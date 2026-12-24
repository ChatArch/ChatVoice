"""Offline end-to-end tests for ChatVoice multi-provider music generation."""
from __future__ import annotations

import asyncio
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import math
import shutil
import struct
import threading
import time
import wave

from click.testing import CliRunner
from fastapi.testclient import TestClient
import pytest

from chatvoice.cli import main as cli_main
from chatvoice.music_library import MusicAudio, MusicError, MusicLibrary, MusicSampleLibrary
from chatvoice.music_service import MusicProviderConfig, MusicService, validate_music_request


def stereo_wav(seconds: float = 1.5, rate: int = 44100) -> bytes:
    """Synthesize a clean 44.1 kHz stereo PCM16 sine wave for real ffmpeg verification."""
    frames = int(seconds * rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_out:
        wav_out.setnchannels(2)
        wav_out.setsampwidth(2)
        wav_out.setframerate(rate)
        samples = bytearray()
        for i in range(frames):
            left = int(12000 * math.sin(2 * math.pi * 440.0 * i / rate))
            right = int(12000 * math.sin(2 * math.pi * 554.37 * i / rate))
            samples.extend(struct.pack("<hh", left, right))
        wav_out.writeframes(bytes(samples))
    return buf.getvalue()


SAMPLE_STEREO_WAV = stereo_wav(1.5)


class _MockServer:
    def __init__(self, handler_cls):
        self.server = HTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def test_validate_music_request_guards():
    ok = validate_music_request(prompt="lo-fi ambient piano", mode="bgm", duration_seconds=60, bpm=95)
    assert ok["mode"] == "bgm"
    assert ok["lyrics"] == ""

    with pytest.raises(MusicError, match="歌曲模式"):
        validate_music_request(prompt="mandopop", mode="song", lyrics="   ")
    with pytest.raises(MusicError, match="duration_seconds"):
        validate_music_request(prompt="ambient", mode="bgm", duration_seconds=5)
    with pytest.raises(MusicError, match="bpm"):
        validate_music_request(prompt="ambient", mode="bgm", bpm=999)
    with pytest.raises(MusicError, match="format"):
        validate_music_request(prompt="ambient", mode="bgm", response_format="ogg")


def test_music_library_storage_range_quota_isolation_and_expiry(tmp_path):
    now = [10_000]
    lib = MusicLibrary(tmp_path / "music", clock=lambda: now[0], max_tracks=2, max_bytes=len(SAMPLE_STEREO_WAV) * 2, retention_seconds=100)
    job = lib.create_job(
        "alice",
        provider="acestep",
        model="acestep-v15-turbo",
        mode="bgm",
        title="Test BGM",
        prompt="ambient",
        lyrics="",
        language="auto",
        duration_seconds=30,
        bpm=95,
        response_format="wav",
    )
    assert job["status"] == "queued"
    lib.mark_running("alice", job["id"])
    assert lib.get_job("alice", job["id"])["status"] == "running"

    track = lib.complete_job("alice", job["id"], MusicAudio(SAMPLE_STEREO_WAV, "audio/wav", "acestep", "acestep-v15-turbo", duration_seconds=1.5))
    assert track["id"].startswith("mus-")
    assert lib.get_job("alice", job["id"])["track_id"] == track["id"]

    # Range slice readback
    chunk, total, mime, _ = lib.read_track("alice", track["id"], start=0, end=43)
    assert len(chunk) == 44
    assert total == len(SAMPLE_STEREO_WAV)
    assert mime == "audio/wav"

    # Cross-owner isolation
    with pytest.raises(MusicError) as exc:
        lib.read_track("bob", track["id"])
    assert exc.value.status == 404

    # Quota enforcement & recovery after delete
    job2 = lib.create_job("alice", provider="acestep", model="acestep-v15-turbo", mode="bgm", title="T2", prompt="p", lyrics="", language="auto", duration_seconds=30, bpm=None, response_format="wav")
    lib.complete_job("alice", job2["id"], MusicAudio(SAMPLE_STEREO_WAV, "audio/wav", "acestep", "acestep-v15-turbo", duration_seconds=1.5))
    with pytest.raises(MusicError) as qexc:
        lib.check_quota("alice")
    assert qexc.value.status == 409

    # Expiry cleanup
    now[0] += 200
    assert lib.purge_expired() == 2
    assert lib.list_tracks("alice") == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required for stereo normalization test")
def test_acestep_lyria_and_minimax_providers_end_to_end(tmp_path):
    captured = {"acestep": [], "lyria": [], "minimax": []}

    class AceStepHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": {"status": "ok"}, "code": 200}).encode())
                return
            if self.path.startswith("/v1/audio?path="):
                assert self.headers.get("Authorization") == "Bearer ace-secret"
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.end_headers()
                self.wfile.write(SAMPLE_STEREO_WAV)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            if self.path == "/release_task":
                assert self.headers.get("Authorization") == "Bearer ace-secret"
                captured["acestep"].append(body)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": {"task_id": "ace-task-1"}, "code": 200}).encode())
                return
            if self.path == "/query_result":
                result = json.dumps([{"file": "/v1/audio?path=out.wav", "status": 1, "lyrics": body.get("lyrics", "")}])
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": [{"task_id": "ace-task-1", "status": 1, "result": result}], "code": 200}).encode())
                return
            self.send_response(404)
            self.end_headers()

    class CloudHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            if self.path == "/v1beta/interactions":
                assert self.headers.get("x-goog-api-key") == "gem-secret"
                captured["lyria"].append(body)
                resp = {
                    "id": "inter-1",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [
                                {"type": "text", "text": "[Chorus]\nLyria plan"},
                                {"type": "audio", "mime_type": "audio/wav", "data": base64.b64encode(SAMPLE_STEREO_WAV).decode()},
                            ],
                        }
                    ],
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode())
                return
            if self.path == "/v1/music_generation":
                assert self.headers.get("Authorization") == "Bearer mm-secret"
                captured["minimax"].append(body)
                resp = {"base_resp": {"status_code": 0}, "data": {"audio": SAMPLE_STEREO_WAV.hex()}}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode())
                return
            self.send_response(404)
            self.end_headers()

    async def scenario():
        with _MockServer(AceStepHandler) as ace, _MockServer(CloudHandler) as cloud:
            # First verify billed APIs fail closed when ALLOWED=0 even with keys present.
            locked_cfg = MusicProviderConfig(
                acestep_url=ace.url,
                acestep_api_key="ace-secret",
                gemini_api_key="gem-secret",
                gemini_base=cloud.url,
                gemini_allowed=False,
                minimax_api_key="mm-secret",
                minimax_base=cloud.url,
                minimax_allowed=False,
            )
            lib = MusicLibrary(tmp_path / "music")
            locked_svc = MusicService(locked_cfg, lib, runtime_root=tmp_path / "music", poll_interval=0.05)
            with pytest.raises(MusicError, match="ALLOWED=1"):
                await locked_svc.submit_generation("alice", prompt="piano", model="lyria-4")
            with pytest.raises(MusicError, match="ALLOWED=1"):
                await locked_svc.submit_generation("alice", prompt="piano", model="music-2.5+")

            # Enable all three providers and run one job per provider.
            cfg = MusicProviderConfig(
                acestep_url=ace.url,
                acestep_api_key="ace-secret",
                gemini_api_key="gem-secret",
                gemini_base=cloud.url,
                gemini_allowed=True,
                minimax_api_key="mm-secret",
                minimax_base=cloud.url,
                minimax_model="minimax-music-v3.0",
                minimax_allowed=True,
            )
            svc = MusicService(cfg, lib, runtime_root=tmp_path / "music", poll_interval=0.05)
            models = await svc.list_models()
            assert any(m["provider"] == "acestep" and m["available"] for m in models)
            assert any(m["id"] == "lyria-4" and m["available"] for m in models)
            assert any(m["provider"] == "minimax" and m["available"] for m in models)

            j1 = await svc.submit_generation("alice", prompt="warm piano BGM", mode="bgm", model="acestep-v15-turbo", response_format="wav", duration_seconds=30)
            j2 = await svc.submit_generation("alice", prompt="Mandopop ballad", mode="song", lyrics="[Chorus]\n夏夜星轨", language="zh", model="lyria-4", response_format="mp3", duration_seconds=60)
            j3 = await svc.submit_generation("alice", prompt="Chinese acoustic pop", mode="song", lyrics="[Verse]\n微风吹过", language="zh", model="minimax-music-v3.0", response_format="mp3", duration_seconds=60)

            for j in (j1, j2, j3):
                for _ in range(80):
                    cur = lib.get_job("alice", j["id"])
                    if cur["status"] in {"succeeded", "failed"}:
                        break
                    await asyncio.sleep(0.05)
                assert cur["status"] == "succeeded", cur
                raw, total, mime, _ = lib.read_track("alice", cur["track_id"])
                assert total == len(raw) and total > 1000
                if j is j1:
                    with wave.open(io.BytesIO(raw), "rb") as w:
                        assert w.getnchannels() == 2
                        assert w.getframerate() == 44100
                else:
                    assert mime == "audio/mpeg"
            assert captured["acestep"][0]["lyrics"] == "[Instrumental]"
            assert captured["lyria"][0]["model"] == "lyria-4"
            assert captured["minimax"][0]["is_instrumental"] is False
            await svc.shutdown()

    asyncio.run(scenario())


def test_music_routes_scopes_csrf_range_and_cli_preview(monkeypatch, tmp_path):
    from chatvoice.web import legacy_app

    lib = MusicLibrary(tmp_path / "music")

    class FakeMusicService:
        async def list_models(self):
            return [{"id": "acestep-v15-turbo", "name": "ACE-Step 1.5", "provider": "acestep", "kind": "local", "billable": False, "configured": True, "available": True, "status": "ready"}]

        async def submit_generation(self, owner, **kwargs):
            job = lib.create_job(
                owner,
                provider="acestep",
                model=kwargs.get("model") or "acestep-v15-turbo",
                mode=kwargs.get("mode", "bgm"),
                title=kwargs.get("title") or "Fake Song",
                prompt=kwargs["prompt"],
                lyrics=kwargs.get("lyrics", ""),
                language=kwargs.get("language", "auto"),
                duration_seconds=kwargs.get("duration_seconds", 60),
                bpm=kwargs.get("bpm"),
                response_format=kwargs.get("response_format", "wav"),
            )
            lib.complete_job(owner, job["id"], MusicAudio(SAMPLE_STEREO_WAV, "audio/wav", "acestep", "acestep-v15-turbo", duration_seconds=1.5))
            return lib.get_job(owner, job["id"])

        async def shutdown(self):
            pass

    monkeypatch.setattr(legacy_app, "MEETING_DB_PATH", tmp_path / "meetings.sqlite3")
    monkeypatch.setattr(legacy_app, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(legacy_app, "_music_library", lambda: lib)
    monkeypatch.setattr(legacy_app, "_music_service", lambda: FakeMusicService())
    legacy_app.app.state.music_limits.events.clear()

    client = TestClient(legacy_app.app)
    legacy_app.provision_managed_account("alice@example.invalid", "correct-horse", "Alice")
    login = client.post("/api/auth/login", json={"account": "alice@example.invalid", "password": "correct-horse"})
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]

    # Channels include music capability
    channels = client.get("/api/channels").json()
    assert any(cap["id"] == "music" for cap in channels["capabilities"])

    # Web CSRF required on POST
    assert client.post("/api/music/generations", json={"prompt": "ambient"}).status_code == 403
    created = client.post("/api/music/generations", headers={"X-CSRF-Token": csrf}, json={"prompt": "ambient", "format": "wav"})
    assert created.status_code == 202
    job = created.json()
    assert job["status"] == "succeeded" and job["track_id"]

    # Range 206 playback
    r206 = client.get(f"/api/music/tracks/{job['track_id']}/audio", headers={"Range": "bytes=0-99"})
    assert r206.status_code == 206
    assert len(r206.content) == 100
    assert r206.headers["content-range"].startswith("bytes 0-99/")

    # Token scope enforcement
    tok_read = client.post("/api/tokens", headers={"X-CSRF-Token": csrf}, json={"name": "mread", "scopes": ["music:read"]}).json()["token"]
    assert client.get("/v1/music/models", headers={"Authorization": f"Bearer {tok_read}"}).status_code == 200
    assert client.post("/v1/music/generations", headers={"Authorization": f"Bearer {tok_read}"}, json={"prompt": "ambient"}).status_code == 403
    assert client.delete(f"/v1/music/tracks/{job['track_id']}", headers={"Authorization": f"Bearer {tok_read}"}).status_code == 403

    tok_write = client.post("/api/tokens", headers={"X-CSRF-Token": csrf}, json={"name": "mwrite", "scopes": ["music:write"]}).json()["token"]
    assert client.delete(f"/v1/music/tracks/{job['track_id']}", headers={"Authorization": f"Bearer {tok_write}"}).status_code == 200

    # CLI offline preview (does not require network or token)
    runner = CliRunner()
    out_file = tmp_path / "preview.mp3"
    res = runner.invoke(
        cli_main,
        ["music", "gen", "--mode", "bgm", "--prompt", "warm piano BGM", "--duration", "45", "--out", str(out_file), "--json"],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["submitted"] is False
    assert data["mode"] == "bgm"
    assert not out_file.exists()


def test_acestep_health_reports_starting_when_models_uninitialized(tmp_path):
    class StartingHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {"data": {"status": "ok", "models_initialized": False}, "code": 200}
                    ).encode()
                )
                return
            self.send_response(404)
            self.end_headers()

    async def scenario():
        with _MockServer(StartingHandler) as ace:
            cfg = MusicProviderConfig(acestep_url=ace.url)
            lib = MusicLibrary(tmp_path / "music")
            svc = MusicService(cfg, lib, runtime_root=tmp_path / "music")
            probe = await svc.probe_acestep_health()
            assert probe == {"configured": True, "ready": False, "status": "starting"}
            with pytest.raises(MusicError) as exc:
                await svc.submit_generation("alice", prompt="warm piano", mode="bgm")
            assert exc.value.code == "model_stopped"

    asyncio.run(scenario())


def test_music_samples_library_validation_and_range_routes(monkeypatch, tmp_path):
    from chatvoice.web import legacy_app

    samples_root = tmp_path / "music-samples"
    # Missing directory degrades cleanly
    empty_lib = MusicSampleLibrary(samples_root)
    assert empty_lib.list_samples() == []

    audio_dir = samples_root / "audio"
    audio_dir.mkdir(parents=True)
    good_wav = audio_dir / "bgm-demo.wav"
    good_wav.write_bytes(SAMPLE_STEREO_WAV)
    bad_hash_wav = audio_dir / "tampered.wav"
    bad_hash_wav.write_bytes(SAMPLE_STEREO_WAV)

    manifest = {
        "samples": [
            {
                "id": "bgm-demo",
                "title": "极简钢琴播客 BGM",
                "mode": "bgm",
                "provider": "acestep",
                "model": "acestep-v15-turbo",
                "duration_seconds": 45,
                "bpm": 96,
                "language": "auto",
                "prompt": "Warm minimalist piano BGM",
                "note": "RTX 3090 实测样例",
                "file": "audio/bgm-demo.wav",
                "sha256": hashlib.sha256(SAMPLE_STEREO_WAV).hexdigest(),
                "external_links": [
                    {"label": "Suno 对比", "url": "https://suno.com/song/example"},
                    {"label": "Bad XSS", "url": "javascript:alert(1)"},
                ],
            },
            {
                "id": "tampered",
                "title": "Should be skipped",
                "file": "audio/tampered.wav",
                "sha256": "0" * 64,
            },
            {
                "id": "escape-attempt",
                "title": "Traversal",
                "file": "audio/../samples.json",
            },
        ]
    }
    (samples_root / "samples.json").write_text(json.dumps(manifest), encoding="utf-8")

    sample_lib = MusicSampleLibrary(samples_root)
    items = sample_lib.list_samples()
    assert len(items) == 1
    assert items[0]["id"] == "bgm-demo"
    assert items[0]["external_links"] == [{"label": "Suno 对比", "url": "https://suno.com/song/example"}]

    monkeypatch.setattr(legacy_app, "MUSIC_SAMPLES_DIR", samples_root)
    client = TestClient(legacy_app.app)

    # Public read-only listing (no login required, mirrors /api/voice-library)
    listed = client.get("/api/music/samples")
    assert listed.status_code == 200
    body = listed.json()
    assert body["available"] is True and len(body["items"]) == 1

    # Range 206 playback & download
    r206 = client.get("/api/music/samples/bgm-demo/audio", headers={"Range": "bytes=0-63"})
    assert r206.status_code == 206
    assert len(r206.content) == 64
    assert r206.headers["content-range"].startswith("bytes 0-63/")

    dl = client.get("/api/music/samples/bgm-demo/audio?download=1")
    assert dl.status_code == 200
    assert dl.content == SAMPLE_STEREO_WAV
    assert "attachment" in dl.headers["content-disposition"]

    assert client.get("/api/music/samples/tampered/audio").status_code == 404
    assert client.get("/api/music/samples/nonexistent/audio").status_code == 404
