"""The optional local TTS path must never silently use a cloud credential."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from chatvoice import kokoro_tts as kokoro
from test_tts_api import MP3, Response
from test_tts_web import app_module  # noqa: F401
from test_voice_library import make_release


@pytest.fixture
def local_python(tmp_path):
    interpreter = tmp_path / "venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to(sys.executable)
    models = tmp_path / "models" / "kokoro-1.1-zh"
    models.mkdir(parents=True)
    for name in ("config.json", "kokoro-v1.1-zh.onnx", "voices-v1.1-zh.bin"):
        (models / name).touch()
    return str(interpreter)


def test_local_worker_uses_short_lived_isolated_process_and_pipes(monkeypatch, local_python):
    text = "演示文字"
    monkeypatch.setenv("CHATVOICE_TTS_API_KEY", "sensitive")

    def run(args, **kwargs):
        assert args[:3] == [local_python, "-I", "-B"]
        assert text not in str(args)
        assert json.loads(kwargs["input"]) == [text, "zf_001", "mp3"]
        assert kwargs["timeout"] == 50
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["stdout"] == subprocess.PIPE
        assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == "-1"
        assert "CHATVOICE_TTS_API_KEY" not in kwargs["env"]
        with pytest.raises(kokoro.KokoroError) as busy:
            kokoro.synthesize(local_python, text, "zf_001", "wav")
        assert busy.value.status == 429
        return subprocess.CompletedProcess(args, 0, stdout=MP3)

    monkeypatch.setattr(subprocess, "run", run)
    assert kokoro.synthesize(local_python, text, "zf_001", "mp3") == MP3


def test_worker_failure_timeout_and_invalid_audio_are_safe_and_release_slot(monkeypatch, local_python):
    cases = [
        (OSError("secret"), 503),
        (subprocess.TimeoutExpired("secret", 50), 504),
        (subprocess.CompletedProcess([], 0, stdout=b"secret"), 502),
        (subprocess.CompletedProcess([], 1, stdout=MP3), 502),
    ]
    for outcome, status in cases:
        def run(*args, **kwargs):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        monkeypatch.setattr(subprocess, "run", run)
        with pytest.raises(kokoro.KokoroError) as error:
            kokoro.synthesize(local_python, "你好", "zm_010", "mp3")
        assert error.value.status == status
        assert "secret" not in str(error.value)


def test_local_default_isolated_from_cloud_and_status_does_not_launch_worker(app_module, local_python, monkeypatch):
    monkeypatch.setattr(app_module, "KOKORO_PYTHON", local_python)
    calls = []
    monkeypatch.setattr(kokoro, "synthesize", lambda *args: calls.append(args) or MP3)
    monkeypatch.setattr(app_module.tts_api, "_open_request", lambda *_a, **_k: Response(MP3))
    client = TestClient(app_module.app)
    status = client.get("/api/status?models=0").json()
    assert local_python not in json.dumps(status)
    assert status["tts"]["provider"] == "kokoro"
    assert status["audio_channels"]["default_channel"] == "tts-kokoro"
    channels = {c["id"]: c for c in status["audio_channels"]["channels"]}
    local = channels["tts-kokoro"]
    assert local["active"] and local["selectable"] and local["kind"] == "local"
    assert local["health"]["state"] == "unverified"
    assert local["max_chars"] == 80
    assert [v["id"] for v in local["voices"]] == list(kokoro.VOICES)
    assert channels["tts-openai"]["voices"][0]["id"] == "speaker-one"
    assert not calls
    result = client.post("/api/tts", json={"text": "你好"})
    assert result.status_code == 200 and result.content == MP3
    assert result.headers["x-tts-channel"] == "tts-kokoro"
    assert result.headers["x-tts-voice"] == "zf_001"
    assert result.headers["cache-control"] == "no-store"
    assert app_module._CHANNEL_HEALTH.view("tts-kokoro")["state"] == "available"
    assert calls == [(local_python, "你好", "zf_001", "mp3")]
    explicit = client.post("/api/tts", json={"text": "Hello", "voice": "speaker-one", "channel": "tts-openai"})
    assert explicit.status_code == 200 and explicit.headers["x-tts-channel"] == "tts-openai"
    assert len(calls) == 1


def test_missing_model_bad_voice_and_overlength_never_fall_back(app_module, monkeypatch, local_python):
    monkeypatch.setattr(app_module, "KOKORO_PYTHON", local_python)
    monkeypatch.setattr(app_module.tts_api, "synthesize", lambda *a, **kw: pytest.fail("cloud fallback"))
    client = TestClient(app_module.app)
    for body in ({"text": "好"*81}, {"text": "好", "channel": "tts-kokoro", "voice": "speaker-one"}):
        assert client.post("/api/tts", json=body).status_code == 400
    assert app_module._CHANNEL_HEALTH.view("tts-kokoro")["state"] == "unverified"
    monkeypatch.setattr(app_module, "KOKORO_PYTHON", str(Path(local_python).with_name("missing")))
    for body in ({"text": "好"}, {"text": "好", "channel": "tts-kokoro"}):
        assert client.post("/api/tts", json=body).status_code == 503


def test_library_kokoro_handoff_requires_the_correct_model(app_module, monkeypatch, tmp_path, local_python):
    from chatvoice.voice_library import import_release, load_library
    root = tmp_path / "library"
    import_release(make_release(tmp_path / "source"), root)
    library = load_library(root)
    monkeypatch.setattr(app_module, "_voice_library", lambda: library)
    monkeypatch.setattr(app_module, "KOKORO_PYTHON", local_python)
    client = TestClient(app_module.app)

    def voice():
        return next(row for row in client.get("/api/voice-library").json()["voices"] if row["id"] == "kokoro-zf")

    assert voice()["synth_channel"] is None
    for clip in library.manifest["clips"]:
        if clip["variant"] == "kokoro-zf":
            clip["model"] = kokoro.MODEL
    assert voice()["synth_channel"] == "tts-kokoro"
    assert voice()["synth_voice"] == "zf_001"
