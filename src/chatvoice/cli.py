"""CLI entrypoint for chatvoice."""

from __future__ import annotations

import json as jsonlib
import os
import shlex
import sqlite3
import sys
import tarfile
import zlib

import click
from chatstyle import add_tree_option

from chatvoice import __version__
from chatvoice.accounts import AccountRuntimeError, create_account, list_accounts
from chatvoice.asr import get_asr_channels
from chatvoice.backup import DataBackupError, dump_database, import_database
from chatvoice.client import (
    ChatVoiceApiError,
    create_remote_token,
    get_remote_conversation,
    get_remote_meeting,
    list_remote_conversations,
    list_remote_meetings,
    list_remote_tokens,
    revoke_remote_token,
)
from chatvoice.doctor import run_doctor
from chatvoice.health import get_status
from chatvoice.migration import MigrationError, dump_runtime, load_runtime
from chatvoice.paths import ensure_runtime_dirs, state_paths
from chatvoice.service import render_service_plan, serve_app
from chatvoice.speech_service import CUSTOM_ID, QWEN_LANGUAGES


def _emit(payload: object, *, as_json: bool = False) -> None:
    if as_json:
        click.echo(jsonlib.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(value, dict):
                click.echo(f"{key}:")
                for child_key, child_value in value.items():
                    click.echo(f"  {child_key}: {child_value}")
            else:
                click.echo(f"{key}: {value}")
    else:
        click.echo(str(payload))


def _env_value(env_name: str, *, label: str) -> str:
    value = os.getenv(env_name, "")
    if not value:
        raise click.ClickException(f"Missing {label}; set environment variable {env_name}")
    return value


def _api_call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except ChatVoiceApiError as exc:
        prefix = f"HTTP {exc.status_code}: " if exc.status_code else ""
        raise click.ClickException(prefix + str(exc)) from exc


@click.group(
    name="chatvoice",
    invoke_without_command=True,
    no_args_is_help=True,
)
@click.version_option(__version__, prog_name="chatvoice")
@add_tree_option(renderer_options={"root_name": "chatvoice"})
def main() -> None:
    """ChatVoice command line interface."""


@main.command("paths")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def paths_command(as_json: bool) -> None:
    """Show resolved runtime paths; read-only text or JSON output."""

    _emit(state_paths().as_dict(), as_json=as_json)


@main.command("doctor")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def doctor_command(as_json: bool) -> None:
    """Check local service readiness; read-only and secret-safe."""

    _emit(run_doctor(), as_json=as_json)


@main.group()
def serve() -> None:
    """Start packaged ChatVoice services; long-running side effects."""


@serve.command("app")
@click.option("--host", default="127.0.0.1", show_default=True, help="Host interface for Uvicorn.")
@click.option("--port", default=18087, show_default=True, type=int, help="Port for Uvicorn.")
@click.option("--reload", is_flag=True, help="Enable Uvicorn reload for development.")
@click.option("--workers", default=1, show_default=True, type=int, help="Number of Uvicorn workers. Keep 1 with SQLite.")
@click.option("--dry-run", is_flag=True, help="Print the sanitized service plan without starting.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output for --dry-run.")
def serve_app_command(host: str, port: int, reload: bool, workers: int, dry_run: bool, as_json: bool) -> None:
    """Start the Speakr web app; --dry-run only prints a safe plan."""

    if dry_run:
        _emit(render_service_plan(host=host, port=port, workers=workers), as_json=as_json)
        return
    if workers != 1:
        click.echo("Warning: SQLite WAL supports one service node; use workers=1 unless storage has been migrated.", err=True)
    serve_app(host=host, port=port, reload=reload, workers=workers)


@main.group()
def health() -> None:
    """Read health from a running ChatVoice service; no writes."""


@health.command("status")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--timeout", default=5.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def health_status_command(url: str, timeout: float, as_json: bool) -> None:
    """Read /api/status; returns redacted text or JSON."""

    result = get_status(url, timeout=timeout)
    _emit(result, as_json=as_json)
    if not result.get("ok"):
        raise click.ClickException(str(result.get("error") or result.get("error_type") or "health check failed"))


@main.group()
def asr() -> None:
    """Inspect ASR provider configuration; no secret values."""


@asr.command("channels")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def asr_channels_command(as_json: bool) -> None:
    """List ASR channel readiness; read-only and secret-safe."""

    _emit(get_asr_channels(), as_json=as_json)


@main.group("accounts")
def accounts_group() -> None:
    """Manage invited accounts in the local service database."""


@accounts_group.command("add")
@click.argument("account")
@click.option("--display-name", default=None, help="Optional display name shown in the web UI.")
@click.option("--password-env", default="CHATVOICE_ACCOUNT_LOGIN", show_default=True, help="Environment variable containing the new account password.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def account_add_command(account: str, display_name: str | None, password_env: str, as_json: bool) -> None:
    """Create one invited account; writes the local service database."""

    password = _env_value(password_env, label="new account password")
    try:
        payload = create_account(account, password, display_name)
    except (AccountRuntimeError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(payload, as_json=as_json)


@accounts_group.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def account_list_command(as_json: bool) -> None:
    """List invited account metadata; read-only, without passwords."""

    try:
        payload = {"accounts": list_accounts()}
    except AccountRuntimeError as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(payload, as_json=as_json)


@main.group("tokens")
def tokens_group() -> None:
    """Manage service API tokens; remote credential side effects."""


@tokens_group.command("create")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--account", required=True, help="Managed account name or email.")
@click.option("--password-env", default="CHATVOICE_ACCOUNT_LOGIN", show_default=True, help="Environment variable containing the account password.")
@click.option("--name", default="cli", show_default=True, help="Human-readable token name.")
@click.option("--expires-days", type=int, default=None, help="Optional token expiry in days.")
@click.option("--scope", "scopes", multiple=True, help="Token scope. Repeat for multiple scopes.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def token_create_command(url: str, account: str, password_env: str, name: str, expires_days: int | None, scopes: tuple[str, ...], timeout: float, as_json: bool) -> None:
    """Create a remote token; prints its secret value exactly once."""

    password = _env_value(password_env, label="account password")
    payload = _api_call(create_remote_token, url, account, password, name, expires_days, scopes, timeout=timeout)
    _emit(payload, as_json=as_json)


@tokens_group.command("list")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--account", required=True, help="Managed account name or email.")
@click.option("--password-env", default="CHATVOICE_ACCOUNT_LOGIN", show_default=True, help="Environment variable containing the account password.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def token_list_command(url: str, account: str, password_env: str, timeout: float, as_json: bool) -> None:
    """List remote token metadata; read-only, without token values."""

    password = _env_value(password_env, label="account password")
    payload = _api_call(list_remote_tokens, url, account, password, timeout=timeout)
    _emit(payload, as_json=as_json)


@tokens_group.command("revoke")
@click.argument("token_id")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--account", required=True, help="Managed account name or email.")
@click.option("--password-env", default="CHATVOICE_ACCOUNT_LOGIN", show_default=True, help="Environment variable containing the account password.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def token_revoke_command(token_id: str, url: str, account: str, password_env: str, timeout: float, as_json: bool) -> None:
    """Revoke a remote API token by id; destructive credential write."""

    password = _env_value(password_env, label="account password")
    payload = _api_call(revoke_remote_token, url, account, password, token_id, timeout=timeout)
    _emit(payload, as_json=as_json)


def _migration_call(operation, archive: str, as_json: bool, **options) -> None:
    try:
        result = operation(archive, **options)
    except MigrationError as exc:
        raise click.ClickException(str(exc)) from exc
    except (sqlite3.Error, OSError, EOFError, ValueError, RecursionError, tarfile.TarError, zlib.error) as exc:
        # Archive contents and database exceptions can contain private data.
        raise click.ClickException("Migration failed. Check the archive, database schema and path permissions.") from exc
    if not as_json and "next_start" in result:
        result["next_start"] = shlex.join(result["next_start"])
    _emit(result, as_json=as_json)


@main.command("dump")
@click.argument("archive", type=click.Path(dir_okay=False))
@click.option("--home", type=click.Path(file_okay=False), help="Source runtime root. Overrides database path variables.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def dump_command(archive: str, home: str | None, as_json: bool) -> None:
    """Export text and account metadata to a new .tar.gz or .tar.zst archive."""

    _migration_call(dump_runtime, archive, as_json, home=home)


@main.command("load")
@click.argument("archive", type=click.Path(exists=True, dir_okay=False))
@click.option("--home", type=click.Path(file_okay=False), help="Target runtime root. Overrides database path variables.")
@click.option("--dry-run", is_flag=True, help="Validate without changing the destination.")
@click.option("--force", "--backup-existing", "replace", is_flag=True, help="Back up and replace an existing database.")
@click.option("--password-env", type=(str, str), multiple=True, metavar="ACCOUNT ENV",
              help="Read a new password from ENV for ACCOUNT. Repeat for multiple accounts.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def load_command(archive: str, home: str | None, dry_run: bool, replace: bool,
                 password_env: tuple[tuple[str, str], ...], as_json: bool) -> None:
    """Validate or restore a portable archive. Stop the target service before restoring."""

    _migration_call(load_runtime, archive, as_json, home=home, dry_run=dry_run,
                    replace=replace, password_env=password_env)


@main.group("speech")
def speech_group() -> None:
    """Manage personal voices and synthesize speech through a running ChatVoice service."""


def _speech_options(timeout: float):
    def decorate(fn):
        fn = click.option("--json", "as_json", is_flag=True, help="Print JSON output.")(fn)
        fn = click.option("--timeout", default=timeout, show_default=True, type=float, help="HTTP timeout in seconds.")(fn)
        fn = click.option("--token-env", default="VOICE_API_TOKEN", show_default=True, help="Environment variable name only.")(fn)
        return click.option("--url", envvar="VOICE_BASE_URL", default="http://127.0.0.1:18087",
                            show_default=True, help="HTTPS service origin or local loopback URL.")(fn)
    return decorate


def _speech_token(name: str) -> str:
    if not name.isidentifier() or not os.getenv(name):
        raise click.ClickException("Set VOICE_API_TOKEN or name a populated variable with --token-env")
    return os.environ[name]


@speech_group.command("voices")
@_speech_options(10.0)
def speech_voices(url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """List the voices accessible to this token."""
    from chatvoice.client import list_remote_voices

    payload = _api_call(list_remote_voices, url, _speech_token(token_env), timeout=timeout)
    if as_json:
        _emit(payload, as_json=True)
    else:
        click.echo("ID\tName\tDefault model\tModels\tAvailable")
        for row in payload["data"]:
            fields = [row["id"], row.get("name"), row.get("default_model"), row.get("models"), row.get("available")]
            click.echo("\t".join("".join(c for c in str(v) if c.isprintable()) for v in fields))


@speech_group.command("register")
@click.option("--name", required=True, help="Personal voice name (1–80 characters).")
@click.option("--reference", required=True, type=click.Path(exists=True, dir_okay=False),
              help="Authorized PCM16 WAV file, 3–30 seconds, at most 4 MiB.")
@click.option("--prompt-text", required=True, help="Exact reference transcript (1–500 characters), or - for stdin.")
@click.option("--consent", is_flag=True, help="Confirm permission from the owner of this voice.")
@click.option("--submit", is_flag=True, help="Upload and store the reference once (requires voices:write).")
@_speech_options(30.0)
def speech_register(name: str, reference: str, prompt_text: str, consent: bool, submit: bool,
                    url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Validate a reference offline or register it with explicit consent."""
    import base64
    from pathlib import Path
    from chatvoice.client import register_remote_voice, speech_origin
    from chatvoice.speech_service import MAX_REFERENCE_BYTES, SpeechError, validate_reference

    origin = _api_call(speech_origin, url)
    if submit and not consent:
        raise click.ClickException("Pass --consent only if you have the voice owner's permission")
    if prompt_text == "-":
        # Allow one terminal CRLF and read one extra character to detect truncation.
        prompt_text = sys.stdin.read(503).removesuffix("\n").removesuffix("\r")
        if len(prompt_text) > 500:
            raise click.ClickException("Provide at most 500 transcript characters")
    path = Path(reference)
    if not path.is_file():
        raise click.ClickException("Choose a regular WAV file")
    try:
        with path.open("rb") as stream:
            audio = stream.read(MAX_REFERENCE_BYTES + 1)
        validate_reference(name, prompt_text, audio)
    except OSError:
        raise click.ClickException("Cannot read the reference WAV file") from None
    except SpeechError as exc:
        raise click.ClickException(exc.message) from None
    summary = {"submitted": submit, "bytes": len(audio), "characters": len(prompt_text.strip())}
    if submit:
        payload = {"name": name, "prompt_text": prompt_text.strip(), "consent": True,
                   "reference_audio_base64": base64.b64encode(audio).decode("ascii")}
        summary.update(_api_call(register_remote_voice, origin, _speech_token(token_env), payload, timeout=timeout))
    _emit(summary, as_json=as_json)


@speech_group.command("delete")
@click.argument("voice_id")
@click.option("--submit", is_flag=True, help="Delete this personal voice (requires voices:write).")
@_speech_options(10.0)
def speech_delete(voice_id: str, submit: bool, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Preview or delete a personal voice. Saved clips remain separate."""
    from chatvoice.client import delete_remote_voice, speech_origin

    origin = _api_call(speech_origin, url)
    if not CUSTOM_ID.fullmatch(voice_id):
        raise click.ClickException("Choose a personal voice ID from speech voices")
    summary = {"id": voice_id, "submitted": submit, "deleted": False}
    if submit:
        summary.update(_api_call(delete_remote_voice, origin, _speech_token(token_env), voice_id, timeout=timeout))
    _emit(summary, as_json=as_json)


@speech_group.command("gen")
@click.argument("text")
@click.option("--voice", required=True, help="Voice ID from speech voices.")
@click.option("--model", help="Model supported by this voice. Defaults to the voice's model.")
@click.option("--language", type=click.Choice(QWEN_LANGUAGES), help="Qwen3-TTS output language. Omit for the service default.")
@click.option("--out", required=True, type=click.Path(dir_okay=False), help="New .wav or .mp3 file.")
@click.option("--format", "audio_format", type=click.Choice(["wav", "mp3"]), help="Defaults to the output suffix.")
@click.option("--save", is_flag=True, help="Also save to the account library (requires audio:write).")
@click.option("--submit", is_flag=True, help="Send one potentially billable request. Default is offline preview.")
@_speech_options(180.0)
def speech_gen(text: str, voice: str, model: str | None, language: str | None, out: str, audio_format: str | None, save: bool,
               submit: bool, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Preview or submit speech synthesis. Pass - to read text from stdin."""
    from pathlib import Path
    from chatvoice.client import generate_remote_speech, speech_origin

    origin = _api_call(speech_origin, url)
    if text == "-":
        text = sys.stdin.read(1001)
    limit = 800 if model == "yunzhou" else 1000
    if not text.strip() or len(text) > limit:
        raise click.ClickException(f"Provide 1 to {limit} characters")
    if not voice.strip() or len(voice) > 100 or (model is not None and not 1 <= len(model.strip()) <= 256):
        raise click.ClickException("Invalid voice or model")
    target = Path(out)
    suffix = target.suffix.lower().lstrip(".")
    if suffix not in {"wav", "mp3"} or (audio_format and audio_format != suffix):
        raise click.ClickException("Use a new .wav or .mp3 file matching the requested format")
    if not target.parent.is_dir() or os.path.lexists(target):
        raise click.ClickException("Choose a new output file in an existing directory")
    summary = {"submitted": submit, "voice": voice, "model": model, "characters": len(text),
               "format": suffix, "output": str(target), "save": save}
    if language is not None:
        summary["language"] = language
    if not submit:
        _emit(summary, as_json=as_json)
        return
    token = _speech_token(token_env)
    payload = {"input": text, "voice": voice, "response_format": suffix, "save": save}
    if model:
        payload["model"] = model
    if language is not None:
        payload["language"] = language
    try:
        # Reserve a private, new file before any potentially billable request.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        raise click.ClickException("Cannot create a new output file") from None
    reserved = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            audio, metadata = _api_call(generate_remote_speech, origin, token, payload, timeout=timeout)
            stream.write(audio)
    except BaseException as exc:
        # The user may have moved or replaced the file during synthesis.
        try:
            if os.path.samestat(reserved, target.lstat()):
                target.unlink()
        except FileNotFoundError:
            pass
        if isinstance(exc, OSError):
            raise click.ClickException("Audio write failed. Check the service before submitting again.") from None
        raise
    _emit({**summary, **metadata, "bytes": len(audio)}, as_json=as_json)


@main.group("music")
def music_group() -> None:
    """List models, submit async music generation and manage music tracks."""


@music_group.command("models")
@_speech_options(15.0)
def music_models(url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """List self-hosted and official API music models available on the service."""
    from chatvoice.client import list_remote_music_models, speech_origin

    origin = _api_call(speech_origin, url)
    _emit(_api_call(list_remote_music_models, origin, _speech_token(token_env), timeout=timeout), as_json=as_json)


@music_group.command("gen")
@click.option("--mode", type=click.Choice(["bgm", "song"]), default="bgm", show_default=True, help="bgm (instrumental) or song (vocals + lyrics).")
@click.option("--prompt", required=True, help="Style, mood, instruments and mix prompt.")
@click.option("--lyrics", default="", help="Song lyrics (required when --mode song unless --lyrics-file is given).")
@click.option("--lyrics-file", type=click.Path(exists=True, dir_okay=False), help="Read UTF-8 lyrics from a file.")
@click.option("--model", help="Explicit model ID from music models (e.g. acestep-v15-turbo, lyria-4, music-2.5+).")
@click.option("--language", type=click.Choice(["auto", "zh", "en", "ja", "ko", "es", "fr", "de"]), default="auto", show_default=True)
@click.option("--duration", "duration_seconds", type=int, default=60, show_default=True, help="Target duration in seconds (15-300).")
@click.option("--bpm", type=int, default=None, help="Optional tempo in BPM (30-300).")
@click.option("--format", "audio_format", type=click.Choice(["mp3", "wav", "flac"]), default="mp3", show_default=True)
@click.option("--title", default="", help="Optional track title.")
@click.option("--seed", type=int, default=None, help="Optional integer seed.")
@click.option("--out", type=click.Path(dir_okay=False), help="Download completed audio to a new local file.")
@click.option("--no-wait", is_flag=True, help="Return immediately after submitting with the async job ID.")
@click.option("--poll-interval", type=float, default=2.0, show_default=True, help="Polling interval in seconds when waiting.")
@click.option("--submit", is_flag=True, help="Submit a real generation request. Default is offline preview.")
@_speech_options(360.0)
def music_gen(
    mode: str,
    prompt: str,
    lyrics: str,
    lyrics_file: str | None,
    model: str | None,
    language: str,
    duration_seconds: int,
    bpm: int | None,
    audio_format: str,
    title: str,
    seed: int | None,
    out: str | None,
    no_wait: bool,
    poll_interval: float,
    submit: bool,
    url: str,
    token_env: str,
    timeout: float,
    as_json: bool,
) -> None:
    """Preview or submit async music generation."""
    from pathlib import Path
    import time
    from chatvoice.client import download_remote_music_track, get_remote_music_job, speech_origin, submit_remote_music
    from chatvoice.music_library import MusicError
    from chatvoice.music_service import validate_music_request

    origin = _api_call(speech_origin, url)
    if lyrics_file:
        if lyrics:
            raise click.ClickException("Specify either --lyrics or --lyrics-file, not both")
        lyrics = Path(lyrics_file).read_text(encoding="utf-8")
    try:
        validated = validate_music_request(
            prompt=prompt,
            mode=mode,
            lyrics=lyrics,
            language=language,
            duration_seconds=duration_seconds,
            bpm=bpm,
            response_format=audio_format,
            title=title,
            seed=seed,
        )
    except MusicError as exc:
        raise click.ClickException(exc.message) from None

    target = Path(out) if out else None
    if target is not None:
        if not target.parent.is_dir() or os.path.lexists(target):
            raise click.ClickException("Choose a new output file in an existing directory")
    payload = {
        "mode": validated["mode"],
        "prompt": validated["prompt"],
        "lyrics": validated["lyrics"],
        "language": validated["language"],
        "duration_seconds": validated["duration_seconds"],
        "format": validated["response_format"],
        "title": validated["title"],
    }
    if model:
        payload["model"] = model
    if validated["bpm"] is not None:
        payload["bpm"] = validated["bpm"]
    if validated["seed"] is not None:
        payload["seed"] = validated["seed"]

    preview = {"submitted": submit, **payload, "output": str(target) if target else None, "wait": not no_wait}
    if not submit:
        _emit(preview, as_json=as_json)
        return

    token = _speech_token(token_env)
    job = _api_call(submit_remote_music, origin, token, payload, timeout=min(timeout, 60.0))
    if no_wait:
        _emit({"submitted": True, "job": job}, as_json=as_json)
        return

    deadline = time.monotonic() + timeout
    while job.get("status") in {"queued", "running"}:
        if time.monotonic() >= deadline:
            raise click.ClickException(f"Timed out waiting for music job {job.get('id')}. Check with: chatvoice music status {job.get('id')}")
        time.sleep(max(0.2, poll_interval))
        job = _api_call(get_remote_music_job, origin, token, job["id"], timeout=20.0)
    if job.get("status") != "succeeded":
        err = job.get("error") or {}
        raise click.ClickException(err.get("message") or f"Music job failed ({job.get('id')})")

    result = {"submitted": True, "job": job}
    if target is not None and job.get("track_id"):
        audio, mime = _api_call(download_remote_music_track, origin, token, job["track_id"], timeout=120.0)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(audio)
        result.update(output=str(target), bytes=len(audio), media_type=mime)
    _emit(result, as_json=as_json)


@music_group.command("status")
@click.argument("job_id")
@_speech_options(15.0)
def music_status(job_id: str, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Check one async music generation job."""
    from chatvoice.client import get_remote_music_job, speech_origin

    origin = _api_call(speech_origin, url)
    _emit(_api_call(get_remote_music_job, origin, _speech_token(token_env), job_id, timeout=timeout), as_json=as_json)


@music_group.command("list")
@_speech_options(15.0)
def music_list(url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """List saved music tracks in the account library."""
    from chatvoice.client import list_remote_music_tracks, speech_origin

    origin = _api_call(speech_origin, url)
    _emit(_api_call(list_remote_music_tracks, origin, _speech_token(token_env), timeout=timeout), as_json=as_json)


@music_group.command("download")
@click.argument("track_id")
@click.option("--out", required=True, type=click.Path(dir_okay=False), help="New destination audio file.")
@_speech_options(120.0)
def music_download(track_id: str, out: str, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Download one saved music track to a new local file."""
    from pathlib import Path
    from chatvoice.client import download_remote_music_track, speech_origin

    origin = _api_call(speech_origin, url)
    target = Path(out)
    if not target.parent.is_dir() or os.path.lexists(target):
        raise click.ClickException("Choose a new output file in an existing directory")
    audio, mime = _api_call(download_remote_music_track, origin, _speech_token(token_env), track_id, timeout=timeout)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(audio)
    _emit({"id": track_id, "output": str(target), "bytes": len(audio), "media_type": mime}, as_json=as_json)


@music_group.command("delete")
@click.argument("track_id")
@click.option("--submit", is_flag=True, help="Delete the track on the service. Default is offline preview.")
@_speech_options(15.0)
def music_delete(track_id: str, submit: bool, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Preview or delete one saved music track."""
    from chatvoice.client import delete_remote_music_track, speech_origin
    from chatvoice.music_library import TRACK_ID

    origin = _api_call(speech_origin, url)
    if not TRACK_ID.fullmatch(track_id):
        raise click.ClickException("Invalid music track ID")
    summary = {"id": track_id, "submitted": submit, "deleted": False}
    if submit:
        summary.update(_api_call(delete_remote_music_track, origin, _speech_token(token_env), track_id, timeout=timeout))
    _emit(summary, as_json=as_json)


@main.group("data")
def data_group() -> None:
    """Read meeting and conversation records from a running service."""


def _resolved_api_token(token_env: str) -> str:
    return _env_value(token_env, label="API token")


@data_group.command("meetings")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--token-env", default="CHATVOICE_DATA_READ", show_default=True, help="Environment variable containing the API token.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def data_meetings_command(url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """List meeting metadata; read-only text or JSON output."""

    payload = _api_call(list_remote_meetings, url, _resolved_api_token(token_env), timeout=timeout)
    _emit(payload, as_json=as_json)


@data_group.command("meeting")
@click.argument("meeting_id")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--token-env", default="CHATVOICE_DATA_READ", show_default=True, help="Environment variable containing the API token.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def data_meeting_command(meeting_id: str, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Read one meeting; outputs its transcript and summary."""

    payload = _api_call(get_remote_meeting, url, _resolved_api_token(token_env), meeting_id, timeout=timeout)
    _emit(payload, as_json=as_json)


@data_group.command("conversations")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--token-env", default="CHATVOICE_DATA_READ", show_default=True, help="Environment variable containing the API token.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def data_conversations_command(url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """List realtime conversation metadata; read-only output."""

    payload = _api_call(list_remote_conversations, url, _resolved_api_token(token_env), timeout=timeout)
    _emit(payload, as_json=as_json)


@data_group.command("conversation")
@click.argument("conversation_id")
@click.option("--url", default="http://127.0.0.1:18087", show_default=True, help="Base service URL.")
@click.option("--token-env", default="CHATVOICE_DATA_READ", show_default=True, help="Environment variable containing the API token.")
@click.option("--timeout", default=10.0, show_default=True, type=float, help="HTTP timeout in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def data_conversation_command(conversation_id: str, url: str, token_env: str, timeout: float, as_json: bool) -> None:
    """Read one realtime conversation; outputs stored messages."""

    payload = _api_call(get_remote_conversation, url, _resolved_api_token(token_env), conversation_id, timeout=timeout)
    _emit(payload, as_json=as_json)


@data_group.command("dump")
@click.option("--output", "output_path", required=True, type=click.Path(dir_okay=False, path_type=str), help="Destination SQLite backup file.")
@click.option("--overwrite", is_flag=True, help="Overwrite the output file if it already exists.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def data_dump_command(output_path: str, overwrite: bool, as_json: bool) -> None:
    """Dump local ChatVoice data to one consistent SQLite file."""

    try:
        payload = dump_database(output_path, overwrite=overwrite).as_dict()
    except DataBackupError as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(payload, as_json=as_json)


@data_group.command("import")
@click.argument("input_path", type=click.Path(exists=True, dir_okay=False, path_type=str))
@click.option("--yes", is_flag=True, help="Confirm replacing the active local SQLite database file.")
@click.option("--no-backup-current", is_flag=True, help="Do not create a backup of the current database before replacing it.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def data_import_command(input_path: str, yes: bool, no_backup_current: bool, as_json: bool) -> None:
    """Import one SQLite dump as the active local database; stop the service first."""

    if not yes:
        raise click.ClickException("Refusing to replace the active database without --yes. Stop the service first, then retry with --yes.")
    try:
        payload = import_database(input_path, backup_current=not no_backup_current).as_dict()
    except DataBackupError as exc:
        raise click.ClickException(str(exc)) from exc
    _emit(payload, as_json=as_json)


@main.group()
def service() -> None:
    """Plan and inspect ChatVoice service deployment."""


@service.command("plan")
@click.option("--host", default="127.0.0.1", show_default=True, help="Host interface for the generated plan.")
@click.option("--port", default=18087, show_default=True, type=int, help="Service port for the generated plan.")
@click.option("--workers", default=1, show_default=True, type=int, help="Worker count for the generated plan.")
@click.option("--ensure-dirs", is_flag=True, help="Create runtime directories before printing the plan.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
def service_plan_command(host: str, port: int, workers: int, ensure_dirs: bool, as_json: bool) -> None:
    """Render a safe plan; --ensure-dirs creates runtime directories."""

    if ensure_dirs:
        ensure_runtime_dirs()
    _emit(render_service_plan(host=host, port=port, workers=workers), as_json=as_json)


if __name__ == "__main__":
    main()
