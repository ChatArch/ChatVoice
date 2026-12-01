"""Audio selection is explicit and local-clone availability stays truthful."""
import httpx
import pytest
from fastapi.testclient import TestClient

from test_tts_api import MP3, Response
from test_tts_web import app_module  # noqa: F401
from test_nonbrowser_routes import flows_app, login, run_flow  # noqa: F401


def test_catalog_contains_channel_owned_voices_and_honest_states(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "_voiceclone_get_json", lambda *_: pytest.fail("catalog must not probe local service"))
    client = TestClient(app_module.app)
    payload = client.get("/api/audio/channels").json()
    channels = {item["id"]: item for item in payload["channels"]}
    assert payload["default_channel"] == "tts-openai"
    assert [voice["id"] for voice in channels["tts-openai"]["voices"]] == ["speaker-one", "speaker-two"]
    assert channels["tts-openai"]["health"]["state"] == "unverified"
    assert channels["tts-kokoro"]["selectable"] is False
    assert channels["tts-kokoro"]["reason"]
    assert "voice-clone-api" not in channels
    assert channels["voice-clone-sidecar"]["requires_reference_text"] is False
    assert client.get("/api/status?models=0").json()["audio_channels"] == payload


def test_explicit_tts_channel_cannot_borrow_another_channel_voice(app_module, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module.tts_api, "_open_request", lambda *_a, **_k: calls.append("openai") or Response(MP3))
    monkeypatch.setattr(app_module, "_token_plan_ready", lambda: True)
    def legacy(req):
        calls.append("token-plan")
        return {"audio": MP3, "provider": "qwen", "model": app_module.TTS_MODEL, "voice": req.voice or app_module.DEFAULT_VOICE}
    monkeypatch.setattr(app_module, "_legacy_tts_blocking", legacy)
    client = TestClient(app_module.app)
    result = client.post("/api/tts", json={"text": "test", "channel": "tts-openai", "voice": "speaker-two"})
    assert result.status_code == 200
    assert result.headers["X-TTS-Channel"] == "tts-openai"
    assert result.headers["X-TTS-Voice"] == "speaker-two"
    result = client.post("/api/tts", json={"text": "test", "channel": "tts-token-plan", "voice": app_module.DEFAULT_VOICE})
    assert result.status_code == 200
    assert result.headers["X-TTS-Channel"] == "tts-token-plan"
    assert calls == ["openai", "token-plan"]
    for channel, voice, expected in [("tts-openai", app_module.DEFAULT_VOICE, 400), ("tts-token-plan", "speaker-one", 400),
                                      ("voice-clone-api", "clone", 400), ("unknown", "speaker-one", 400), ("tts-edge", "edge", 503)]:
        response = client.post("/api/tts", json={"text": "test", "channel": channel, "voice": voice})
        assert response.status_code == expected, response.text
    assert calls == ["openai", "token-plan"], "invalid selections must not consume another channel"


def test_unconfigured_explicit_api_does_not_fall_back(app_module, monkeypatch):
    monkeypatch.setenv("CHATVOICE_TTS_API_KEY", "")
    monkeypatch.setitem(app_module._CHATVOICE_ENV, "CHATVOICE_TTS_API_KEY", "")
    monkeypatch.setattr(app_module, "_legacy_tts_blocking", lambda *_: pytest.fail("no silent fallback"))
    result = TestClient(app_module.app).post("/api/tts", json={"text": "test", "channel": "tts-api"})
    assert result.status_code == 503


def test_local_clone_catalog_reports_readiness_without_claiming_verified_synthesis(flows_app, monkeypatch):
    monkeypatch.setattr(flows_app, "VOICECLONE_API_URL", "http://local.example.test")
    ready = [False]
    monkeypatch.setattr(flows_app, "_voiceclone_get_json", lambda *_: {"ok": ready[0], "engine": "IndexTTS"})
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=flows_app.app), base_url="https://app.example.test") as client:
            data = (await client.get("/api/voice-clone/status")).json()
            assert data["default_channel"] == "voice-clone-sidecar"
            assert data["channels"][0]["selectable"] is False
            assert data["channels"][0]["reason"]
            ready[0] = True
            data = (await client.get("/api/voice-clone/status")).json()
            assert data["channels"][0]["selectable"] is True
            assert data["channels"][0]["health"]["state"] == "failed", "reachability must not erase failed synthesis health"
    run_flow(scenario())


def test_ready_local_job_records_positive_health(flows_app, monkeypatch):
    monkeypatch.setattr(flows_app, "_voiceclone_get_json", lambda *_: {"job_id": "local", "status": "ready"})
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=flows_app.app), base_url="https://app.example.test") as client:
            await login(client, flows_app, "local-health@example.test")
            assert (await client.get("/api/voice-clone/jobs/local")).status_code == 200
            assert flows_app._CHANNEL_HEALTH.view("voice-clone-sidecar")["state"] == "available"
    run_flow(scenario())


def test_catalog_keeps_partial_independent_channel_selected_when_legacy_is_ready(app_module, monkeypatch):
    monkeypatch.setenv("CHATVOICE_TTS_API_KEY", "")
    monkeypatch.setitem(app_module._CHATVOICE_ENV, "CHATVOICE_TTS_API_KEY", "")
    monkeypatch.setattr(app_module, "_token_plan_ready", lambda: True)
    calls = []
    monkeypatch.setattr(app_module, "_legacy_tts_blocking", lambda *_: calls.append("legacy"))
    client = TestClient(app_module.app)
    catalog = client.get("/api/audio/channels").json()
    channels = {item["id"]: item for item in catalog["channels"]}
    assert catalog["default_channel"] == "tts-api"
    assert channels["tts-api"]["selectable"] is False
    assert channels["tts-api"]["reason"]
    assert channels["tts-token-plan"]["selectable"] is True
    for payload in ({"text": "test"}, {"text": "test", "channel": catalog["default_channel"]}):
        response = client.post("/api/tts", json=payload)
        assert response.status_code == 503, response.text
    assert calls == [], "invalid independent configuration must never consume legacy credentials"


def test_legacy_channel_voice_ids_labels_and_default_match_status(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "_tts_values", lambda: {})
    catalog = app_module._audio_channels()
    legacy = next(item for item in catalog["channels"] if item["id"] == "tts-token-plan")
    status = app_module._tts_status()
    assert catalog["default_channel"] == "tts-token-plan"
    assert legacy["voices"] == status["voices"]
    assert legacy["default_voice"] == status["default_voice"] == app_module.DEFAULT_VOICE
