"""Behavior regressions for independent PR35 review findings; no live providers."""
import asyncio
from contextlib import closing
import json

import httpx
import pytest

from test_asr_plan_routing import settings
from test_meeting_audio_storage import audio_app, _login, _meeting_payload


@pytest.mark.parametrize("failure_count, expected", [(1, "funasr-gpu"), (2, "funasr-cpu")])
def test_live_auto_http_failure_continues_to_local_without_cloud_replay(audio_app, monkeypatch, failure_count, expected):
    from chatvoice.asr_routing import AsrRouter

    audio_app._ASR_ROUTER = AsrRouter(settings(), api_server_configured=True)
    audio_app._ASR_ROUTER.mark_failure("network")
    calls = []

    def recognize(channel, *args):
        calls.append(channel)
        if len(calls) <= failure_count:
            if channel == "api-server":
                raise audio_app.ApiServerAsrError("network")
            raise audio_app.FunasrUnavailableError("unavailable")
        assert channel in {"funasr-gpu", "funasr-cpu"}
        return audio_app.normalize_asr_result(channel, "recovered")

    class Client:
        def __init__(self):
            self.sent = []

        async def send_json(self, value):
            self.sent.append(value)

    monkeypatch.setattr(audio_app, "_run_asr_channel", recognize)
    session = audio_app.AsrStreamSession(channel="api-server")
    session.selected_channel = "auto"
    client = Client()
    asyncio.run(audio_app._send_asr_stream_result(client, session, 1, b"RIFFfake", final=True))
    assert calls == ["api-server", "funasr-gpu", "funasr-cpu"][:failure_count + 1]
    result = next(item["result"] for item in client.sent if item["demo_event"] == "asr.stream.result")
    assert result["channel"] == session.channel == expected
    assert result["meta"]["selected_channel"] == "auto"
    assert result["meta"]["actual_channel"] == expected
    assert not any(item["demo_event"] == "asr.stream.error" for item in client.sent)
    assert any(item["demo_event"] == "asr.stream.started" and item["channel"] == expected for item in client.sent)


@pytest.mark.parametrize("new_window", [False, True])
def test_live_auto_does_not_replay_an_already_displayed_revision(audio_app, monkeypatch, new_window):
    from chatvoice.asr_routing import AsrRouter

    audio_app._ASR_ROUTER = AsrRouter(settings(), api_server_configured=True)
    calls = []

    def recognize(channel, *args):
        calls.append(channel)
        if len(calls) == 1:
            return audio_app.normalize_asr_result(channel, "already shown")
        if channel == "api-server":
            raise audio_app.ApiServerAsrError("network")
        return audio_app.normalize_asr_result(channel, "replayed replacement")

    class Client:
        def __init__(self):
            self.sent = []

        async def send_json(self, value):
            self.sent.append(value)

    monkeypatch.setattr(audio_app, "_run_asr_channel", recognize)
    session = audio_app.AsrStreamSession(channel="api-server")
    session.selected_channel = "auto"
    client = Client()

    async def flow():
        await audio_app._send_asr_stream_result(client, session, 1, b"first")
        if new_window:
            session.rotate_window()
            await audio_app._send_asr_stream_result(client, session, 2, b"new-window-only")
        else:
            with pytest.raises(audio_app.ApiServerAsrError):
                await audio_app._send_asr_stream_result(client, session, 2, b"first-plus-second")
    asyncio.run(flow())
    assert calls == ["api-server", "api-server"] + (["funasr-gpu"] if new_window else [])
    results = [item for item in client.sent if item["demo_event"] == "asr.stream.result"]
    assert len(results) == (2 if new_window else 1)
    assert results[0]["result"]["raw_text"] == "already shown"


@pytest.mark.parametrize("selected,bad_input", [("api-server", False), ("auto", True)])
def test_live_manual_and_bad_input_never_fall_back(audio_app, monkeypatch, selected, bad_input):
    calls = []

    def recognize(channel, *args):
        calls.append(channel)
        if bad_input:
            raise ValueError("invalid audio")
        raise audio_app.ApiServerAsrError("network")

    class Client:
        async def send_json(self, value):
            pass

    monkeypatch.setattr(audio_app, "_run_asr_channel", recognize)
    session = audio_app.AsrStreamSession(channel="api-server")
    session.selected_channel = selected
    with pytest.raises(ValueError if bad_input else audio_app.ApiServerAsrError):
        asyncio.run(audio_app._send_asr_stream_result(Client(), session, 1, b"RIFFfake"))
    assert calls == ["api-server"]


@pytest.mark.parametrize("field,value", [
    ("summary_content", "Saved notes"),
    ("todo_markdown", "- [ ] Saved task"),
    ("summary_chat_messages", [{"role": "user", "text": "Refine notes"}]),
    ("todo_chat_messages", [{"role": "user", "text": "Refine task"}]),
])
def test_saved_text_locks_mode_but_does_not_invent_a_finished_capture(audio_app, field, value):
    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=audio_app.app), base_url="https://app.example.test") as client:
            csrf = await _login(client, audio_app, "text-mode@example.test")
            path = "/api/meetings/text-mode"
            payload = _meeting_payload(meeting_mode="recording", **{field: value})
            saved = await client.put(path, headers=csrf, json=payload)
            assert saved.status_code == 200, saved.text
            assert saved.json()["mode_locked"] is True
            assert saved.json()["capture_state"] == "blank"
            # Even old buggy rows whose persisted flag is false cannot change
            # mode while simultaneously clearing the previously saved content.
            with closing(audio_app._meeting_db()) as connection:
                connection.execute("UPDATE meeting_records SET mode_locked = 0 WHERE meeting_id = ?", ("text-mode",))
                connection.commit()
            switched = await client.put(path, headers=csrf, json=_meeting_payload(meeting_mode="recognition"))
            assert switched.status_code == 409
    asyncio.run(flow())


def test_clone_health_probe_is_not_successful_synthesis(audio_app, monkeypatch):
    from chatvoice.model_channels import HealthBook

    monkeypatch.setattr(audio_app, "VOICECLONE_API_URL", "http://sidecar.invalid")
    monkeypatch.setattr(audio_app, "_CHANNEL_HEALTH", HealthBook())
    monkeypatch.setattr(audio_app, "_voiceclone_get_json", lambda path: {"ok": True, "engine": "indextts"})
    response = asyncio.run(audio_app.voice_clone_status())
    assert json.loads(response.body)["status"] == "ready"
    assert audio_app._CHANNEL_HEALTH.view(audio_app.VOICECLONE_CHANNEL_ID)["state"] == "unverified"

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=audio_app.app), base_url="https://app.example.test") as client:
            await _login(client, audio_app, "clone-health@example.test")
            monkeypatch.setattr(audio_app, "_voiceclone_get_json", lambda path: {"status": "running"})
            assert (await client.get("/api/voice-clone/jobs/synthetic-job")).status_code == 200
            assert audio_app._CHANNEL_HEALTH.view(audio_app.VOICECLONE_CHANNEL_ID)["state"] == "unverified"
            monkeypatch.setattr(audio_app, "_voiceclone_get_json", lambda path: {"status": "completed"})
            assert (await client.get("/api/voice-clone/jobs/synthetic-job")).status_code == 200
            assert audio_app._CHANNEL_HEALTH.view(audio_app.VOICECLONE_CHANNEL_ID)["state"] == "available"
    asyncio.run(flow())
