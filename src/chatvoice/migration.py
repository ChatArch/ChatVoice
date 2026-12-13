"""Portable, credential-free ChatVoice text archives.

The transport schema is an allowlist. Never restore an input database wholesale,
run its DDL, extract arbitrary tar members, or trust paths supplied by metadata.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import tarfile
import tempfile
import time

from chatlogin.credentials import hash_password

from . import __version__
from .paths import state_paths

_DB = "data/meetings.sqlite3"
_MAX_DB = 128 * 1024 * 1024
_MAX_MANIFEST = 16 * 1024
_FLAGS = {"text": True, "authentication": False, "audio": False, "voices": False}
_PATHS = {"database": _DB, "home": "."}
# No session, API-token, password, media-reference or transient operation fields.
_TABLES = {
    "accounts": """
        id TEXT NOT NULL PRIMARY KEY, account TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT,
        role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin','owner')),
        enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
        deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)),
        CHECK(role != 'owner' OR (enabled=1 AND deleted=0))""",
    "meeting_records": """
        owner_id TEXT NOT NULL, meeting_id TEXT NOT NULL, title TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, duration_seconds INTEGER NOT NULL DEFAULT 0,
        transcript_json TEXT NOT NULL DEFAULT '[]', summary_title TEXT NOT NULL DEFAULT '',
        summary_content TEXT NOT NULL DEFAULT '', summary_customized INTEGER NOT NULL DEFAULT 0,
        summary_chat_json TEXT NOT NULL DEFAULT '[]', preview TEXT NOT NULL DEFAULT '',
        tags_json TEXT NOT NULL DEFAULT '[]', todo_markdown TEXT NOT NULL DEFAULT '',
        todo_chat_json TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(owner_id,meeting_id)""",
    "conversation_records": """
        owner_id TEXT NOT NULL, conversation_id TEXT NOT NULL, title TEXT NOT NULL,
        model TEXT NOT NULL, voice TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        messages_json TEXT NOT NULL DEFAULT '[]', preview TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(owner_id,conversation_id)""",
    "copilot_materials": """
        owner_id TEXT NOT NULL, material_id TEXT NOT NULL, filename TEXT NOT NULL, content_type TEXT NOT NULL,
        text TEXT NOT NULL, preview TEXT NOT NULL, byte_size INTEGER NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,material_id), FOREIGN KEY(owner_id) REFERENCES accounts(id) ON DELETE CASCADE""",
}
_DDL = {table: f"CREATE TABLE {table} ({columns})" for table, columns in _TABLES.items()}


class MigrationError(ValueError):
    """A validation error safe to surface in the CLI."""


def _check(ok, message: str) -> None:
    if not ok:
        raise MigrationError(message)


def _integrity(db):
    _check(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "SQLite integrity check failed")
    _check(db.execute("PRAGMA foreign_key_check").fetchone() is None, "Foreign key check failed")


def _read_only(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _copy_business(source, dest):
    """Rebuild from explicit field lists. Reject unknown ownership or ambiguous accounts."""
    dest.execute("PRAGMA foreign_keys=ON")
    counts = {}
    for table, ddl in _DDL.items():
        dest.execute(ddl)
        columns = [row[1] for row in dest.execute(f"PRAGMA table_info({table})")]
        rows = source.execute(f"SELECT {','.join(columns)} FROM {table}")
        dest.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", rows)
        counts[table] = dest.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        if table != "accounts":
            orphan = dest.execute(f"SELECT 1 FROM {table} t LEFT JOIN accounts a ON a.id=t.owner_id "
                                  "WHERE a.id IS NULL LIMIT 1").fetchone()
            _check(not orphan, "Business record has no matching account")
    _check(not dest.execute("SELECT 1 FROM accounts WHERE trim(id)='' OR trim(account)=''").fetchone(),
           "Missing account identity")
    _check(not dest.execute("SELECT 1 FROM accounts GROUP BY lower(account) HAVING count(*)>1").fetchone(),
           "Ambiguous account names")
    _check(dest.execute("SELECT count(*) FROM accounts WHERE role='owner'").fetchone()[0] <= 1,
           "Ambiguous owner")
    dest.commit()
    _integrity(dest)
    return counts


def _media_counts(snapshot, home):
    owners = home / "speech" / "owners"
    voices = 0
    if owners.is_dir() and not owners.is_symlink():
        for directory in owners.iterdir():
            if not directory.is_symlink() and directory.is_dir():
                voices += sum(1 for item in directory.glob("usr-*") if not item.is_symlink() and item.is_dir())
    return {
        "meeting_audio": snapshot.execute("SELECT count(*) FROM meeting_audio_assets").fetchone()[0],
        "personal_voices": voices,
        "generated_libraries": int((home / "speech/generated/audio.sqlite3").exists()),
    }


@contextmanager
def _compressed(path, raw, *, writing):
    if path.name.endswith(".tar.gz"):
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb" if writing else "rb") as stream:
            yield stream
    elif path.name.endswith(".tar.zst"):
        try:
            import zstandard as zstd
        except ImportError:
            raise MigrationError("Install optional zstandard or use a .tar.gz archive") from None
        try:
            if writing:
                with zstd.ZstdCompressor(write_checksum=True).stream_writer(raw, closefd=False) as stream:
                    yield stream
            else:
                # stream_reader silently accepts some truncated checksums. Require
                # exactly one complete frame. Limit input per call as a small
                # compressed block can expand to many megabytes.
                decoder = zstd.ZstdDecompressor(max_window_size=8 * 1024 * 1024).decompressobj()
                with io.BytesIO() as stream:
                    while chunk := raw.read(256):
                        _check(not decoder.eof, "Unexpected data after zstd frame")
                        stream.write(decoder.decompress(chunk))
                        _check(stream.tell() <= _MAX_DB + _MAX_MANIFEST + 16384, "Archive is too large")
                    _check(decoder.eof and not decoder.unused_data, "Invalid zstd frame")
                    stream.seek(0)
                    yield stream
        except zstd.ZstdError:
            raise MigrationError("Invalid zstd stream") from None
    else:
        raise MigrationError("Choose a .tar.gz or .tar.zst archive")


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dump_runtime(path, *, home=None):
    """Capture a consistent SQLite snapshot, then project it into a new private archive."""
    path = Path(path).expanduser().absolute()
    _check(not os.path.lexists(path), "Archive already exists")
    _check(path.name.endswith((".tar.gz", ".tar.zst")), "Choose a .tar.gz or .tar.zst archive")
    paths = state_paths(chatvoice_home=home)
    source = paths.root / _DB if home else paths.database_path.absolute()
    _check(source.is_file(), "No ChatVoice database found")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".chatvoice-", dir=path.parent) as work:
        payload = Path(work) / "payload"
        # Capture WAL transactions through the backup API, not by copying the main file.
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live, \
                closing(sqlite3.connect(":memory:")) as snapshot, closing(sqlite3.connect(payload)) as portable:
            deadline = time.monotonic() + 60
            page_size = live.execute("PRAGMA page_size").fetchone()[0]

            def limit(status, remaining, total):
                _check(time.monotonic() < deadline, "Source backup timed out. Retry when write activity is lower.")
                _check(total * page_size <= _MAX_DB, "Source database exceeds 128 MiB")

            limit(0, 0, live.execute("PRAGMA page_count").fetchone()[0])
            live.backup(snapshot, pages=128, progress=limit)
            snapshot.execute("PRAGMA trusted_schema=OFF")
            _integrity(snapshot)
            counts = _copy_business(snapshot, portable)
            excluded = _media_counts(snapshot, paths.root)
        size = payload.stat().st_size
        _check(size <= _MAX_DB, "Portable database exceeds 128 MiB")
        manifest = {
            "format": "chatvoice", "schema_version": 1, "package_version": __version__,
            "created_at": datetime.now(timezone.utc).isoformat(), "source_host": socket.gethostname(),
            "paths": _PATHS, "features": _FLAGS, "counts": counts, "excluded": excluded,
            "files": {_DB: {"sha256": _digest(payload), "bytes": size}},
        }
        header = json.dumps(manifest, sort_keys=True).encode()
        packed = Path(work) / "packed"
        with packed.open("xb") as raw, _compressed(path, raw, writing=True) as stream, \
                tarfile.open(fileobj=stream, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
            for name, length in (("manifest.json", len(header)), (_DB, size)):
                entry = tarfile.TarInfo(name)
                entry.mode, entry.size = 0o600, length
                with (payload.open("rb") if name == _DB else io.BytesIO(header)) as data:
                    tar.addfile(entry, data)
        packed.chmod(0o600)
        os.link(packed, path)  # publish only the complete archive; never overwrite a racing creator
    return {"archive": str(path), "counts": counts, "excluded": excluded, "authentication": "excluded"}


def _member(stream, name, maximum):
    # Parse two ordinary USTAR entries ourselves, before tarfile can follow PAX,
    # sparse or long-name extensions, or allocate an attacker-supplied length.
    header = tarfile.TarInfo.frombuf(stream.read(512), "utf-8", "strict")
    _check(header.name == name and header.type == tarfile.REGTYPE and not header.linkname
           and 0 < header.size <= maximum, "Unexpected archive member or size")
    content = stream.read(header.size)
    padding = (-header.size) % 512
    _check(len(content) == header.size and stream.read(padding) == bytes(padding), "Truncated archive")
    return content


def _validate_manifest(data):
    _check(isinstance(data, dict) and data.get("format") == "chatvoice" and data.get("schema_version") == 1
           and data.get("features") == _FLAGS and data.get("paths") == _PATHS, "Unsupported archive schema")
    version = str(data.get("package_version", ""))
    _check(re.fullmatch(r"\d+\.\d+\.\d+", version) and
           tuple(map(int, version.split("."))) <= tuple(map(int, __version__.split("."))),
           "Unsupported ChatVoice package version")
    _check(isinstance(data.get("source_host"), str) and isinstance(data.get("created_at"), str),
           "Missing provenance")
    excluded = data.get("excluded")
    _check(isinstance(excluded, dict) and set(excluded) == {"meeting_audio", "personal_voices", "generated_libraries"}
           and all(type(n) is int and n >= 0 for n in excluded.values()), "Invalid exclusion counts")
    files = data.get("files")
    _check(isinstance(files, dict) and set(files) == {_DB} and isinstance(files[_DB], dict),
           "Unexpected payload list")


def _read_archive(path):
    _check(path.is_file() and path.stat().st_size <= _MAX_DB + 2**20, "Invalid archive file or size")
    with path.open("rb") as raw, _compressed(path, raw, writing=False) as stream:
        data = json.loads(_member(stream, "manifest.json", _MAX_MANIFEST))
        _validate_manifest(data)
        payload = _member(stream, _DB, _MAX_DB)
        trailer = stream.read(10753)
        _check(1024 <= len(trailer) <= 10752 and len(trailer) % 512 == 0 and not any(trailer), "Unexpected trailing archive members")
    _check(data["files"][_DB] == {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
           "Payload size or SHA-256 mismatch")
    return data, payload


@contextmanager
def _payload_db(payload, directory):
    with closing(sqlite3.connect(":memory:")) as db:
        if hasattr(db, "deserialize"):
            db.deserialize(payload)
            yield db
        else:
            # Python 3.10 lacks deserialize. Only the already filtered payload is
            # staged, in an isolated private sibling directory of the archive.
            with tempfile.TemporaryDirectory(prefix=".chatvoice-", dir=directory) as work:
                path = Path(work) / "payload"
                path.write_bytes(payload)
                with closing(_read_only(path)) as staged:
                    yield staged


def _restore_schema(db, password_env, dry_run):
    """Rebuild login fields locally. No old hash, digest, session or API scope is imported."""
    db.executescript("""
        ALTER TABLE accounts ADD COLUMN password_salt BLOB NOT NULL DEFAULT X'';
        ALTER TABLE accounts ADD COLUMN password_hash BLOB NOT NULL DEFAULT X'';
        ALTER TABLE accounts ADD COLUMN password_iterations INTEGER NOT NULL DEFAULT 600000;
        ALTER TABLE accounts ADD COLUMN auth_revision INTEGER NOT NULL DEFAULT 0;
        UPDATE accounts SET password_salt=randomblob(16), password_hash=randomblob(32);
        ALTER TABLE meeting_records ADD COLUMN audio_retention INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE meeting_records ADD COLUMN import_token TEXT NOT NULL DEFAULT '';
        ALTER TABLE meeting_records ADD COLUMN audio_generation INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE meeting_records ADD COLUMN meeting_mode TEXT NOT NULL DEFAULT 'recognition';
        ALTER TABLE meeting_records ADD COLUMN mode_locked INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE meeting_records ADD COLUMN capture_state TEXT NOT NULL DEFAULT 'finished';
        ALTER TABLE meeting_records ADD COLUMN capture_token TEXT NOT NULL DEFAULT '';
    """)
    active = dict(db.execute("SELECT account,role FROM accounts WHERE enabled=1 AND deleted=0"))
    required = {name for name, role in active.items() if role == "owner"} or set(active)
    supplied = dict(password_env)
    _check(len(supplied) == len(password_env) and supplied.keys() <= active.keys(),
           "Select each active account by exact name at most once")
    if not dry_run:
        _check(required <= supplied.keys(),
               "Use --password-env ACCOUNT ENV for the owner (or every active account if there is no owner)")
        for account, variable in supplied.items():
            password = os.environ.get(variable, "")
            _check(8 <= len(password) <= 128, "A new password must contain 8–128 characters")
            hashed = hash_password(password)
            db.execute("UPDATE accounts SET password_salt=?,password_hash=?,password_iterations=? WHERE account=?",
                       (hashed.salt, hashed.digest, hashed.iterations, account))
    db.commit()
    _integrity(db)
    return {"active_accounts": len(active), "passwords_required": len(required),
            "passwords_to_set": len(supplied), "has_owner": "owner" in active.values()}


def _target(home):
    if not home:
        _check(not (os.getenv("MEETING_DB_PATH") or os.getenv("CHATVOICE_SQLITE_PATH")),
               "Use --home to override custom database paths explicitly")
    configured = home or os.getenv("CHATVOICE_RUNTIME_ROOT", "").strip() or os.getenv("CHATVOICE_HOME", "").strip()
    root = Path(configured).expanduser().absolute() if configured else state_paths().root
    db = root / _DB
    for node in (db, *db.parents):
        _check(not node.is_symlink(), "Target path cannot contain symbolic links")
        if node.exists():
            _check(node.is_file() if node == db else node.is_dir(), "Invalid target path")
    parent = next(entry for entry in db.parents if entry.exists())
    _check(os.access(parent, os.W_OK | os.X_OK), "Target directory is not writable")
    for suffix in ("-wal", "-shm", "-journal"):
        _check(not os.path.lexists(str(db) + suffix), "Stop service and resolve SQLite side files first")
    for relative in ("data/meeting-audio", "speech/owners", "speech/generated"):
        folder = root / relative
        _check(not folder.parent.is_symlink() and not folder.is_symlink()
               and (not folder.exists() or (folder.is_dir() and not any(folder.iterdir()))),
               "Existing media would be orphaned or reassigned; use a fresh runtime home")
    return db


def _revision(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _install(prepared, target, original):
    """Stage beside the destination; retain a private rollback copy on overwrite."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = None
    with tempfile.TemporaryDirectory(prefix=".chatvoice-", dir=target.parent) as work:
        staged = Path(work) / "restore"
        with closing(sqlite3.connect(staged)) as fresh:
            prepared.backup(fresh)
            _integrity(fresh)
        staged.chmod(0o600)
        _target(target.parent.parent)
        if original is not None:
            _check(_revision(target) == original, "Target changed during validation")
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix="before-load-", suffix=".sqlite3",
                                             delete=False) as saved, target.open("rb") as old:
                backup = Path(saved.name)
                shutil.copyfileobj(old, saved)
            with closing(_read_only(backup)) as check:
                _integrity(check)
            _target(target.parent.parent)
            _check(_revision(target) == original, "Target changed during backup")
            os.replace(staged, target)
        else:
            os.link(staged, target)
        try:
            with closing(_read_only(target)) as check:
                _integrity(check)
        except BaseException:
            if backup:
                os.replace(backup, target)
            else:
                target.unlink()
            raise
    return backup


def load_runtime(path, *, home=None, dry_run=False, replace=False, password_env=()):
    """Check, rebuild and optionally publish a portable database for a stopped runtime."""
    target = _target(home)
    original = _revision(target) if target.exists() else None
    _check(not original or dry_run or replace, "Target exists; pass --backup-existing or --force to replace it")
    if original:
        with closing(_read_only(target)) as existing:
            _integrity(existing)
    archive = Path(path).expanduser().absolute()
    manifest, payload = _read_archive(archive)
    with closing(sqlite3.connect(":memory:")) as prepared:
        with _payload_db(payload, archive.parent) as src:
            src.execute("PRAGMA trusted_schema=OFF")
            src.execute("PRAGMA query_only=ON")
            objects = dict(src.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL"))
            _check(objects == _DDL, "Unexpected portable database schema")
            _integrity(src)
            counts = _copy_business(src, prepared)
        _check(manifest.get("counts") == counts, "Record count mismatch")
        auth = _restore_schema(prepared, password_env, dry_run)
        backup = None if dry_run else _install(prepared, target, original)
    return {"dry_run": dry_run, "database": str(target), "integrity": "ok", "counts": counts,
            "excluded": manifest["excluded"], "authentication": auth, "overwrite": original is not None,
            "backup": str(backup) if backup else None,
            "service_plan": {"host": "127.0.0.1", "port": 18087, "workers": 1,
                             "home": str(target.parent.parent), "backend": "sqlite"},
            "next_start": ["env", "-u", "MEETING_DB_PATH", "-u", "CHATVOICE_SQLITE_PATH",
                           f"CHATVOICE_RUNTIME_ROOT={target.parent.parent}", "chatvoice", "serve", "app",
                           "--host", "127.0.0.1", "--port", "18087", "--workers", "1"]}
