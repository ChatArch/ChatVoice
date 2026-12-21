"""Use real authenticated storage and synthesized WAVs for continuation coverage."""

import asyncio
from contextlib import closing

import httpx
import pytest

from test_meeting_audio_storage import audio_app, _login, _meeting_payload, _start_capture, _wav_bytes  # noqa: F401


PATH = "/api/meetings/continued-meeting"


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="https://app.example.test")


def _version(meeting):
    return {"expected_generation": meeting["audio_generation"], "expected_updated_at": meeting["updated_at"]}


def _claim(meeting, token, *, recover=False):
    return {
        **_version(meeting),
        "capture_token": token,
        "meeting_mode": meeting["meeting_mode"],
        "recover": recover,
    }


async def _upload(client, csrf, token, generation, upload, frames=800):
    return await client.post(
        PATH + "/audio", headers=csrf,
        data={"capture_token": token, "generation": str(generation), "upload_token": upload},
        files={"file": ("sample.wav", _wav_bytes(frames), "audio/wav")},
    )


async def _finish(client, csrf, token):
    return await client.post(PATH + "/capture/finish", headers=csrf, json={"capture_token": token})


def test_continue_multiple_recordings_preserves_assets_and_notes(audio_app, monkeypatch):
    # Tie timestamps to prove that random audio ID order cannot reorder playback.
    monkeypatch.setattr(audio_app, "_iso_utc", lambda *args: "2026-10-06T11:00:00Z")
    async def flow():
        async with _client(audio_app) as client:
            csrf = await _login(client, audio_app, "resume@example.test")
            created = await client.put(PATH, headers=csrf, json=_meeting_payload(meeting_mode="recording"))
            token = await _start_capture(client, PATH, csrf)
            payload = {
                **_meeting_payload(meeting_mode="recording", duration_seconds=15,
                                   transcript_segments=[{"text": "开场"}], tags=["评审"],
                                   summary_title="项目", summary_content="请保留我的修改", summary_customized=True,
                                   todo_markdown="- [ ] 确认任务"),
                **_version(created.json()), "capture_token": token, "updated_at": "2026-10-06T00:00:15Z",
            }
            assert (await client.put(PATH, headers=csrf, json=payload)).status_code == 200
            assert (await _upload(client, csrf, token, 0, "upload-0")).status_code == 201
            assert (await _finish(client, csrf, token)).status_code == 200
            for generation in (1, 2):
                before = (await client.get(PATH)).json()
                new_token = f"resume-capture-{generation}"
                claim = _claim(before, new_token)
                response = await client.post(PATH + "/capture/resume", headers=csrf, json=claim)
                assert response.status_code == 200, response.text
                resumed = response.json()["meeting"]
                assert resumed == {**before, "capture_state": "started", "audio_generation": generation}
                assert not response.json()["duplicate"] and "capture_token" not in resumed
                retry = await client.post(PATH + "/capture/resume", headers=csrf, json=claim)
                assert retry.json() == {"meeting": resumed, "duplicate": True}
                assert (await _finish(client, csrf, token)).status_code == 409
                assert (await _upload(client, csrf, token, generation - 1, "upload-0")).status_code == 409
                assert (await _upload(client, csrf, new_token, generation, "upload-0")).status_code == 409
                token = new_token
                payload = {
                    **resumed, **_version(resumed), "capture_token": token,
                    "transcript_segments": [*resumed["transcript_segments"], {"text": f"续录{generation}"}],
                    "duration_seconds": resumed["duration_seconds"] + 10,
                    "updated_at": f"2026-10-06T00:00:{15 + 10 * generation}Z",
                }
                saved = await client.put(PATH, headers=csrf, json=payload)
                assert saved.status_code == 200, saved.text
                upload = f"upload-{generation}"
                sent = await _upload(client, csrf, token, generation, upload, frames=800 + generation)
                assert sent.status_code == 201
                assert (await _upload(client, csrf, token, generation, "unrelated")).status_code == 409
                assert (await _finish(client, csrf, token)).status_code == 200
                retry = await _upload(client, csrf, token, generation, upload, frames=800 + generation)
                assert retry.json() == {"audio": sent.json()["audio"], "duplicate": True}
                assert (await client.post(PATH + "/capture/resume", headers=csrf, json=claim)).status_code == 409
            final = (await client.get(PATH)).json()
            assert [s["text"] for s in final["transcript_segments"]] == ["开场", "续录1", "续录2"]
            assert final["duration_seconds"] == 35 and final["capture_state"] == "finished"
            assert final["summary_customized"] and final["summary_content"] == "请保留我的修改"
            assert final["todo_markdown"] == "- [ ] 确认任务" and final["tags"] == ["评审"]
            assert len(final["audio_assets"]) == 3
            for i, item in enumerate(final["audio_assets"]):
                for key in ("stream_url", "download_url"):
                    assert (await client.get(item[key])).content == _wav_bytes(800 + i)
            assert len((await client.get("/api/meetings")).json()["meetings"]) == 1
            assert (await client.delete(PATH, headers=csrf)).status_code == 200
            assert (await client.put(PATH, headers=csrf, json=payload)).status_code == 412
            assert not list(audio_app.MEETING_AUDIO_DIR.iterdir())
            with closing(audio_app._meeting_db()) as db:
                assert db.execute("SELECT COUNT(*) FROM meeting_capture_segments").fetchone()[0] == 0

    asyncio.run(asyncio.wait_for(flow(), 15))


def test_recover_interrupted_meeting_requires_explicit_fresh_claim(audio_app):
    async def flow():
        async with _client(audio_app) as client, _client(audio_app) as other:
            csrf = await _login(client, audio_app, "recover@example.test")
            record = _meeting_payload(meeting_mode="recognition")
            blank = (await client.put(PATH, headers=csrf, json=record)).json()
            url = PATH + "/capture/resume"
            assert (await client.post(url, headers=csrf, json=_claim(blank, "invalid-blank"))).status_code == 409
            token = "original-session"
            started = await client.post(PATH + "/capture/start", headers=csrf,
                                        json={"meeting_mode": "recognition", "capture_token": token})
            assert started.status_code == 200
            stale = started.json()["meeting"]
            recovery = _claim(stale, "new-session", recover=True)
            assert (await other.post(url, json=recovery)).status_code == 401
            other_csrf = await _login(other, audio_app, "other@example.test")
            assert (await other.post(url, headers=other_csrf, json=recovery)).status_code == 404
            assert (await client.post(url, json=recovery)).status_code == 403
            assert (await client.post(url, headers=csrf, json={**recovery, "recover": "true"})).status_code == 422
            assert (await client.post(url, headers=csrf, json=_claim(stale, "new-session"))).status_code == 409
            assert (await client.post(url, headers=csrf, json={**recovery, "meeting_mode": "recording"})).status_code == 409
            assert (await client.put(PATH, headers=csrf, json=record)).status_code == 409
            assert (await client.put(PATH, headers=csrf, json={**record, **_version(stale), "capture_token": ""})).status_code == 409
            payload = {**record, **_version(stale), "capture_token": token, "transcript_segments": [{"text": "第一段"}],
                       "updated_at": "2026-10-06T00:00:10Z"}
            saved = (await client.put(PATH, headers=csrf, json=payload)).json()
            assert (await client.post(url, headers=csrf, json=recovery)).status_code == 409
            assert (await client.put(PATH, headers=csrf, json=payload)).status_code == 409
            fresh = _claim(saved, "new-session", recover=True)
            claims = [fresh, {**fresh, "capture_token": "competing-tab"}]
            winners = await asyncio.gather(*(client.post(url, headers=csrf, json=x) for x in claims))
            assert sorted(r.status_code for r in winners) == [200, 409]
            winning_token = next(c["capture_token"] for c, r in zip(claims, winners) if r.status_code == 200)
            current = (await client.get(PATH)).json()
            assert current["audio_generation"] == 1 and current["transcript_segments"] == saved["transcript_segments"]
            assert (await _finish(client, csrf, token)).status_code == 409
            assert (await client.put(PATH, headers=csrf, json={**payload, **_version(saved)})).status_code == 409
            assert (await client.put(PATH, headers=csrf, json={**payload, **_version(current)})).status_code == 409
            assert (await _upload(client, csrf, winning_token, 1, "no-retain")).status_code == 409
            assert (await _finish(client, csrf, winning_token)).status_code == 200
            assert (await client.put(PATH, headers=csrf, json=record)).status_code == 409
            assert (await client.post(url, headers=csrf, json=_claim(current, token))).status_code == 409
            assert (await client.get(PATH)).json() == {**current, "capture_state": "finished"}
            assert (await client.get("/api/asr/channels")).json()["stream_policy"]["can_continue_existing_meeting"]

    asyncio.run(asyncio.wait_for(flow(), 15))


def test_import_continuation_rejects_old_cancel_and_stale_clears(audio_app, monkeypatch):
    monkeypatch.setattr(audio_app, "transcribe_audio_bytes", lambda *a, **k: {"corrected_text": "导入原文"})
    async def flow():
        async with _client(audio_app) as client:
            csrf = await _login(client, audio_app, "import-continued@example.test")
            imported = await client.post(PATH + "/import", headers=csrf, data={"import_token": "initial-import"},
                                         files={"file": ("sample.wav", _wav_bytes(), "audio/wav")})
            assert imported.status_code == 201
            original = imported.json()["meeting"]
            token = "import-resumed"
            resumed = await client.post(PATH + "/capture/resume", headers=csrf, json=_claim(original, token))
            record = resumed.json()["meeting"]
            assert record["audio_assets"] == original["audio_assets"]
            assert (await _upload(client, csrf, token, 1, "second-file", frames=1000)).status_code == 201
            assert (await _finish(client, csrf, token)).status_code == 200
            assert (await client.delete("/api/meeting-imports/initial-import", headers=csrf)).status_code == 409
            for params in ({}, _version(original), {**_version(record), "expected_updated_at": "stale"}):
                assert (await client.delete(PATH + "/audio", headers=csrf, params=params)).status_code == 409
            final = (await client.get(PATH)).json()
            assert final["transcript_segments"][0]["text"] == "导入原文"
            assert [x["source"] for x in final["audio_assets"]] == ["import", "recording"]
            assert (await client.get(final["audio_assets"][0]["stream_url"])).content == _wav_bytes()
            assert (await client.get(final["audio_assets"][1]["stream_url"])).content == _wav_bytes(1000)
            cleared = await client.delete(PATH + "/audio", headers=csrf, params=_version(final))
            assert cleared.json()["deleted"] == 2 and cleared.json()["audio_generation"] == 2
            assert (await _upload(client, csrf, token, 1, "second-file")).status_code == 409
            assert not list(audio_app.MEETING_AUDIO_DIR.iterdir())

    asyncio.run(asyncio.wait_for(flow(), 15))


def test_takeover_during_staging_rejects_late_upload(audio_app, monkeypatch):
    staged, release = asyncio.Event(), asyncio.Event()
    upload = audio_app._stage_audio_upload
    async def delayed(*args, **kwargs):
        data = await upload(*args, **kwargs)
        staged.set()
        await release.wait()
        return data
    monkeypatch.setattr(audio_app, "_stage_audio_upload", delayed)
    async def flow():
        async with _client(audio_app) as client:
            csrf = await _login(client, audio_app, "side-by-side@example.test")
            await client.put(PATH, headers=csrf, json=_meeting_payload(meeting_mode="recording"))
            token = await _start_capture(client, PATH, csrf)
            original = (await client.get(PATH)).json()
            pending = asyncio.create_task(_upload(client, csrf, token, 0, "late-upload"))
            await staged.wait()
            try:
                new = await client.post(PATH + "/capture/resume", headers=csrf,
                                        json=_claim(original, "new-owner", recover=True))
                assert new.status_code == 200
            finally:
                release.set()
            assert (await pending).status_code == 409
            monkeypatch.setattr(audio_app, "_stage_audio_upload", upload)
            assert (await _upload(client, csrf, "new-owner", 1, "this-window")).status_code == 201
            assert len(list(audio_app.MEETING_AUDIO_DIR.iterdir())) == 1
            assert not list(audio_app.AUDIO_UPLOAD_TEMP_DIR.iterdir())
    asyncio.run(asyncio.wait_for(flow(), 15))


def test_recover_upgraded_meeting_without_a_capture_token(audio_app):
    async def flow():
        async with _client(audio_app) as client:
            csrf = await _login(client, audio_app, "upgrade@example.test")
            await client.put(PATH, headers=csrf, json=_meeting_payload(
                meeting_mode="recognition", duration_seconds=28, transcript_segments=[{"text": "旧会议"}]))
            # An older service may leave an interrupted row and no portable token.
            with closing(audio_app._meeting_db()) as db:
                db.execute("DROP TABLE meeting_capture_segments")
                db.execute("UPDATE meeting_records SET capture_state = 'started', capture_token = ''")
                db.commit()
            record = (await client.get(PATH)).json()
            assert record["capture_state"] == "started"
            assert (await client.put(PATH, headers=csrf, json={**record, **_version(record)})).status_code == 409
            claim = _claim(record, "new-session", recover=True)
            resumed = await client.post(PATH + "/capture/resume", headers=csrf, json=claim)
            assert resumed.status_code == 200
            assert resumed.json()["meeting"] == {**record, "audio_generation": 1}
            assert (await _finish(client, csrf, "new-session")).status_code == 200

    asyncio.run(asyncio.wait_for(flow(), 15))


@pytest.mark.parametrize("seconds,expected", [(3.2, 4), (None, 6)])
def test_continuation_counts_compressed_import_duration(audio_app, monkeypatch, seconds, expected):
    monkeypatch.setattr(audio_app, "transcribe_audio_bytes",
                        lambda *a, **k: {"corrected_text": "原文", "meta": {"seconds": seconds}})
    def probe(argv, **kwargs):
        assert seconds is None
        assert argv[0] == "/fixture/ffprobe" and "-protocol_whitelist" in argv and kwargs["timeout"] == 4
        return b"5.12\n"

    monkeypatch.setattr(audio_app.shutil, "which", lambda cmd: "/fixture/ffprobe")
    monkeypatch.setattr(audio_app.subprocess, "check_output", probe)
    async def flow():
        async with _client(audio_app) as client:
            csrf = await _login(client, audio_app, "mp3@example.test")
            result = await client.post(PATH + "/import", headers=csrf, data={"import_token": "initial-import"},
                                       files={"file": ("source.mp3", b"ID3" + bytes(2048), "audio/mpeg")})
            assert result.status_code == 201
            original = result.json()["meeting"]
            assert original["duration_seconds"] == expected
            first = await client.post(PATH + "/capture/resume", headers=csrf, json=_claim(original, "first-session"))
            assert first.json()["meeting"]["duration_seconds"] == expected

    asyncio.run(asyncio.wait_for(flow(), 15))
