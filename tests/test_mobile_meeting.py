import asyncio
import subprocess
from pathlib import Path

import httpx
from test_meeting_audio_storage import audio_app, _login  # noqa: F401


def test_mobile_meeting_controller():
    result = subprocess.run(
        ["node", "--test-reporter=tap", str(Path(__file__).with_name("nonbrowser_mobile_meeting.cjs"))],
        text=True, capture_output=True, timeout=16,
    )
    assert result.returncode == 0 and "# pass 7" in result.stdout.splitlines(), result.stdout + result.stderr


def test_mobile_entry_does_not_wait_for_external_catalog(audio_app, monkeypatch):
    app = audio_app
    monkeypatch.setattr(app, "TURN_CHAT_ENABLED", True)
    monkeypatch.setattr(app, "_meeting_notes_provider", lambda: "crs-responses")
    monkeypatch.setattr(app._ASR_ROUTER, "status", lambda selection: {"actual": "funasr-cpu"})
    fetched = []
    monkeypatch.setattr(app, "_available_realtime_models", lambda: fetched.append(True))
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://app.example.test") as c:
            page = (await c.get("/")).text
            assert "/assets/mobile-audio.js" in page
            js = await c.get("/assets/mobile-audio.js")
            assert js.status_code == 200 and "MobilePcmStream" in js.text
            policy = (await c.get("/api/asr/channels")).json()["stream_policy"]
            assert policy["http_segments"] and policy["segment_channel"] == "funasr-cpu"
            models = (await c.get("/api/realtime/models")).json()
            assert models["turn_login_required"] and models["default"] != "turn-chat"
            await _login(c, app, "mobile@example.test")
            models = (await c.get("/api/realtime/models")).json()
            assert models["default"] == "turn-chat" and models["turn_asr"] == "funasr-cpu"
            assert not models["turn_login_required"] and models["http_segments"]
            assert not fetched
    asyncio.run(run())
