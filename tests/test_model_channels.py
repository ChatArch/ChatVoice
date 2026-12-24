"""Model channels: one list of every model integration, API before local, honest health."""

import asyncio

import httpx
import pytest

from test_asr_plan_routing import settings
from test_meeting_audio_storage import audio_app  # noqa: F401  (fixture)


AUTO_ORDER = ["volcengine-plan", "api-server", "funasr-gpu", "funasr-cpu"]
CHANNEL_FIELDS = {"id", "capability", "kind", "provider", "model", "label", "configured", "auto", "order", "active", "health", "experimental"}


# --- routing -----------------------------------------------------------------

def test_auto_order_is_api_first_then_local():
    from chatvoice.asr_routing import AsrRouter

    router = AsrRouter(settings(), api_server_configured=True)
    assert router.auto_order() == AUTO_ORDER
    assert "doubao-web" not in router.auto_order()
    assert router.resolve("auto").actual == "volcengine-plan"


def test_auto_walks_the_chain_when_channels_are_missing_or_failing():
    from chatvoice.asr_routing import AsrRouter

    now = [1000.0]
    router = AsrRouter(settings(CHATVOICE_ASR_PLAN_API_KEY=""), api_server_configured=True, clock=lambda: now[0])
    route = router.resolve("auto")
    assert (route.actual, route.fallback_reason) == ("api-server", "configuration")

    router.mark_failure("network", channel="api-server")
    route = router.resolve("auto")
    assert (route.actual, route.fallback_reason) == ("funasr-gpu", "configuration")

    router.mark_failure("unavailable", channel="funasr-gpu")
    assert router.resolve("auto").actual == "funasr-cpu"

    # Backoff ends: the API channel is preferred again.
    now[0] += 301
    assert router.resolve("auto").actual == "api-server"


def test_unconfigured_api_server_is_skipped_without_inventing_a_reason():
    from chatvoice.asr_routing import AsrRouter

    router = AsrRouter(settings(), api_server_configured=False)
    router.mark_failure("network")
    route = router.resolve("auto")
    assert (route.actual, route.fallback_reason) == ("funasr-gpu", "network")


def test_doubao_web_is_manual_only_and_never_an_auto_fallback():
    from chatvoice.asr_routing import AsrRouter

    router = AsrRouter(settings(CHATVOICE_ASR_PLAN_API_KEY=""), api_server_configured=False)
    for channel in ("funasr-gpu",):
        router.mark_failure("unavailable", channel=channel)
    assert router.resolve("auto").actual == "funasr-cpu"
    assert router.resolve("doubao-web").actual == "doubao-web"


def test_fixed_choice_is_never_rerouted():
    from chatvoice.asr_routing import AsrRouter

    router = AsrRouter(settings(), api_server_configured=True)
    router.mark_failure("network", channel="api-server")
    assert router.resolve("api-server").actual == "api-server"
    assert router.resolve("funasr-cpu").actual == "funasr-cpu"


# --- health ------------------------------------------------------------------

def test_health_is_unverified_until_a_real_call_and_expires():
    from chatvoice.model_channels import HealthBook

    now = [500.0]
    book = HealthBook(clock=lambda: now[0])
    assert book.view("funasr-gpu")["state"] == "unverified"
    book.record_ok("funasr-gpu")
    view = book.view("funasr-gpu")
    assert view["state"] == "available" and view["checked_at"] == 500.0
    now[0] += book.ok_ttl + 1
    stale = book.view("funasr-gpu")
    assert stale["state"] == "unverified"
    assert stale["last_ok_at"] == 500.0


def test_failure_is_shown_then_expires_to_unverified():
    from chatvoice.model_channels import HealthBook

    now = [10.0]
    book = HealthBook(clock=lambda: now[0])
    book.record_ok("tts-volcengine")
    book.record_failure("tts-volcengine", "network")
    view = book.view("tts-volcengine")
    assert (view["state"], view["reason"]) == ("failed", "network")
    now[0] += book.fail_ttl + 1
    assert book.view("tts-volcengine")["state"] == "unverified"


def test_plan_health_follows_router_and_stale_is_not_available():
    from chatvoice.asr_routing import AsrRouter

    now = [1000.0]
    router = AsrRouter(settings(), clock=lambda: now[0])
    assert router.channel_health("volcengine-plan")["state"] == "unverified"
    router.mark_available(speech_verified=True)
    assert router.channel_health("volcengine-plan")["state"] == "available"
    now[0] += 301
    assert router.status()["plan"]["state"] == "stale"
    assert router.channel_health("volcengine-plan")["state"] == "unverified"
    router.mark_failure("quota")
    health = router.channel_health("volcengine-plan")
    assert (health["state"], health["reason"]) == ("failed", "quota")


# --- runtime fallback ----------------------------------------------------------

def test_upload_auto_falls_back_api_first_then_local(audio_app, monkeypatch):
    from chatvoice.volc_plan_asr import PlanError

    audio_app._ASR_ROUTER.settings = settings()
    audio_app._ASR_ROUTER.api_server_configured = True
    calls = []

    def plan(*args):
        calls.append("volcengine-plan")
        raise PlanError("entitlement")

    def api(*args):
        calls.append("api-server")
        raise audio_app.ApiServerAsrError("network")

    def gpu(*args):
        calls.append("funasr-gpu")
        return audio_app.normalize_asr_result("funasr-gpu", "本地文字")

    monkeypatch.setattr(audio_app, "_plan_asr", plan)
    monkeypatch.setattr(audio_app, "_api_server_asr", api)
    monkeypatch.setattr(audio_app, "_funasr_gpu_asr", gpu)
    result = audio_app.transcribe_audio_bytes("auto", b"RIFFfake", "test.wav")
    assert calls == ["volcengine-plan", "api-server", "funasr-gpu"]
    assert result["meta"]["actual_channel"] == "funasr-gpu"
    assert result["meta"]["fallback_reason"] == "entitlement"
    assert audio_app._ASR_ROUTER.channel_health("api-server")["state"] == "failed"
    assert audio_app._ASR_ROUTER.channel_health("funasr-gpu")["state"] == "available"


def test_gpu_model_unavailable_falls_back_to_cpu_only_in_auto(audio_app, monkeypatch):
    audio_app._ASR_ROUTER.settings = settings(CHATVOICE_ASR_PLAN_API_KEY="")

    def gpu(*args):
        raise audio_app.FunasrUnavailableError("no CUDA")

    monkeypatch.setattr(audio_app, "_funasr_gpu_asr", gpu)
    monkeypatch.setattr(audio_app, "_funasr_cpu_asr", lambda *args: audio_app.normalize_asr_result("funasr-cpu", "cpu 文字"))
    result = audio_app.transcribe_audio_bytes("auto", b"RIFFfake", "test.wav")
    assert result["meta"]["actual_channel"] == "funasr-cpu"
    with pytest.raises(audio_app.FunasrUnavailableError):
        audio_app.transcribe_audio_bytes("funasr-gpu", b"RIFFfake", "test.wav")


def test_input_errors_do_not_reroute_or_mark_a_channel_down(audio_app, monkeypatch):
    audio_app._ASR_ROUTER.settings = settings(CHATVOICE_ASR_PLAN_API_KEY="")
    cpu_calls = []

    def gpu(*args):
        raise RuntimeError("bad audio container")

    monkeypatch.setattr(audio_app, "_funasr_gpu_asr", gpu)
    monkeypatch.setattr(audio_app, "_funasr_cpu_asr", lambda *args: cpu_calls.append(1))
    with pytest.raises(RuntimeError, match="bad audio"):
        audio_app.transcribe_audio_bytes("auto", b"RIFFfake", "test.wav")
    assert cpu_calls == []
    assert audio_app._ASR_ROUTER.resolve("auto").actual == "funasr-gpu"


# --- channel list --------------------------------------------------------------

def _channels(module):
    async def run():
        transport = httpx.ASGITransport(app=module.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            response = await client.get("/api/channels")
            assert response.status_code == 200
            return response.json()
    return asyncio.run(run())


def test_channel_list_covers_every_capability_with_required_fields(audio_app):
    audio_app._ASR_ROUTER.settings = settings()
    payload = _channels(audio_app)
    capabilities = [item["id"] for item in payload["capabilities"]]
    assert capabilities == ["asr", "tts", "notes", "title", "realtime", "voice-clone", "music"]
    channels = payload["channels"]
    assert {item["capability"] for item in channels} == set(capabilities)
    for item in channels:
        assert CHANNEL_FIELDS <= set(item), item
        assert item["kind"] in {"api", "local"}
        assert item["health"]["state"] in {"available", "failed", "unverified", "unconfigured", "unintegrated"}
        if not item["configured"]:
            assert item["health"]["state"] in {"unconfigured", "unintegrated"}
            assert item["active"] is False
    asr = {item["id"]: item for item in channels if item["capability"] == "asr"}
    assert set(AUTO_ORDER) | {"doubao-web"} <= set(asr)
    assert "stub-local" not in asr


def test_channel_list_auto_order_matches_router_and_puts_api_first(audio_app):
    audio_app._ASR_ROUTER.settings = settings()
    audio_app._ASR_ROUTER.api_server_configured = True
    payload = _channels(audio_app)
    asr = [item for item in payload["channels"] if item["capability"] == "asr"]
    ordered = sorted((item for item in asr if item["auto"]), key=lambda item: item["order"])
    assert [item["id"] for item in ordered] == AUTO_ORDER
    assert payload["routing"]["asr"]["order"] == AUTO_ORDER
    for capability in {item["capability"] for item in payload["channels"]}:
        auto = sorted((item for item in payload["channels"] if item["capability"] == capability and item["auto"]), key=lambda item: item["order"])
        kinds = [item["kind"] for item in auto]
        assert kinds == sorted(kinds, key=lambda kind: kind != "api"), (capability, kinds)
    doubao = next(item for item in asr if item["id"] == "doubao-web")
    assert (doubao["auto"], doubao["order"], doubao["experimental"], doubao["kind"]) == (False, None, True, "api")


def test_channel_list_active_and_health_match_backend_state(audio_app, monkeypatch):
    # The fixture defaults to the test-only stub channel; production default is auto.
    monkeypatch.setattr(audio_app, "DEFAULT_ASR_CHANNEL", "auto")
    audio_app._ASR_ROUTER.settings = settings()
    audio_app._ASR_ROUTER.api_server_configured = False
    payload = _channels(audio_app)
    asr = {item["id"]: item for item in payload["channels"] if item["capability"] == "asr"}
    actual = audio_app._ASR_ROUTER.status(audio_app.DEFAULT_ASR_CHANNEL)["actual"]
    assert [item_id for item_id, item in asr.items() if item["active"]] == [actual]
    assert payload["routing"]["asr"]["active"] == actual
    # Configured but never checked: shown as unverified, never as available.
    assert asr["volcengine-plan"]["health"]["state"] == "unverified"
    assert asr["api-server"]["configured"] is False
    assert asr["api-server"]["health"]["state"] == "unconfigured"

    audio_app._ASR_ROUTER.mark_available(speech_verified=True)
    asr = {item["id"]: item for item in _channels(audio_app)["channels"] if item["capability"] == "asr"}
    assert asr["volcengine-plan"]["health"]["state"] == "available"

    audio_app._ASR_ROUTER.mark_failure("quota")
    asr = {item["id"]: item for item in _channels(audio_app)["channels"] if item["capability"] == "asr"}
    assert asr["volcengine-plan"]["health"]["state"] == "failed"
    assert asr["funasr-gpu"]["active"] is True


def test_channel_list_never_leaks_credentials(audio_app, monkeypatch):
    audio_app._ASR_ROUTER.settings = settings()
    monkeypatch.setitem(audio_app._CHATVOICE_ENV, "CHATVOICE_OPENAI_API_KEY", "sk-sp-test-only-secret-value")
    text = str(_channels(audio_app))
    assert "test-only-secret" not in text
    assert "sk-sp" not in text


def test_tts_success_and_failure_update_channel_health(audio_app, monkeypatch):
    payload = _channels(audio_app)
    tts = [item for item in payload["channels"] if item["capability"] == "tts" and item["active"]]
    if not tts:
        monkeypatch.setitem(audio_app._CHATVOICE_ENV, "CHATVOICE_OPENAI_API_KEY", "sk-sp-test-only")
        tts = [item for item in _channels(audio_app)["channels"] if item["capability"] == "tts" and item["active"]]
    assert len(tts) == 1
    channel_id = tts[0]["id"]

    monkeypatch.setattr(audio_app, "_tts_blocking", lambda req: {"audio": b"ID3fake", "provider": "qwen", "model": "m", "voice": "v"})

    async def call():
        transport = httpx.ASGITransport(app=audio_app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            return await client.post("/api/tts", json={"text": "你好"})

    assert asyncio.run(call()).status_code == 200
    state = {item["id"]: item for item in _channels(audio_app)["channels"]}[channel_id]["health"]["state"]
    assert state == "available"

    def broken(req):
        raise audio_app.tts_api.TTSRequestError("upstream")

    monkeypatch.setattr(audio_app, "_tts_blocking", broken)
    assert asyncio.run(call()).status_code == 502
    state = {item["id"]: item for item in _channels(audio_app)["channels"]}[channel_id]["health"]["state"]
    assert state == "failed"


def test_text_channel_failure_keeps_upstream_status_for_the_list(audio_app, monkeypatch):
    import urllib.error

    monkeypatch.setenv("CHATVOICE_MEETING_NOTES_API_BASE", "https://ark.example.test/api/v3")
    monkeypatch.setenv("CHATVOICE_MEETING_NOTES_API_KEY", "test-only-notes-key")
    monkeypatch.setenv("CHATVOICE_MEETING_NOTES_MODEL", "unsupported-model")

    def rejected(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(audio_app.text_api, "_open_request", rejected)

    async def call():
        transport = httpx.ASGITransport(app=audio_app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            return await client.post("/api/meeting-notes/polish", json={"transcript": "测试"})

    response = asyncio.run(call())
    assert response.status_code == 502
    assert "test-only-notes-key" not in response.text
    notes = [item for item in _channels(audio_app)["channels"] if item["capability"] == "notes"]
    assert [item["id"] for item in notes] == ["notes-api"]
    assert notes[0]["health"]["state"] == "failed"
    assert notes[0]["health"]["reason"] == "http-404"


def test_page_status_skips_the_slow_provider_model_list(audio_app, monkeypatch):
    calls = []
    monkeypatch.setattr(audio_app, "_fetch_models", lambda: calls.append(1) or {"count": 0, "model_ids": []})

    async def get(path):
        transport = httpx.ASGITransport(app=audio_app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18087") as client:
            return await client.get(path)

    page = asyncio.run(get("/api/status?models=0"))
    assert page.status_code == 200 and "tts" in page.json() and "models" not in page.json()
    assert calls == []
    full = asyncio.run(get("/api/status")).json()
    assert full["models_ok"] is True and calls == [1]
