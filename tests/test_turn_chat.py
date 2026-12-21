"""Turn-based conversation boundaries and controller."""
import asyncio
from pathlib import Path
import subprocess

import httpx
from test_meeting_audio_storage import _login, audio_app  # noqa: F401


def test_turn_limits_auth_context_and_failures(audio_app, monkeypatch):
    app = audio_app
    calls = []
    monkeypatch.setattr(app, "_available_realtime_models", lambda: [{"id": app.REALTIME_MODEL}])
    monkeypatch.setattr(app, "_meeting_notes_provider", lambda: "crs-responses")
    monkeypatch.setattr(app, "TURN_CHAT_ENABLED", False)

    def generate(messages, model, timeout, agent):
        calls.append((messages, model, timeout, agent))
        if len(calls) == 2:
            raise RuntimeError("private")
        return "fixed", ["测试", "回答"], None

    monkeypatch.setattr(app, "_meeting_notes_responses_request", generate)

    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://example.test") as client:
            path = "/api/realtime/turn"
            data = {"messages": [{"role": "user", "text": "你好"}]}
            assert (await client.post(path, json=data)).status_code == 401
            csrf = await _login(client, app, "turn@example.test")
            assert (await client.post(path, json=data, headers=csrf)).status_code == 404
            monkeypatch.setattr(app, "TURN_CHAT_ENABLED", True)
            assert (await client.get("/api/realtime/models")).json()["default"] == "turn-chat"
            assert (await client.post(path, json=data)).status_code == 403
            for messages in ([{"role": "system", "text": "no"}], data["messages"]*8, [{"role": "user", "text": "好"*501}]):
                assert (await client.post(path, json={"messages":messages}, headers=csrf)).status_code == 422
            assert not calls
            for index in range(10):
                response = await client.post(path, json=data, headers=csrf)
                if index == 1:
                    assert response.status_code == 502
                    assert "private" not in response.text
                else:
                    assert response.json() == {"text": "测试回答"}
            assert (await client.post(path, json=data, headers=csrf)).status_code == 429
            assert len(calls) == 10
            messages, model, timeout, agent = calls[0]
            assert messages[0]["role"] == "system"
            assert messages[1] == {"role": "user", "content": "你好"}
            assert (model, timeout, agent) == (None, 30, "chatvoice-turn-chat/0.1")

    asyncio.run(flow())


def test_turn_controller():
    script = Path(__file__).with_name("nonbrowser_turn_chat.cjs")
    result = subprocess.run(["node", "--test-reporter=tap", str(script)], capture_output=True, text=True, timeout=12)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "# pass 4" in result.stdout.splitlines(), result.stdout
