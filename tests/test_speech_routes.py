"""Real account/token boundaries around the public speech API; providers stay offline."""
import asyncio
from contextlib import closing
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from chatvoice.speech_service import SpeechAudio, SpeechError
from chatvoice.web.speech_routes import SpeechLimits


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


def test_cloud_adapter_does_not_fall_back_to_token_plan(api, monkeypatch):
    module = api[0]
    monkeypatch.setattr(module, "_tts_settings", lambda: None)
    with pytest.raises(SpeechError) as error:
        asyncio.run(module._speech_cloud("hello", "yunzhou", "wav"))
    assert error.value.status == 503
