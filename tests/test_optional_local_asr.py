"""Resource policy tests. No local model or network is needed."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

from chatvoice.asr import get_asr_channels
from chatvoice.asr_routing import local_asr_devices


@pytest.fixture
def app_for(monkeypatch, tmp_path):
    monkeypatch.setenv("CHATARCH_HOME", str(tmp_path / "chatarch"))
    monkeypatch.setenv("CHATVOICE_HOME", str(tmp_path / "voice"))
    for name in ("CHATVOICE_ASR_PLAN_API_KEY", "CHATVOICE_ASR_API_URL", "ASR_API_URL",
                 "CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED", "CHATVOICE_LOCAL_ASR_DEVICES"):
        monkeypatch.delenv(name, raising=False)
    module_name = "chatvoice.web.legacy_app"

    def load(devices="cpu", default="auto", prewarm=True):
        if devices is not None:
            monkeypatch.setenv("CHATVOICE_LOCAL_ASR_DEVICES", devices)
        monkeypatch.setenv("CHATVOICE_ASR_CHANNEL", default)
        monkeypatch.setenv("CHATVOICE_ASR_PREWARM", "1" if prewarm else "0")
        sys.modules.pop(module_name, None)
        app = importlib.import_module(module_name)
        monkeypatch.setattr(app, "MEETING_DB_PATH", tmp_path / "meetings.sqlite3")
        monkeypatch.setattr(app, "_get_cached_funasr_model", lambda *_: pytest.fail("unexpected local load"))
        monkeypatch.setattr(app, "_api_server_asr", lambda *_: pytest.fail("unexpected HTTP provider"))
        return app

    yield load
    sys.modules.pop(module_name, None)


def upload(client, channel=None):
    return client.post("/api/asr", data={"channel": channel} if channel else {},
                       files={"file": ("test.wav", b"RIFFtest", "audio/wav")})


def test_allowed_device_values():
    assert local_asr_devices(None) == ("cpu", "gpu")
    assert local_asr_devices("CPU, GPU") == ("cpu", "gpu")
    for invalid in ("cuda", "cpu,none", "cpu,cpu", "cpu,"):
        with pytest.raises(ValueError, match="CHATVOICE_LOCAL_ASR_DEVICES"):
            local_asr_devices(invalid)


@pytest.mark.parametrize("device,blocked", [("cpu", "gpu"), ("gpu", "cpu")])
def test_allowlist_applies_to_discovery_prewarm_upload_and_stream(app_for, monkeypatch, device, blocked):
    app = app_for(device)
    allowed, denied = f"funasr-{device}", f"funasr-{blocked}"
    loads = []
    monkeypatch.setattr(app, "_get_cached_funasr_model", lambda model, target: loads.append(target))
    monkeypatch.setattr(app, f"_funasr_{device}_asr", lambda *_: app.normalize_asr_result(allowed, "文本"))
    assert denied not in get_asr_channels()["channels"]
    with TestClient(app.app) as client:
        assert loads == ["cpu" if device == "cpu" else app.FUNASR_GPU_DEVICE]
        channels = client.get("/api/asr/channels").json()
        assert channels["local_devices"] == [device]
        assert allowed in channels["channels"] and denied not in channels["channels"]
        assert channels["routing"]["actual"] == allowed
        models = client.get("/api/channels").json()
        assert denied not in {item["id"] for item in models["channels"]}
        assert models["routing"]["asr"]["order"] == ["volcengine-plan", "api-server", allowed]
        assert client.get("/api/asr/health", params={"selected": denied}).status_code == 400
        assert upload(client).json()["meta"]["actual_channel"] == allowed
        rejected = upload(client, denied)
        assert rejected.status_code == 400
        assert "未启用" in rejected.json()["detail"]
        with client.websocket_connect("/ws/asr/stream") as socket:
            assert socket.receive_json()["demo_event"] == "asr.stream.ready"
            socket.send_json({"type": "asr.stream.start", "channel": denied})
            assert "未启用" in socket.receive_json()["message"]


def test_typed_none_profile_keeps_web_available_without_inference(app_for, tmp_path):
    from chatenv import EnvStore, get_paths
    from chatvoice.config import ChatVoiceConfig

    store = EnvStore(get_paths(tmp_path / "chatarch").envs_dir)
    store.save_active(ChatVoiceConfig, {"CHATVOICE_LOCAL_ASR_DEVICES": "none"})
    app = app_for(None)
    assert get_asr_channels()["local_devices"] == []
    with TestClient(app.app) as client:
        assert client.get("/").status_code == 200
        health = client.get("/api/heartbeat").json()
        assert health["ok"] is True
        assert health["asr"]["status"] == "unavailable"
        assert health["asr"]["prewarm_status"] == "skipped"
        assert health["asr"]["device"] is None
        assert health["asr"]["local_devices"] == []
        routing = client.get("/api/asr/health").json()
        assert routing["actual"] is None and routing["fallback_reason"] == "unavailable"
        assert routing["local_devices"] == []
        assert upload(client).status_code == 503


def test_remote_only_no_local_fallback_on_outage(app_for, monkeypatch):
    monkeypatch.setenv("CHATVOICE_ASR_API_URL", "https://asr.example.test/transcribe")
    app = app_for("none")
    with TestClient(app.app) as client:
        assert client.get("/api/heartbeat").json()["asr"]["status"] == "unverified"
        monkeypatch.setattr(app, "_api_server_asr", lambda *_: app.normalize_asr_result("api-server", "文本"))
        assert upload(client).json()["meta"]["actual_channel"] == "api-server"

        def outage(*args):
            raise app.ApiServerAsrError("network")

        monkeypatch.setattr(app, "_api_server_asr", outage)
        assert upload(client).status_code == 503
        assert client.get("/api/asr/health").json()["actual"] is None
        assert client.get("/api/heartbeat").json()["ok"] is True


def test_disabled_default_needs_explicit_reselection(app_for, monkeypatch):
    monkeypatch.setenv("CHATVOICE_ASR_API_URL", "https://asr.example.test/transcribe")
    app = app_for("cpu", default="funasr-gpu")
    with TestClient(app.app) as client:
        assert upload(client).status_code == 400
        assert client.get("/api/asr/channels").json()["routing"]["actual"] is None
        monkeypatch.setattr(app, "_funasr_cpu_asr", lambda *_: app.normalize_asr_result("funasr-cpu", "文本"))
        assert upload(client, "funasr-cpu").status_code == 200
        with client.websocket_connect("/ws/asr/stream") as socket:
            assert socket.receive_json()["channel"] is None
            socket.send_bytes(b"\0\0")
            assert socket.receive_json()["demo_event"] == "asr.stream.error"


def test_optional_prewarm_failure_is_nonfatal(app_for, monkeypatch):
    app = app_for("cpu")

    def failed(*args):
        raise ImportError("local inference not installed")

    monkeypatch.setattr(app, "_get_cached_funasr_model", failed)
    with TestClient(app.app) as client:
        health = client.get("/api/heartbeat").json()
        assert health["ok"] is True
        assert health["asr"]["prewarm_status"] == "failed"
        assert health["asr"]["status"] == "unavailable"
        assert health["asr"]["funasr_model_warm"] is False
        assert client.get("/api/status").status_code == 200
