"""Portable archives operate on synthetic runtime homes, including live WAL data."""
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tarfile

from click.testing import CliRunner
from fastapi.testclient import TestClient
import pytest

from chatvoice import migration
from chatvoice.cli import main

DB = "data/meetings.sqlite3"
NEW = "new-synthetic-password"
ENV = "SYNTHETIC_MIGRATION_PASSWORD"


def invoke(*args, error=None):
    result = CliRunner().invoke(main, [str(a) for a in args] + ["--json"])
    assert NEW not in result.output
    assert "private-marker" not in result.output
    if error:
        assert result.exit_code != 0 and error in result.output, (result.output, result.exception)
    else:
        assert result.exit_code == 0, (result.output, result.exception)
        return json.loads(result.output)


@pytest.fixture
def source(tmp_path, monkeypatch):
    from chatvoice.web import legacy_app as app
    home = tmp_path / "source"
    monkeypatch.setattr(app, "MEETING_DB_PATH", home / DB)
    monkeypatch.setenv(ENV, NEW)
    monkeypatch.setenv("CHATVOICE_RUNTIME_ROOT", str(home))
    monkeypatch.setenv("CHATVOICE_ASR_API_KEY", "private-marker-provider")
    for key in ("CHATVOICE_SQLITE_PATH", "MEETING_DB_PATH"):
        monkeypatch.delenv(key, raising=False)
    with closing(app._meeting_db()) as db:
        db.executescript("""
            INSERT INTO accounts (id,account,display_name,password_salt,password_hash,created_at,role)
            VALUES ('a','alice','Alice','private-marker-salt','private-marker-hash','2026-01-01','owner'),
                   ('b','bob','Bob','private-marker-salt2','private-marker-hash2','2026-01-01','user');
            INSERT INTO auth_sessions (token_hash,user_id,csrf_token,created_at,expires_at)
            VALUES ('private-marker-token','a','private-marker-csrf','2026-01-01','2028-01-01');
            INSERT INTO api_tokens (id,owner_id,name,token_hash,token_prefix,created_at)
            VALUES ('1','b','token','private-marker-api','private-marker-prefix','2026-01-01');
            INSERT INTO meeting_records (owner_id,meeting_id,title,created_at,updated_at,todo_markdown,
                capture_token,import_token,meeting_mode,audio_retention)
            VALUES ('a','meeting-123','a-title','2026-01-01','2026-01-01','a-todo',
                    'private-marker-capture','private-marker-import','recording',1),
                   ('b','meeting-123','b-title','2026-02-01','2026-02-01','b-todo','','','recognition',0);
            INSERT INTO meeting_audio_assets
            VALUES ('1','a','meeting-123','private-marker-path','audio/wav',1,'recording','2026-01-01',
                    'private-marker-upload','private-marker-digest');
            INSERT INTO conversation_records (owner_id,conversation_id,title,model,voice,created_at,updated_at)
            VALUES ('b','c','conversation','model','voice','2026-01-01','2026-01-01');
            INSERT INTO copilot_materials
            VALUES ('a','doc','plan.txt','text/plain','content','preview',7,'2026-01-01');
        """)
        for name in (".env", "speech/owners/hash/usr-voice/reference.wav", "speech/generated/audio.sqlite3"):
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private-marker-media")
        assert Path(str(home / DB) + "-wal").stat().st_size > 0
        yield home


@pytest.fixture
def archive(source, tmp_path):
    path = tmp_path / "text.tar.gz"
    result = invoke("dump", path)
    assert result["excluded"] == {"meeting_audio": 1, "personal_voices": 1, "generated_libraries": 1}
    assert result["counts"] == {"accounts": 2, "meeting_records": 2, "conversation_records": 1, "copilot_materials": 1}
    return path


def test_dump_wal_uses_an_allowlist_and_never_overwrites(archive):
    assert archive.stat().st_mode & 0o777 == 0o600
    with tarfile.open(archive) as tar:
        assert tar.getnames() == ["manifest.json", DB]
        header, data = (tar.extractfile(name).read() for name in tar.getnames())
    assert b"private-marker" not in header + data
    assert b"password_hash" not in data
    assert b"b-todo" in data
    manifest = json.loads(header)
    assert manifest["files"][DB] == {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    assert manifest["features"]["authentication"] is False
    invoke("dump", archive, error="already exists")


def test_dry_run_no_target_writes_and_real_login_after_restore(archive, tmp_path, monkeypatch):
    from chatvoice.web import legacy_app as app
    target = tmp_path / "new home"
    command = ("load", archive, "--home", target)
    plan = invoke(*command, "--dry-run")
    assert not target.exists()
    assert plan["dry_run"] and plan["authentication"]["passwords_required"] == 1
    assert plan["service_plan"]["workers"] == 1
    assert f"CHATVOICE_RUNTIME_ROOT={target}" in plan["next_start"]
    invoke(*command, error="--password-env")
    invoke(*command, "--password-env", "alice", "MISSING_SYNTHETIC_VAR", error="new password")
    assert not target.exists()
    restored = invoke(*command, "--password-env", "alice", ENV)
    assert restored["integrity"] == "ok" and restored["backup"] is None
    assert (target / DB).stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(app, "MEETING_DB_PATH", target / DB)
    with closing(app._meeting_db()) as db:
        for table in ("auth_sessions", "api_tokens", "meeting_audio_assets"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert tuple(db.execute("SELECT meeting_mode,mode_locked,capture_state,audio_retention "
                                "FROM meeting_records WHERE owner_id='a'").fetchone()) == ("recognition", 1, "finished", 0)
        assert db.execute("SELECT text FROM copilot_materials").fetchone()[0] == "content"
        assert db.execute("SELECT owner_id FROM conversation_records").fetchone()[0] == "b"
    client = TestClient(app.app, base_url=app._USER_MANAGEMENT.origin)
    assert client.post("/api/auth/login", json={"account": "bob", "password": NEW}).status_code == 401
    response = client.post("/api/auth/login", json={"account": "alice", "password": NEW})
    assert response.json()["user"]["role"] == "owner"
    assert client.get("/api/meetings/meeting-123").json()["title"] == "a-title"


def test_no_owner_requires_explicit_reset_for_every_active_user(source, tmp_path):
    with closing(sqlite3.connect(source / DB)) as db:
        db.execute("UPDATE accounts SET role='user'")
        db.commit()
    file = tmp_path / "runtime.tar.gz"
    invoke("dump", file, "--home", source)
    command = ("load", file, "--home", tmp_path / "dest")
    assert invoke(*command, "--dry-run")["authentication"]["passwords_required"] == 2
    invoke(*command, "--password-env", "alice", ENV, error="every active account")
    invoke(*command, "--password-env", "wrong", ENV, error="exact name")


@pytest.mark.parametrize("flag", ["--force", "--backup-existing"])
def test_overwrite_makes_private_backup(archive, tmp_path, flag):
    home = tmp_path / "destination"
    path = home / DB
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as old:
        old.execute("CREATE TABLE existing (k)")
    before = path.read_bytes()
    command = ("load", archive, "--home", home, "--password-env", "alice", ENV)
    assert invoke(*command, "--dry-run")["overwrite"]
    invoke(*command, error="Target exists")
    assert path.read_bytes() == before
    backup = Path(invoke(*command, flag)["backup"])
    assert backup.read_bytes() == before and path.read_bytes() != before
    assert backup.stat().st_mode & 0o777 == 0o600


def test_failed_post_install_check_rolls_back(archive, tmp_path, monkeypatch):
    path = tmp_path / "dest" / DB
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as old:
        old.execute("CREATE TABLE existing (k)")
    before = path.read_bytes()
    original = migration._read_only

    def fail_after_install(filename):
        if filename == path:
            raise sqlite3.DatabaseError("private-marker")
        return original(filename)

    monkeypatch.setattr(migration, "_read_only", fail_after_install)
    invoke("load", archive, "--force", "--home", tmp_path / "dest", "--password-env", "alice", ENV,
           error="Migration failed")
    assert path.read_bytes() == before


@pytest.mark.parametrize("name", ["data/meeting-audio/clip", "speech/owners/hash", "speech/generated/audio.sqlite3",
                                  "data/meetings.sqlite3-wal"])
def test_refuses_mixed_media_and_live_side_files(archive, tmp_path, name):
    dest = tmp_path / "dest"
    path = dest / name
    path.parent.mkdir(parents=True)
    path.touch()
    invoke("load", archive, "--force", "--dry-run", "--home", dest,
           error="side files" if name.endswith("-wal") else "media")
    assert not (dest / DB).exists()


def test_custom_paths_and_symlinks_fail_closed(archive, tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    dest.symlink_to(tmp_path / "other")
    monkeypatch.setenv("MEETING_DB_PATH", str(tmp_path / "custom.sqlite3"))
    invoke("load", archive, "--dry-run", error="--home")
    invoke("load", archive, "--home", dest, "--dry-run", error="symbolic links")


def repack(path, manifest, data, *, name=DB, member_type=tarfile.REGTYPE):
    with tarfile.open(path, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for filename, content in (("manifest.json", json.dumps(manifest).encode()), (name, data)):
            entry = tarfile.TarInfo(filename)
            if filename == name:
                entry.type = member_type
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))


@pytest.mark.parametrize("change,error", [
    ("version", "package version"), ("schema", "archive schema"), ("checksum", "SHA-256"),
    ("counts", "count mismatch"), ("paths", "archive schema"), ("traversal", "archive member"),
    ("symlink", "archive member"), ("not-sqlite", "Migration failed"), ("truncated", "Migration failed"),
])
def test_rejects_damaged_or_incompatible_archives(archive, tmp_path, change, error):
    manifest, data = migration._read_archive(archive)
    if change == "version":
        manifest["package_version"] = "999.0.0"
    elif change == "schema":
        manifest["schema_version"] = 9
    elif change == "checksum":
        data = bytes(len(data))
    elif change == "counts":
        manifest["counts"]["accounts"] += 1
    elif change == "paths":
        manifest["paths"]["home"] = "/other"
    elif change == "not-sqlite":
        data = b"private-marker" * 100
        manifest["files"][DB] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    repack(archive, manifest, data, name="../outside" if change == "traversal" else DB,
           member_type=tarfile.SYMTYPE if change == "symlink" else tarfile.REGTYPE)
    if change == "truncated":
        archive.write_bytes(archive.read_bytes()[:50])
    invoke("load", archive, "--dry-run", "--home", tmp_path / "dest", error=error)
    assert not (tmp_path / "dest").exists()
    assert not (tmp_path / "outside").exists()


def test_compression_fallback_and_unknown_extension(source, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "zstandard", None)
    invoke("dump", tmp_path / "out.zip", error=".tar.gz")
    invoke("dump", tmp_path / "out.tar.zst", error="zstandard")
    assert not (tmp_path / "out.tar.zst").exists()


def test_zstd_if_available(source, tmp_path):
    pytest.importorskip("zstandard")
    path = tmp_path / "runtime.tar.zst"
    invoke("dump", path)
    assert invoke("load", path, "--dry-run", "--home", tmp_path / "new")["integrity"] == "ok"
    path.write_bytes(path.read_bytes()[:-1])
    invoke("load", path, "--dry-run", "--home", tmp_path / "new", error="Invalid zstd")


@pytest.mark.parametrize("sql,expected", [
    ("CREATE TABLE private_extra (field)", "Unexpected portable database schema"),
    ("UPDATE meeting_records SET owner_id='orphan' WHERE owner_id='b'", "no matching account"),
])
def test_checks_business_ownership_and_schema_even_with_valid_checksum(archive, tmp_path, sql, expected):
    manifest, data = migration._read_archive(archive)
    db_path = tmp_path / "staged"
    db_path.write_bytes(data)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute(sql)
        db.commit()
    data = db_path.read_bytes()
    manifest["files"][DB] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    repack(archive, manifest, data)
    invoke("load", archive, "--dry-run", "--home", tmp_path / "dest", error=expected)
    assert not (tmp_path / "dest").exists()
