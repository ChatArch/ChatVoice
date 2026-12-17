"""Private dialect synthesis with real session, CSRF, socket and library boundaries."""
from contextlib import contextmanager
import json
import os
import socket
import threading

from fastapi.testclient import TestClient
import pytest

from chatvoice.web import teoread
from test_speech_service import wav


@pytest.fixture
def api(tmp_path, monkeypatch):
    from chatvoice.web import legacy_app as module

    monkeypatch.setattr(module, "MEETING_DB_PATH", tmp_path / "accounts.sqlite")
    monkeypatch.setattr(module, "RUNTIME_ROOT", tmp_path)
    module.app.state.speech_limits.events.clear()
    module.app.state.speech_limits.active.clear()
    # Unix socket paths are limited to ~100 bytes, including the temp directory.
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind("tts.sock")
        listener.listen(1)
        listener.settimeout(3)
        monkeypatch.setattr(module, "TEOREAD_SOCKET", str(tmp_path / "tts.sock"))

        def auth(name):
            module.provision_managed_account(name, "offline-pass", name)
            client = TestClient(module.app)
            result = client.post("/api/auth/login", json={"account": name, "password": "offline-pass"})
            assert result.status_code == 200
            client.headers["X-CSRF-Token"] = result.json()["csrf_token"]
            return client, result.json()["user"]["id"]

        client, owner = auth("reader")
        other, _ = auth("other")
        monkeypatch.setattr(module, "TEOREAD_OWNER_ID", str(owner))
        yield module, client, other, listener


URL = "/api/teoread"
BODY = {"text": "今日天时好。", "mode": "colloquial"}


def test_discovery_and_access(api, monkeypatch):
    app, client, other, _ = api
    guest = TestClient(app.app)
    assert guest.get(URL).json() == other.get(URL).json() == {"enabled": False}
    assert guest.post(URL, json=BODY).status_code == 401
    assert other.post(URL, json=BODY).status_code == 404
    assert client.post(URL, headers={"X-CSRF-Token": "wrong"}, json=BODY).status_code == 403
    status = client.get(URL)
    assert status.json() == {"enabled": True, "voice": "我的声音", "max_chars": 100}
    assert "no-store" in status.headers["cache-control"]
    for bad in ({"text": " "}, {"text": "好" * 101}, {"mode": "auto"}, {"save": 1}, {"voice": "injected"}):
        assert client.post(URL, json={**BODY, **bad}).status_code == 422
    assert client.post(URL, json={**BODY, "text": "a" * 4096}).status_code == 413
    monkeypatch.setattr(app, "TEOREAD_OWNER_ID", "")
    assert not client.get(URL).json()["enabled"]
    assert client.post(URL, json=BODY).status_code == 404


@contextmanager
def worker(listener, content, code=200):
    requests = []

    def respond():
        with listener.accept()[0] as conn:
            conn.settimeout(3)
            reader = conn.makefile("rb")
            assert reader.readline().startswith(b"POST /synthesize ")
            headers = dict(line.decode().strip().lower().split(": ", 1) for line in iter(reader.readline, b"\r\n"))
            requests.append(json.loads(reader.read(int(headers["content-length"]))))
            conn.sendall((f"HTTP/1.1 {code} Test\r\nContent-Type: audio/wav\r\n"
                          f"Content-Length: {len(content)}\r\nConnection: close\r\n\r\n").encode() + content)
            reader.close()

    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    yield requests
    thread.join(timeout=4)
    assert not thread.is_alive()


def test_private_output_and_opt_in_save(api, monkeypatch):
    app, client, other, listener = api
    audio = wav(1)
    # Use a short socket path even when the absolute pytest cache exceeds sun_path.
    monkeypatch.setattr(app, "TEOREAD_SOCKET", "/dev/null")
    assert client.post(URL, json=BODY).status_code == 404
    monkeypatch.setattr(app, "TEOREAD_SOCKET", os.path.abspath("tts.sock"))
    synth = teoread.synthesize

    async def short_path(_, req):
        return await synth("tts.sock", req)

    monkeypatch.setattr(teoread, "synthesize", short_path)
    with worker(listener, audio) as calls:
        r = client.post(URL, json=BODY)
    assert calls == [BODY] and r.content == audio and "no-store" in r.headers["cache-control"]
    assert "X-Audio-Id" not in r.headers
    body = dict(BODY, mode="literary")
    with worker(listener, audio) as calls:
        r = client.post(URL, json={**body, "save": True})
    assert calls == [body]
    key = r.headers["X-Audio-Id"]
    assert app._audio_library().read(app.TEOREAD_OWNER_ID, key) == (audio, "audio/wav")
    assert len(app._audio_library().items(app.TEOREAD_OWNER_ID)) == 1
    assert client.get("/api/audio-library/" + key).content == audio
    assert other.get("/api/audio-library/" + key).status_code == 404
    for code, result in ((200, 502), (503, 503), (429, 429), (302, 503)):
        with worker(listener, b"private-error", code):
            r = client.post(URL, json=BODY)
        assert r.status_code == result and "private-error" not in r.text


def test_session_rechecked_and_offline_isolated(api, monkeypatch):
    app, client, _, listener = api

    async def expired(_, req):
        from chatvoice.speech_service import SpeechAudio
        client.cookies.clear()
        monkeypatch.setattr(app, "_auth_row", lambda *args, **kwargs: {"user_id": "someone-else"})
        monkeypatch.setattr(app, "_require_csrf", lambda *_: None)
        return SpeechAudio(wav(1), "audio/wav", "m", "v")

    listener.close()
    assert client.post(URL, json=BODY).status_code == 503
    assert client.get("/api/heartbeat").json()["ok"]
    monkeypatch.setattr(teoread, "synthesize", expired)
    assert client.post(URL, json={**BODY, "save": True}).status_code == 403
    assert not app._audio_library().items(app.TEOREAD_OWNER_ID)
