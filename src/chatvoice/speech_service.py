"""Private voice registry and bounded synthesis; authentication belongs to the router.

Only server-selected lab providers and explicitly authorized references are sent upstream.
This module never reads credentials from the environment or accepts reference URLs.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import uuid
from urllib.parse import urlsplit
import wave

from .clone_lab import forward_headers, parse_upstream


MAX_REFERENCE_BYTES = 4 * 1024 * 1024
MAX_AUDIO_BYTES = 16 * 1024 * 1024
MAX_RESPONSE_BYTES = 24 * 1024 * 1024
MAX_AUDIO_SECONDS = 300
CUSTOM_ID = re.compile(r"usr-[0-9a-f]{32}\Z")
QWEN_LANGUAGES = ("auto", "zh", "ja", "en", "ko", "de", "fr", "ru", "pt", "es", "it")
MODELS = {
    "qwen3-tts": ("qwen3-tts-self", "Qwen3-TTS-12Hz-1.7B-Base"),
    "cosyvoice3": ("cosyvoice-self", "Fun-CosyVoice3-0.5B-2512"),
}
MODEL_ALIASES = {alias: model for model, (provider, checkpoint) in MODELS.items()
                 for alias in (model, provider, checkpoint)}
MODEL_ALIASES["Qwen/Qwen3-TTS-12Hz-1.7B-Base"] = "qwen3-tts"
MODEL_ALIASES["cosyvoice"] = "cosyvoice3"
BUILTINS = (
    {"id": "rex-qr-07", "name": "Rex QR07", "model": "qwen3-tts", "default": True},
    {"id": "rex-qr-07", "name": "Rex QR07 · CosyVoice", "model": "cosyvoice3", "default": False, "reference": True},
    {"id": "rex-qr-06", "name": "Rex QR06", "model": "qwen3-tts", "default": False},
    {"id": "rex-magic-02", "name": "Rex · CosyVoice", "model": "cosyvoice3", "default": False},
)


class SpeechError(Exception):
    """A public, sanitized API failure. Never include an upstream body in message."""

    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


@dataclass(frozen=True)
class SpeechAudio:
    data: bytes
    media_type: str
    model: str
    voice: str
    provider: str = ""


def _invalid(message: str) -> SpeechError:
    return SpeechError(400, "invalid_request", message)


def _storage_error() -> SpeechError:
    return SpeechError(503, "voice_storage_unavailable", "音色存储暂不可用。")


def _private_directory(path: Path) -> None:
    """Reject symlink components, including pre-existing operator-supplied roots."""
    if not path.is_absolute():
        raise ValueError("speech store_root must be absolute")
    for parent in reversed((path, *path.parents)):
        if parent.exists() or parent.is_symlink():
            mode = parent.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise _storage_error()
        else:
            parent.mkdir(mode=0o700)
    path.chmod(0o700)


def _read_private(path: Path, limit: int) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise _storage_error()
        data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise _storage_error()
        return data


def _write_private(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _wav_info(data: bytes, *, reference: bool = False) -> tuple[float, int, int]:
    """Walk the entire RIFF file and require complete, non-silent PCM16 samples."""
    maximum = MAX_REFERENCE_BYTES if reference else MAX_AUDIO_BYTES
    minimum_seconds, maximum_seconds = (3, 30) if reference else (0.05, MAX_AUDIO_SECONDS)
    try:
        if (not isinstance(data, bytes) or not 44 <= len(data) <= maximum or data[:4] != b"RIFF"
                or data[8:12] != b"WAVE" or int.from_bytes(data[4:8], "little") + 8 != len(data)):
            raise ValueError
        offset, chunks = 12, {}
        while offset < len(data):
            if offset + 8 > len(data):
                raise ValueError
            kind, size = data[offset:offset + 4], int.from_bytes(data[offset + 4:offset + 8], "little")
            end = offset + 8 + size
            if end > len(data) or (kind in {b"fmt ", b"data"} and kind in chunks):
                raise ValueError
            chunks[kind] = size
            offset = end + (size % 2)
        if offset != len(data) or b"fmt " not in chunks or b"data" not in chunks:
            raise ValueError
        with wave.open(io.BytesIO(data), "rb") as audio:
            channels, rate, frames = audio.getnchannels(), audio.getframerate(), audio.getnframes()
            if (audio.getcomptype() != "NONE" or audio.getsampwidth() != 2 or channels not in {1, 2}
                    or not 16000 <= rate <= 48000 or chunks[b"data"] != frames * channels * 2
                    or not minimum_seconds <= frames / rate <= maximum_seconds):
                raise ValueError
            pcm = audio.readframes(frames)
            if len(pcm) != frames * channels * 2 or not any(abs(sample[0]) > 32 for sample in struct.iter_unpack("<h", pcm)):
                raise ValueError
            return frames / rate, rate, channels
    except (ValueError, EOFError, wave.Error, struct.error, ZeroDivisionError):
        if reference:
            raise _invalid("参考音须为完整的 3–30 秒 PCM16 WAV，单/双声道、16–48 kHz，且不超过 4 MiB。") from None
        raise SpeechError(502, "invalid_audio", "语音服务未返回完整、有效的音频。") from None


def validate_reference(name: str, prompt: str, audio: bytes) -> None:
    """Use identical file and metadata checks for offline CLI previews and registration."""
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or any(ord(c) < 32 for c in name):
        raise _invalid("音色名称须为 1–80 字符。")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 500:
        raise _invalid("参考逐字稿须为 1–500 字符。")
    _wav_info(audio, reference=True)


def _check_language(language: str | None) -> None:
    if language is not None and language not in QWEN_LANGUAGES:
        raise _invalid("language 必须是以下语种代码之一：" + ", ".join(QWEN_LANGUAGES))


class SpeechService:
    def __init__(self, lab_url: str, store_root: Path, *, lab_origin: str | None = None,
                 cloud_adapter: Callable[[str, str, str], Awaitable[SpeechAudio]] | None = None,
                 cloud_voices: Sequence[dict] = (), max_voices_per_owner: int = 8,
                 max_owner_bytes: int = 32 * 1024 * 1024, ffmpeg_binary: str = "ffmpeg"):
        self.lab_url = parse_upstream(lab_url)
        self.lab_origin = lab_origin
        if self.lab_url:
            parsed = urlsplit(self.lab_url)
            if parsed.fragment or parsed.password or not parsed.port or not 1 <= parsed.port <= 65535:
                raise ValueError("speech lab URL must be a loopback origin with an explicit port")
            origin = urlsplit(lab_origin or "")
            if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
                    or origin.path not in {"", "/"} or origin.query or origin.fragment):
                raise ValueError("speech lab_origin must be an HTTPS origin")
            self.lab_origin = (lab_origin or "").rstrip("/")
        self.root = Path(store_root)
        _private_directory(self.root)
        self.runtime = self.root / "runtime"
        _private_directory(self.runtime)
        if not 1 <= max_voices_per_owner <= 64 or not MAX_REFERENCE_BYTES <= max_owner_bytes <= 256 * 1024 * 1024:
            raise ValueError("invalid per-owner voice quota")
        self.max_voices, self.max_owner_bytes = max_voices_per_owner, max_owner_bytes
        self.cloud_adapter, self.ffmpeg_binary = cloud_adapter, ffmpeg_binary
        self.cloud_voices = {}
        for item in cloud_voices:
            voice_id, name = item.get("id"), item.get("name") or item.get("label")
            if (not isinstance(voice_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", voice_id)
                    or voice_id in self.cloud_voices or CUSTOM_ID.fullmatch(voice_id)
                    or any(row["id"] == voice_id for row in BUILTINS)
                    or not isinstance(name, str) or not name.strip() or len(name) > 100):
                raise ValueError("invalid configured cloud voice")
            self.cloud_voices[voice_id] = {"id": voice_id, "name": name, "model": "yunzhou", "default": False}

    @contextmanager
    def _locked(self):
        import fcntl

        _private_directory(self.root)
        descriptor = os.open(self.root / ".storage.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise _storage_error()
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def _owner(self, owner_id: str) -> tuple[Path, str]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise _invalid("缺少有效的音色所有者。")
        owner_hash = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        directory = self.root / "owners" / owner_hash
        _private_directory(directory)
        return directory, owner_hash

    def _record(self, directory: Path, voice_id: str, owner_hash: str) -> dict:
        if not CUSTOM_ID.fullmatch(voice_id):
            raise SpeechError(404, "voice_not_found", "未找到可用音色。")
        target = directory / voice_id
        if not target.exists() and not target.is_symlink():
            raise SpeechError(404, "voice_not_found", "未找到可用音色。")
        if target.is_symlink() or not target.is_dir():
            raise _storage_error()
        try:
            record = json.loads(_read_private(target / "metadata.json", 8192))
            if (not isinstance(record, dict) or record.get("id") != voice_id or record.get("owner_hash") != owner_hash
                    or record.get("model") != "qwen3-tts" or not isinstance(record.get("name"), str)
                    or not 1 <= len(record["name"]) <= 80 or not isinstance(record.get("prompt_text"), str)
                    or not 1 <= len(record["prompt_text"]) <= 500 or not isinstance(record.get("audio_bytes"), int)
                    or not isinstance(record.get("created_at", ""), str)
                    or not 1 <= record["audio_bytes"] <= MAX_REFERENCE_BYTES
                    or not re.fullmatch(r"[0-9a-f]{64}", record.get("sha256", ""))):
                raise _storage_error()
            return record
        except (OSError, ValueError, TypeError):
            raise _storage_error() from None

    @staticmethod
    def _public(record: dict, kind: str, available: bool) -> dict:
        result = {key: record[key] for key in ("id", "name", "model")}
        maximum = 800 if record["model"] == "yunzhou" else 1000
        result.update(kind=kind, default=bool(record.get("default")), formats=["wav", "mp3"],
                      available=available, verification="configured" if available else "unavailable",
                      default_model=record["model"], models=[record["model"]], max_input_characters=maximum,
                      model_limits={record["model"]: {"max_input_characters": maximum, "available": available}})
        return result

    async def _request_lab(self, route: str, payload: dict | None = None, *, binary: bool = False) -> dict | bytes:
        if not self.lab_url:
            raise SpeechError(503, "model_unavailable", "自建语音服务未配置。")
        import aiohttp

        headers = forward_headers({"content-type": "application/json"}, self.lab_origin or "")
        limit = MAX_REFERENCE_BYTES if binary else 1024 * 1024 if payload is None else MAX_RESPONSE_BYTES
        timeout = aiohttp.ClientTimeout(total=8 if payload is None else 160, connect=5, sock_read=155)
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False, auto_decompress=False) as session:
                async with session.request("GET" if payload is None else "POST", self.lab_url + route,
                                           headers=headers, json=payload, allow_redirects=False) as response:
                    if response.headers.get("Content-Encoding", "identity") != "identity":
                        raise SpeechError(502, "upstream_error", "语音服务响应格式无效。")
                    if response.content_length is not None and response.content_length > limit:
                        raise SpeechError(502, "upstream_too_large", "语音服务响应过大。")
                    result = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        result.extend(chunk)
                        if len(result) > limit:
                            raise SpeechError(502, "upstream_too_large", "语音服务响应过大。")
                    status = response.status
            if status >= 400 or status < 200 or status >= 300:
                # Lab historically flattens bridge failures into 400; preserve only
                # recognized status markers, never forward private upstream text.
                marker = bytes(result[:8192]).decode("utf-8", "replace")
                if status == 429 or (status == 400 and re.search(r"HTTP\s+429(?:\D|$)", marker)):
                    raise SpeechError(429, "model_busy", "语音服务正在生成，请稍后重试。")
                if status in {503, 504} or (status == 400 and re.search(r"HTTP\s+(503|504)(?:\D|$)|响应超过 150 秒", marker)):
                    raise SpeechError(504 if status == 504 or "504" in marker or "响应超过 150 秒" in marker else 503,
                                      "model_unavailable", "语音服务暂不可用或响应超时。")
                raise SpeechError(502, "upstream_error", "语音服务请求失败。")
            if binary:
                return bytes(result)
            data = json.loads(result)
            if not isinstance(data, dict):
                raise ValueError
            return data
        except SpeechError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise SpeechError(504, "synthesis_timeout", "语音服务响应超时；请确认任务结束后再重试。") from None
        except (aiohttp.ClientError, OSError, ValueError):
            raise SpeechError(502, "upstream_error", "语音服务请求失败。") from None

    async def _catalog(self) -> dict:
        data = await self._request_lab("/api/catalog")
        providers = data.get("providers")
        if not isinstance(providers, list):
            raise SpeechError(502, "upstream_error", "语音服务目录无效。")
        return {p["id"]: p for p in providers if isinstance(p, dict) and isinstance(p.get("id"), str)}

    @staticmethod
    def _configured(catalog: dict, model: str, voice: str | None = None) -> bool:
        provider, checkpoint = MODELS[model]
        row = catalog.get(provider, {})
        voices = row.get("managedVoices")
        return (row.get("managedConnection") is True and row.get("managedModel") == checkpoint
                and (voice is None or (isinstance(voices, list) and any(isinstance(v, dict) and v.get("id") == voice
                                                                      for v in voices))))

    def _owned_records(self, owner_id: str) -> list[dict]:
        with self._locked():
            directory, owner_hash = self._owner(owner_id)
            return [self._record(directory, entry.name, owner_hash) for entry in sorted(directory.iterdir())
                    if CUSTOM_ID.fullmatch(entry.name)]

    def personal_voices(self, owner_id: str) -> dict:
        """Local-only library. Listing must work without contacting a model provider."""
        try:
            records = self._owned_records(owner_id)
        except OSError:
            raise _storage_error() from None
        voices = [{"id": row["id"], "name": row["name"], "model": row["model"], "kind": "custom",
                   "created_at": row.get("created_at", ""), "audio_bytes": row["audio_bytes"]}
                  for row in records]
        voices.sort(key=lambda item: item["created_at"], reverse=True)
        return {"object": "list", "data": voices,
                "quota": {"max_voices": self.max_voices, "max_bytes": self.max_owner_bytes,
                          "used_bytes": sum(item["audio_bytes"] for item in voices)}}

    def personal_reference(self, owner_id: str, voice_id: str) -> bytes:
        """Preview only the signed-in owner's verified reference, never a provider preset."""
        try:
            return self._reference(owner_id, voice_id)[1]
        except OSError:
            raise _storage_error() from None

    async def list_voices(self, owner_id: str, *, allow_builtin_rex: bool = False) -> list[dict]:
        owned = await asyncio.to_thread(self._owned_records, owner_id)
        try:
            catalog = await self._catalog() if self.lab_url else {}
        except SpeechError:
            catalog = {}
        grouped = {}
        for row in BUILTINS if allow_builtin_rex else ():
            public = self._public(row, "builtin", self._configured(catalog, row["model"], None if row.get("reference") else row["id"]))
            if row["id"] not in grouped:
                grouped[row["id"]] = public
            else:
                grouped[row["id"]]["models"].extend(public["models"])
                grouped[row["id"]]["model_limits"].update(public["model_limits"])
        result = list(grouped.values())
        result.extend(self._public(row, "custom", self._configured(catalog, row["model"])) for row in owned)
        result.extend(self._public(row, "system", self.cloud_adapter is not None) for row in self.cloud_voices.values())
        return result

    def _create_voice(self, owner_id: str, name: str, encoded: str, prompt: str) -> dict:
        if not isinstance(encoded, str) or not encoded or len(encoded) > 4 * ((MAX_REFERENCE_BYTES + 2) // 3):
            raise _invalid("参考音频不能超过 4 MiB，且须使用纯 Base64。")
        try:
            audio = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise _invalid("参考音频须使用纯 Base64。") from None
        validate_reference(name, prompt, audio)
        with self._locked():
            directory, owner_hash = self._owner(owner_id)
            records = [self._record(directory, entry.name, owner_hash) for entry in directory.iterdir()
                       if CUSTOM_ID.fullmatch(entry.name)]
            if len(records) >= self.max_voices or sum(row["audio_bytes"] for row in records) + len(audio) > self.max_owner_bytes:
                raise SpeechError(409, "voice_quota_exceeded", "已达到个人音色数量或存储上限，请先删除不再使用的音色。")
            voice_id = "usr-" + uuid.uuid4().hex
            record = {"version": 1, "id": voice_id, "owner_hash": owner_hash, "name": name.strip(),
                      "model": "qwen3-tts", "prompt_text": prompt.strip(), "audio_bytes": len(audio),
                      "sha256": hashlib.sha256(audio).hexdigest(), "created_at": datetime.now(timezone.utc).isoformat()}
            staging = Path(tempfile.mkdtemp(prefix=".stage-", dir=directory))
            try:
                _write_private(staging / "reference.wav", audio)
                _write_private(staging / "metadata.json", json.dumps(record, ensure_ascii=False).encode("utf-8"))
                staging.rename(directory / voice_id)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
            return self._public(record, "custom", True)

    async def create_voice(self, owner_id: str, name: str, reference_audio_base64: str,
                           prompt_text: str, model: str = "qwen3-tts", *, consent: bool = False) -> dict:
        if consent is not True:
            raise _invalid("请确认拥有该声音的使用授权，并设置 consent=true。")
        if model != "qwen3-tts":
            raise _invalid("本人音色目前仅支持 qwen3-tts。")
        catalog = await self._catalog()
        if not self._configured(catalog, "qwen3-tts"):
            raise SpeechError(503, "model_unavailable", "Qwen 自建语音服务未配置。")
        try:
            return await asyncio.to_thread(self._create_voice, owner_id, name, reference_audio_base64, prompt_text)
        except OSError:
            raise _storage_error() from None

    def _delete_voice(self, owner_id: str, voice_id: str) -> dict:
        with self._locked():
            directory, owner_hash = self._owner(owner_id)
            self._record(directory, voice_id, owner_hash)
            target = directory / voice_id
            tombstone = directory / (".delete-" + uuid.uuid4().hex)
            target.rename(tombstone)
            shutil.rmtree(tombstone)
        return {"id": voice_id, "deleted": True}

    async def delete_voice(self, owner_id: str, voice_id: str) -> dict:
        if not isinstance(voice_id, str) or not CUSTOM_ID.fullmatch(voice_id):
            raise SpeechError(404, "voice_not_found", "未找到可删除的本人音色。")
        try:
            return await asyncio.to_thread(self._delete_voice, owner_id, voice_id)
        except OSError:
            raise _storage_error() from None

    def _reference(self, owner_id: str, voice_id: str) -> tuple[dict, bytes]:
        with self._locked():
            directory, owner_hash = self._owner(owner_id)
            record = self._record(directory, voice_id, owner_hash)
            try:
                audio = _read_private(directory / voice_id / "reference.wav", MAX_REFERENCE_BYTES)
            except OSError:
                raise _storage_error() from None
            if len(audio) != record["audio_bytes"] or hashlib.sha256(audio).hexdigest() != record["sha256"]:
                raise _storage_error()
            _wav_info(audio, reference=True)
            return record, audio

    async def _builtin_reference(self, voice_id: str) -> tuple[dict, bytes]:
        # The reference path is derived from an allowlisted ID, never from metadata
        # or caller input. No download URL or local path is accepted by this API.
        if voice_id != "rex-qr-07":
            raise SpeechError(404, "voice_not_found", "未找到预置参考音色。")
        samples = await self._request_lab("/api/samples")
        candidates = samples.get("candidates", [])
        record = next((row for row in candidates if isinstance(row, dict) and row.get("id") == voice_id), None)
        prompt = record.get("transcript") if record else None
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 500:
            raise SpeechError(503, "model_unavailable", "预置参考音色的逐字稿未配置。")
        audio = await self._request_lab("/audio/samples/" + voice_id + ".wav", binary=True)
        duration, _, _ = _wav_info(audio)
        if not 1 <= duration <= 30:
            raise SpeechError(503, "model_unavailable", "预置参考音色的长度无效。")
        return {"prompt_text": prompt.strip()}, audio

    def _transcode(self, data: bytes, input_format: str, output_format: str) -> bytes:
        _private_directory(self.runtime)
        with tempfile.TemporaryDirectory(prefix="speech-", dir=self.runtime) as directory:
            root = Path(directory)
            source, target = root / ("input." + input_format), root / ("output." + output_format)
            _write_private(source, data)
            args = [self.ffmpeg_binary, "-v", "error", "-xerror", "-nostdin", "-threads", "1",
                    "-protocol_whitelist", "file,pipe", "-format_whitelist", "wav,mp3", "-f", input_format,
                    "-i", str(source), "-map", "0:a:0", "-vn", "-map_metadata", "-1", "-ac", "1", "-ar", "24000",
                    "-fs", str(MAX_AUDIO_BYTES + 1)]
            args += ["-c:a", "pcm_s16le"] if output_format == "wav" else ["-c:a", "libmp3lame", "-b:a", "128k"]
            try:
                subprocess.run([*args, "-f", output_format, str(target)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=25)
                target.chmod(0o600)
                return _read_private(target, MAX_AUDIO_BYTES)
            except FileNotFoundError:
                raise SpeechError(503, "audio_converter_unavailable", "音频格式转换工具未配置。") from None
            except (subprocess.SubprocessError, OSError):
                raise SpeechError(502, "invalid_audio", "音频无法完整解码或转换。") from None

    def _audio(self, data: bytes, media_type: str, response_format: str) -> bytes:
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_AUDIO_BYTES or not isinstance(media_type, str):
            raise SpeechError(502, "invalid_audio", "语音服务返回了无效大小的音频。")
        mime = media_type.split(";", 1)[0].strip().lower()
        if mime in {"audio/wav", "audio/x-wav", "audio/wave"}:
            _wav_info(data)
            if response_format == "wav":
                return data
            converted = self._transcode(data, "wav", "mp3")
            _wav_info(self._transcode(converted, "mp3", "wav"))
            return converted
        if mime in {"audio/mpeg", "audio/mp3"}:
            decoded = self._transcode(data, "mp3", "wav")
            _wav_info(decoded)
            return data if response_format == "mp3" else decoded
        raise SpeechError(502, "invalid_audio", "语音服务返回了不支持的音频格式。")

    async def synthesize(self, owner_id: str, input: str, voice: str = "rex-qr-07", model: str | None = None,
                         response_format: str = "wav", *, allow_builtin_rex: bool = False,
                         language: str | None = None) -> SpeechAudio:
        _check_language(language)
        if not isinstance(input, str) or not input.strip() or len(input) > 1000:
            raise _invalid("合成文本须为 1–1000 字符。")
        if not isinstance(response_format, str) or response_format not in {"wav", "mp3"}:
            raise _invalid("response_format 仅支持 wav 或 mp3。")
        if not isinstance(voice, str) or len(voice) > 100:
            raise _invalid("音色 ID 无效。")
        reference, record = None, None
        resolved = "yunzhou" if model == "yunzhou" else MODEL_ALIASES.get(model) if isinstance(model, str) else None
        builtins = [row for row in BUILTINS if row["id"] == voice]
        builtin = next((row for row in builtins if model is None or row["model"] == resolved), None)
        if builtins and not allow_builtin_rex:
            raise SpeechError(403, "voice_forbidden", "该音色仅向本人授权账户开放。")
        if builtin:
            selected_model = builtin["model"]
        elif builtins:
            raise _invalid("所选模型与音色不匹配。")
        elif CUSTOM_ID.fullmatch(voice):
            record, reference = await asyncio.to_thread(self._reference, owner_id, voice)
            selected_model = record["model"]
        elif voice in self.cloud_voices:
            selected_model = "yunzhou"
        else:
            raise SpeechError(404, "voice_not_found", "未找到可用的音色与模型组合。")
        if model is not None and resolved != selected_model:
            raise _invalid("所选模型与音色不匹配。")
        if language is not None and selected_model != "qwen3-tts":
            raise _invalid("仅 Qwen3-TTS 支持指定 language。")
        if builtin and builtin.get("reference"):
            record, reference = await self._builtin_reference(voice)
        if selected_model == "yunzhou":
            if len(input) > 800:
                raise _invalid("系统云舟语音每次最多 800 字符，请分段生成。")
            if self.cloud_adapter is None:
                raise SpeechError(503, "model_unavailable", "系统语音服务未配置。")
            try:
                result = await asyncio.wait_for(self.cloud_adapter(input, voice, response_format), timeout=160)
            except SpeechError:
                raise
            except (asyncio.TimeoutError, TimeoutError):
                raise SpeechError(504, "synthesis_timeout", "系统语音服务响应超时。") from None
            except Exception:
                raise SpeechError(502, "upstream_error", "系统语音服务请求失败。") from None
            if not isinstance(result, SpeechAudio):
                raise SpeechError(502, "invalid_audio", "系统语音服务返回格式无效。")
            audio, mime = result.data, result.media_type
            output_model, output_provider = result.model, result.provider
        else:
            return await self._lab_audio(input, voice, selected_model, response_format, reference,
                                         record["prompt_text"] if record else "", language)
        complete = await asyncio.to_thread(self._audio, audio, mime, response_format)
        return SpeechAudio(complete, "audio/wav" if response_format == "wav" else "audio/mpeg", output_model, voice, output_provider)

    async def synthesize_once(self, text: str, reference_audio: bytes, prompt_text: str, *,
                              consent: bool, language: str | None = None) -> SpeechAudio:
        """Use only this request's reference. Never register, fetch presets or fall back to a cloud voice."""
        if consent is not True:
            raise _invalid("请先确认已获得声音本人授权。")
        _check_language(language)
        if not isinstance(text, str) or not text.strip() or len(text) > 1000:
            raise _invalid("合成文本须为 1–1000 字符。")
        if not isinstance(prompt_text, str) or not prompt_text.strip() or len(prompt_text) > 500:
            raise _invalid("参考逐字稿须为 1–500 字符。")
        await asyncio.to_thread(_wav_info, reference_audio, reference=True)
        # The lab selects a managed default if voiceId is blank. A fresh, unsaved
        # custom ID uses the same zero-shot protocol as a registered reference.
        return await self._lab_audio(text.strip(), "usr-" + uuid.uuid4().hex, "qwen3-tts", "wav",
                                     reference_audio, prompt_text.strip(), language)

    async def _lab_audio(self, input: str, voice: str, selected_model: str, response_format: str,
                         reference: bytes | None, prompt_text: str, language: str | None) -> SpeechAudio:
        catalog = await self._catalog()
        if not self._configured(catalog, selected_model, None if reference else voice):
            raise SpeechError(503, "model_unavailable", "所选自建模型或预置音色未配置。")
        provider, checkpoint = MODELS[selected_model]
        payload = {"provider": provider, "action": "tts", "consent": True, "credentials": {},
                   "model": checkpoint, "voiceId": voice, "text": input, "instruction": ""}
        if language is not None:
            # Older labs ignore unknown fields and would silently use their default language.
            supported = catalog[provider].get("managedLanguages")
            if not isinstance(supported, list) or language not in supported:
                raise SpeechError(503, "language_unavailable", "当前自建语音服务未启用所选语种。")
            payload["language"] = language
        if reference is not None:
            payload.update(audioBase64=base64.b64encode(reference).decode("ascii"), audioMime="audio/wav",
                           promptText=prompt_text, audioName="reference.wav")
        data = await self._request_lab("/api/action", payload)
        if data.get("ok") is not True or data.get("model") != checkpoint or data.get("provider") != provider:
            raise SpeechError(502, "upstream_error", "语音服务返回的模型或响应无效。")
        try:
            encoded, mime = data["audioBase64"], data["mime"]
            if (not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_AUDIO_BYTES + 2) // 3)
                    or not isinstance(mime, str)):
                raise ValueError
            audio = base64.b64decode(encoded, validate=True)
        except (KeyError, ValueError, binascii.Error):
            raise SpeechError(502, "invalid_audio", "语音服务返回的音频无效。") from None
        complete = await asyncio.to_thread(self._audio, audio, mime, response_format)
        return SpeechAudio(complete, "audio/wav" if response_format == "wav" else "audio/mpeg", checkpoint, voice, provider)
