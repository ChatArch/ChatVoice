"""Scoped machine and session music generation APIs (/v1/music/* and /api/music/*)."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import contextmanager, suppress
import json
import logging
import math
import re
import threading
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from chatvoice.music_library import ALLOWED_MEDIA_TYPES, MusicError

logger = logging.getLogger(__name__)
MUSIC_SWEEP_SECONDS = 3600
RANGE_HEADER = re.compile(r"bytes=(\d+)-(\d*)\Z")


class MusicLimits:
    """Per-account async music submission and read/write limits."""

    def __init__(self, clock=time.monotonic, *, concurrency: int = 1, per_hour: int = 20):
        self.clock = clock
        self.lock = threading.Lock()
        self.events: dict[tuple[str, str], deque] = {}
        self.concurrency = max(1, min(int(concurrency), 8))
        self.per_hour = max(1, min(int(per_hour), 240))

    @contextmanager
    def admit(self, owner: str, action: str):
        maximum, window = {
            "read": (120, 60),
            "generate": (self.per_hour, 3600),
            "delete": (60, 3600),
        }[action]
        with self.lock:
            now = self.clock()
            for key in list(self.events):
                if not self.events[key] or self.events[key][-1] <= now - 3600:
                    del self.events[key]
            events = self.events.setdefault((owner, action), deque())
            while events and events[0] <= now - window:
                events.popleft()
            if len(events) >= maximum:
                retry = max(1, math.ceil(events[0] + window - now))
                raise HTTPException(429, "music API rate limit exceeded", headers={"Retry-After": str(retry)})
            events.append(now)
        yield


async def _json_body(request: Request, *, limit: int, allowed: set[str], required: set[str]) -> dict:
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
    try:
        for item in value.values():
            if isinstance(item, str):
                item.encode("utf-8")
    except UnicodeError:
        raise HTTPException(400, "invalid text encoding") from None
    return value


def _parse_range(header: str | None) -> tuple[int, int | None] | None:
    if not header:
        return None
    match = RANGE_HEADER.fullmatch(header.strip())
    if not match:
        raise MusicError(416, "range_not_satisfiable", "不支持的音频 Range 请求头。")
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else None
    return start, end


def install_music_routes(
    app,
    *,
    authenticate,
    service_factory,
    library_factory,
    session_auth,
    require_csrf,
    samples_factory=None,
    concurrency: int = 1,
    per_hour: int = 20,
):
    limits = MusicLimits(concurrency=concurrency, per_hour=per_hour)
    app.state.music_limits = limits

    def failure(exc: MusicError):
        headers = {"Cache-Control": "no-store"}
        if exc.status == 429:
            headers["Retry-After"] = "5"
        return JSONResponse(
            {"error": {"code": exc.code, "message": exc.message}},
            status_code=exc.status,
            headers=headers,
        )

    def api_owner(scope: str):
        def _dep(request: Request) -> str:
            row = authenticate(request, scope=scope)
            return str(row["owner_id"])

        return _dep

    def web_owner(request: Request) -> str:
        row = session_auth(request)
        if request.method not in {"GET", "HEAD"}:
            require_csrf(request, row)
        return str(row["user_id"])

    async def sweep():
        try:
            await asyncio.to_thread(library_factory().purge_expired)
        except MusicError:
            logger.warning("Music library cleanup unavailable, will retry on the next sweep")

    async def periodic_cleanup():
        while True:
            await asyncio.sleep(MUSIC_SWEEP_SECONDS)
            await sweep()

    @app.on_event("startup")
    async def start_music_cleanup():
        await sweep()
        app.state.music_cleanup = asyncio.create_task(periodic_cleanup())

    @app.on_event("shutdown")
    async def stop_music_cleanup():
        task = getattr(app.state, "music_cleanup", None)
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        service = service_factory()
        if hasattr(service, "shutdown"):
            await service.shutdown()

    def register(prefix: str, *, read_dep, gen_dep, write_dep):
        @app.get(prefix + "/models")
        async def list_models(owner: str = Depends(read_dep)):
            with limits.admit(owner, "read"):
                try:
                    models = await service_factory().list_models()
                    quota = await asyncio.to_thread(library_factory().quota_summary, owner)
                    return JSONResponse(
                        {"object": "list", "data": models, "quota": quota},
                        headers={"Cache-Control": "no-store"},
                    )
                except MusicError as exc:
                    return failure(exc)

        @app.post(prefix + "/generations")
        async def create_generation(request: Request, owner: str = Depends(gen_dep)):
            with limits.admit(owner, "generate"):
                allowed = {
                    "prompt", "model", "mode", "lyrics", "language",
                    "duration_seconds", "bpm", "format", "title", "seed",
                }
                payload = await _json_body(request, limit=32 * 1024, allowed=allowed, required={"prompt"})
                # Prevent simultaneous active jobs beyond per-account concurrency.
                active_jobs = await asyncio.to_thread(library_factory().list_jobs, owner, limit=10)
                in_flight = sum(1 for item in active_jobs if item["status"] in {"queued", "running"})
                if in_flight >= limits.concurrency:
                    return failure(MusicError(429, "music_busy", "已有正在进行的音乐生成任务，请等待完成后再提交。"))
                fmt = payload.pop("format", "mp3")
                try:
                    job = await service_factory().submit_generation(owner, response_format=fmt, **payload)
                    return JSONResponse(job, status_code=202, headers={"Cache-Control": "no-store"})
                except MusicError as exc:
                    return failure(exc)

        @app.get(prefix + "/generations")
        async def list_generations(owner: str = Depends(read_dep)):
            with limits.admit(owner, "read"):
                try:
                    jobs = await asyncio.to_thread(library_factory().list_jobs, owner)
                    return JSONResponse({"object": "list", "data": jobs}, headers={"Cache-Control": "no-store"})
                except MusicError as exc:
                    return failure(exc)

        @app.get(prefix + "/generations/{job_id}")
        async def get_generation(job_id: str, owner: str = Depends(read_dep)):
            with limits.admit(owner, "read"):
                try:
                    job = await asyncio.to_thread(library_factory().get_job, owner, job_id)
                    return JSONResponse(job, headers={"Cache-Control": "no-store"})
                except MusicError as exc:
                    return failure(exc)

        @app.get(prefix + "/tracks")
        async def list_tracks(owner: str = Depends(read_dep)):
            with limits.admit(owner, "read"):
                try:
                    tracks = await asyncio.to_thread(library_factory().list_tracks, owner)
                    quota = await asyncio.to_thread(library_factory().quota_summary, owner)
                    return JSONResponse(
                        {"object": "list", "data": tracks, "quota": quota},
                        headers={"Cache-Control": "no-store"},
                    )
                except MusicError as exc:
                    return failure(exc)

        @app.get(prefix + "/tracks/{track_id}/audio")
        async def read_track_audio(
            track_id: str,
            request: Request,
            download: bool = False,
            owner: str = Depends(read_dep),
        ):
            with limits.admit(owner, "read"):
                try:
                    byte_range = _parse_range(request.headers.get("range"))
                    start, end = byte_range if byte_range is not None else (0, None)
                    chunk, total, media_type, filename = await asyncio.to_thread(
                        library_factory().read_track, owner, track_id, start=start, end=end
                    )
                except MusicError as exc:
                    return failure(exc)
                ext = ALLOWED_MEDIA_TYPES.get(media_type, "mp3")
                disposition = "attachment" if download else "inline"
                headers = {
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Accept-Ranges": "bytes",
                    "Content-Disposition": f'{disposition}; filename="{track_id}.{ext}"',
                }
                if byte_range is not None:
                    actual_end = start + len(chunk) - 1
                    headers["Content-Range"] = f"bytes {start}-{actual_end}/{total}"
                    return Response(chunk, status_code=206, media_type=media_type, headers=headers)
                return Response(chunk, status_code=200, media_type=media_type, headers=headers)

        @app.delete(prefix + "/tracks/{track_id}")
        async def delete_track(track_id: str, owner: str = Depends(write_dep)):
            with limits.admit(owner, "delete"):
                try:
                    await asyncio.to_thread(library_factory().delete_track, owner, track_id)
                    return JSONResponse({"id": track_id, "deleted": True}, headers={"Cache-Control": "no-store"})
                except MusicError as exc:
                    return failure(exc)

    register(
        "/v1/music",
        read_dep=api_owner("music:read"),
        gen_dep=api_owner("music:generate"),
        write_dep=api_owner("music:write"),
    )
    register(
        "/api/music",
        read_dep=web_owner,
        gen_dep=web_owner,
        write_dep=web_owner,
    )

    @app.get("/api/music/samples")
    async def list_music_samples():
        """Read-only showcase samples installed in the data root (mirrors /api/voice-library)."""
        if samples_factory is None:
            return JSONResponse({"available": False, "items": []}, headers={"Cache-Control": "no-store"})
        items = await asyncio.to_thread(samples_factory().list_samples)
        return JSONResponse(
            {"available": bool(items), "items": items},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/music/samples/{sample_id}/audio")
    async def read_music_sample_audio(sample_id: str, request: Request, download: bool = False):
        if samples_factory is None:
            return failure(MusicError(404, "sample_not_found", "未找到该音乐样例。"))
        try:
            byte_range = _parse_range(request.headers.get("range"))
            start, end = byte_range if byte_range is not None else (0, None)
            chunk, total, media_type, filename = await asyncio.to_thread(
                samples_factory().read_sample, sample_id, start=start, end=end
            )
        except MusicError as exc:
            return failure(exc)
        ext = ALLOWED_MEDIA_TYPES.get(media_type, "mp3")
        disposition = "attachment" if download else "inline"
        headers = {
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'{disposition}; filename="{sample_id}.{ext}"',
        }
        if byte_range is not None:
            actual_end = start + len(chunk) - 1
            headers["Content-Range"] = f"bytes {start}-{actual_end}/{total}"
            return Response(chunk, status_code=206, media_type=media_type, headers=headers)
        return Response(chunk, status_code=200, media_type=media_type, headers=headers)

    return limits


__all__ = ["MusicLimits", "install_music_routes"]
