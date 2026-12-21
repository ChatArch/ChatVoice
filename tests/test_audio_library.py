"""Offline tests with real session/token auth and temporary generated media."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import logging
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from chatvoice import audio_library
from chatvoice.audio_library import AudioLibrary, RETENTION_SECONDS
from chatvoice.speech_service import SpeechAudio, SpeechError
from chatvoice.web import speech_routes
from test_speech_service import lab, wav


SAMPLE = SpeechAudio(b"offline-audio", "audio/wav", "test-model", "test-voice", "test-provider")


def test_expiry_visibility_cleanup_private_metadata_and_restart(tmp_path, caplog):
    now = [1000]
    library = AudioLibrary(tmp_path / "generated", clock=lambda: now[0])
    assert library.purge_expired() == 0
    assert library.items("owner-id") == []
    assert not library.path.exists()
    with caplog.at_level(logging.INFO, logger="chatvoice.audio_library"):
        item = library.save("owner-id", SAMPLE)
        assert library.items("owner-id") == [item]
        assert library.path.stat().st_mode & 0o777 == 0o600
        assert library.path.parent.stat().st_mode & 0o777 == 0o700
        library = AudioLibrary(library.path.parent, clock=lambda: now[0])
        assert library.read("owner-id", item["id"]) == (SAMPLE.data, "audio/wav")
        now[0] += 1
        other = library.save("owner-id", SAMPLE)
        assert library.items("owner-id") == [other, item]
        now[0] += RETENTION_SECONDS - 1
        assert library.items("owner-id") == [other]
        for operation in (library.read, library.delete):
            with pytest.raises(SpeechError) as failure:
                operation("owner-id", item["id"])
            assert failure.value.status == 404
        assert library.purge_expired() == 1
        assert library.purge_expired() == 0
        library.delete("owner-id", other["id"])
    for operation in ("save", "list", "read", "delete", "expire"):
        assert "audio." + operation in caplog.text
    for private in ("owner-id", SAMPLE.voice, item["id"], SAMPLE.data.decode()):
        assert private not in caplog.text
    with closing(sqlite3.connect(library.path)) as db:
        assert db.execute("SELECT count(*) FROM audio").fetchone()[0] == 0


@pytest.mark.parametrize("quota", ["MAX_ITEMS", "MAX_BYTES"])
def test_quota_per_account_is_atomic_and_deletion_recovers_space(tmp_path, monkeypatch, quota):
    monkeypatch.setattr(audio_library, quota, 1 if quota == "MAX_ITEMS" else len(SAMPLE.data))
    library = AudioLibrary(tmp_path / "generated")

    def try_save(_):
        try:
            return library.save("alice", SAMPLE)["id"]
        except SpeechError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(try_save, range(3)))
    assert results.count(409) == 2
    item, = library.items("alice")
    assert item["id"] in results
    library.save("bob", SAMPLE)
    with pytest.raises(SpeechError, match="音频库已满"):
        library.check_quota("alice")
    library.delete("alice", item["id"])
    library.check_quota("alice")
    library.save("alice", SAMPLE)


def test_symlinks_invalid_media_and_ids_fail_closed(tmp_path):
    target = tmp_path / "other"
    target.write_bytes(b"private")
    library = AudioLibrary(tmp_path)
    library.path.symlink_to(target)
    with pytest.raises(SpeechError) as failure:
        library.save("alice", SAMPLE)
    assert failure.value.status == 503
    assert target.read_bytes() == b"private"
    for data, mime in ((b"", "audio/wav"), (b"other", "text/html")):
        with pytest.raises(SpeechError) as failure:
            library.save("alice", SpeechAudio(data, mime, "m", "v"))
        assert failure.value.status == 502
    for method in (library.read, library.delete):
        with pytest.raises(SpeechError) as failure:
            method("alice", "../other")
        assert failure.value.status == 404


@pytest.fixture
def api(tmp_path, monkeypatch):
    from chatvoice.web import legacy_app as module

    class FakeSpeech:
        calls = 0

        async def synthesize(self, owner, *, input, allow_builtin_rex, response_format="wav"):
            self.calls += 1
            if response_format == "mp3":
                return SpeechAudio(b"mp3-offline", "audio/mpeg", "m", "v")
            return SAMPLE

    service = FakeSpeech()
    monkeypatch.setattr(module, "MEETING_DB_PATH", tmp_path / "accounts.sqlite")
    monkeypatch.setattr(module, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(module, "_speech_service", lambda: service)
    module.app.state.speech_limits.events.clear()
    module.app.state.speech_limits.active.clear()
    return module, service


def login(module, username):
    module.provision_managed_account(username, "offline-pass", username)
    client = TestClient(module.app)
    login = client.post("/api/auth/login", json={"account": username, "password": "offline-pass"})
    assert login.status_code == 200
    return client, {"X-CSRF-Token": login.json()["csrf_token"]}


def token(client, csrf, *scopes):
    response = client.post("/api/tokens", json={"name": "offline", "scopes": list(scopes)}, headers=csrf)
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


def test_personal_voices_share_registry_with_api_and_keep_history_independent(api, lab, monkeypatch, caplog):
    module, _ = api
    monkeypatch.setattr(module, "_speech_service", lambda: lab)
    alice, csrf = login(module, "alice")
    headers = token(alice, csrf, "voices:write", "voices:read", "speech:generate")
    url = "/api/my-voices"
    reference = {"name": "private A", "reference_audio_base64": base64.b64encode(wav()).decode(),
                 "prompt_text": "private transcript", "consent": True}
    second = {**reference, "name": "private B", "reference_audio_base64": base64.b64encode(wav(4)).decode()}
    with caplog.at_level(logging.INFO, logger="chatvoice.audio_library"):
        first = alice.post(url, json=reference, headers=csrf)
        assert first.status_code == 201
        a = first.json()["id"]
        b = alice.post("/v1/voices", json=second, headers=headers).json()["id"]
        assert a != b
        lab.calls.clear()
        listing = alice.get(url)
        assert listing.headers["cache-control"] == "no-store" and reference["prompt_text"] not in listing.text
        assert {item["id"]: item["name"] for item in listing.json()["data"]} == {a: "private A", b: "private B"}
        assert listing.json()["quota"] == {"max_voices": 8, "max_bytes": 32 * 1024 * 1024,
                                           "used_bytes": len(wav()) + len(wav(4))}
        for key, original in [(a, wav()), (b, wav(4))]:
            preview = alice.get(f"{url}/{key}/reference")
            assert preview.content == original and preview.headers["content-type"] == "audio/wav"
            assert preview.headers["cache-control"] == "no-store"
            assert preview.headers["cross-origin-resource-policy"] == "same-origin"
        assert not lab.calls
        assert {v["id"] for v in alice.get("/v1/voices", headers=headers).json()["data"]} == {a, b}
        payload = {"input": "日本語のテスト", "voice": a, "language": "ja"}
        clip = alice.post(url + "/speech", json={**payload, "save": True}, headers=csrf)
        assert clip.content == wav(0.3) and clip.headers["x-tts-voice"] == a
        action = lab.calls[-1][1]
        assert action["voiceId"] == a and action["language"] == "ja"
        assert action["audioBase64"] == reference["reference_audio_base64"]
        saved = clip.headers["x-audio-id"]
        for path, auth in [(url + "/speech", csrf), ("/v1/audio/speech", headers)]:
            clip = alice.post(path, json={**payload, "voice": b}, headers=auth)
            assert clip.content == wav(0.3) and "x-audio-id" not in clip.headers
            action = lab.calls[-1][1]
            assert action["voiceId"] == b and action["language"] == "ja"
            assert action["audioBase64"] == second["reference_audio_base64"]
        assert alice.delete(f"{url}/{a}", headers=csrf).json() == {"id": a, "deleted": True}
        assert alice.get(f"{url}/{a}/reference").status_code == 404
        assert alice.post("/v1/audio/speech", json=payload, headers=headers).status_code == 404
        assert [v["id"] for v in alice.get(url).json()["data"]] == [b]
        item, = alice.get("/api/audio-library").json()["data"]
        assert item["voice"] == a and item["id"] == saved
        assert alice.get("/api/audio-library/" + saved).content == wav(0.3)
        assert all(s not in caplog.text for s in ["private A", "private transcript", payload["input"]])


def test_personal_voices_reject_cross_owner_and_token_only_preview(api, lab, monkeypatch):
    module, _ = api
    monkeypatch.setattr(module, "_speech_service", lambda: lab)
    alice, csrf = login(module, "alice")
    bob, other_csrf = login(module, "bob")
    with closing(module._meeting_db()) as db, db:
        db.execute("UPDATE accounts SET role='admin' WHERE account='bob'")
    url = "/api/my-voices"
    reference = {"name": "A", "reference_audio_base64": base64.b64encode(wav()).decode(),
                 "prompt_text": "private", "consent": True}
    key = alice.post(url, headers=csrf, json=reference).json()["id"]
    path = f"{url}/{key}"
    lab.calls.clear()
    anonymous = TestClient(module.app)
    headers = token(alice, csrf, "voices:read", "voices:write")
    assert anonymous.get(url, headers=headers).status_code == 401
    assert anonymous.get(path + "/reference", headers=headers).status_code == 401
    assert bob.get(url).json()["data"] == []
    assert bob.get(path + "/reference").status_code == 404
    assert bob.delete(path, headers=other_csrf).status_code == 404
    for voice in [key, "rex-qr-07"]:
        assert bob.post(url + "/speech", headers=other_csrf, json={"voice": voice, "input": "X"}).status_code == 404
    assert alice.get(path + "/reference").content == wav()
    assert not lab.calls


def test_personal_voice_save_checks_session_again_after_synthesis(api, monkeypatch):
    module, service = api
    client, csrf = login(module, "alice")
    user_id = client.get("/api/auth/session").json()["user"]["id"]

    async def logout_during_synthesis(owner, **kwargs):
        module._AUTH.logout(client.cookies[module.AUTH_COOKIE_NAME])
        return SAMPLE

    monkeypatch.setattr(service, "synthesize", logout_during_synthesis)
    result = client.post("/api/my-voices/speech", headers=csrf,
                         json={"input": "hello", "voice": "usr-" + "a" * 32, "save": True})
    assert result.status_code == 401 and "x-audio-id" not in result.headers
    assert module._audio_library().items(user_id) == []


def test_opt_in_scope_and_binary_compatibility(api):
    module, service = api
    client, csrf = login(module, "alice")
    old = token(client, csrf, "speech:generate", "voices:write", "voices:read")
    write = token(client, csrf, "audio:write", "speech:generate")
    read = token(client, csrf, "audio:read")
    body = {"input": "private-synthesis-text"}
    url = "/v1/audio/speech"
    for payload in (body, {**body, "save": False}):
        out = client.post(url, json=payload, headers=old)
        assert out.content == SAMPLE.data and "X-Audio-Id" not in out.headers
    assert not module._audio_library().path.exists()
    for value in (1, "true", None):
        assert client.post(url, json={**body, "save": value}, headers=write).status_code == 400
    saving = {**body, "save": True}
    assert client.post(url, json=saving, headers=old).status_code == 403
    assert client.post(url, json=saving, headers=read).status_code == 403
    assert service.calls == 2
    assert not module._audio_library().path.exists()


def test_saved_binary_and_audit(api, caplog):
    module, _ = api
    client, csrf = login(module, "alice")
    old = token(client, csrf, "speech:generate", "voices:write", "voices:read")
    write = token(client, csrf, "audio:write", "speech:generate")
    read = token(client, csrf, "audio:read")
    saving = {"input": "private-synthesis-text", "save": True}
    url = "/v1/audio/speech"
    with caplog.at_level(logging.INFO, logger="chatvoice.audio_library"):
        out = client.post(url, json={**saving, "response_format": "mp3"}, headers=write)
    assert out.status_code == 200 and out.content == b"mp3-offline"
    assert "audio.save" in caplog.text and saving["input"] not in caplog.text
    key = out.headers["X-Audio-Id"]
    assert client.get("/v1/audio", headers=write).status_code == 403
    assert client.get("/v1/audio", headers=old).status_code == 403
    listing = client.get("/v1/audio", headers=read)
    assert listing.headers["Cache-Control"] == "no-store"
    item, = listing.json()["data"]
    assert set(item) == {"id", "model", "voice", "provider", "media_type", "created_at", "expires_at", "bytes"}
    assert item["id"] == key and item["media_type"] == "audio/mpeg"
    assert saving["input"].encode() not in module._audio_library().path.read_bytes()
    path = "/v1/audio/" + key
    download = client.get(path, headers=read)
    assert download.content == out.content and download.headers["content-type"] == "audio/mpeg"
    assert download.headers["cache-control"] == "no-store"
    assert client.delete(path, headers=read).status_code == 403
    assert client.delete(path, headers=write).status_code == 200
    assert client.get(path, headers=read).status_code == 404


def test_owner_boundaries_web_csrf_and_revocation(api):
    module, _ = api
    alice, csrf = login(module, "alice")
    bob, bob_csrf = login(module, "bob")
    anonymous = TestClient(module.app)
    headers = token(alice, csrf, "speech:generate", "audio:write", "audio:read")
    foreign = token(bob, bob_csrf, "audio:read", "audio:write")
    saved = alice.post("/v1/audio/speech", headers=headers, json={"input": "abc", "save": True})
    key = saved.headers["X-Audio-Id"]
    web = "/api/audio-library"
    assert alice.get("/v1/audio").status_code == 401
    assert anonymous.get(web, headers=headers).status_code == 401
    assert alice.get(web).json()["data"][0]["id"] == key
    assert bob.get(web).json()["data"] == []
    assert bob.get("/v1/audio", headers=foreign).json()["data"] == []
    for prefix, auth in ((web, bob_csrf), ("/v1/audio", foreign)):
        assert bob.get(prefix + "/" + key, headers=auth).status_code == 404
        assert bob.delete(prefix + "/" + key, headers=auth).status_code == 404
    token_id = alice.get("/api/tokens").json()["tokens"][0]["id"]
    assert alice.delete("/api/tokens/" + token_id, headers=csrf).status_code == 200
    assert alice.get("/v1/audio/" + key, headers=headers).status_code == 401
    path = web + "/" + key
    assert alice.get(path).content == SAMPLE.data
    assert alice.delete(path).status_code == 403
    assert alice.delete(path, headers=bob_csrf).status_code == 403
    assert alice.delete(path, headers=csrf).status_code == 200
    assert alice.get(web).json()["data"] == []


def test_full_library_rejects_before_inference(api, monkeypatch):
    module, service = api
    client, csrf = login(module, "alice")
    write = token(client, csrf, "speech:generate", "audio:write")
    monkeypatch.setattr(audio_library, "MAX_ITEMS", 1)
    payload = {"input": "abc", "save": True}
    assert client.post("/v1/audio/speech", headers=write, json=payload).status_code == 200
    assert client.post("/v1/audio/speech", headers=write, json=payload).status_code == 409
    assert service.calls == 1


def test_idle_periodic_cleanup_and_shutdown(api, monkeypatch):
    module, _ = api
    now = [1000]
    library = AudioLibrary(module.RUNTIME_ROOT / "speech" / "generated", clock=lambda: now[0])
    monkeypatch.setattr(module, "_audio_library", lambda: library)
    monkeypatch.setattr(module, "_prewarm_asr_if_configured", lambda: {})
    monkeypatch.setattr(speech_routes, "LIBRARY_SWEEP_SECONDS", 0.02)
    library.save("alice", SAMPLE)
    now[0] += RETENTION_SECONDS
    with TestClient(module.app):
        with closing(sqlite3.connect(library.path)) as db:
            assert db.execute("SELECT count(*) FROM audio").fetchone()[0] == 0
            library.save("alice", SAMPLE)
            now[0] += RETENTION_SECONDS
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if not db.execute("SELECT count(*) FROM audio").fetchone()[0]:
                    break
                time.sleep(0.01)
            assert db.execute("SELECT count(*) FROM audio").fetchone()[0] == 0
    assert module.app.state.audio_cleanup.done()


def test_token_revoked_during_generation_cannot_save(api, monkeypatch):
    module, service = api
    client, csrf = login(module, "alice")
    headers = token(client, csrf, "speech:generate", "audio:write")

    async def revoked(owner, **kwargs):
        with closing(module._meeting_db()) as db, db:
            db.execute("UPDATE api_tokens SET revoked_at=? WHERE owner_id=?", ("2026-01-01", owner))
        return SAMPLE

    monkeypatch.setattr(service, "synthesize", revoked)
    result = client.post("/v1/audio/speech", headers=headers, json={"input": "private", "save": True})
    assert result.status_code == 401
    assert "X-Audio-Id" not in result.headers
    assert client.get("/api/audio-library").json()["data"] == []


def test_failure_then_retry_never_creates_partial_saved_audio(api, monkeypatch):
    module, service = api
    client, csrf = login(module, "alice")
    headers = token(client, csrf, "speech:generate", "audio:write", "audio:read")
    payload = {"input": "test", "save": True}
    url = "/v1/audio/speech"

    async def fail(owner, **kwargs):
        raise SpeechError(502, "failed", "upstream unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(service, "synthesize", fail)
        failed = client.post(url, headers=headers, json=payload)
        assert failed.status_code == 502 and "X-Audio-Id" not in failed.headers
    with monkeypatch.context() as patch:
        patch.setattr(audio_library, "MAX_BYTES", len(SAMPLE.data) - 1)
        full = client.post(url, headers=headers, json=payload)
        assert full.status_code == 409 and "X-Audio-Id" not in full.headers
    assert client.get("/v1/audio", headers=headers).json()["data"] == []
    saved = client.post(url, headers=headers, json=payload)
    item, = client.get("/v1/audio", headers=headers).json()["data"]
    assert saved.headers["X-Audio-Id"] == item["id"]


def test_saved_voice_and_clips_have_independent_lifetimes(api, lab, monkeypatch, caplog):
    module, _ = api
    monkeypatch.setattr(module, "_speech_service", lambda: lab)
    client, csrf = login(module, "alice")
    headers = token(client, csrf, "speech:generate", "audio:write", "audio:read", "voices:write")
    reference = {"name": "private name", "reference_audio_base64": base64.b64encode(wav()).decode(),
                 "prompt_text": "private transcript", "consent": True}
    with caplog.at_level(logging.INFO, logger="chatvoice.audio_library"):
        voice = client.post("/v1/voices", json=reference, headers=headers).json()["id"]
        body = {"voice": voice, "input": "private text", "save": True}

        def save():
            out = client.post("/v1/audio/speech", json=body, headers=headers)
            assert out.content == wav(0.3)
            return "/v1/audio/" + out.headers["X-Audio-Id"]

        first = save()
        assert client.delete(first, headers=headers).status_code == 200
        second = save()
        assert client.delete("/v1/voices/" + voice, headers=headers).status_code == 200
        assert client.get(second, headers=headers).content == wav(0.3)
        assert client.post("/v1/audio/speech", json=body, headers=headers).status_code == 404
    assert "voice.register" in caplog.text and "voice.delete" in caplog.text
    for private in (reference["name"], reference["prompt_text"], body["input"], headers["Authorization"], voice):
        assert private not in caplog.text
    assert wav() not in module._audio_library().path.read_bytes()
    with closing(module._meeting_db()) as db, db:
        db.execute("UPDATE accounts SET enabled=0")
    assert client.get(second, headers=headers).status_code == 401
    assert client.get("/api/audio-library").status_code == 401
