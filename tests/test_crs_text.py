"""Opt-in CRS title and notes contracts, without a live provider or credentials."""
import io
import json
import ssl
import urllib.request

import pytest
from fastapi.testclient import TestClient

from test_meeting_audio_storage import audio_app  # noqa: F401


@pytest.fixture
def crs_app(audio_app, monkeypatch):
    app = audio_app
    monkeypatch.setattr(app, "MEETING_NOTES_CRS_PROFILE", "")
    monkeypatch.setattr(app, "MEETING_NOTES_CRS_API_BASE", "https://crs.example.wzhecnu.cn/openai/v1")
    monkeypatch.setattr(app, "MEETING_NOTES_CRS_API_KEY", "fake-key")
    for purpose in ("NOTES", "TITLE"):
        monkeypatch.setattr(app, f"MEETING_{purpose}_PROVIDER", "crs-responses")
        monkeypatch.setenv(f"CHATVOICE_MEETING_{purpose}_MODEL", f"{purpose.lower()}-model")
    monkeypatch.setattr(app, "_token_plan_key", lambda: pytest.fail("Unexpected Token Plan fallback"))
    return app


def response(*events):
    return io.BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events))


def test_crs_streaming_titles_notes_revisions_and_todos(crs_app, monkeypatch):
    app = crs_app
    assert app._meeting_title_status() == {
        "provider": "crs-responses", "model": "title-model", "base_host": "crs.example.wzhecnu.cn",
        "key_configured": True, "configured": True,
    }
    for purpose in ("title", "notes"):
        channel = app._text_model_channel(purpose)
        assert channel.id == purpose + "-crs" and channel.configured and channel.model == purpose + "-model"
    actual_models = []
    answers = iter(["《研发进度评审安排》", "请整理反馈。", "[[[CANVAS]]]整理反馈。[[[REPLY]]]已精简", "- [ ] 整理反馈"])
    def serve(request, timeout):
        body = json.loads(request.data)
        assert request.full_url == "https://crs.example.wzhecnu.cn/openai/v1/responses"
        assert request.get_header("Authorization") == "Bearer fake-key"
        assert body["stream"] and body["input"][0]["role"] == "system"
        actual_models.append(body["model"])
        return response({"type": "response.output_text.delta", "delta": next(answers)},
                        {"type": "response.completed", "response": {"status": "completed"}})
    monkeypatch.setattr(app, "_open_crs_request", serve)
    client = TestClient(app.app)
    text = {"transcript": "本次研发例会评审进度并要求整理反馈。"}
    assert client.post("/api/meeting-title", json=text).json()["title"] == "研发进度评审安排"
    note = client.post("/api/meeting-notes/polish", json=text).json()["content"]
    assert note == "请整理反馈。"
    revised = client.post("/api/meeting-notes/revise/stream", json={**text, "current_summary": note, "instruction": "精简"})
    assert "event: done" in revised.text and "[[[CANVAS]]]" in revised.text
    todo = client.post("/api/meeting-notes/todo", json={"summary": note})
    assert todo.json()["content"] == "- [ ] 整理反馈"
    assert actual_models == ["title-model", "notes-model", "notes-model", "notes-model"]
    assert app._CHANNEL_HEALTH.view("title-crs")["state"] == "available"
    assert app._CHANNEL_HEALTH.view("notes-crs")["state"] == "available"


@pytest.mark.parametrize("error", [None, {"type": "response.failed", "error": {"message": "private diagnostic"}}])
def test_crs_interrupted_stream_never_counts_as_completed(crs_app, monkeypatch, error):
    events = [{"type": "response.output_text.delta", "delta": "partial"}]
    if error:
        events.append(error)
    monkeypatch.setattr(crs_app, "_open_crs_request", lambda *args: response(*events))
    client = TestClient(crs_app.app)
    title = client.post("/api/meeting-title", json={"transcript": "标题测试"})
    assert title.status_code == 502 and "private diagnostic" not in title.text
    revision = client.post("/api/meeting-notes/revise/stream", json={
        "transcript": "纪要测试", "current_summary": "旧纪要", "instruction": "精简"})
    assert "event: error" in revision.text and "event: done" not in revision.text
    assert "private diagnostic" not in revision.text
    for purpose in ("title", "notes"):
        assert crs_app._CHANNEL_HEALTH.view(purpose + "-crs")["state"] == "failed"


def test_crs_title_does_not_override_independent_settings(crs_app, monkeypatch):
    monkeypatch.setenv("CHATVOICE_MEETING_TITLE_API_BASE", "https://example.test/v1")
    assert crs_app._text_channel_id("title") == "title-api"
    assert not crs_app._text_model_channel("title").configured
    result = TestClient(crs_app.app).post("/api/meeting-title", json={"transcript": "标题测试"})
    assert result.status_code == 503


def test_crs_transport_verifies_host_and_cert_and_refuses_redirects(crs_app, monkeypatch):
    class Opener:
        def open(self, request, timeout):
            return "ok"
    def build(*handlers):
        redir, https = handlers
        assert redir.redirect_request(None, None, 302, "", {}, "https://example.test/") is None
        assert https._context.check_hostname
        assert https._context.verify_mode == ssl.CERT_REQUIRED
        return Opener()
    monkeypatch.setattr(urllib.request, "build_opener", build)
    for base in ("https://example.test/v1", "http://crs.example.wzhecnu.cn",
                 "https://user@crs.example.wzhecnu.cn", "https://crs.example.wzhecnu.cn.example.test"):
        with pytest.raises(crs_app.HTTPException):
            crs_app._open_crs_request(urllib.request.Request(base), 3)
    url = "https://crs.example.wzhecnu.cn/openai/v1/responses"
    assert crs_app._open_crs_request(urllib.request.Request(url), 3) == "ok"


def test_direct_crs_mss_is_opt_in_and_applies_before_connect(crs_app, monkeypatch):
    import socket
    host = "crs.example.wzhecnu.cn"
    request = urllib.request.Request("https://" + host + "/openai/v1/responses")
    monkeypatch.setattr(socket, "TCP_MAXSEG", 2, raising=False)
    calls = []

    class Sock:
        def settimeout(self, t):
            calls.append(("timeout", t))

        def setsockopt(self, level, option, value):
            assert (level, option) == (socket.IPPROTO_TCP, socket.TCP_MAXSEG)
            calls.append(("mss", value))

        def connect(self, address):
            calls.append(("connect", address))

    monkeypatch.setattr(socket, "socket", lambda *_args: Sock())
    addr = ("192.0.2.1", 443)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: [(2, 1, 6, "", addr)])

    class Opener:
        def open(self, req, timeout):
            return "ok"

    def build(redir, proxy, handler):
        assert proxy.proxies == {}
        assert handler._context.check_hostname and handler._context.verify_mode == ssl.CERT_REQUIRED
        with pytest.raises(OSError):
            handler._connect((host, 80), 2)
        with pytest.raises(OSError):
            handler._connect(("example.test", 443), 2)
        handler._connect((host, 443), 2)
        return Opener()

    monkeypatch.setattr(urllib.request, "build_opener", build)
    for invalid in ("0", "1500", "bad"):
        monkeypatch.setenv("CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS", invalid)
        with pytest.raises(crs_app.HTTPException):
            crs_app._open_crs_request(request, 3)
    monkeypatch.setenv("CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS", "1180")
    assert crs_app._open_crs_request(request, 3) == "ok"
    assert calls == [("timeout", 2), ("mss", 1180), ("connect", addr)]
