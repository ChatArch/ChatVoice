"""Real account/token boundaries around the public speech API; providers stay offline."""
import asyncio
from contextlib import ExitStack, closing
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from chatvoice.speech_service import SpeechAudio, SpeechError
from chatvoice.web.speech_routes import SpeechLimits, parse_speech_limits


class Service:
    def __init__(self):
        self.seen = []

    async def list_voices(self, owner, *, allow_builtin_rex=False):
        self.seen.append(("list", owner, allow_builtin_rex))
        return [{"id": "rex-qr-07"}] if allow_builtin_rex else []

    async def synthesize(self, owner, *, allow_builtin_rex=False, **value):
        self.seen.append(("speech", owner, allow_builtin_rex))
        if value.get("voice", "rex-qr-07") == "rex-qr-07" and not allow_builtin_rex:
            raise SpeechError(403, "voice_forbidden", "voice is not available")
        return SpeechAudio(b"RIFFoffline", "audio/wav", "qwen3-tts", value.get("voice", "rex-qr-07"), provider="qwen3-tts-self")

    async def create_voice(self, owner, **value):
        self.seen.append(("create", owner, value["name"]))
        return {"id": "usr-offline", "name": value["name"]}

    async def delete_voice(self, owner, voice_id):
        self.seen.append(("delete", owner, voice_id))


@pytest.fixture
def api(monkeypatch, tmp_path):
    from chatvoice.web import legacy_app as module
    monkeypatch.setattr(module, "MEETING_DB_PATH", tmp_path / "accounts.sqlite")
    service = Service()
    monkeypatch.setattr(module, "_speech_service", lambda: service)
    module.app.state.speech_limits.events.clear()
    module.app.state.speech_limits.active.clear()
    return module, TestClient(module.app), service


def account(api, role="user", username="alice"):
    module, client, _ = api
    user = module.provision_managed_account(username, "offline-password", username)
    with closing(module._meeting_db()) as db, db:
        db.execute("UPDATE accounts SET role=? WHERE id=?", (role, user["id"]))
    logged = client.post("/api/auth/login", json={"account": username, "password": "offline-password"})
    assert logged.status_code == 200
    return user, logged.json()["csrf_token"]


def token(api, csrf, scopes=None):
    body = {"name": "offline", "expires_days": 1}
    if scopes is not None:
        body["scopes"] = scopes
    response = api[1].post("/api/tokens", json=body, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.text
    payload = response.json()
    return {"Authorization": "Bearer " + payload["token"]}, payload


def test_new_scopes_are_explicit_and_session_cookie_is_not_machine_auth(api):
    _, csrf = account(api, "owner")
    headers, old = token(api, csrf)
    assert old["token_info"]["scopes"] == ["read:meetings", "read:conversations"]
    assert api[1].get("/v1/voices").status_code == 401
    assert api[1].get("/v1/voices", headers=headers).status_code == 403
    speech, _ = token(api, csrf, ["speech:generate"])
    assert api[1].get("/v1/voices", headers=speech).status_code == 403
    response = api[1].post("/v1/audio/speech", headers=speech, json={"input": "你好", "response_format": "wav"})
    assert response.status_code == 200 and response.content == b"RIFFoffline"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-tts-voice"] == "rex-qr-07"
    assert response.headers["x-tts-provider"] == "qwen3-tts-self"


def test_builtin_rex_uses_current_role_and_disabled_owner_is_rejected(api):
    module, client, service = api
    user, csrf = account(api, "owner")
    headers, _ = token(api, csrf, ["voices:read", "speech:generate"])
    assert client.get("/v1/voices", headers=headers).json()["data"] == [{"id": "rex-qr-07"}]
    with closing(module._meeting_db()) as db, db:
        db.execute("UPDATE accounts SET role='user' WHERE id=?", (user["id"],))
    assert client.get("/v1/voices", headers=headers).json()["data"] == []
    assert client.post("/v1/audio/speech", headers=headers, json={"input": "hello"}).status_code == 403
    before = len(service.seen)
    with closing(module._meeting_db()) as db, db:
        db.execute("UPDATE accounts SET enabled=0 WHERE id=?", (user["id"],))
    assert client.get("/v1/voices", headers=headers).status_code == 401
    assert len(service.seen) == before


def test_voice_writes_bind_to_authenticated_owner_and_enforce_scope(api):
    user, csrf = account(api)
    headers, _ = token(api, csrf, ["voices:write"])
    payload = {"name": "My voice", "reference_audio_base64": "offline", "prompt_text": "reference", "consent": True}
    assert api[1].post("/v1/voices", headers=headers, json={key: value for key, value in payload.items() if key != "consent"}).status_code == 400
    assert api[1].post("/v1/voices", headers=headers, json={**payload, "consent": False}).status_code == 400
    assert api[1].post("/v1/voices", headers=headers, json=payload).status_code == 201
    assert api[2].seen[-1] == ("create", user["id"], "My voice")
    assert api[1].post("/v1/voices", headers=headers, json={**payload, "owner_id": "other"}).status_code == 400
    assert api[1].delete("/v1/voices/usr-offline", headers=headers).status_code == 200
    assert api[2].seen[-1] == ("delete", user["id"], "usr-offline")
    readonly, _ = token(api, csrf, ["voices:read"])
    assert api[1].delete("/v1/voices/usr-offline", headers=readonly).status_code == 403


def test_personal_voice_writes_require_session_csrf_and_bounded_authorized_input(api):
    _, client, service = api
    url = "/api/my-voices"
    key = "usr-" + "a" * 32
    for status in (401, 403):
        assert client.post(url).status_code == status
        assert client.post(url + "/speech").status_code == status
        assert client.delete(f"{url}/{key}").status_code == status
        if status == 401:
            _, csrf = account(api)
    headers = {"X-CSRF-Token": csrf}
    payload = {"name": "A", "reference_audio_base64": "offline", "prompt_text": "reference"}
    for fields in ({}, {"consent": False}, {"consent": "true"}, {"consent": True, "owner_id": "other"}):
        assert client.post(url, headers=headers, json={**payload, **fields}).status_code == 400
    assert client.post(url, headers={**headers, "Content-Length": str(6 * 1024 * 1024 + 1)},
                       json={**payload, "consent": True}).status_code == 413
    for text in (r'{"input":"X","input":"Y"}', r'{"input":"\ud800"}'):
        assert client.post(url + "/speech", headers={**headers, "Content-Type": "application/json"},
                           content=text.replace("{", '{"voice":"' + key + '",')).status_code == 400
    for extra in ({}, {"voice": key, "owner_id": "other"}, {"voice": key, "save": 1},
                  {"voice": key, "language": []}):
        assert client.post(url + "/speech", headers=headers, json={"input": "X", **extra}).status_code == 400
    assert not service.seen


def test_revoke_and_expiry_stop_voice_access(api):
    module, client, _ = api
    _, csrf = account(api, "admin")
    headers, created = token(api, csrf, ["voices:read"])
    assert client.delete("/api/tokens/" + created["token_info"]["id"], headers={"X-CSRF-Token": csrf}).status_code == 200
    assert client.get("/v1/voices", headers=headers).status_code == 401
    expired, created = token(api, csrf, ["voices:read"])
    with closing(module._meeting_db()) as db, db:
        db.execute("UPDATE api_tokens SET expires_at=? WHERE id=?", (module._iso_utc(module._utc_now() - timedelta(seconds=1)), created["token_info"]["id"]))
    assert client.get("/v1/voices", headers=expired).status_code == 401


def test_auth_happens_before_reading_body_and_chunked_body_is_bounded(api):
    _, csrf = account(api, "admin")
    headers, _ = token(api, csrf, ["speech:generate"])

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api[0].app), base_url="http://testserver") as client:
            async def unread():
                raise AssertionError("unauthenticated body must not be consumed")
                yield b""
            assert (await client.post("/v1/audio/speech", content=unread())).status_code == 401
            async def oversized():
                yield b'{"input":"'
                yield b"x" * 32768
            response = await client.post("/v1/audio/speech", headers={**headers, "Content-Type": "application/json"}, content=oversized())
            assert response.status_code == 413
    asyncio.run(run())
    assert api[2].seen == []


def test_rate_limit_is_shared_by_owner_across_tokens(api):
    _, csrf = account(api, "admin")
    first, _ = token(api, csrf, ["speech:generate"])
    second, _ = token(api, csrf, ["speech:generate"])
    for i in range(6):
        response = api[1].post("/v1/audio/speech", headers=first if i % 2 else second, json={"input": "offline"})
        assert response.status_code == 200
    response = api[1].post("/v1/audio/speech", headers=second, json={"input": "offline"})
    assert response.status_code == 429 and int(response.headers["retry-after"]) > 0


def test_concurrent_operation_is_rejected_and_released_after_failure():
    limiter = SpeechLimits()
    with pytest.raises(RuntimeError), limiter.admit("alice", "speech"):
        with pytest.raises(HTTPException) as error, limiter.admit("alice", "create"):
            pass
        assert error.value.status_code == 429
        with limiter.admit("bob", "speech"):
            pass
        raise RuntimeError("offline")
    with limiter.admit("alice", "speech"):
        pass


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def rejected(limiter, owner, action, account=None):
    with pytest.raises(HTTPException) as error, limiter.admit(owner, action, account):
        pass
    return error.value.status_code == 429


def test_speech_limits_default_to_one_in_flight_and_six_per_minute():
    clock = Clock()
    limiter = SpeechLimits(clock)
    with limiter.admit("alice", "speech", "alice"):
        assert rejected(limiter, "alice", "speech", "alice")
    for _ in range(5):
        with limiter.admit("alice", "speech", "alice"):
            pass
    assert rejected(limiter, "alice", "speech", "alice")
    clock.now += 60
    with limiter.admit("alice", "speech", "alice"):
        pass
    assert limiter.active == {}


def test_account_override_raises_speech_limits_for_that_account_only():
    clock = Clock()
    limiter = SpeechLimits(clock, account_limits={"rex": (4, 30)})
    with ExitStack() as stack:
        for _ in range(4):
            stack.enter_context(limiter.admit("1", "speech", "rex"))
        assert limiter.active == {"1": 4}
        assert rejected(limiter, "1", "speech", "rex")
        with limiter.admit("2", "speech", "bob"):
            assert rejected(limiter, "2", "speech", "bob")
    assert limiter.active == {}
    for _ in range(26):
        with limiter.admit("1", "speech", "rex"):
            pass
    assert rejected(limiter, "1", "speech", "rex")
    for _ in range(5):
        with limiter.admit("2", "speech", "bob"):
            pass
    assert rejected(limiter, "2", "speech", "bob")
    clock.now += 60
    with limiter.admit("1", "speech", "rex"):
        pass


def test_registration_never_overlaps_speech_even_with_parallel_speech():
    limiter = SpeechLimits(speech_concurrency=4, speech_per_minute=30)
    with limiter.admit("alice", "speech"):
        assert rejected(limiter, "alice", "create")
        with limiter.admit("alice", "speech"):
            pass
    with pytest.raises(RuntimeError), limiter.admit("alice", "create"):
        assert rejected(limiter, "alice", "speech")
        assert rejected(limiter, "alice", "create")
        raise RuntimeError("offline")
    assert limiter.active == {} and limiter.creating == set()
    with limiter.admit("alice", "speech"):
        pass


def test_parse_speech_limits_accepts_defaults_and_named_accounts():
    assert parse_speech_limits() == {"speech_concurrency": 1, "speech_per_minute": 6, "account_limits": {}}
    parsed = parse_speech_limits(" 1 ", "6", '{"rex": {"concurrency": 4, "per_minute": 30}, "bob": {"per_minute": 12}}')
    assert parsed["account_limits"] == {"rex": (4, 30), "bob": (1, 12)}
    assert parse_speech_limits("2", "10", "")["speech_concurrency"] == 2


@pytest.mark.parametrize("concurrency, per_minute, accounts", [
    ("0", "6", ""), ("17", "6", ""), ("1.5", "6", ""), ("abc", "6", ""), ("1", "601", ""), ("1", "-1", ""),
    ("1", "6", "[]"), ("1", "6", "{bad json"), ("1", "6", '{"rex": {"parallel": 4}}'),
    ("1", "6", '{"rex": {"concurrency": true}}'), ("1", "6", '{"rex": {"concurrency": 4.0}}'),
    ("1", "6", '{"rex": {}}'), ("1", "6", '{"": {"concurrency": 2}}'), ("1", "6", '{"rex": 4}'),
])
def test_parse_speech_limits_rejects_bad_values(concurrency, per_minute, accounts):
    with pytest.raises(ValueError):
        parse_speech_limits(concurrency, per_minute, accounts)


def test_account_limits_apply_to_the_token_owner_by_account_name(api, monkeypatch):
    module = api[0]
    monkeypatch.setattr(module.app.state.speech_limits, "account_limits", {"alice": (4, 30)})
    _, csrf = account(api, "admin")
    alice, _ = token(api, csrf, ["speech:generate"])
    for _ in range(30):
        assert api[1].post("/v1/audio/speech", headers=alice, json={"input": "offline"}).status_code == 200
    assert api[1].post("/v1/audio/speech", headers=alice, json={"input": "offline"}).status_code == 429
    _, csrf = account(api, "admin", "bob")
    bob, _ = token(api, csrf, ["speech:generate"])
    for _ in range(6):
        assert api[1].post("/v1/audio/speech", headers=bob, json={"input": "offline"}).status_code == 200
    assert api[1].post("/v1/audio/speech", headers=bob, json={"input": "offline"}).status_code == 429


def test_account_limit_admits_four_parallel_syntheses_and_rejects_the_fifth(api, monkeypatch):
    module, _, service = api
    monkeypatch.setattr(module.app.state.speech_limits, "account_limits", {"alice": (4, 30)})
    _, csrf = account(api, "admin")
    headers, _ = token(api, csrf, ["speech:generate"])
    entered, release = [], None
    original = service.synthesize

    async def held(owner, **value):
        entered.append(owner)
        await asyncio.wait_for(release.wait(), 5)
        return await original(owner, **value)

    monkeypatch.setattr(service, "synthesize", held)

    async def run():
        nonlocal release
        release = asyncio.Event()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url="http://testserver") as client:
            post = lambda: client.post("/v1/audio/speech", headers=headers, json={"input": "offline"})
            first = [asyncio.create_task(post()) for _ in range(4)]
            for _ in range(500):
                if len(entered) == 4:
                    break
                await asyncio.sleep(0.01)
            assert len(entered) == 4
            fifth = await post()
            assert fifth.status_code == 429 and fifth.headers["retry-after"] == "2"
            release.set()
            assert [response.status_code for response in await asyncio.gather(*first)] == [200] * 4
    asyncio.run(run())
    assert module.app.state.speech_limits.active == {}


def test_cloud_adapter_does_not_fall_back_to_token_plan(api, monkeypatch):
    module = api[0]
    monkeypatch.setattr(module, "_tts_settings", lambda: None)
    with pytest.raises(SpeechError) as error:
        asyncio.run(module._speech_cloud("hello", "yunzhou", "wav"))
    assert error.value.status == 503
