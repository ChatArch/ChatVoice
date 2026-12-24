"""Voice cloning area: voice fronts the clone lab at /clone for signed-in administrators only."""

import asyncio
import http.server
import json
import threading

import httpx
import pytest

from chatvoice import clone_lab
from test_meeting_audio_storage import audio_app  # noqa: F401  (fixture)


class Lab(http.server.BaseHTTPRequestHandler):
    seen: list[dict] = []

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        Lab.seen.append({"method": self.command, "path": self.path, "host": self.headers.get("Host"), "origin": self.headers.get("Origin"),
                         "cookie": self.headers.get("Cookie"), "csrf": self.headers.get("X-CSRF-Token"), "body": body})
        if self.path.startswith("/audio/"):
            payload, kind, status = b"RIFFdata", "audio/wav", 206 if self.headers.get("Range") else 200
        elif self.path == "/api/action":
            ok = json.loads(body).get("provider") == "good"
            payload, kind, status = json.dumps({"ok": ok} if ok else {"ok": False, "error": "x"}, separators=(",", ":")).encode(), "application/json", 200 if ok else 400
        elif self.path == "/missing":
            payload, kind, status = b'{"error":"none"}', "application/json", 404
        else:
            payload, kind, status = b"<!doctype html><title>lab</title>", "text/html; charset=utf-8", 200
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Set-Cookie", "leak=1")
        if status == 206:
            self.send_header("Content-Range", "bytes 0-7/8")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    do_GET = do_POST = do_HEAD = _answer

    def log_message(self, *args):
        pass


@pytest.fixture()
def lab(audio_app, monkeypatch):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Lab)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Lab.seen = []
    app = audio_app[0] if isinstance(audio_app, tuple) else audio_app
    module = __import__("chatvoice.web.legacy_app", fromlist=["app"])
    monkeypatch.setattr(module, "CLONE_LAB_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(module, "CLONE_LAB_ORIGIN", "https://voice.example.test")
    yield module
    server.shutdown()


def call(module, method, path, *, role=None, csrf=None, **kwargs):
    row = None if role is None else {"user_id": 1, "account": "a", "display_name": "A", "role": role, "csrf_token": "tok"}

    async def run():
        transport = httpx.ASGITransport(app=module.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            headers = {"X-CSRF-Token": csrf} if csrf else {}
            return await client.request(method, path, headers={**headers, **kwargs.pop("headers", {})}, **kwargs)

    original_auth, original_csrf = module._auth_row, module._require_csrf
    module._auth_row = lambda request, required=True: row

    def check(request, auth):
        if request.headers.get("X-CSRF-Token") != auth["csrf_token"]:
            raise module.HTTPException(status_code=403, detail="无效的请求令牌")
    module._require_csrf = check
    try:
        return asyncio.run(run())
    finally:
        module._auth_row, module._require_csrf = original_auth, original_csrf


def test_upstream_must_be_loopback_http():
    assert clone_lab.parse_upstream("") == ""
    assert clone_lab.parse_upstream("http://127.0.0.1:18189/") == "http://127.0.0.1:18189"
    for bad in ("https://127.0.0.1:18189", "http://10.0.0.5:18189", "http://example.com", "http://127.0.0.1:1/x", "http://u@127.0.0.1:1"):
        with pytest.raises(ValueError):
            clone_lab.parse_upstream(bad)


def test_paths_are_plain_and_absolute():
    assert clone_lab.lab_path("") == "/" and clone_lab.lab_path("platform/volcengine") == "/platform/volcengine"
    for bad in ("../etc", "a/../b", "a//b", "a\\b", "a\nb"):
        with pytest.raises(ValueError):
            clone_lab.lab_path(bad)


def test_guests_and_ordinary_accounts_cannot_open_the_area(lab):
    assert call(lab, "GET", "/api/clone-lab/status").json() == {"configured": True, "allowed": False, "reason": "login"}
    assert call(lab, "GET", "/api/clone-lab/status", role="user").json()["reason"] == "role"
    assert call(lab, "GET", "/clone/samples").status_code == 401
    assert call(lab, "GET", "/clone/audio/samples/a.wav", role="user").status_code == 403
    assert Lab.seen == [], "nothing reaches the lab without access"


def test_administrator_reads_pages_and_audio_through_voice(lab):
    assert call(lab, "GET", "/api/clone-lab/status", role="admin").json() == {"configured": True, "allowed": True, "reason": ""}
    page = call(lab, "GET", "/clone/platform/volcengine?tab=1", role="admin", headers={"Cookie": "session=secret"})
    assert page.status_code == 200 and "lab" in page.text
    assert "frame-ancestors 'self'" in page.headers["content-security-policy"] and "set-cookie" not in page.headers
    sent = Lab.seen[-1]
    assert (sent["path"], sent["host"], sent["origin"]) == ("/platform/volcengine?tab=1", "voice.example.test", "https://voice.example.test")
    assert sent["cookie"] is None and sent["csrf"] is None, "session material stays in voice"
    assert call(lab, "GET", "/clone", role="admin").status_code == 200 and Lab.seen[-1]["path"] == "/"
    audio = call(lab, "GET", "/clone/audio/samples/a.wav", role="admin", headers={"Range": "bytes=0-7"})
    assert audio.status_code == 206 and audio.headers["content-range"] == "bytes 0-7/8" and audio.content == b"RIFFdata"
    assert call(lab, "GET", "/clone/missing", role="admin").status_code == 404
    assert call(lab, "GET", "/clone/auth/session", role="admin").json() == {"authenticated": True, "csrf_token": "tok"}
    assert call(lab, "GET", "/clone/samples", role="owner").status_code == 200


def test_writes_need_the_session_csrf_token_and_feed_channel_health(lab):
    before = len(Lab.seen)
    assert call(lab, "POST", "/clone/api/action", role="admin", json={"provider": "good"}).status_code == 403
    assert len(Lab.seen) == before
    ok = call(lab, "POST", "/clone/api/action", role="admin", csrf="tok", json={"provider": "good"})
    assert ok.status_code == 200 and ok.json() == {"ok": True}
    assert json.loads(Lab.seen[-1]["body"]) == {"provider": "good"}
    assert lab._CHANNEL_HEALTH.view(lab.CLONE_LAB_CHANNEL_ID)["state"] == "available"
    assert call(lab, "POST", "/clone/api/action", role="admin", csrf="tok", json={"provider": "bad"}).status_code == 400
    assert lab._CHANNEL_HEALTH.view(lab.CLONE_LAB_CHANNEL_ID)["state"] == "failed"
    assert call(lab, "DELETE", "/clone/api/action", role="admin", csrf="tok").status_code == 405


def test_unconfigured_or_offline_lab(lab, monkeypatch):
    monkeypatch.setattr(lab, "CLONE_LAB_URL", "http://127.0.0.1:9")
    offline = call(lab, "GET", "/clone/", role="admin")
    assert offline.status_code == 503 and offline.json()["ok"] is False
    monkeypatch.setattr(lab, "CLONE_LAB_URL", "")
    assert call(lab, "GET", "/clone/", role="admin").status_code == 404
    assert call(lab, "GET", "/api/clone-lab/status", role="admin").json()["configured"] is False


def test_page_has_the_fourth_area_and_frames_the_lab():
    from pathlib import Path
    import re

    html = (Path(__file__).resolve().parents[1] / "src/chatvoice/web/static/index.html").read_text(encoding="utf-8")
    tabs = re.findall(r'<button class="product-tab[^"]*" id="[a-z]+-product-tab" data-product="([a-z]+)" type="button" role="tab"', html)
    assert tabs == ["meeting", "studio", "music", "clone", "library"]
    assert '<section class="voice-clone product-view" id="voice-clone" data-product-view="clone" hidden>' in html
    assert '<iframe class="clone-frame" id="clone-frame" title="声音克隆" hidden></iframe>' in html, "no src until access is confirmed"
    assert "['meeting', 'studio', 'music', 'clone', 'library', 'conversation'].includes(view)" in html
    assert "fetch('/api/clone-lab/status'" in html and "frame.src = '/clone' + (clonePendingPath || '/')" in html
    assert "event.origin !== location.origin || event.source !== $('clone-frame').contentWindow" in html


def test_clone_lab_settings_are_profile_fields():
    """The service reads its profile through the typed config; an undeclared key would be ignored."""
    from chatvoice.config import ChatVoiceConfig

    fields = ChatVoiceConfig.get_fields()
    assert {"CHATVOICE_CLONE_LAB_URL", "CHATVOICE_CLONE_LAB_ORIGIN"} <= set(fields)
