"""Scoped machine and session speech APIs. Authenticate before reading private input."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import contextmanager, suppress
import json
import logging
import math
import threading
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from chatvoice.audio_library import audit
from chatvoice.speech_service import CUSTOM_ID, SpeechError

logger = logging.getLogger(__name__)
LIBRARY_SWEEP_SECONDS = 3600


SPEECH_LIMIT_KEYS = {"concurrency", "per_minute"}
MAX_SPEECH_CONCURRENCY = 16
MAX_SPEECH_PER_MINUTE = 600


def _limit_int(value, name: str, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if isinstance(value, str):
        value = value.strip()
        if not value.isascii() or not value.isdigit():
            raise ValueError(f"{name} must be an integer")
        value = int(value)
    if not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return value


def parse_speech_limits(concurrency="1", per_minute="6", accounts="") -> dict:
    """Validate speech limit settings; raise ValueError on any bad value.

    ``accounts`` is empty or a JSON object keyed by account name, for example
    ``{"alice": {"concurrency": 4, "per_minute": 30}}``. A missing key keeps the
    default for that account.
    """
    default = (_limit_int(concurrency, "speech concurrency", MAX_SPEECH_CONCURRENCY),
               _limit_int(per_minute, "speech per-minute limit", MAX_SPEECH_PER_MINUTE))
    overrides = {}
    raw = accounts.strip() if isinstance(accounts, str) else accounts
    if raw:
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            raise ValueError("speech account limits must be a JSON object") from None
        if not isinstance(value, dict):
            raise ValueError("speech account limits must be a JSON object")
        for account, item in value.items():
            if not isinstance(account, str) or not account.strip() or not isinstance(item, dict) or not item:
                raise ValueError("each speech account limit needs an account name and an object")
            if set(item) - SPEECH_LIMIT_KEYS:
                raise ValueError(f"unsupported speech limit keys for {account}")
            overrides[account] = (
                _limit_int(item.get("concurrency", default[0]), f"{account} concurrency", MAX_SPEECH_CONCURRENCY),
                _limit_int(item.get("per_minute", default[1]), f"{account} per-minute limit", MAX_SPEECH_PER_MINUTE),
            )
    return {"speech_concurrency": default[0], "speech_per_minute": default[1], "account_limits": overrides}


class SpeechLimits:
    """Per-account limits shared by all of that account's tokens in this worker.

    Production uses one worker. Multiple workers require a shared limiter.
    Speech defaults to one request in flight and six per minute per account;
    ``account_limits`` maps an account name to its own ``(concurrency, per_minute)``.
    A voice registration never overlaps another registration or a synthesis of
    the same account.
    """

    def __init__(self, clock=time.monotonic, *, speech_concurrency: int = 1, speech_per_minute: int = 6,
                 account_limits: dict[str, tuple[int, int]] | None = None):
        self.clock = clock
        self.lock = threading.Lock()
        self.events: dict[tuple[str, str], deque] = {}
        self.active: dict[str, int] = {}
        self.creating: set[str] = set()
        self.speech_default = (speech_concurrency, speech_per_minute)
        self.account_limits = dict(account_limits or {})

    def speech_limit(self, account: str | None) -> tuple[int, int]:
        return self.account_limits.get(account, self.speech_default) if account else self.speech_default

    @contextmanager
    def admit(self, owner: str, action: str, account: str | None = None):
        concurrency = 1
        if action == "speech":
            concurrency, maximum = self.speech_limit(account)
            window = 60
        else:
            maximum, window = {"read": (60, 60), "create": (6, 3600), "delete": (30, 3600)}[action]
        exclusive = action in {"speech", "create"}
        with self.lock:
            now = self.clock()
            for key in list(self.events):
                if not self.events[key] or self.events[key][-1] <= now - 3600:
                    del self.events[key]
            events = self.events.setdefault((owner, action), deque())
            while events and events[0] <= now - window:
                events.popleft()
            running = self.active.get(owner, 0)
            if exclusive and (owner in self.creating or running >= concurrency or (action == "create" and running)):
                raise HTTPException(429, "another voice operation is in progress", headers={"Retry-After": "2"})
            if len(events) >= maximum:
                retry = max(1, math.ceil(events[0] + window - now))
                raise HTTPException(429, "voice API rate limit exceeded", headers={"Retry-After": str(retry)})
            events.append(now)
            if exclusive:
                self.active[owner] = running + 1
                if action == "create":
                    self.creating.add(owner)
        try:
            yield
        finally:
            if exclusive:
                with self.lock:
                    left = self.active.get(owner, 1) - 1
                    if left > 0:
                        self.active[owner] = left
                    else:
                        self.active.pop(owner, None)
                    if action == "create":
                        self.creating.discard(owner)


async def _body(request: Request, *, limit: int, allowed: set[str], required: set[str]) -> dict:
    length = request.headers.get("content-length")
    if length is not None:
        if len(length) > 20 or not length.isascii() or not length.isdigit():
            raise HTTPException(400, "invalid content length")
        if int(length) > limit:
            raise HTTPException(413, "request too large")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "application/json is required")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "request too large")
        body.extend(chunk)
    def unique_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    try:
        value = json.loads(body, object_pairs_hook=unique_fields)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(400, "invalid JSON") from None
    if not isinstance(value, dict) or not required.issubset(value) or set(value) - allowed:
        raise HTTPException(400, "missing or unsupported fields")
    if "consent" in required and value.get("consent") is not True:
        raise HTTPException(400, "explicit voice owner consent is required")
    if "save" in value and not isinstance(value["save"], bool):
        raise HTTPException(400, "save must be a boolean")
    if any(not isinstance(item, str) for key, item in value.items() if key not in {"consent", "save"}):
        raise HTTPException(400, "fields must be strings")
    # JSON escapes can represent lone surrogates, which cannot be persisted or sent as UTF-8.
    try:
        for key, item in value.items():
            if key not in {"consent", "save", "reference_audio_base64"}:
                item.encode("utf-8")
    except UnicodeError:
        raise HTTPException(400, "invalid text encoding") from None
    return value


def install_speech_routes(app, *, authenticate, service_factory, library_factory, session_auth, require_csrf,
                          speech_concurrency: int = 1, speech_per_minute: int = 6,
                          account_limits: dict[str, tuple[int, int]] | None = None):
    limits = SpeechLimits(speech_concurrency=speech_concurrency, speech_per_minute=speech_per_minute,
                          account_limits=account_limits)
    app.state.speech_limits = limits

    def actor_row(request, scope):
        row = authenticate(request, scope=scope)
        account = row["account"] if "account" in row.keys() else None
        return str(row["owner_id"]), row["account_role"] in {"owner", "admin"}, account

    def actor(request, scope):
        return actor_row(request, scope)[:2]

    def failure(exc: SpeechError):
        headers = {"Cache-Control": "no-store"}
        if exc.status == 429:
            headers["Retry-After"] = "2"
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status, headers=headers)

    async def sweep():
        try:
            await asyncio.to_thread(library_factory().purge_expired)
        except SpeechError:
            logger.warning("Audio library cleanup unavailable, will retry on the next sweep")

    async def periodic_cleanup():
        while True:
            await asyncio.sleep(LIBRARY_SWEEP_SECONDS)
            await sweep()

    @app.on_event("startup")
    async def start_audio_cleanup():
        await sweep()
        app.state.audio_cleanup = asyncio.create_task(periodic_cleanup())

    @app.on_event("shutdown")
    async def stop_audio_cleanup():
        task = getattr(app.state, "audio_cleanup", None)
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def api_owner(request: Request):
        return actor(request, "audio:write" if request.method == "DELETE" else "audio:read")[0]

    def web_session(request: Request):
        row = session_auth(request)
        if request.method != "GET":
            require_csrf(request, row)
        return row

    def web_owner(request: Request):
        return str(web_session(request)["user_id"])

    def register_library(prefix, owner_for_request):
        @app.get(prefix)
        def list_audio(owner: str = Depends(owner_for_request)):
            with limits.admit(owner, "read"):
                try:
                    data = library_factory().items(owner)
                    return JSONResponse({"object": "list", "data": data}, headers={"Cache-Control": "no-store"})
                except SpeechError as exc:
                    return failure(exc)

        @app.get(prefix + "/{audio_id}")
        def read_audio(audio_id: str, owner: str = Depends(owner_for_request)):
            with limits.admit(owner, "read"):
                try:
                    data, media_type = library_factory().read(owner, audio_id)
                except SpeechError as exc:
                    return failure(exc)
                extension = "wav" if media_type == "audio/wav" else "mp3"
                return Response(data, media_type=media_type, headers={
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": f'inline; filename="{audio_id}.{extension}"',
                })

        @app.delete(prefix + "/{audio_id}")
        def delete_audio(audio_id: str, owner: str = Depends(owner_for_request)):
            with limits.admit(owner, "delete"):
                try:
                    library_factory().delete(owner, audio_id)
                    return JSONResponse({"id": audio_id, "deleted": True}, headers={"Cache-Control": "no-store"})
                except SpeechError as exc:
                    return failure(exc)

    register_library("/v1/audio", api_owner)
    register_library("/api/audio-library", web_owner)

    @app.get("/v1/voices")
    async def list_voices(request: Request):
        owner, rex_allowed = actor(request, "voices:read")
        with limits.admit(owner, "read"):
            try:
                voices = await service_factory().list_voices(owner, allow_builtin_rex=rex_allowed)
                return JSONResponse({"object": "list", "data": voices}, headers={"Cache-Control": "no-store"})
            except SpeechError as exc:
                return failure(exc)

    @app.get("/api/my-voices")
    def personal_voices(owner: str = Depends(web_owner)):
        with limits.admit(owner, "read"):
            try:
                result = service_factory().personal_voices(owner)
                return JSONResponse(result, headers={"Cache-Control": "no-store"})
            except SpeechError as exc:
                return failure(exc)

    @app.get("/api/my-voices/{voice_id}/reference")
    def personal_reference(voice_id: str, owner: str = Depends(web_owner)):
        with limits.admit(owner, "read"):
            try:
                data = service_factory().personal_reference(owner, voice_id)
            except SpeechError as exc:
                return failure(exc)
            audit("voice.preview", owner, voice_id)
            return Response(data, media_type="audio/wav", headers={
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Disposition": 'inline; filename="reference.wav"',
            })

    def api_voice_writer(request: Request):
        return actor(request, "voices:write")[0]

    @app.post("/v1/voices")
    async def create_voice(request: Request, owner: str = Depends(api_voice_writer)):
        return await register_reference(request, owner)

    @app.post("/api/my-voices")
    async def create_personal_voice(request: Request, owner: str = Depends(web_owner)):
        return await register_reference(request, owner)

    async def register_reference(request: Request, owner: str):
        with limits.admit(owner, "create"):
            fields = {"name", "reference_audio_base64", "prompt_text", "model", "consent"}
            value = await _body(request, limit=6 * 1024 * 1024, allowed=fields, required=fields - {"model"})
            try:
                voice = await service_factory().create_voice(owner, **value)
                audit("voice.register", owner, voice["id"])
                return JSONResponse(voice, status_code=201, headers={"Cache-Control": "no-store"})
            except SpeechError as exc:
                return failure(exc)

    @app.delete("/v1/voices/{voice_id}")
    async def delete_voice(voice_id: str, owner: str = Depends(api_voice_writer)):
        return await remove_reference(voice_id, owner)

    @app.delete("/api/my-voices/{voice_id}")
    async def delete_personal_voice(voice_id: str, owner: str = Depends(web_owner)):
        return await remove_reference(voice_id, owner)

    async def remove_reference(voice_id: str, owner: str):
        with limits.admit(owner, "delete"):
            try:
                await service_factory().delete_voice(owner, voice_id)
                audit("voice.delete", owner, voice_id)
                return JSONResponse({"id": voice_id, "deleted": True}, headers={"Cache-Control": "no-store"})
            except SpeechError as exc:
                return failure(exc)

    @app.post("/v1/audio/speech")
    async def speech(request: Request):
        owner, rex_allowed, account = actor_row(request, "speech:generate")
        return await synthesize(request, owner, account, rex_allowed=rex_allowed, personal=False)

    @app.post("/api/my-voices/speech")
    async def personal_speech(request: Request):
        row = web_session(request)
        return await synthesize(request, str(row["user_id"]), row["account"], rex_allowed=False, personal=True)

    async def synthesize(request, owner, account, *, rex_allowed, personal):
        with limits.admit(owner, "speech", account):
            fields = {"input", "voice", "model", "response_format", "save", "language"}
            value = await _body(request, limit=32 * 1024, allowed=fields,
                                required={"input", "voice"} if personal else {"input"})
            if personal and not CUSTOM_ID.fullmatch(value["voice"]):
                raise HTTPException(404, "未找到可用的个人音色。")
            save = value.pop("save", False)
            headers = {}
            try:
                if save:
                    if not personal:
                        actor(request, "audio:write")
                    library = library_factory()
                    await asyncio.to_thread(library.check_quota, owner)
                audio = await service_factory().synthesize(owner, allow_builtin_rex=rex_allowed, **value)
                if save:
                    # A long-running synthesis may outlive a token or browser session.
                    current = web_owner(request) if personal else actor(request, "audio:write")[0]
                    if current != owner:
                        raise HTTPException(403, "账号已变更，请重新生成。")
                    item = await asyncio.to_thread(library.save, owner, audio)
                    headers["X-Audio-Id"] = item["id"]
            except SpeechError as exc:
                return failure(exc)
            return Response(audio.data, media_type=audio.media_type, headers={
                **headers,
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "X-TTS-Provider": audio.provider, "X-TTS-Model": audio.model, "X-TTS-Voice": audio.voice,
            })

    return limits
