"""Channel checks use fixed fixtures and never read from a visitor's microphone."""
import asyncio
import io
import json
from pathlib import Path
import subprocess
import urllib.error

import httpx
import pytest

from chatvoice.asr_routing import AsrRouter
from test_asr_plan_routing import settings
from test_meeting_audio_storage import _login, audio_app  # noqa: F401
from test_tts_api import MP3, Response, ndjson, values


def test_plan_silence_cannot_extend_real_speech_success():
    now = [500.0]
    router = AsrRouter(settings(), clock=lambda: now[0])
    router.mark_available(speech_verified=True)
    now[0] += 298
    router.mark_available(speech_verified=False)
    assert router.channel_health("volcengine-plan")["checked_at"] == 500
    now[0] += 4
    assert router.channel_health("volcengine-plan")["state"] == "connected"
    assert router.status()["plan"]["speech_verified"] is False


def test_check_access_rate_limit_and_silence(audio_app, monkeypatch):
    app = audio_app
    calls = []
    app._ASR_ROUTER.settings = settings()

    async def doubao(pcm):
        calls.append(pcm)
        return ""

    async def plan():
        return {"functional": True, "speech_verified": False}

    monkeypatch.setattr(app, "_recognize_doubao_pcm", doubao)
    monkeypatch.setattr(app, "_probe_plan_asr", plan)
    monkeypatch.setattr(app, "_funasr_cpu_asr", lambda data, name: calls.append(data))

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://example.test") as client:
            path = "/api/channels/doubao-web/probe"
            assert (await client.get("/api/channels")).status_code == 200
            assert (await client.post(path)).status_code == 401
            csrf = await _login(client, app, "test-probes@example.test")
            assert (await client.post(path)).status_code == 403
            assert (await client.post(path, headers=csrf)).status_code == 400
            assert (await client.post("/api/channels/no-such-model/probe", headers=csrf)).status_code == 404
            assert (await client.post("/api/channels/tts-edge/probe", headers=csrf)).status_code == 409
            assert calls == []
            result = await client.post(path + "?confirm=true", headers=csrf, json={"audio": "never send this"})
            assert result.json()["health"]["state"] == "connected"
            assert calls == [bytes(16000)]
            assert (await client.post(path + "?confirm=true", headers=csrf)).status_code == 429
            cpu = await client.post("/api/channels/funasr-cpu/probe", headers=csrf)
            assert cpu.json()["health"]["state"] == "connected"
            assert calls[1] == app.pcm16_to_wav_bytes(bytes(16000))
            plan_check = await client.post("/api/channels/volcengine-plan/probe?confirm=true", headers=csrf)
            assert plan_check.json()["health"]["state"] == "connected"
            assert (await client.post("/api/asr/health/probe", headers=csrf)).status_code == 429

    asyncio.run(flow())


def test_readiness_does_not_start_models(audio_app, monkeypatch):
    app = audio_app
    app._ASR_ROUTER.api_server_configured = True
    monkeypatch.setattr(app, "QWEN_ASR", True)
    monkeypatch.setattr(app, "ASR_API_URL", "http://127.0.0.1:9000/asr")
    monkeypatch.setattr(app, "CLONE_LAB_URL", "http://127.0.0.1:9001")
    monkeypatch.setattr(app, "CLONE_LAB_ORIGIN", "https://example.test")
    seen = []

    async def inspect(url, headers=None):
        seen.append(url)
        if url.endswith("/api/managed-health"):
            return {"qwen3-tts-self": {"ready": False}, "cosyvoice-self": {"ready": True}}
        if url.endswith("/healthz"):
            return {"ready": True}
        return {"ok": True}

    monkeypatch.setattr(app, "_local_health_json", inspect)

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://example.test") as client:
            csrf = await _login(client, app, "models@example.test")
            assert (await client.post("/api/channels/clone-lab/probe", headers=csrf)).status_code == 403
            assert seen == []
            monkeypatch.setattr(app, "_clone_lab_access", lambda request: (None, True, ""))
            for channel, state in [("api-server", "connected"), ("funasr-gpu", "idle"),
                                   ("voice-clone-qwen3", "idle"), ("voice-clone-cosyvoice3", "connected"),
                                   ("clone-lab", "connected")]:
                response = await client.post(f"/api/channels/{channel}/probe", headers=csrf)
                assert response.json()["health"]["state"] == state, response.text
            assert seen == ["http://127.0.0.1:9000/healthz"] + ["http://127.0.0.1:9001/api/managed-health"] * 2 + [
                "http://127.0.0.1:9001/api/health"]
            assert not app._FUNASR_MODELS

    asyncio.run(flow())


def test_external_checks_discard_data_and_report_subscription_errors(audio_app, monkeypatch):
    app = audio_app
    for key, value in values().items():
        monkeypatch.setenv(key, value)
    for purpose in ("NOTES", "TITLE"):
        for suffix, value in [("API_BASE", "https://provider.example.test"), ("API_KEY", "secret"), ("MODEL", "demo")]:
            monkeypatch.setenv(f"CHATVOICE_MEETING_{purpose}_{suffix}", value)
    closed = []

    class Upstream:
        configured = False

        async def recv(self):
            return '{"type":"session.updated"}' if self.configured else '{"type":"session.created"}'

        async def send(self, payload):
            assert json.loads(payload)["type"] == "session.update"
            self.configured = True

        async def close(self):
            closed.append(True)

    async def connect(url, key):
        return Upstream()

    def expired(request, timeout):
        err = io.BytesIO(b'{"error":{"code":"InvalidSubscription","message":"secret"}}')
        raise urllib.error.HTTPError(request.full_url, 400, "error", {}, err)

    monkeypatch.setattr(app, "_connect_upstream", connect)
    monkeypatch.setattr(app, "_token_plan_ready", lambda: True)
    monkeypatch.setattr(app, "_token_plan_key", lambda: "secret")
    monkeypatch.setattr(app.text_api, "_open_request", expired)
    monkeypatch.setattr(app, "_meeting_title_blocking", lambda req: {"title": "secret"})
    monkeypatch.setattr(app.tts_api, "_open_request", lambda *_a, **_k: Response(ndjson(
        {"code": 45000000, "message": "InvalidSubscription secret"})))
    monkeypatch.setattr(app, "_legacy_tts_blocking", lambda req: {"audio": MP3})

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://example.test") as client:
            csrf = await _login(client, app, "checks@example.test")
            for channel, expected in [("notes-api", "failed"), ("title-api", "available"),
                                      ("tts-volcengine", "failed"), ("tts-token-plan", "available"),
                                      ("realtime-token-plan", "connected")]:
                response = await client.post(f"/api/channels/{channel}/probe?confirm=true", headers=csrf)
                assert "secret" not in response.text
                health = response.json()["health"]
                assert health["state"] == expected, response.text
                if expected == "failed":
                    assert health["reason"] == "entitlement"
                assert (health["last_ok_at"] is not None) == (expected == "available")
            assert closed == [True]
            models = (await client.get("/api/channels")).json()
            assert not any("secret" in json.dumps(item) for item in models["channels"])

    asyncio.run(flow())


def test_realtime_denial_after_handshake_is_not_connected(audio_app, monkeypatch):
    app = audio_app
    sent = []
    events = iter([{"type": "session.created"}, {"code": "AccessDenied.Unpurchased", "message": "secret"}])

    class Upstream:
        async def recv(self):
            return json.dumps(next(events))

        async def send(self, data):
            sent.append(json.loads(data)["type"])

        async def close(self):
            sent.append("close")

    async def connect(*args):
        return Upstream()

    monkeypatch.setattr(app, "_connect_upstream", connect)
    monkeypatch.setattr(app, "_token_plan_ready", lambda: True)
    monkeypatch.setattr(app, "_token_plan_key", lambda: "secret")

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://example.test") as client:
            csrf = await _login(client, app, "realtime@example.test")
            result = await client.post("/api/channels/realtime-token-plan/probe?confirm=true", headers=csrf)
            assert "secret" not in result.text
            assert result.json()["health"]["state"] == "failed"
            assert result.json()["health"]["reason"] == "entitlement"
            assert sent == ["session.update", "close"]

    asyncio.run(flow())


def test_disabled_plan_does_not_mask_real_automatic_fallback():
    router = AsrRouter(settings(CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED="0"), api_server_configured=True, local_devices=("cpu",))
    assert router.status()["actual"] == "api-server"
    assert router.status()["fallback_reason"] is None
    router.mark_failure("timeout", channel="api-server")
    assert router.status()["actual"] == "funasr-cpu"
    assert router.status()["fallback_reason"] == "timeout"


def test_turn_probe_uses_normal_limits_and_fixed_prompt(audio_app, monkeypatch):
    app = audio_app
    monkeypatch.setattr(app, "TURN_CHAT_ENABLED", True)
    monkeypatch.setattr(app, "MEETING_NOTES_PROVIDER", "crs-responses")
    monkeypatch.setattr(app, "_meeting_notes_crs_settings", lambda **kw: {"base": "https://example.test", "key": "secret", "model": "model"})
    calls = []

    def answer(messages, model, timeout, agent):
        calls.append(messages[-1])
        return "model", ["secret response"], None

    monkeypatch.setattr(app, "_meeting_notes_responses_request", answer)
    app._ASR_ROUTER.settings = settings()
    with pytest.raises(app.PlanError, match="configuration"):
        asyncio.run(app._check_channel("turn-chat", "realtime", None))
    app._ASR_ROUTER.settings = settings(CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED="0")

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://example.test") as client:
            csrf = await _login(client, app, "turn-probe@example.test")
            path = "/api/channels/turn-chat/probe"
            assert (await client.post(path, headers=csrf)).status_code == 400
            response = await client.post(path + "?confirm=true", headers=csrf, json={"text": "user data"})
            assert response.json()["health"]["state"] == "available"
            assert "secret" not in response.text
            assert calls == [{"role": "user", "content": "请只回复测试二字。"}]
            assert len(app._TURN_LIMITS.events) == 1

    asyncio.run(flow())


def test_channel_probe_controller():
    script = Path(__file__).with_name("nonbrowser_channel_probes.cjs")
    result = subprocess.run(["node", "--test-reporter=tap", str(script)], capture_output=True, text=True, timeout=12)
    assert result.returncode == 0 and "# pass 5" in result.stdout.splitlines(), result.stdout + result.stderr
