"""Offline service contract: owner isolation, actual WAV/MP3 and bounded upstreams."""
import asyncio
import base64
import copy
import hashlib
import io
import json
from pathlib import Path
import shutil
import stat
import struct
import wave

import pytest

from chatvoice import speech_service as service
from chatvoice.speech_service import SpeechAudio, SpeechError, SpeechService


def wav(seconds=3, rate=16000, channels=1, width=2, *, silent=False):
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(width)
        stream.setframerate(rate)
        # Audible deterministic samples, not an upstream fixture claiming real inference.
        sample = (b"\0" * width) if silent else (b"\x10\x27" + b"\0" * max(0, width - 2))[:width]
        stream.writeframes(sample * channels * int(seconds * rate))
    return output.getvalue()


def run(coro):
    return asyncio.run(coro)


def catalog():
    return {"providers": [
        {"id": "qwen3-tts-self", "managedConnection": True, "managedModel": "Qwen3-TTS-12Hz-1.7B-Base",
         "managedLanguages": ["auto", "zh", "ja", "en", "ko", "de", "fr", "ru", "pt", "es", "it"],
         "managedVoices": [{"id": "rex-qr-06"}, {"id": "rex-qr-07"}]},
        {"id": "cosyvoice-self", "managedConnection": True, "managedModel": "Fun-CosyVoice3-0.5B-2512",
         "managedVoices": [{"id": "rex-magic-02"}]},
    ]}


@pytest.fixture
def lab(tmp_path):
    result = SpeechService("http://127.0.0.1:18189", tmp_path / "speech", lab_origin="https://voice.example")
    result.calls = []

    async def request(route, payload=None, **kwargs):
        result.calls.append((route, payload, kwargs))
        if route == "/api/catalog":
            return copy.deepcopy(catalog())
        if route == "/api/samples":
            return {"candidates": [{"id": "rex-qr-07", "transcript": "这是原声逐字稿。", "wavUrl": "http://evil.invalid/reference.wav"}]}
        if kwargs.get("binary"):
            return wav()
        assert route == "/api/action"
        return {"ok": True, "provider": payload["provider"], "model": payload["model"], "mime": "audio/wav",
                "audioBase64": base64.b64encode(wav(0.3)).decode()}

    result._request_lab = request
    return result


def register(lab, owner="alice", **kwargs):
    return run(lab.create_voice(owner, kwargs.pop("name", "我的声音"), kwargs.pop("reference_audio_base64", base64.b64encode(wav()).decode()),
                                kwargs.pop("prompt_text", "这是我的参考原声。"), consent=kwargs.pop("consent", True), **kwargs))


def test_builtin_registry_keeps_owner_boundary_and_actual_model_pairs(lab):
    assert run(lab.list_voices("alice")) == []
    voices = run(lab.list_voices("owner", allow_builtin_rex=True))
    assert [(v["id"], v["model"]) for v in voices] == [
        ("rex-qr-07", "qwen3-tts"), ("rex-qr-06", "qwen3-tts"), ("rex-magic-02", "cosyvoice3")]
    assert voices[0]["default_model"] == "qwen3-tts" and voices[0]["models"] == ["qwen3-tts", "cosyvoice3"]
    assert voices[0]["model_limits"] == {model: {"max_input_characters": 1000, "available": True}
                                         for model in ["qwen3-tts", "cosyvoice3"]}
    assert all(v["available"] and v["verification"] == "configured" for v in voices)
    assert sum(v["default"] for v in voices) == 1
    assert not any("reference" in v or "prompt_text" in v for v in voices)
    with pytest.raises(SpeechError) as failure:
        run(lab.synthesize("member", "你好"))
    assert failure.value.status == 403
    assert all(path != "/api/action" for path, _, _ in lab.calls)


def test_default_rex_synthesis_pins_qwen_and_has_complete_metadata(lab):
    result = run(lab.synthesize("owner", "你好", allow_builtin_rex=True))
    assert result == SpeechAudio(wav(0.3), "audio/wav", "Qwen3-TTS-12Hz-1.7B-Base", "rex-qr-07", "qwen3-tts-self")
    payload = lab.calls[-1][1]
    assert payload == {"provider": "qwen3-tts-self", "action": "tts", "consent": True, "credentials": {},
                       "model": "Qwen3-TTS-12Hz-1.7B-Base", "voiceId": "rex-qr-07", "text": "你好", "instruction": ""}


@pytest.mark.parametrize("language", service.QWEN_LANGUAGES)
def test_optional_language_preserved_for_qwen_only(lab, language):
    run(lab.synthesize("owner", "テスト", language=language, allow_builtin_rex=True))
    assert lab.calls[-1][1]["language"] == language
    lab.calls.clear()
    with pytest.raises(SpeechError) as err:
        run(lab.synthesize("owner", "テスト", model="cosyvoice3", language=language, allow_builtin_rex=True))
    assert err.value.status == 400 and not lab.calls


@pytest.mark.parametrize("languages", [None, ["zh"], "ja"])
def test_explicit_language_fails_closed_on_legacy_lab(lab, languages, monkeypatch):
    async def legacy():
        row = catalog()["providers"][0]
        if languages is None:
            del row["managedLanguages"]
        else:
            row["managedLanguages"] = languages
        return {row["id"]: row}

    monkeypatch.setattr(lab, "_catalog", legacy)
    with pytest.raises(SpeechError) as err:
        run(lab.synthesize("owner", "テスト", language="ja", allow_builtin_rex=True))
    assert err.value.code == "language_unavailable" and not lab.calls
    run(lab.synthesize("owner", "你好", allow_builtin_rex=True))
    assert "language" not in lab.calls[-1][1]


@pytest.mark.parametrize("alias", ["qwen3-tts", "qwen3-tts-self", "Qwen3-TTS-12Hz-1.7B-Base", "Qwen/Qwen3-TTS-12Hz-1.7B-Base"])
def test_qwen_model_aliases_are_explicit(lab, alias):
    assert run(lab.synthesize("owner", "你好", model=alias, allow_builtin_rex=True)).provider == "qwen3-tts-self"


def test_rex_cosy_uses_only_controlled_reference_and_zero_shot(lab):
    audio = run(lab.synthesize("owner", "你好", model="cosyvoice3", allow_builtin_rex=True))
    assert audio.model == "Fun-CosyVoice3-0.5B-2512"
    payload = lab.calls[-1][1]
    assert payload["provider"] == "cosyvoice-self" and payload["voiceId"] == "rex-qr-07"
    assert payload["promptText"] == "这是原声逐字稿。" and payload["instruction"] == ""
    assert base64.b64decode(payload["audioBase64"]) == wav()
    assert any(path == "/audio/samples/rex-qr-07.wav" for path, _, _ in lab.calls)
    assert all("evil.invalid" not in path for path, _, _ in lab.calls)


@pytest.mark.parametrize("kwargs", [{"input": ""}, {"input": "字" * 1001}, {"response_format": "pcm"},
                                     {"response_format": []}, {"voice": "../../other"}, {"model": "unknown"},
                                     {"language": "xx"}, {"language": []}, {"language": ""}])
def test_invalid_synthesis_never_calls_model(lab, kwargs):
    with pytest.raises(SpeechError):
        run(lab.synthesize("owner", **{"input": "你好", "allow_builtin_rex": True, **kwargs}))
    assert not lab.calls


def test_custom_voice_is_private_persistent_and_owner_bound(lab):
    voice = register(lab)
    assert voice["id"].startswith("usr-") and voice["kind"] == "custom"
    assert set(voice) == {"id", "name", "model", "kind", "default", "formats", "available", "verification",
                          "default_model", "models", "max_input_characters", "model_limits"}
    directory = lab.root / "owners" / hashlib.sha256(b"alice").hexdigest() / voice["id"]
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    for file in directory.iterdir():
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert run(lab.list_voices("bob")) == []
    with pytest.raises(SpeechError) as missing:
        run(lab.synthesize("bob", "你好", voice["id"]))
    assert missing.value.status == 404
    result = run(lab.synthesize("alice", "你好", voice["id"]))
    assert result.voice == voice["id"] and result.provider == "qwen3-tts-self"
    assert lab.calls[-1][1]["promptText"] == "这是我的参考原声。"
    # A new service instance reads the same private registry rather than process memory.
    other = SpeechService(lab.lab_url, lab.root, lab_origin=lab.lab_origin)
    other._request_lab = lab._request_lab
    assert run(other.list_voices("alice"))[0]["id"] == voice["id"]


def test_owner_input_never_becomes_a_filesystem_path(lab):
    voice = register(lab, owner="../../bob")
    assert (lab.root / "owners" / hashlib.sha256(b"../../bob").hexdigest() / voice["id"]).is_dir()


def test_delete_is_owner_scoped_and_builtin_cannot_be_deleted(lab):
    voice = register(lab)
    with pytest.raises(SpeechError) as failure:
        run(lab.delete_voice("bob", voice["id"]))
    assert failure.value.status == 404
    with pytest.raises(SpeechError):
        run(lab.delete_voice("alice", "rex-qr-07"))
    assert run(lab.delete_voice("alice", voice["id"])) == {"id": voice["id"], "deleted": True}
    assert run(lab.list_voices("alice")) == []
    with pytest.raises(SpeechError) as deleted:
        run(lab.synthesize("alice", "你好", voice["id"]))
    assert deleted.value.status == 404


@pytest.mark.parametrize("kwargs", [{"consent": False}, {"consent": 1}, {"model": "cosyvoice3"},
                                     {"name": ""}, {"name": "n" * 81}, {"name": "bad\nname"},
                                     {"prompt_text": " "}, {"prompt_text": "文" * 501},
                                     {"reference_audio_base64": "data:audio/wav;base64,AAAA"},
                                     {"reference_audio_base64": "http://example.invalid/audio.wav"}])
def test_invalid_registration_is_rejected_without_storing_a_voice(lab, kwargs):
    with pytest.raises(SpeechError) as error:
        register(lab, **kwargs)
    assert error.value.status == 400
    assert not list((lab.root / "owners").glob("*/*/metadata.json"))


@pytest.mark.parametrize("audio", [wav(2.99), wav(30.01), wav(rate=8000), wav(rate=96000),
                                    wav(channels=3), wav(width=1), wav(width=4), wav(silent=True),
                                    wav()[:-2], wav() + b"trailing", b"not audio"])
def test_registered_wav_constraints_validate_the_complete_file(lab, audio):
    with pytest.raises(SpeechError) as error:
        register(lab, reference_audio_base64=base64.b64encode(audio).decode())
    assert error.value.status == 400


def test_reference_size_limit_is_not_just_a_duration_limit(lab):
    audio = wav(25, rate=48000, channels=2)
    assert len(audio) > service.MAX_REFERENCE_BYTES
    with pytest.raises(SpeechError):
        register(lab, reference_audio_base64=base64.b64encode(audio).decode())


def test_voice_quota_is_atomic_across_concurrent_registrations(lab):
    lab.max_voices = 1

    async def compete():
        return await asyncio.gather(*[lab.create_voice("alice", "声", base64.b64encode(wav()).decode(), "原声", consent=True)
                                      for _ in range(2)], return_exceptions=True)

    results = run(compete())
    assert sum(isinstance(result, dict) for result in results) == 1
    errors = [result for result in results if isinstance(result, SpeechError)]
    assert len(errors) == 1 and errors[0].code == "voice_quota_exceeded"
    assert len(run(lab.list_voices("alice"))) == 1
    assert register(lab, owner="bob")["id"]


def test_total_byte_quota_is_independent_of_voice_count(lab):
    lab.max_owner_bytes = service.MAX_REFERENCE_BYTES
    audio = base64.b64encode(wav(20, rate=48000, channels=2)).decode()
    register(lab, reference_audio_base64=audio)
    with pytest.raises(SpeechError) as failure:
        register(lab, reference_audio_base64=audio)
    assert failure.value.code == "voice_quota_exceeded"


def test_symlink_root_and_replaced_reference_are_rejected(tmp_path, lab):
    other = tmp_path / "outside"
    other.mkdir()
    link = tmp_path / "linked-store"
    link.symlink_to(other, target_is_directory=True)
    with pytest.raises(SpeechError):
        SpeechService("", link)
    voice = register(lab)
    reference = next((lab.root / "owners").glob("*/" + voice["id"] + "/reference.wav"))
    reference.unlink()
    outside = other / "secret.wav"
    outside.write_bytes(wav())
    reference.symlink_to(outside)
    with pytest.raises(SpeechError) as failure:
        run(lab.synthesize("alice", "你好", voice["id"]))
    assert failure.value.code == "voice_storage_unavailable"
    assert outside.read_bytes() == wav()


def test_reference_digest_prevents_silent_voice_replacement(lab):
    voice = register(lab)
    reference = next((lab.root / "owners").glob("*/" + voice["id"] + "/reference.wav"))
    changed = bytearray(reference.read_bytes())
    changed[-1] ^= 1
    reference.write_bytes(changed)
    with pytest.raises(SpeechError) as failure:
        run(lab.synthesize("alice", "你好", voice["id"]))
    assert failure.value.code == "voice_storage_unavailable"


def test_unconfigured_catalog_does_not_advertise_or_call_models(lab):
    async def request(route, payload=None, **kwargs):
        assert route == "/api/catalog"
        return {"providers": [{"id": "qwen3-tts-self", "managedConnection": False}]}

    lab._request_lab = request
    assert not any(v["available"] for v in run(lab.list_voices("owner", allow_builtin_rex=True)))
    with pytest.raises(SpeechError) as failure:
        run(lab.synthesize("owner", "你好", allow_builtin_rex=True))
    assert failure.value.status == 503


def test_explicit_cloud_voice_uses_its_default_model_but_never_acts_as_fallback(lab):
    calls = []

    async def cloud(text, voice, format):
        calls.append((text, voice, format))
        return SpeechAudio(wav(0.3), "audio/wav", "doubao-seed-tts-2.0", voice, "volcengine")

    lab.cloud_adapter = cloud
    lab.cloud_voices = {"yunzhou-id": {"id": "yunzhou-id", "name": "云舟", "model": "yunzhou"}}
    output = run(lab.synthesize("alice", "你好", "yunzhou-id"))
    assert output.provider == "volcengine" and output.model == "doubao-seed-tts-2.0"
    assert calls == [("你好", "yunzhou-id", "wav")]

    async def broken(*args, **kwargs):
        raise SpeechError(503, "upstream_error", "模型不可用")

    lab._request_lab = broken
    with pytest.raises(SpeechError) as error:
        run(lab.synthesize("owner", "你好", allow_builtin_rex=True))
    assert error.value.status == 503 and len(calls) == 1


def test_cloud_limits_are_in_catalog_and_enforced_before_adapter(lab):
    calls = []

    async def cloud(text, voice, format):
        calls.append(text)
        return SpeechAudio(wav(0.3), "audio/wav", "doubao-seed-tts-2.0", voice, "volcengine")

    lab.cloud_adapter = cloud
    lab.cloud_voices = {"yunzhou-id": {"id": "yunzhou-id", "name": "云舟", "model": "yunzhou"}}
    row = next(v for v in run(lab.list_voices("alice")) if v["id"] == "yunzhou-id")
    assert row["default_model"] == "yunzhou" and row["models"] == ["yunzhou"]
    assert row["max_input_characters"] == row["model_limits"]["yunzhou"]["max_input_characters"] == 800
    for model in [None, "yunzhou"]:
        with pytest.raises(SpeechError) as failure:
            run(lab.synthesize("alice", "字" * 801, "yunzhou-id", model=model))
        assert failure.value.status == 400
    assert calls == []
    run(lab.synthesize("alice", "字" * 800, "yunzhou-id"))
    assert len(calls) == 1


@pytest.mark.parametrize("change", [{"provider": "other"}, {"model": "other"}, {"ok": False},
                                    {"audioBase64": "invalid!"}, {"audioBase64": base64.b64encode(wav(0.3)[:-3]).decode()},
                                    {"mime": "text/html"}])
def test_upstream_metadata_and_audio_are_verified(lab, change):
    original = lab._request_lab

    async def request(route, payload=None, **kwargs):
        data = await original(route, payload, **kwargs)
        return {**data, **change} if payload else data

    lab._request_lab = request
    with pytest.raises(SpeechError) as failure:
        run(lab.synthesize("owner", "你好", allow_builtin_rex=True))
    assert failure.value.status == 502


def test_wav_mp3_roundtrip_and_runtime_cleanup(lab):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is required for the actual audio codec test")
    output = run(lab.synthesize("owner", "你好", response_format="mp3", allow_builtin_rex=True))
    assert output.media_type == "audio/mpeg" and len(output.data) > 500
    decoded = lab._audio(output.data, "audio/mpeg", "wav")
    duration, rate, channels = service._wav_info(decoded)
    assert 0.25 < duration < 0.5 and rate == 24000 and channels == 1
    assert list(lab.runtime.iterdir()) == []
    with pytest.raises(SpeechError):
        lab._audio(b"#EXTM3U\nhttp://example.invalid/snoop", "audio/mpeg", "wav")
    assert list(lab.runtime.iterdir()) == []


@pytest.mark.parametrize("status,body,expected", [(400, '{"error":"HTTP 429: busy secret"}', 429),
                                                  (400, '{"error":"HTTP 503: secret"}', 503),
                                                  (400, '{"error":"响应超过 150 秒 secret"}', 504),
                                                  (400, '{"error":"secret internal path"}', 502),
                                                  (503, "secret", 503), (302, "secret", 502)])
def test_http_errors_are_bounded_sanitized_and_never_retried(tmp_path, status, body, expected):
    from aiohttp import web

    async def scenario():
        calls = []

        async def handler(request):
            calls.append((request.method, request.headers.get("Host"), request.headers.get("Origin")))
            return web.Response(status=status, text=body, headers={"Location": "/redirected"})

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        api = SpeechService(f"http://127.0.0.1:{port}", tmp_path / "http-store", lab_origin="https://voice.example")
        try:
            with pytest.raises(SpeechError) as error:
                await api._request_lab("/api/action", {"text": "hello"})
            assert error.value.status == expected
            assert "secret" not in str(error.value)
            assert calls == [("POST", "voice.example", "https://voice.example")]
        finally:
            await runner.cleanup()

    run(scenario())


def test_http_streaming_body_limit_without_content_length(tmp_path, monkeypatch):
    from aiohttp import web

    monkeypatch.setattr(service, "MAX_RESPONSE_BYTES", 64)

    async def scenario():
        async def handler(request):
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b"x" * 65)
            await response.write_eof()
            return response

        app = web.Application()
        app.router.add_post("/api/action", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        api = SpeechService(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", tmp_path / "http-store",
                            lab_origin="https://voice.example")
        try:
            with pytest.raises(SpeechError) as error:
                await api._request_lab("/api/action", {})
            assert error.value.code == "upstream_too_large"
        finally:
            await runner.cleanup()

    run(scenario())
