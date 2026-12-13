"""Opt-in, owner-scoped generated audio. No input text or reference samples."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import logging
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
import uuid

from .speech_service import MAX_AUDIO_BYTES, SpeechAudio, SpeechError, _private_directory

logger = logging.getLogger(__name__)
AUDIO_ID = re.compile(r"aud-[0-9a-f]{32}")
RETENTION_SECONDS = 30 * 86400
MAX_ITEMS = 50
MAX_BYTES = 128 * 1024 * 1024
_INITIALIZE = threading.Lock()


def _owner(owner: str) -> str:
    if not isinstance(owner, str) or not owner.strip():
        raise SpeechError(403, "owner_required", "缺少音频所有者。")
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()


def audit(action: str, owner: str, asset: str = "-") -> None:
    """Only opaque identifiers and fixed actions, never user-supplied names or text."""
    logger.info("speech action=%s owner=%s object=%s", action, _owner(owner)[:16],
                hashlib.sha256(asset.encode("utf-8")).hexdigest()[:16])


def _missing() -> SpeechError:
    return SpeechError(404, "audio_not_found", "未找到该音频或已过期。")


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


class AudioLibrary:
    """One private SQLite file. A transaction covers quota, metadata and bytes."""

    def __init__(self, root: Path, *, clock=time.time):
        self.path = root / "audio.sqlite3"
        self.clock = clock

    @contextmanager
    def _database(self):
        try:
            with _INITIALIZE:
                _private_directory(self.path.parent)
                # Never open/close a second descriptor on a live SQLite file:
                # closing it could release this process's advisory locks.
                try:
                    os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
                except FileExistsError:
                    pass
                info = self.path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise OSError("invalid library file")
                if info.st_mode & 0o077:
                    self.path.chmod(0o600)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA secure_delete=ON")
                db.execute("""CREATE TABLE IF NOT EXISTS audio (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, created INTEGER NOT NULL,
                    expires INTEGER NOT NULL, voice TEXT NOT NULL, model TEXT NOT NULL,
                    provider TEXT NOT NULL, media_type TEXT NOT NULL, audio BLOB NOT NULL
                )""")
                db.execute("CREATE INDEX IF NOT EXISTS audio_owner ON audio(owner, created)")
                db.execute("CREATE INDEX IF NOT EXISTS audio_expiry ON audio(expires)")
                yield db
        except (OSError, sqlite3.Error):
            raise SpeechError(503, "audio_storage_unavailable", "音频库暂不可用。") from None

    @staticmethod
    def _quota(db, owner_hash, now, size):
        count, used = db.execute(
            "SELECT count(*), coalesce(sum(length(audio)), 0) FROM audio WHERE owner=? AND expires>?",
            (owner_hash, now),
        ).fetchone()
        if count >= MAX_ITEMS or used + size > MAX_BYTES:
            raise SpeechError(409, "audio_quota_exceeded", "音频库已满，请删除部分成品后再保存。")

    def check_quota(self, owner: str) -> None:
        """Reject already-full accounts before invoking a potentially paid provider."""
        with self._database() as db:
            self._quota(db, _owner(owner), int(self.clock()), 1)

    def save(self, owner: str, audio: SpeechAudio) -> dict:
        """Store only finalized, validated TTS output from the service."""
        if (audio.media_type not in {"audio/wav", "audio/mpeg"} or not isinstance(audio.data, bytes)
                or not 0 < len(audio.data) <= MAX_AUDIO_BYTES
                or not all(isinstance(v, str) and len(v) <= 256 for v in (audio.voice, audio.model, audio.provider))):
            raise SpeechError(502, "invalid_audio", "无法保存无效的合成结果。")
        owner_hash = _owner(owner)
        key = "aud-" + uuid.uuid4().hex
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            self._quota(db, owner_hash, now, len(audio.data))
            expires = now + RETENTION_SECONDS
            db.execute("""INSERT INTO audio (id, owner, created, expires, voice, model, provider, media_type, audio)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (key, owner_hash, now, expires, audio.voice, audio.model, audio.provider, audio.media_type, audio.data))
        audit("audio.save", owner, key)
        return {"id": key, "voice": audio.voice, "model": audio.model, "provider": audio.provider,
                "media_type": audio.media_type, "bytes": len(audio.data),
                "created_at": _iso(now), "expires_at": _iso(expires)}

    def items(self, owner: str) -> list[dict]:
        owner_hash = _owner(owner)
        # Listing a new account must not create an empty database. In
        # particular, it should not block a subsequent migration on this host.
        if not self.path.exists():
            audit("audio.list", owner)
            return []
        with self._database() as db:
            rows = db.execute("""SELECT id, voice, model, provider, media_type, length(audio) AS bytes,
                                        created, expires FROM audio WHERE owner=? AND expires>?
                                 ORDER BY created DESC, rowid DESC""", (owner_hash, int(self.clock()))).fetchall()
        audit("audio.list", owner)
        return [{"id": row["id"], "voice": row["voice"], "model": row["model"], "provider": row["provider"],
                 "media_type": row["media_type"], "bytes": row["bytes"],
                 "created_at": _iso(row["created"]), "expires_at": _iso(row["expires"])} for row in rows]

    def read(self, owner: str, key: str) -> tuple[bytes, str]:
        if not AUDIO_ID.fullmatch(key) or not self.path.exists():
            raise _missing()
        with self._database() as db:
            row = db.execute("SELECT audio, media_type FROM audio WHERE owner=? AND id=? AND expires>?",
                             (_owner(owner), key, int(self.clock()))).fetchone()
        if row is None:
            raise _missing()
        audit("audio.read", owner, key)
        return row["audio"], row["media_type"]

    def delete(self, owner: str, key: str) -> None:
        if not AUDIO_ID.fullmatch(key) or not self.path.exists():
            raise _missing()
        with self._database() as db:
            cursor = db.execute("DELETE FROM audio WHERE owner=? AND id=? AND expires>?",
                                (_owner(owner), key, int(self.clock())))
            if not cursor.rowcount:
                raise _missing()
        audit("audio.delete", owner, key)

    def purge_expired(self) -> int:
        """Idle services also reclaim expired clips. Bound each deletion transaction."""
        if not self.path.exists():
            return 0
        deleted = 0
        with self._database() as db:
            cutoff = int(self.clock())
            while True:
                with db:
                    n = db.execute("""DELETE FROM audio WHERE id IN
                                    (SELECT id FROM audio WHERE expires<=? LIMIT 8)""", (cutoff,)).rowcount
                deleted += n
                if n < 8:
                    break
        if deleted:
            logger.info("speech action=audio.expire count=%d", deleted)
        return deleted
