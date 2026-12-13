"""Scoped machine API; authenticate before reading private audio or text bodies."""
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
from chatvoice.speech_service import SpeechError

logger = logging.getLogger(__name__)
LIBRARY_SWEEP_SECONDS = 3600


class SpeechLimits:
    """Per-account limits shared by all of that account's tokens in this worker.

    Production uses one worker. Multiple workers require a shared limiter.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.events: dict[tuple[str, str], deque] = {}
        self.active: set[str] = set()

    @contextmanager
    def admit(self, owner: str, action: str):
        maximum, window = {"read": (60, 60), "speech": (6, 60), "create": (6, 3600), "delete": (30, 3600)}[action]
        exclusive = action in {"speech", "create"}
        with self.lock:
            now = self.clock()
            for key in list(self.events):
                if not self.events[key] or self.events[key][-1] <= now - 3600:
                    del self.events[key]
            events = self.events.setdefault((owner, action), deque())
            while events and events[0] <= now - window:
                events.popleft()
            if exclusive and owner in self.active:
                raise HTTPException(429, "another voice operation is in progress", headers={"Retry-After": "2"})
            if len(events) >= maximum:
                retry = max(1, math.ceil(events[0] + window - now))
                raise HTTPException(429, "voice API rate limit exceeded", headers={"Retry-After": str(retry)})
            events.append(now)
            if exclusive:
                self.active.add(owner)
        try:
            yield
        finally:
            if exclusive:
                with self.lock:
                    self.active.discard(owner)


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
    try:
        value = json.loads(body)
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
    return value


def install_speech_routes(app, *, authenticate, service_factory, library_factory, session_auth, require_csrf):
    limits = SpeechLimits()
    app.state.speech_limits = limits

    def actor(request, scope):
        row = authenticate(request, scope=scope)
        return str(row["owner_id"]), row["account_role"] in {"owner", "admin"}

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

    def web_owner(request: Request):
        row = session_auth(request)
        if request.method == "DELETE":
            require_csrf(request, row)
        return str(row["user_id"])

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

    @app.post("/v1/voices")
    async def create_voice(request: Request):
        owner, _ = actor(request, "voices:write")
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
    async def delete_voice(voice_id: str, request: Request):
        owner, _ = actor(request, "voices:write")
        with limits.admit(owner, "delete"):
            try:
                await service_factory().delete_voice(owner, voice_id)
                audit("voice.delete", owner, voice_id)
                return JSONResponse({"id": voice_id, "deleted": True}, headers={"Cache-Control": "no-store"})
            except SpeechError as exc:
                return failure(exc)

    @app.post("/v1/audio/speech")
    async def speech(request: Request):
        owner, rex_allowed = actor(request, "speech:generate")
        with limits.admit(owner, "speech"):
            value = await _body(request, limit=32 * 1024, allowed={"input", "voice", "model", "response_format", "save"}, required={"input"})
            save = value.pop("save", False)
            headers = {}
            try:
                if save:
                    actor(request, "audio:write")
                    library = library_factory()
                    await asyncio.to_thread(library.check_quota, owner)
                audio = await service_factory().synthesize(owner, allow_builtin_rex=rex_allowed, **value)
                if save:
                    # A long-running synthesis may outlive a token or its account.
                    actor(request, "audio:write")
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
