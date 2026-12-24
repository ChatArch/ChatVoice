"""HTTP client helpers for ChatVoice services.

The CLI intentionally calls these importable functions instead of embedding HTTP
logic in command handlers, so downstream ChatArch tools can reuse the same API.
"""

from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Iterable


class ChatVoiceApiError(RuntimeError):
    """Raised when a ChatVoice service returns an error response."""

    def __init__(self, message: str, *, status_code: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def _decode_json_response(response) -> dict[str, Any]:
    body = response.read(5_000_000)
    if not body:
        return {}
    return json.loads(body.decode("utf-8"))


def _read_error_payload(exc: urllib.error.HTTPError) -> Any:
    try:
        body = exc.read(1_000_000)
        return json.loads(body.decode("utf-8")) if body else None
    except Exception:
        return None


def _error_message(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail
        if detail is not None:
            return json.dumps(detail, ensure_ascii=False)
    return fallback


@dataclass
class ChatVoiceClient:
    """Small urllib-based client for a running ChatVoice service."""

    base_url: str = "http://127.0.0.1:18087"
    timeout: float = 10.0

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        self._cookie_jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cookie_jar))
        self._csrf_token: str | None = None

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        bearer_token: str | None = None,
        csrf: bool = False,
    ) -> dict[str, Any]:
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Accept": "application/json", "User-Agent": "chatvoice-cli/0.1"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        if csrf:
            if not self._csrf_token:
                raise ChatVoiceApiError("login required before CSRF-protected request")
            headers["X-CSRF-Token"] = self._csrf_token
        request = urllib.request.Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return _decode_json_response(response)
        except urllib.error.HTTPError as exc:
            payload = _read_error_payload(exc)
            raise ChatVoiceApiError(_error_message(payload, exc.reason), status_code=exc.code, payload=payload) from exc
        except Exception as exc:
            raise ChatVoiceApiError(str(exc)) from exc

    def login(self, account: str, password: str) -> dict[str, Any]:
        payload = self._request("/api/auth/login", method="POST", payload={"account": account, "password": password})
        csrf_token = payload.get("csrf_token")
        if not isinstance(csrf_token, str) or not csrf_token:
            raise ChatVoiceApiError("login response did not include a CSRF token")
        self._csrf_token = csrf_token
        return payload

    def list_tokens(self) -> dict[str, Any]:
        return self._request("/api/tokens")

    def create_token(
        self,
        *,
        name: str = "cli",
        expires_days: int | None = None,
        scopes: Iterable[str] = (),
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        if expires_days is not None:
            payload["expires_days"] = expires_days
        scope_list = [scope for scope in scopes if scope]
        if scope_list:
            payload["scopes"] = scope_list
        return self._request("/api/tokens", method="POST", payload=payload, csrf=True)

    def revoke_token(self, token_id: str) -> dict[str, Any]:
        return self._request(f"/api/tokens/{urllib.parse.quote(token_id, safe='')}", method="DELETE", csrf=True)

    def list_meetings(self, token: str) -> dict[str, Any]:
        return self._request("/api/data/meetings", bearer_token=token)

    def get_meeting(self, token: str, meeting_id: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(meeting_id, safe="")
        return self._request(f"/api/data/meetings/{quoted}", bearer_token=token)

    def list_conversations(self, token: str) -> dict[str, Any]:
        return self._request("/api/data/conversations", bearer_token=token)

    def get_conversation(self, token: str, conversation_id: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(conversation_id, safe="")
        return self._request(f"/api/data/conversations/{quoted}", bearer_token=token)


def create_remote_token(
    base_url: str,
    account: str,
    password: str,
    name: str,
    expires_days: int | None,
    scopes: Iterable[str] = (),
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    client = ChatVoiceClient(base_url, timeout=timeout)
    client.login(account, password)
    return client.create_token(name=name, expires_days=expires_days, scopes=scopes)


def list_remote_tokens(base_url: str, account: str, password: str, *, timeout: float = 10.0) -> dict[str, Any]:
    client = ChatVoiceClient(base_url, timeout=timeout)
    client.login(account, password)
    return client.list_tokens()


def revoke_remote_token(base_url: str, account: str, password: str, token_id: str, *, timeout: float = 10.0) -> dict[str, Any]:
    client = ChatVoiceClient(base_url, timeout=timeout)
    client.login(account, password)
    return client.revoke_token(token_id)


def list_remote_meetings(base_url: str, token: str, *, timeout: float = 10.0) -> dict[str, Any]:
    return ChatVoiceClient(base_url, timeout=timeout).list_meetings(token)


def get_remote_meeting(base_url: str, token: str, meeting_id: str, *, timeout: float = 10.0) -> dict[str, Any]:
    return ChatVoiceClient(base_url, timeout=timeout).get_meeting(token, meeting_id)


def list_remote_conversations(base_url: str, token: str, *, timeout: float = 10.0) -> dict[str, Any]:
    return ChatVoiceClient(base_url, timeout=timeout).list_conversations(token)


def get_remote_conversation(base_url: str, token: str, conversation_id: str, *, timeout: float = 10.0) -> dict[str, Any]:
    return ChatVoiceClient(base_url, timeout=timeout).get_conversation(token, conversation_id)


def speech_origin(url: str) -> str:
    """Accept only a bare HTTPS origin or a loopback HTTP development server."""
    invalid = ChatVoiceApiError("Use an HTTPS origin without credentials, path or query, or loopback HTTP")
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise invalid from None
    if (not host or port == 0 or parts.username is not None or parts.path not in ("", "/")
            or any(c in url for c in "?#\\%") or any(c.isspace() or ord(c) < 32 for c in url)):
        raise invalid
    if parts.scheme != "https" and not (parts.scheme == "http" and host in {"127.0.0.1", "::1", "localhost"}):
        raise invalid
    return f"{parts.scheme}://{parts.netloc}"


def _speech_request(url: str, token: str, timeout: float, method: str, path: str, *, payload: dict | None = None):
    """One authenticated request. A redirect or failure never replays a paid POST."""
    import http.client
    import math

    parts = urllib.parse.urlsplit(speech_origin(url))
    if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        raise ChatVoiceApiError("Missing or invalid speech API token")
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 3600:
        raise ChatVoiceApiError("Timeout must be positive and at most 3600 seconds")
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    body = None
    limit = 1024 * 1024
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    if path == "/v1/audio/speech":
        headers["Accept"] = "audio/wav, audio/mpeg"
        limit = 16 * 1024 * 1024
    expected_status = 201 if (method, path) == ("POST", "/v1/voices") else 200
    conn = connection(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        with conn.getresponse() as response:
            if response.status != expected_status:
                raise ChatVoiceApiError("Speech request rejected. Check the origin, token scopes and model.",
                                        status_code=response.status)
            raw = response.read(limit + 1)
            expected = response.getheader("Content-Length")
            if not raw or len(raw) > limit or (expected is not None and str(len(raw)) != expected):
                raise ChatVoiceApiError("Empty, incomplete or oversized speech response")
            mime = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            metadata = {key: response.getheader(header) for key, header in (
                ("model", "X-TTS-Model"), ("provider", "X-TTS-Provider"),
                ("voice", "X-TTS-Voice"), ("audio_id", "X-Audio-Id"),
            ) if response.getheader(header)}
            if token.encode() in raw or any(token in value or not value.isprintable() for value in metadata.values()):
                raise ChatVoiceApiError("Unsafe speech response")
            return mime, raw, metadata
    except (OSError, ValueError, http.client.HTTPException):
        raise ChatVoiceApiError("Speech connection failed. Check task status before submitting again.") from None
    finally:
        conn.close()


def list_remote_voices(base_url: str, token: str, *, timeout: float = 10.0) -> dict:
    mime, raw, _ = _speech_request(base_url, token, timeout, "GET", "/v1/voices")
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise ChatVoiceApiError("Invalid voice list") from None
    rows = result.get("data") if isinstance(result, dict) else None
    if (mime != "application/json" or not isinstance(rows, list)
            or not all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in rows)
            or token in json.dumps(rows, ensure_ascii=False)):
        raise ChatVoiceApiError("Invalid voice list")
    return {"object": "list", "data": rows}


def _voice_result(mime: str, raw: bytes, token: str, *, deleted_id: str | None = None) -> dict:
    from chatvoice.speech_service import CUSTOM_ID

    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise ChatVoiceApiError("Invalid voice response") from None
    key = result.get("id") if isinstance(result, dict) else None
    if mime != "application/json" or not isinstance(key, str) or not CUSTOM_ID.fullmatch(key) or token in key:
        raise ChatVoiceApiError("Invalid voice response")
    if deleted_id is not None:
        if key != deleted_id or result.get("deleted") is not True:
            raise ChatVoiceApiError("Voice deletion could not be verified")
        return {"id": key, "deleted": True}
    return {"id": key}


def register_remote_voice(base_url: str, token: str, payload: dict, *, timeout: float = 30.0) -> dict:
    """Register an authorized reference once. Only return the stable voice ID."""
    if payload.get("consent") is not True:
        raise ChatVoiceApiError("Explicit consent is required")
    mime, raw, _ = _speech_request(base_url, token, timeout, "POST", "/v1/voices", payload=payload)
    return _voice_result(mime, raw, token)


def delete_remote_voice(base_url: str, token: str, voice_id: str, *, timeout: float = 10.0) -> dict:
    from chatvoice.speech_service import CUSTOM_ID

    if not isinstance(voice_id, str) or not CUSTOM_ID.fullmatch(voice_id):
        raise ChatVoiceApiError("Invalid personal voice ID")
    mime, raw, _ = _speech_request(base_url, token, timeout, "DELETE", "/v1/voices/" + voice_id)
    return _voice_result(mime, raw, token, deleted_id=voice_id)


def generate_remote_speech(base_url: str, token: str, payload: dict, *, timeout: float = 180.0) -> tuple[bytes, dict]:
    """Submit a single synthesis request and return validated audio and selected headers."""
    mime, raw, metadata = _speech_request(base_url, token, timeout, "POST", "/v1/audio/speech", payload=payload)
    if payload["response_format"] == "wav":
        valid = mime == "audio/wav" and raw.startswith(b"RIFF") and raw[8:12] == b"WAVE"
    else:
        valid = mime == "audio/mpeg" and (raw.startswith(b"ID3") or (len(raw) > 1 and raw[0] == 255 and raw[1] & 224 == 224))
    if not valid:
        raise ChatVoiceApiError("The speech response does not match the requested audio format")
    return raw, metadata


def _music_request(
    url: str,
    token: str,
    timeout: float,
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    binary: bool = False,
    expected_statuses: tuple[int, ...] = (200,),
):
    """One authenticated music API call without redirects or retry replays."""
    import http.client
    import math

    parts = urllib.parse.urlsplit(speech_origin(url))
    if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        raise ChatVoiceApiError("Missing or invalid music API token")
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 3600:
        raise ChatVoiceApiError("Timeout must be positive and at most 3600 seconds")
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    headers = {"Authorization": f"Bearer {token}", "Accept": "audio/mpeg, audio/wav, audio/flac" if binary else "application/json"}
    body = None
    limit = 64 * 1024 * 1024 if binary else 2 * 1024 * 1024
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    conn = connection(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        with conn.getresponse() as response:
            if response.status not in expected_statuses:
                raise ChatVoiceApiError(
                    "Music request rejected. Check the origin, token scopes, model and service status.",
                    status_code=response.status,
                )
            raw = response.read(limit + 1)
            if not raw or len(raw) > limit:
                raise ChatVoiceApiError("Empty or oversized music response")
            if token.encode() in raw:
                raise ChatVoiceApiError("Unsafe music response")
            mime = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            return mime, raw
    except (OSError, ValueError, http.client.HTTPException):
        raise ChatVoiceApiError("Music connection failed. Check job status before submitting again.") from None
    finally:
        conn.close()


def list_remote_music_models(base_url: str, token: str, *, timeout: float = 15.0) -> dict:
    mime, raw = _music_request(base_url, token, timeout, "GET", "/v1/music/models")
    if mime != "application/json":
        raise ChatVoiceApiError("Invalid music models response")
    return json.loads(raw)


def submit_remote_music(base_url: str, token: str, payload: dict, *, timeout: float = 30.0) -> dict:
    mime, raw = _music_request(
        base_url, token, timeout, "POST", "/v1/music/generations", payload=payload, expected_statuses=(202, 200)
    )
    if mime != "application/json":
        raise ChatVoiceApiError("Invalid music generation response")
    return json.loads(raw)


def get_remote_music_job(base_url: str, token: str, job_id: str, *, timeout: float = 15.0) -> dict:
    from chatvoice.music_library import JOB_ID

    if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
        raise ChatVoiceApiError("Invalid music job ID")
    mime, raw = _music_request(base_url, token, timeout, "GET", "/v1/music/generations/" + job_id)
    if mime != "application/json":
        raise ChatVoiceApiError("Invalid music job response")
    return json.loads(raw)


def list_remote_music_tracks(base_url: str, token: str, *, timeout: float = 15.0) -> dict:
    mime, raw = _music_request(base_url, token, timeout, "GET", "/v1/music/tracks")
    if mime != "application/json":
        raise ChatVoiceApiError("Invalid music track list")
    return json.loads(raw)


def download_remote_music_track(base_url: str, token: str, track_id: str, *, timeout: float = 120.0) -> tuple[bytes, str]:
    from chatvoice.music_library import TRACK_ID

    if not isinstance(track_id, str) or not TRACK_ID.fullmatch(track_id):
        raise ChatVoiceApiError("Invalid music track ID")
    mime, raw = _music_request(
        base_url, token, timeout, "GET", f"/v1/music/tracks/{track_id}/audio?download=1", binary=True
    )
    return raw, mime


def delete_remote_music_track(base_url: str, token: str, track_id: str, *, timeout: float = 15.0) -> dict:
    from chatvoice.music_library import TRACK_ID

    if not isinstance(track_id, str) or not TRACK_ID.fullmatch(track_id):
        raise ChatVoiceApiError("Invalid music track ID")
    mime, raw = _music_request(base_url, token, timeout, "DELETE", "/v1/music/tracks/" + track_id)
    if mime != "application/json":
        raise ChatVoiceApiError("Invalid music delete response")
    return json.loads(raw)


__all__ = [
    "speech_origin",
    "generate_remote_speech",
    "list_remote_voices",
    "register_remote_voice",
    "delete_remote_voice",
    "list_remote_music_models",
    "submit_remote_music",
    "get_remote_music_job",
    "list_remote_music_tracks",
    "download_remote_music_track",
    "delete_remote_music_track",
    "ChatVoiceApiError",
    "ChatVoiceClient",
    "create_remote_token",
    "get_remote_conversation",
    "get_remote_meeting",
    "list_remote_conversations",
    "list_remote_meetings",
    "list_remote_tokens",
    "revoke_remote_token",
]
