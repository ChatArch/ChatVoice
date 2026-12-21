"""Bounded microphone HTTPS fallback. No network or model downloads."""
import asyncio
import io
import sys
import threading
import types
import wave

import httpx
import pytest

from chatvoice.asr_routing import AsrRouter
from test_asr_plan_routing import settings
from test_meeting_audio_storage import audio_app, _login  # noqa: F401


ENDPOINT = "/api/asr/segment"
HEADERS = {"content-type": "application/octet-stream"}
PCM = b"\x01\x00" * 1600


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://app.example.test")


@pytest.fixture
def mobile(audio_app, monkeypatch):
    app = audio_app
    # Even an eligible Plan is never used by the dedicated local path.
    app._ASR_ROUTER = AsrRouter(settings(), api_server_configured=True, local_devices=("cpu",))
    monkeypatch.setattr(app, "QWEN_ASR", True)
    monkeypatch.setattr(app, "ASR_API_URL", "http://127.0.0.1:18731/asr")

    def prohibited(*args, **kwargs):
        pytest.fail("unexpected storage, cloud, or file route")

    for name in ("_write_upload_to_temp", "_doubao_asr", "_plan_asr", "transcribe_audio_bytes"):
        monkeypatch.setattr(app, name, prohibited)
    return app


def test_raw_pcm_converted_in_memory_for_guest_and_account(mobile, monkeypatch):
    calls = []

    def recognize(wav, filename, *, timeout):
        with wave.open(io.BytesIO(wav)) as audio:
            assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (16000, 1, 2)
            calls.append(audio.readframes(audio.getnframes()))
        assert filename.endswith(".wav") and timeout <= 22
        return {"corrected_text": "录音测试"}

    monkeypatch.setattr(mobile, "_api_server_asr", recognize)

    async def flow():
        async with _client(mobile) as client:
            for signed_in in (False, True):
                if signed_in:
                    await _login(client, mobile, "mobile-asr@example.test")
                data = PCM * (80 if signed_in else 1)
                response = await client.post(ENDPOINT, headers=HEADERS, content=data)
                assert response.status_code == 200
                assert response.headers["cache-control"] == "no-store"
                assert response.json() == {"text": "录音测试", "channel": "api-server", "fallback_reason": None}
                assert calls[-1] == data
            assert len(calls) == 2
            assert mobile._ASR_HEALTH["inflight"] == 0 and mobile._ASR_HEALTH["last_channel"] == "api-server"
            assert mobile._ASR_ROUTER.health.view("api-server")["state"] == "available"

    asyncio.run(flow())


def test_bad_or_silent_segments_never_invoke_inference(mobile, monkeypatch):
    monkeypatch.setattr(mobile, "_segment_text", lambda *_: pytest.fail("unexpected provider"))

    async def chunks():
        yield bytes(150000)
        yield bytes(106002)

    async def flow():
        async with _client(mobile) as client:
            for data, headers, code in (
                (b"", HEADERS, 400), (b"x", HEADERS, 400), (PCM, {}, 415),
                (PCM, {"content-type": "audio/wav"}, 415), (bytes(256002), HEADERS, 413),
                (chunks(), HEADERS, 413), (PCM, {**HEADERS, "content-length": "3"}, 400),
                (PCM, {**HEADERS, "content-length": "abc"}, 400),
            ):
                assert (await client.post(ENDPOINT, headers=headers, content=data)).status_code == code
            for channel in ("volcengine-plan", "doubao-web", "stub-local", "funasr-gpu", "unknown"):
                r = await client.post(ENDPOINT, params={"channel": channel}, headers=HEADERS, content=PCM)
                assert r.status_code == 400
            r = await client.post(ENDPOINT, headers=HEADERS, content=bytes(3200))
            assert r.status_code == 200 and r.json() == {"text": "", "channel": "api-server", "fallback_reason": None}
            assert mobile._ASR_HEALTH["inflight"] == 0 and mobile._ASR_HEALTH["last_started_at"] is None

    asyncio.run(flow())


def test_only_loopback_qwen_or_enabled_local_models_are_permitted(mobile, monkeypatch):
    monkeypatch.setattr(mobile, "QWEN_ASR", False)
    monkeypatch.setattr(mobile, "ASR_API_URL", "https://external.example.test/asr")
    calls = []

    def local(channel, pcm):
        calls.append(channel)
        return "本地"

    monkeypatch.setattr(mobile, "_segment_text", local)

    async def flow():
        async with _client(mobile) as client:
            assert (await client.post(ENDPOINT + "?channel=api-server", headers=HEADERS, content=PCM)).status_code == 400
            assert (await client.post(ENDPOINT, headers=HEADERS, content=PCM)).json()["channel"] == "funasr-cpu"
            mobile._ASR_ROUTER = AsrRouter(settings(), api_server_configured=True, local_devices=())
            assert (await client.post(ENDPOINT, headers=HEADERS, content=PCM)).status_code == 503
            assert calls == ["funasr-cpu"]

    asyncio.run(flow())


def test_manual_errors_do_not_fallback_and_auto_retries_only_locally(mobile, monkeypatch):
    attempts = []
    def transcribe(channel, pcm):
        attempts.append(channel)
        if channel == "api-server":
            raise mobile.ApiServerAsrError("network", "PRIVATE DIAGNOSTIC")
        return "本地测试"
    monkeypatch.setattr(mobile, "_segment_text", transcribe)

    async def flow():
        async with _client(mobile) as client:
            response = await client.post(ENDPOINT, headers=HEADERS, content=PCM)
            assert response.json() == {"text": "本地测试", "channel": "funasr-cpu", "fallback_reason": "network"}
            assert attempts == ["api-server", "funasr-cpu"]
            assert (await client.post(ENDPOINT, headers=HEADERS, content=PCM)).json() == response.json()
            assert attempts[-1] == "funasr-cpu" and len(attempts) == 3
            manual = await client.post(ENDPOINT + "?channel=api-server", headers=HEADERS, content=PCM)
            assert manual.status_code == 503 and "PRIVATE" not in manual.text
            assert len(attempts) == 4 and attempts[-1] == "api-server"
            assert mobile._ASR_HEALTH["inflight"] == 0 and "PRIVATE" not in str(mobile._ASR_HEALTH)

    asyncio.run(flow())


def test_timeout_does_not_release_a_running_worker_or_leave_inflight(mobile, monkeypatch):
    gate = threading.Event()
    begun = threading.Event()
    def slow(*args):
        begun.set()
        gate.wait(3)
        return "late"
    monkeypatch.setattr(mobile, "_segment_text", slow)
    monkeypatch.setattr(mobile, "_SEGMENT_WORKERS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(mobile, "_SEGMENT_TIMEOUT", .2)

    async def flow():
        try:
            async with _client(mobile) as client:
                result = await client.post(ENDPOINT, headers=HEADERS, content=PCM)
                assert result.status_code == 504 and begun.is_set()
                assert mobile._ASR_HEALTH["inflight"] == 0
                assert not mobile._SEGMENT_WORKERS.acquire(blocking=False)
                assert (await client.post(ENDPOINT, headers=HEADERS, content=PCM)).status_code == 503
        finally:
            gate.set()

    asyncio.run(flow())
    assert mobile._SEGMENT_WORKERS.acquire(blocking=False)


def test_funasr_receives_memory_samples_only(mobile, monkeypatch):
    class Samples:
        def astype(self, dtype):
            assert dtype == "float32"
            return self
        def __truediv__(self, scale):
            assert scale == 32768
            return "samples"

    def frombuffer(data, dtype):
        assert data == PCM and dtype == "<i2"
        return Samples()

    def generate(input, language, use_itn):
        assert input == "samples" and language == "zh" and use_itn
        return [{"text": "<|zh|>本地合成测试"}]
    monkeypatch.setitem(sys.modules, "numpy", types.SimpleNamespace(frombuffer=frombuffer))
    monkeypatch.setattr(mobile, "_get_cached_funasr_model",
                        lambda model, device: (types.SimpleNamespace(generate=generate), threading.Lock()))
    assert mobile._segment_text("funasr-cpu", PCM) == "本地合成测试。"


def test_client_disconnect_does_not_enter_the_inference_queue(mobile, monkeypatch):
    async def disconnected():
        raise mobile.ClientDisconnect()
        yield b""  # Async generator like Request.stream.

    request = types.SimpleNamespace(headers=HEADERS, stream=disconnected)
    monkeypatch.setattr(mobile, "_segment_text", lambda *_: pytest.fail("unexpected inference"))
    with pytest.raises(mobile.HTTPException) as exc:
        asyncio.run(mobile.asr_segment(request))
    assert exc.value.status_code == 400 and mobile._ASR_HEALTH["inflight"] == 0


def test_loopback_disables_http_proxy_and_refuses_redirects(mobile, monkeypatch):
    seen = []
    class Opener:
        def open(self, request, *, timeout):
            seen.append((request.full_url, timeout))
            raise TimeoutError
    def opener(proxy, block):
        assert proxy.proxies == {}
        assert block().redirect_request(None, None, 302, "", {}, "https://external.example.test") is None
        return Opener()
    monkeypatch.setattr(mobile.urllib.request, "build_opener", opener)
    with pytest.raises(mobile.ApiServerAsrError) as exc:
        mobile._segment_text("api-server", PCM)
    assert exc.value.reason == "timeout"
    assert seen == [(mobile.ASR_API_URL, 22)]
