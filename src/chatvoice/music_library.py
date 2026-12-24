"""Owner-scoped music jobs and private stereo track storage for ChatVoice.

Metadata and async job records live in a dedicated SQLite database under
``<runtime>/music/music.sqlite3`` while audio payloads live as private ``0600``
files under ``<runtime>/music/tracks/<owner_hash>/<track_id>.<ext>`` so large
stereo tracks never bloat the SQLite file and natively support HTTP Range plays.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
import uuid

from .speech_service import _private_directory

logger = logging.getLogger(__name__)

JOB_ID = re.compile(r"mjob-[0-9a-f]{32}\Z")
TRACK_ID = re.compile(r"mus-[0-9a-f]{32}\Z")
SAMPLE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,63}\Z")
MAX_MUSIC_AUDIO_BYTES = 64 * 1024 * 1024
DEFAULT_RETENTION_SECONDS = 90 * 86400
DEFAULT_MAX_TRACKS = 100
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
ALLOWED_MEDIA_TYPES = {
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/flac": "flac",
}
EXT_TO_MEDIA_TYPE = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
}
_INITIALIZE = threading.Lock()


class MusicError(Exception):
    """Public, sanitized music API failure. Never forward raw upstream bodies."""

    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


@dataclass(frozen=True)
class MusicAudio:
    data: bytes
    media_type: str
    provider: str
    model: str
    duration_seconds: float | None = None
    generated_lyrics: str = ""


def _owner_hash(owner: str) -> str:
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 256:
        raise MusicError(403, "owner_required", "缺少音乐作品所有者。")
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()


def audit(action: str, owner: str, asset: str = "-") -> None:
    """Only opaque identifiers and fixed actions, never user prompts or titles."""
    logger.info(
        "music action=%s owner=%s object=%s",
        action,
        _owner_hash(owner)[:16],
        hashlib.sha256(asset.encode("utf-8")).hexdigest()[:16],
    )


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _storage_error() -> MusicError:
    return MusicError(503, "music_storage_unavailable", "音乐库暂不可用。")


def _write_private_atomic(target: Path, data: bytes) -> None:
    _private_directory(target.parent)
    tmp_path = target.parent / f".stage-{uuid.uuid4().hex}"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        tmp_path.replace(target)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _read_private_slice(path: Path, *, limit: int, start: int = 0, end: int | None = None) -> tuple[bytes, int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise _storage_error()
        total = info.st_size
        if start < 0 or start >= total:
            raise MusicError(416, "range_not_satisfiable", "请求的音频字节区间无效。")
        stop = total - 1 if end is None else min(end, total - 1)
        if stop < start:
            raise MusicError(416, "range_not_satisfiable", "请求的音频字节区间无效。")
        stream.seek(start)
        length = stop - start + 1
        chunk = stream.read(length)
        if len(chunk) != length:
            raise _storage_error()
        return chunk, total


class MusicLibrary:
    """Private per-owner music jobs and track storage."""

    def __init__(
        self,
        root: Path,
        *,
        clock=time.time,
        max_tracks: int = DEFAULT_MAX_TRACKS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        retention_seconds: int = DEFAULT_RETENTION_SECONDS,
    ):
        self.root = Path(root)
        self.path = self.root / "music.sqlite3"
        self.tracks_root = self.root / "tracks"
        self.clock = clock
        self.max_tracks = max_tracks
        self.max_bytes = max_bytes
        self.retention_seconds = retention_seconds

    @contextmanager
    def _database(self):
        try:
            with _INITIALIZE:
                _private_directory(self.root)
                _private_directory(self.tracks_root)
                try:
                    os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
                except FileExistsError:
                    pass
                info = self.path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise OSError("invalid music library file")
                if info.st_mode & 0o077:
                    self.path.chmod(0o600)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA secure_delete=ON")
                db.execute(
                    """CREATE TABLE IF NOT EXISTS music_jobs (
                        id TEXT PRIMARY KEY,
                        owner TEXT NOT NULL,
                        status TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        model TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        title TEXT NOT NULL,
                        prompt TEXT NOT NULL,
                        lyrics TEXT NOT NULL,
                        language TEXT NOT NULL,
                        duration_seconds INTEGER NOT NULL,
                        bpm INTEGER,
                        response_format TEXT NOT NULL,
                        track_id TEXT,
                        generated_lyrics TEXT NOT NULL DEFAULT '',
                        error_code TEXT,
                        error_message TEXT,
                        created INTEGER NOT NULL,
                        updated INTEGER NOT NULL,
                        completed INTEGER
                    )"""
                )
                db.execute("CREATE INDEX IF NOT EXISTS music_jobs_owner ON music_jobs(owner, created)")
                db.execute(
                    """CREATE TABLE IF NOT EXISTS music_tracks (
                        id TEXT PRIMARY KEY,
                        owner TEXT NOT NULL,
                        job_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        model TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        prompt TEXT NOT NULL,
                        lyrics TEXT NOT NULL,
                        generated_lyrics TEXT NOT NULL DEFAULT '',
                        language TEXT NOT NULL,
                        duration_seconds REAL,
                        media_type TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        bytes INTEGER NOT NULL,
                        sha256 TEXT NOT NULL,
                        created INTEGER NOT NULL,
                        expires INTEGER NOT NULL
                    )"""
                )
                db.execute("CREATE INDEX IF NOT EXISTS music_tracks_owner ON music_tracks(owner, created)")
                db.execute("CREATE INDEX IF NOT EXISTS music_tracks_expiry ON music_tracks(expires)")
                yield db
        except (OSError, sqlite3.Error):
            raise _storage_error() from None

    @staticmethod
    def _job_row(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "status": row["status"],
            "provider": row["provider"],
            "model": row["model"],
            "mode": row["mode"],
            "title": row["title"],
            "prompt": row["prompt"],
            "lyrics": row["lyrics"],
            "language": row["language"],
            "duration_seconds": row["duration_seconds"],
            "bpm": row["bpm"],
            "format": row["response_format"],
            "track_id": row["track_id"],
            "generated_lyrics": row["generated_lyrics"],
            "error": (
                {"code": row["error_code"], "message": row["error_message"]}
                if row["error_code"]
                else None
            ),
            "created_at": _iso(row["created"]),
            "updated_at": _iso(row["updated"]),
            "completed_at": _iso(row["completed"]) if row["completed"] is not None else None,
        }

    @staticmethod
    def _track_row(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "job_id": row["job_id"],
            "title": row["title"],
            "provider": row["provider"],
            "model": row["model"],
            "mode": row["mode"],
            "prompt": row["prompt"],
            "lyrics": row["lyrics"],
            "generated_lyrics": row["generated_lyrics"],
            "language": row["language"],
            "duration_seconds": row["duration_seconds"],
            "media_type": row["media_type"],
            "bytes": row["bytes"],
            "created_at": _iso(row["created"]),
            "expires_at": _iso(row["expires"]),
        }

    def _quota(self, db: sqlite3.Connection, owner_hash: str, now: int, incoming_bytes: int) -> None:
        count, used = db.execute(
            "SELECT count(*), coalesce(sum(bytes), 0) FROM music_tracks WHERE owner=? AND expires>?",
            (owner_hash, now),
        ).fetchone()
        if count >= self.max_tracks or used + incoming_bytes > self.max_bytes:
            raise MusicError(409, "music_quota_exceeded", "音乐库已满，请删除部分作品后再生成。")

    def check_quota(self, owner: str) -> None:
        with self._database() as db:
            self._quota(db, _owner_hash(owner), int(self.clock()), 1)

    def quota_summary(self, owner: str) -> dict:
        if not self.path.exists():
            return {"max_tracks": self.max_tracks, "max_bytes": self.max_bytes, "used_tracks": 0, "used_bytes": 0}
        with self._database() as db:
            count, used = db.execute(
                "SELECT count(*), coalesce(sum(bytes), 0) FROM music_tracks WHERE owner=? AND expires>?",
                (_owner_hash(owner), int(self.clock())),
            ).fetchone()
        return {
            "max_tracks": self.max_tracks,
            "max_bytes": self.max_bytes,
            "used_tracks": int(count),
            "used_bytes": int(used),
        }

    def create_job(
        self,
        owner: str,
        *,
        provider: str,
        model: str,
        mode: str,
        title: str,
        prompt: str,
        lyrics: str,
        language: str,
        duration_seconds: int,
        bpm: int | None,
        response_format: str,
    ) -> dict:
        owner_hash = _owner_hash(owner)
        job_id = "mjob-" + uuid.uuid4().hex
        now = int(self.clock())
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._quota(db, owner_hash, now, 1)
            db.execute(
                """INSERT INTO music_jobs (
                    id, owner, status, provider, model, mode, title, prompt, lyrics,
                    language, duration_seconds, bpm, response_format, created, updated
                ) VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    owner_hash,
                    provider,
                    model,
                    mode,
                    title,
                    prompt,
                    lyrics,
                    language,
                    duration_seconds,
                    bpm,
                    response_format,
                    now,
                    now,
                ),
            )
            row = db.execute("SELECT * FROM music_jobs WHERE id=?", (job_id,)).fetchone()
        audit("job.create", owner, job_id)
        return self._job_row(row)

    def mark_running(self, owner: str, job_id: str) -> None:
        if not JOB_ID.fullmatch(job_id):
            return
        with self._database() as db:
            db.execute(
                "UPDATE music_jobs SET status='running', updated=? WHERE id=? AND owner=? AND status='queued'",
                (int(self.clock()), job_id, _owner_hash(owner)),
            )

    def complete_job(self, owner: str, job_id: str, audio: MusicAudio) -> dict:
        if not JOB_ID.fullmatch(job_id):
            raise MusicError(404, "job_not_found", "未找到该音乐任务。")
        extension = ALLOWED_MEDIA_TYPES.get(audio.media_type)
        if not extension or not isinstance(audio.data, bytes) or not 0 < len(audio.data) <= MAX_MUSIC_AUDIO_BYTES:
            raise MusicError(502, "invalid_audio", "音乐服务返回了无效的音频内容。")
        owner_hash = _owner_hash(owner)
        track_id = "mus-" + uuid.uuid4().hex
        filename = f"{track_id}.{extension}"
        digest = hashlib.sha256(audio.data).hexdigest()
        target = self.tracks_root / owner_hash / filename
        try:
            _write_private_atomic(target, audio.data)
        except OSError:
            raise _storage_error() from None
        try:
            with self._database() as db:
                db.execute("BEGIN IMMEDIATE")
                now = int(self.clock())
                job = db.execute(
                    "SELECT * FROM music_jobs WHERE id=? AND owner=?", (job_id, owner_hash)
                ).fetchone()
                if job is None:
                    raise MusicError(404, "job_not_found", "未找到该音乐任务。")
                self._quota(db, owner_hash, now, len(audio.data))
                expires = now + self.retention_seconds
                db.execute(
                    """INSERT INTO music_tracks (
                        id, owner, job_id, title, provider, model, mode, prompt, lyrics,
                        generated_lyrics, language, duration_seconds, media_type, filename,
                        bytes, sha256, created, expires
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        track_id,
                        owner_hash,
                        job_id,
                        job["title"],
                        audio.provider,
                        audio.model,
                        job["mode"],
                        job["prompt"],
                        job["lyrics"],
                        audio.generated_lyrics or "",
                        job["language"],
                        audio.duration_seconds if audio.duration_seconds is not None else float(job["duration_seconds"]),
                        audio.media_type,
                        filename,
                        len(audio.data),
                        digest,
                        now,
                        expires,
                    ),
                )
                db.execute(
                    """UPDATE music_jobs
                       SET status='succeeded', track_id=?, generated_lyrics=?, updated=?, completed=?
                       WHERE id=? AND owner=?""",
                    (track_id, audio.generated_lyrics or "", now, now, job_id, owner_hash),
                )
                track = db.execute("SELECT * FROM music_tracks WHERE id=?", (track_id,)).fetchone()
        except BaseException:
            try:
                target.unlink()
            except OSError:
                pass
            raise
        audit("track.save", owner, track_id)
        return self._track_row(track)

    def fail_job(self, owner: str, job_id: str, code: str, message: str) -> None:
        if not JOB_ID.fullmatch(job_id):
            return
        now = int(self.clock())
        with self._database() as db:
            db.execute(
                """UPDATE music_jobs
                   SET status='failed', error_code=?, error_message=?, updated=?, completed=?
                   WHERE id=? AND owner=?""",
                (code[:64], message[:240], now, now, job_id, _owner_hash(owner)),
            )
        audit("job.fail", owner, job_id)

    def get_job(self, owner: str, job_id: str) -> dict:
        if not JOB_ID.fullmatch(job_id) or not self.path.exists():
            raise MusicError(404, "job_not_found", "未找到该音乐任务。")
        with self._database() as db:
            row = db.execute(
                "SELECT * FROM music_jobs WHERE id=? AND owner=?", (job_id, _owner_hash(owner))
            ).fetchone()
        if row is None:
            raise MusicError(404, "job_not_found", "未找到该音乐任务。")
        return self._job_row(row)

    def list_jobs(self, owner: str, *, limit: int = 20) -> list[dict]:
        if not self.path.exists():
            return []
        with self._database() as db:
            rows = db.execute(
                "SELECT * FROM music_jobs WHERE owner=? ORDER BY created DESC, rowid DESC LIMIT ?",
                (_owner_hash(owner), max(1, min(limit, 100))),
            ).fetchall()
        return [self._job_row(row) for row in rows]

    def list_tracks(self, owner: str, *, limit: int = 100) -> list[dict]:
        if not self.path.exists():
            return []
        with self._database() as db:
            rows = db.execute(
                """SELECT * FROM music_tracks
                   WHERE owner=? AND expires>?
                   ORDER BY created DESC, rowid DESC LIMIT ?""",
                (_owner_hash(owner), int(self.clock()), max(1, min(limit, 200))),
            ).fetchall()
        audit("track.list", owner)
        return [self._track_row(row) for row in rows]

    def read_track(
        self, owner: str, track_id: str, *, start: int = 0, end: int | None = None
    ) -> tuple[bytes, int, str, str]:
        if not TRACK_ID.fullmatch(track_id) or not self.path.exists():
            raise MusicError(404, "track_not_found", "未找到该音乐作品或已过期。")
        owner_hash = _owner_hash(owner)
        with self._database() as db:
            row = db.execute(
                "SELECT filename, media_type, title FROM music_tracks WHERE id=? AND owner=? AND expires>?",
                (track_id, owner_hash, int(self.clock())),
            ).fetchone()
        if row is None:
            raise MusicError(404, "track_not_found", "未找到该音乐作品或已过期。")
        filename = row["filename"]
        if "/" in filename or "\\" in filename or ".." in filename:
            raise _storage_error()
        path = self.tracks_root / owner_hash / filename
        try:
            chunk, total = _read_private_slice(path, limit=MAX_MUSIC_AUDIO_BYTES, start=start, end=end)
        except FileNotFoundError:
            raise MusicError(404, "track_not_found", "音乐文件已不存在。") from None
        except OSError:
            raise _storage_error() from None
        audit("track.read", owner, track_id)
        return chunk, total, row["media_type"], filename

    def delete_track(self, owner: str, track_id: str) -> None:
        if not TRACK_ID.fullmatch(track_id) or not self.path.exists():
            raise MusicError(404, "track_not_found", "未找到该音乐作品或已过期。")
        owner_hash = _owner_hash(owner)
        with self._database() as db:
            row = db.execute(
                "SELECT filename FROM music_tracks WHERE id=? AND owner=?", (track_id, owner_hash)
            ).fetchone()
            if row is None:
                raise MusicError(404, "track_not_found", "未找到该音乐作品或已过期。")
            db.execute("DELETE FROM music_tracks WHERE id=? AND owner=?", (track_id, owner_hash))
        filename = row["filename"]
        if "/" not in filename and "\\" not in filename and ".." not in filename:
            try:
                (self.tracks_root / owner_hash / filename).unlink()
            except FileNotFoundError:
                pass
        audit("track.delete", owner, track_id)

    def purge_expired(self) -> int:
        if not self.path.exists():
            return 0
        deleted = 0
        with self._database() as db:
            cutoff = int(self.clock())
            while True:
                rows = db.execute(
                    "SELECT id, owner, filename FROM music_tracks WHERE expires<=? LIMIT 16", (cutoff,)
                ).fetchall()
                if not rows:
                    break
                with db:
                    for row in rows:
                        db.execute("DELETE FROM music_tracks WHERE id=?", (row["id"],))
                        filename = row["filename"]
                        if "/" not in filename and "\\" not in filename and ".." not in filename:
                            try:
                                (self.tracks_root / row["owner"] / filename).unlink()
                            except OSError:
                                pass
                deleted += len(rows)
                if len(rows) < 16:
                    break
        if deleted:
            logger.info("music action=track.expire count=%d", deleted)
        return deleted


def count_music_tracks(runtime_root: Path) -> int:
    """Read-only track count helper for migration status summaries."""
    db_path = runtime_root / "music" / "music.sqlite3"
    if not db_path.exists() or db_path.is_symlink():
        return 0
    try:
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            row = db.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='music_tracks'"
            ).fetchone()
            if not row or not row[0]:
                return 0
            return int(db.execute("SELECT count(*) FROM music_tracks").fetchone()[0])
    except sqlite3.Error:
        return 0


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class MusicSampleLibrary:
    """Read-only showcase music samples stored under ``<data_dir>/music-samples``.

    Mirrors ``voice_library``: sample audio files never go into git or the
    Python wheel. Operators install ``samples.json`` plus ``audio/*.mp3|wav|flac``
    into the data root, and the web UI serves verified files with HTTP Range.
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    def _safe_audio_path(self, rel: str) -> tuple[Path, str] | None:
        if not isinstance(rel, str):
            return None
        parts = rel.split("/")
        if len(parts) != 2 or parts[0] != "audio":
            return None
        name = parts[1]
        if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
            return None
        ext = Path(name).suffix.lower()
        media_type = EXT_TO_MEDIA_TYPE.get(ext)
        if not media_type:
            return None
        audio_dir = self.root / "audio"
        candidate = audio_dir / name
        if self.root.is_symlink() or audio_dir.is_symlink() or candidate.is_symlink():
            return None
        if not candidate.is_file():
            return None
        try:
            candidate.resolve().relative_to(audio_dir.resolve())
        except ValueError:
            return None
        return candidate, media_type

    def _safe_external_links(self, raw: object) -> list[dict]:
        links: list[dict] = []
        if not isinstance(raw, list):
            return links
        for entry in raw[:8]:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get("label") or "").strip()[:80]
            url = str(entry.get("url") or "").strip()[:512]
            if label and url.startswith("https://") and not any(ord(c) < 32 for c in url):
                links.append({"label": label, "url": url})
        return links

    def _load_entries(self) -> list[tuple[dict, Path, str]]:
        manifest_path = self.root / "samples.json"
        if not manifest_path.is_file() or manifest_path.is_symlink() or self.root.is_symlink():
            return []
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        raw_items = raw.get("samples") if isinstance(raw, dict) else None
        if not isinstance(raw_items, list):
            return []
        seen: set[str] = set()
        entries: list[tuple[dict, Path, str]] = []
        for item in raw_items[:32]:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            if not SAMPLE_ID.fullmatch(sid) or sid in seen:
                continue
            resolved = self._safe_audio_path(str(item.get("file") or ""))
            if resolved is None:
                continue
            audio_path, media_type = resolved
            expected_sha = str(item.get("sha256") or "").strip().lower()
            try:
                size = audio_path.stat().st_size
                if not 0 < size <= MAX_MUSIC_AUDIO_BYTES:
                    continue
                if expected_sha and _file_sha256(audio_path) != expected_sha:
                    continue
            except OSError:
                continue
            seen.add(sid)
            mode = "song" if item.get("mode") == "song" else "bgm"
            duration = item.get("duration_seconds")
            bpm = item.get("bpm")
            meta = {
                "id": sid,
                "title": str(item.get("title") or sid).strip()[:120],
                "mode": mode,
                "provider": str(item.get("provider") or "acestep").strip()[:40],
                "model": str(item.get("model") or "").strip()[:80],
                "duration_seconds": float(duration) if isinstance(duration, (int, float)) else None,
                "bpm": int(bpm) if isinstance(bpm, int) and not isinstance(bpm, bool) else None,
                "language": str(item.get("language") or "auto").strip()[:16],
                "prompt": str(item.get("prompt") or "").strip()[:1000],
                "lyrics": str(item.get("lyrics") or "").strip()[:3500],
                "note": str(item.get("note") or "").strip()[:300],
                "media_type": media_type,
                "bytes": size,
                "audio_url": f"/api/music/samples/{sid}/audio",
                "download_url": f"/api/music/samples/{sid}/audio?download=1",
                "external_links": self._safe_external_links(item.get("external_links")),
            }
            entries.append((meta, audio_path, media_type))
        return entries

    def list_samples(self) -> list[dict]:
        return [meta for meta, _, _ in self._load_entries()]

    def read_sample(
        self, sample_id: str, *, start: int = 0, end: int | None = None
    ) -> tuple[bytes, int, str, str]:
        if not SAMPLE_ID.fullmatch(sample_id):
            raise MusicError(404, "sample_not_found", "未找到该音乐样例。")
        for meta, audio_path, media_type in self._load_entries():
            if meta["id"] == sample_id:
                try:
                    chunk, total = _read_private_slice(
                        audio_path, limit=MAX_MUSIC_AUDIO_BYTES, start=start, end=end
                    )
                except FileNotFoundError:
                    raise MusicError(404, "sample_not_found", "音乐样例文件已不存在。") from None
                except OSError:
                    raise _storage_error() from None
                return chunk, total, media_type, audio_path.name
        raise MusicError(404, "sample_not_found", "未找到该音乐样例。")


__all__ = [
    "ALLOWED_MEDIA_TYPES",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_TRACKS",
    "DEFAULT_RETENTION_SECONDS",
    "EXT_TO_MEDIA_TYPE",
    "JOB_ID",
    "MAX_MUSIC_AUDIO_BYTES",
    "MusicAudio",
    "MusicError",
    "MusicLibrary",
    "MusicSampleLibrary",
    "SAMPLE_ID",
    "TRACK_ID",
    "audit",
    "count_music_tracks",
]
