"""Multi-provider async music generation service for ChatVoice.

Supports both self-hosted open-source engines (ACE-Step 1.5 via loopback HTTP
bridge) and explicit opt-in official cloud APIs (Google Gemini Lyria via v1beta
Interactions API, MiniMax Music via /v1/music_generation).

Key invariants:
- Explicit provider selection only: never silently fall back from a stopped
  self-hosted GPU service to a billed cloud provider.
- Billed cloud providers require both a dedicated API key and an explicit
  opt-in flag (``CHATVOICE_MUSIC_GEMINI_ALLOWED=1`` or
  ``CHATVOICE_MUSIC_MINIMAX_ALLOWED=1``).
- All outputs are validated and normalized to stereo 44.1 kHz (MP3 / WAV / FLAC)
  with stripped metadata via bounded ffmpeg execution.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit
import wave

from .clone_lab import parse_upstream
from .music_library import (
    ALLOWED_MEDIA_TYPES,
    MAX_MUSIC_AUDIO_BYTES,
    MusicAudio,
    MusicError,
    MusicLibrary,
)
from .speech_service import _private_directory, _read_private, _write_private

MUSIC_MODES = ("bgm", "song")
MUSIC_FORMATS = ("mp3", "wav", "flac")
MUSIC_LANGUAGES = ("auto", "zh", "en", "ja", "ko", "es", "fr", "de")
MIN_DURATION_SECONDS = 15
MAX_DURATION_SECONDS = 300
MIN_BPM = 30
MAX_BPM = 300
MAX_PROMPT_CHARS = 1000
MAX_LYRICS_CHARS = 3500
MAX_TITLE_CHARS = 100
MAX_UPSTREAM_JSON_BYTES = 80 * 1024 * 1024

DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com"
DEFAULT_MINIMAX_BASE = "https://api.minimaxi.com"

LYRIA_MODELS = (
    ("lyria-4", "Google Lyria 4", "48 kHz 立体声全曲（45s–5min），官方付费 API", 300, True),
    ("lyria-3.5", "Google Lyria 3.5", "44.1 kHz 立体声全曲，官方付费 API", 240, True),
    ("lyria-3-clip-preview", "Google Lyria 3 Clip", "30 秒立体声片段/循环，官方付费 API", 30, True),
)
MINIMAX_DEFAULT_MODEL = "music-2.5+"
ACESTEP_DEFAULT_MODEL = "acestep-v15-turbo"


def _parse_https_or_loopback(url: str, *, field_name: str) -> str:
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return ""
    parts = urlsplit(raw)
    if (
        not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"{field_name} must be a clean origin without credentials or query")
    if parts.scheme == "https":
        return raw
    if parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}:
        return raw
    raise ValueError(f"{field_name} must use https or loopback http")


def _flag_enabled(value: str | bool | None) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class MusicProviderConfig:
    acestep_url: str = ""
    acestep_api_key: str = ""
    acestep_model: str = ACESTEP_DEFAULT_MODEL
    gemini_api_key: str = ""
    gemini_base: str = DEFAULT_GEMINI_BASE
    gemini_allowed: bool = False
    minimax_api_key: str = ""
    minimax_base: str = DEFAULT_MINIMAX_BASE
    minimax_model: str = MINIMAX_DEFAULT_MODEL
    minimax_allowed: bool = False

    @classmethod
    def from_env_map(cls, values: dict[str, str]) -> "MusicProviderConfig":
        acestep_url = parse_upstream(values.get("CHATVOICE_MUSIC_ACESTEP_URL", ""))
        gemini_base = _parse_https_or_loopback(
            values.get("CHATVOICE_MUSIC_GEMINI_BASE", "") or DEFAULT_GEMINI_BASE,
            field_name="CHATVOICE_MUSIC_GEMINI_BASE",
        )
        minimax_base = _parse_https_or_loopback(
            values.get("CHATVOICE_MUSIC_MINIMAX_BASE", "") or DEFAULT_MINIMAX_BASE,
            field_name="CHATVOICE_MUSIC_MINIMAX_BASE",
        )
        return cls(
            acestep_url=acestep_url,
            acestep_api_key=values.get("CHATVOICE_MUSIC_ACESTEP_API_KEY", "").strip(),
            acestep_model=(values.get("CHATVOICE_MUSIC_ACESTEP_MODEL", "").strip() or ACESTEP_DEFAULT_MODEL),
            gemini_api_key=values.get("CHATVOICE_MUSIC_GEMINI_API_KEY", "").strip(),
            gemini_base=gemini_base,
            gemini_allowed=_flag_enabled(values.get("CHATVOICE_MUSIC_GEMINI_ALLOWED", "0")),
            minimax_api_key=values.get("CHATVOICE_MUSIC_MINIMAX_API_KEY", "").strip(),
            minimax_base=minimax_base,
            minimax_model=(values.get("CHATVOICE_MUSIC_MINIMAX_MODEL", "").strip() or MINIMAX_DEFAULT_MODEL),
            minimax_allowed=_flag_enabled(values.get("CHATVOICE_MUSIC_MINIMAX_ALLOWED", "0")),
        )


def _invalid(message: str) -> MusicError:
    return MusicError(400, "invalid_request", message)


def validate_music_request(
    *,
    prompt: str,
    mode: str = "bgm",
    lyrics: str = "",
    language: str = "auto",
    duration_seconds: int = 60,
    bpm: int | None = None,
    response_format: str = "mp3",
    title: str = "",
    seed: int | None = None,
) -> dict:
    if not isinstance(mode, str) or mode not in MUSIC_MODES:
        raise _invalid("mode 必须是 bgm（纯音乐）或 song（带歌词歌曲）。")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.strip()) > MAX_PROMPT_CHARS:
        raise _invalid(f"风格提示词须为 1–{MAX_PROMPT_CHARS} 字符。")
    if not isinstance(lyrics, str) or len(lyrics) > MAX_LYRICS_CHARS:
        raise _invalid(f"歌词不能超过 {MAX_LYRICS_CHARS} 字符。")
    if mode == "song" and not lyrics.strip():
        raise _invalid("歌曲模式（song）需要提供歌词；生成纯音乐请切换为 bgm 模式。")
    if not isinstance(language, str) or language not in MUSIC_LANGUAGES:
        raise _invalid("language 必须是以下之一：" + ", ".join(MUSIC_LANGUAGES))
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int) or not MIN_DURATION_SECONDS <= duration_seconds <= MAX_DURATION_SECONDS:
        raise _invalid(f"duration_seconds 须为 {MIN_DURATION_SECONDS}–{MAX_DURATION_SECONDS} 之间的整数秒。")
    if bpm is not None:
        if isinstance(bpm, bool) or not isinstance(bpm, int) or not MIN_BPM <= bpm <= MAX_BPM:
            raise _invalid(f"bpm 须为 {MIN_BPM}–{MAX_BPM} 之间的整数。")
    if not isinstance(response_format, str) or response_format not in MUSIC_FORMATS:
        raise _invalid("format 仅支持 mp3、wav 或 flac。")
    if not isinstance(title, str) or len(title.strip()) > MAX_TITLE_CHARS or any(ord(c) < 32 for c in title):
        raise _invalid(f"标题不能超过 {MAX_TITLE_CHARS} 字符，且不能包含控制字符。")
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2_147_483_647:
            raise _invalid("seed 须为 0 至 2147483647 之间的整数。")
    clean_prompt = prompt.strip()
    clean_lyrics = "" if mode == "bgm" else lyrics.strip()
    clean_title = title.strip() or (clean_prompt[:32] + ("…" if len(clean_prompt) > 32 else ""))
    return {
        "mode": mode,
        "prompt": clean_prompt,
        "lyrics": clean_lyrics,
        "language": language,
        "duration_seconds": duration_seconds,
        "bpm": bpm,
        "response_format": response_format,
        "title": clean_title,
        "seed": seed,
    }


def _detect_input_format(data: bytes, media_type: str) -> str:
    mime = (media_type or "").split(";", 1)[0].strip().lower()
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mp3"
    if mime in {"audio/wav", "audio/x-wav", "audio/wave"}:
        return "wav"
    if mime in {"audio/flac", "audio/x-flac"}:
        return "flac"
    if mime in {"audio/mpeg", "audio/mp3"}:
        return "mp3"
    raise MusicError(502, "invalid_audio", "音乐服务返回了不支持或损坏的音频格式。")


class MusicService:
    """Coordinates provider discovery, async jobs, stereo normalization and storage."""

    def __init__(
        self,
        config: MusicProviderConfig,
        library: MusicLibrary,
        *,
        runtime_root: Path,
        ffmpeg_binary: str = "ffmpeg",
        poll_interval: float = 1.5,
        acestep_timeout: float = 420.0,
        cloud_timeout: float = 320.0,
    ):
        self.config = config
        self.library = library
        self.runtime = Path(runtime_root) / "runtime"
        _private_directory(self.runtime)
        self.ffmpeg_binary = ffmpeg_binary
        self.poll_interval = poll_interval
        self.acestep_timeout = acestep_timeout
        self.cloud_timeout = cloud_timeout
        self._tasks: set[asyncio.Task] = set()

    def catalog_static(self) -> list[dict]:
        """Return every known music model with honest configuration and billing metadata."""
        rows: list[dict] = [
            {
                "id": self.config.acestep_model,
                "name": f"ACE-Step 1.5 ({self.config.acestep_model})",
                "provider": "acestep",
                "kind": "local",
                "billable": False,
                "configured": bool(self.config.acestep_url),
                "available": False,
                "status": "configured" if self.config.acestep_url else "unconfigured",
                "modes": list(MUSIC_MODES),
                "formats": list(MUSIC_FORMATS),
                "max_duration_seconds": MAX_DURATION_SECONDS,
                "note": "内网 GPU 自托管开源模型（MIT 协议，零 API 费用，按需启停）",
            }
        ]
        gemini_ready = bool(self.config.gemini_api_key and self.config.gemini_allowed)
        gemini_status = (
            "configured"
            if gemini_ready
            else ("disabled" if self.config.gemini_api_key else "unconfigured")
        )
        for model_id, label, note, max_dur, billable in LYRIA_MODELS:
            rows.append(
                {
                    "id": model_id,
                    "name": label,
                    "provider": "lyria",
                    "kind": "api",
                    "billable": billable,
                    "configured": gemini_ready,
                    "available": gemini_ready,
                    "status": gemini_status,
                    "modes": list(MUSIC_MODES),
                    "formats": ["mp3", "wav"],
                    "max_duration_seconds": max_dur,
                    "note": note if gemini_ready else (note + "（需配置 Key 且开启 ALLOWED=1）"),
                }
            )
        minimax_ready = bool(self.config.minimax_api_key and self.config.minimax_allowed)
        minimax_status = (
            "configured"
            if minimax_ready
            else ("disabled" if self.config.minimax_api_key else "unconfigured")
        )
        rows.append(
            {
                "id": self.config.minimax_model,
                "name": f"MiniMax Music ({self.config.minimax_model})",
                "provider": "minimax",
                "kind": "api",
                "billable": True,
                "configured": minimax_ready,
                "available": minimax_ready,
                "status": minimax_status,
                "modes": list(MUSIC_MODES),
                "formats": ["mp3", "wav"],
                "max_duration_seconds": MAX_DURATION_SECONDS,
                "note": (
                    "国内直连官方 API，中文流行人声与纯器乐均支持（按首付费）"
                    if minimax_ready
                    else "国内直连官方 API（需配置 Key 且开启 ALLOWED=1）"
                ),
            }
        )
        return rows

    async def probe_acestep_health(self) -> dict:
        """Read-only readiness check against the loopback ACE-Step API server."""
        if not self.config.acestep_url:
            return {"configured": False, "ready": False, "status": "unconfigured"}
        import aiohttp

        headers = {}
        if self.config.acestep_api_key:
            headers["Authorization"] = f"Bearer {self.config.acestep_api_key}"
        timeout = aiohttp.ClientTimeout(total=5, connect=3)
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
                async with session.get(
                    self.config.acestep_url + "/health", headers=headers, allow_redirects=False
                ) as resp:
                    if resp.status != 200:
                        return {"configured": True, "ready": False, "status": "stopped"}
                    payload = await resp.json(content_type=None)
                    data = payload.get("data") if isinstance(payload, dict) else None
                    status = data.get("status") if isinstance(data, dict) else (payload.get("status") if isinstance(payload, dict) else None)
                    models_initialized = data.get("models_initialized") if isinstance(data, dict) else None
                    ready = status in {"ok", "healthy", "ready", None} and models_initialized is not False
                    return {"configured": True, "ready": bool(ready), "status": "ready" if ready else "starting"}
        except Exception:
            return {"configured": True, "ready": False, "status": "stopped"}

    async def list_models(self) -> list[dict]:
        rows = self.catalog_static()
        if self.config.acestep_url:
            probe = await self.probe_acestep_health()
            rows[0]["available"] = bool(probe["ready"])
            rows[0]["status"] = probe["status"]
            if not probe["ready"]:
                rows[0]["note"] = "内网 GPU 服务当前未启动，请先在 ChatServe 启动后生成"
        return rows

    def resolve_model(self, model: str | None) -> tuple[str, str]:
        """Resolve an explicit model identifier to (provider, model_id). Never fallback to paid cloud."""
        if not model or not isinstance(model, str) or not model.strip():
            if self.config.acestep_url:
                return "acestep", self.config.acestep_model
            raise MusicError(503, "music_unconfigured", "尚未配置默认自托管音乐模型，请显式选择已启用的音乐模型。")
        clean = model.strip()
        if clean in {"acestep", "ace-step", "ace-step-1.5", self.config.acestep_model}:
            if not self.config.acestep_url:
                raise MusicError(503, "model_unavailable", "自建 ACE-Step 1.5 服务未配置。")
            return "acestep", self.config.acestep_model
        if clean in {row[0] for row in LYRIA_MODELS}:
            if not self.config.gemini_api_key or not self.config.gemini_allowed:
                raise MusicError(503, "model_unavailable", "Google Lyria 官方付费渠道未启用（需配置 Key 并开启 ALLOWED=1）。")
            return "lyria", clean
        if clean in {"minimax", "minimax-music", "minimax-music-v3.0", "music-2.5+", self.config.minimax_model}:
            if not self.config.minimax_api_key or not self.config.minimax_allowed:
                raise MusicError(503, "model_unavailable", "MiniMax Music 官方付费渠道未启用（需配置 Key 并开启 ALLOWED=1）。")
            target_model = self.config.minimax_model if clean in {"minimax", "minimax-music"} else clean
            return "minimax", target_model
        raise _invalid(f"不支持的音乐模型：{clean}")

    def _normalize_stereo(self, raw: bytes, media_type: str, target_format: str) -> tuple[bytes, str, float | None]:
        """Validate decoded audio and transcode to clean stereo 44.1 kHz without metadata."""
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_MUSIC_AUDIO_BYTES:
            raise MusicError(502, "invalid_audio", "音乐服务返回了无效大小的音频。")
        src_fmt = _detect_input_format(raw, media_type)
        _private_directory(self.runtime)
        with tempfile.TemporaryDirectory(prefix="music-", dir=self.runtime) as directory:
            root = Path(directory)
            source = root / f"input.{src_fmt}"
            probe_wav = root / "probe.wav"
            output = root / f"output.{target_format}"
            _write_private(source, raw)
            # First decode to a short header check or stereo WAV to verify audio integrity and compute duration.
            decode_cmd = [
                self.ffmpeg_binary,
                "-v", "error", "-xerror", "-nostdin", "-threads", "2",
                "-protocol_whitelist", "file,pipe",
                "-format_whitelist", "mp3,wav,flac",
                "-f", src_fmt, "-i", str(source),
                "-map", "0:a:0", "-vn", "-map_metadata", "-1",
                "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le",
                "-fs", str(MAX_MUSIC_AUDIO_BYTES * 2),
                "-f", "wav", str(probe_wav),
            ]
            try:
                subprocess.run(
                    decode_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=60,
                )
                with wave.open(str(probe_wav), "rb") as wav_in:
                    frames = wav_in.getnframes()
                    rate = wav_in.getframerate()
                    duration = round(frames / rate, 2) if rate else None
                    if not frames or (duration is not None and duration < 1.0):
                        raise MusicError(502, "invalid_audio", "生成的音乐时长过短或为空音频。")
                if target_format == "wav":
                    probe_wav.chmod(0o600)
                    return _read_private(probe_wav, MAX_MUSIC_AUDIO_BYTES), "audio/wav", duration
                encode_args = (
                    ["-c:a", "libmp3lame", "-b:a", "256k"]
                    if target_format == "mp3"
                    else ["-c:a", "flac"]
                )
                encode_cmd = [
                    self.ffmpeg_binary,
                    "-v", "error", "-xerror", "-nostdin", "-threads", "2",
                    "-protocol_whitelist", "file,pipe",
                    "-f", "wav", "-i", str(probe_wav),
                    "-map", "0:a:0", "-vn", "-map_metadata", "-1",
                    *encode_args,
                    "-fs", str(MAX_MUSIC_AUDIO_BYTES + 1),
                    "-f", target_format, str(output),
                ]
                subprocess.run(
                    encode_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=60,
                )
                output.chmod(0o600)
                target_mime = "audio/mpeg" if target_format == "mp3" else "audio/flac"
                return _read_private(output, MAX_MUSIC_AUDIO_BYTES), target_mime, duration
            except MusicError:
                raise
            except FileNotFoundError:
                raise MusicError(503, "audio_converter_unavailable", "音频格式转换工具 ffmpeg 未配置。") from None
            except (subprocess.SubprocessError, OSError, wave.Error):
                raise MusicError(502, "invalid_audio", "音乐音频无法完整解码或转码。") from None

    async def _run_acestep(self, params: dict, model_id: str) -> MusicAudio:
        import aiohttp

        headers = {"Content-Type": "application/json"}
        if self.config.acestep_api_key:
            headers["Authorization"] = f"Bearer {self.config.acestep_api_key}"
        payload = {
            "task_type": "text2music",
            "prompt": params["prompt"],
            "lyrics": "[Instrumental]" if params["mode"] == "bgm" else params["lyrics"],
            "audio_duration": params["duration_seconds"],
            "vocal_language": "unknown" if params["mode"] == "bgm" else (
                "zh" if params["language"] == "auto" and re.search(r"[\u4e00-\u9fff]", params["lyrics"]) else (
                    "en" if params["language"] == "auto" else params["language"]
                )
            ),
            "audio_format": params["response_format"],
            "batch_size": 1,
            "thinking": True,
            "model": model_id,
        }
        if params["bpm"] is not None:
            payload["bpm"] = params["bpm"]
        if params["seed"] is not None:
            payload["use_random_seed"] = False
            payload["seed"] = params["seed"]

        timeout = aiohttp.ClientTimeout(total=30, connect=5)
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
                async with session.post(
                    self.config.acestep_url + "/release_task",
                    headers=headers,
                    json=payload,
                    allow_redirects=False,
                ) as resp:
                    if resp.status >= 400:
                        raise MusicError(503 if resp.status in {502, 503, 504} else 502, "acestep_rejected", "自建 ACE-Step 服务拒绝了任务请求。")
                    body = await resp.json(content_type=None)
                task_id = (body.get("data") or {}).get("task_id") if isinstance(body, dict) else None
                if not isinstance(task_id, str) or not task_id.strip():
                    raise MusicError(502, "acestep_invalid_response", "自建 ACE-Step 未返回有效任务编号。")

                deadline = asyncio.get_running_loop().time() + self.acestep_timeout
                file_path = ""
                returned_lyrics = ""
                while True:
                    if asyncio.get_running_loop().time() > deadline:
                        raise MusicError(504, "music_timeout", "自建音乐生成超时。")
                    await asyncio.sleep(self.poll_interval)
                    async with session.post(
                        self.config.acestep_url + "/query_result",
                        headers=headers,
                        json={"task_id_list": [task_id]},
                        allow_redirects=False,
                    ) as poll_resp:
                        if poll_resp.status >= 400:
                            raise MusicError(502, "acestep_poll_failed", "查询自建音乐任务进度失败。")
                        poll_body = await poll_resp.json(content_type=None)
                    items = poll_body.get("data") if isinstance(poll_body, dict) else None
                    item = items[0] if isinstance(items, list) and items else None
                    if not isinstance(item, dict):
                        continue
                    status = item.get("status")
                    if status == 0:
                        continue
                    if status == 2:
                        raise MusicError(502, "acestep_failed", "自建 ACE-Step 生成失败。")
                    if status == 1:
                        raw_result = item.get("result")
                        parsed = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
                        first = parsed[0] if isinstance(parsed, list) and parsed else (parsed if isinstance(parsed, dict) else None)
                        if not isinstance(first, dict) or not isinstance(first.get("file"), str):
                            raise MusicError(502, "acestep_invalid_result", "自建 ACE-Step 返回的音频路径无效。")
                        file_path = first["file"]
                        returned_lyrics = str(first.get("lyrics") or "")
                        break

                if not file_path.startswith("/v1/audio?"):
                    raise MusicError(502, "acestep_unsafe_path", "自建 ACE-Step 返回了非法音频路径。")
                dl_timeout = aiohttp.ClientTimeout(total=60, connect=5)
                async with session.get(
                    self.config.acestep_url + file_path,
                    headers={"Authorization": headers["Authorization"]} if "Authorization" in headers else {},
                    timeout=dl_timeout,
                    allow_redirects=False,
                ) as dl_resp:
                    if dl_resp.status != 200:
                        raise MusicError(502, "acestep_download_failed", "从自建 ACE-Step 下载音频失败。")
                    mime = dl_resp.headers.get("Content-Type", "audio/mpeg")
                    buf = bytearray()
                    async for chunk in dl_resp.content.iter_chunked(65536):
                        buf.extend(chunk)
                        if len(buf) > MAX_MUSIC_AUDIO_BYTES:
                            raise MusicError(502, "upstream_too_large", "自建音乐输出超过大小上限。")
                return MusicAudio(bytes(buf), mime, "acestep", model_id, generated_lyrics=returned_lyrics)
        except MusicError:
            raise
        except (aiohttp.ClientConnectorError, ConnectionRefusedError):
            raise MusicError(503, "model_stopped", "自建 ACE-Step 服务未启动或连接被拒绝，请先在 ChatServe 启动后再试。") from None
        except (asyncio.TimeoutError, TimeoutError):
            raise MusicError(504, "music_timeout", "自建音乐服务响应超时。") from None
        except (aiohttp.ClientError, OSError, ValueError):
            raise MusicError(502, "acestep_error", "自建 ACE-Step 服务请求失败。") from None

    async def _run_lyria(self, params: dict, model_id: str) -> MusicAudio:
        """Invoke Google Gemini Lyria via official v1beta Interactions REST endpoint."""
        import aiohttp

        prompt_parts = [params["prompt"]]
        if params["bpm"] is not None:
            prompt_parts.append(f"Tempo: {params['bpm']} BPM.")
        if model_id != "lyria-3-clip-preview":
            prompt_parts.append(f"Target duration: about {params['duration_seconds']} seconds.")
        if params["mode"] == "bgm":
            prompt_parts.append("Purely instrumental background music with no vocals or singing.")
        else:
            if params["language"] != "auto":
                prompt_parts.append(f"Vocal language: {params['language']}.")
            prompt_parts.append("Use these exact lyrics:\n" + params["lyrics"])

        body: dict = {"model": model_id, "input": "\n".join(prompt_parts)}
        if params["response_format"] == "wav":
            body["response_format"] = {"type": "audio", "mime_type": "audio/wav"}
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.config.gemini_api_key,
        }
        timeout = aiohttp.ClientTimeout(total=self.cloud_timeout, connect=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                async with session.post(
                    self.config.gemini_base + "/v1beta/interactions",
                    headers=headers,
                    json=body,
                    allow_redirects=False,
                ) as resp:
                    raw = await resp.read()
                    if len(raw) > MAX_UPSTREAM_JSON_BYTES:
                        raise MusicError(502, "upstream_too_large", "Google Lyria 响应过大。")
                    if resp.status == 429:
                        raise MusicError(429, "provider_rate_limited", "Google Lyria 请求限流，请稍后重试。")
                    if resp.status in {401, 403}:
                        raise MusicError(503, "provider_auth_failed", "Google Lyria 鉴权或 Paid Tier 权限不可用。")
                    if resp.status >= 400:
                        raise MusicError(502, "lyria_error", "Google Lyria 生成失败，请检查提示词或账号权限。")
                    payload = json.loads(raw)
        except MusicError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise MusicError(504, "music_timeout", "Google Lyria 响应超时。") from None
        except (aiohttp.ClientError, OSError, ValueError):
            raise MusicError(502, "lyria_error", "Google Lyria 连接失败。") from None

        audio_b64, mime, text_parts = "", "audio/mpeg", []
        containers = []
        if isinstance(payload, dict):
            for step in payload.get("steps") or []:
                if isinstance(step, dict) and step.get("type") == "model_output":
                    containers.extend(step.get("content") or [])
            for out in payload.get("outputs") or []:
                if isinstance(out, dict):
                    containers.append(out)
        for item in containers:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "audio" and isinstance(item.get("data"), str):
                audio_b64 = item["data"]
                mime = str(item.get("mime_type") or "audio/mpeg")
            elif item.get("type") == "text" and isinstance(item.get("text"), str):
                text_parts.append(item["text"])
        if not audio_b64:
            raise MusicError(502, "invalid_audio", "Google Lyria 未返回音频内容。")
        try:
            audio_bytes = base64.b64decode(audio_b64, validate=True)
        except (ValueError, binascii.Error):
            raise MusicError(502, "invalid_audio", "Google Lyria 返回的音频编码无效。") from None
        return MusicAudio(audio_bytes, mime, "lyria", model_id, generated_lyrics="\n".join(text_parts).strip())

    async def _run_minimax(self, params: dict, model_id: str) -> MusicAudio:
        """Invoke MiniMax official /v1/music_generation endpoint with hex audio payload."""
        import aiohttp

        is_bgm = params["mode"] == "bgm"
        body: dict = {
            "model": model_id,
            "prompt": params["prompt"],
            "output_format": "hex",
            "audio_setting": {
                "sample_rate": 44100,
                "bitrate": 256000,
                "format": "mp3",
            },
        }
        if is_bgm:
            body["is_instrumental"] = True
            body["lyrics"] = "[Instrumental]"
        else:
            body["is_instrumental"] = False
            body["lyrics"] = params["lyrics"]

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.minimax_api_key}",
        }
        timeout = aiohttp.ClientTimeout(total=self.cloud_timeout, connect=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
                async with session.post(
                    self.config.minimax_base + "/v1/music_generation",
                    headers=headers,
                    json=body,
                    allow_redirects=False,
                ) as resp:
                    raw = await resp.read()
                    if len(raw) > MAX_UPSTREAM_JSON_BYTES:
                        raise MusicError(502, "upstream_too_large", "MiniMax Music 响应过大。")
                    if resp.status == 429:
                        raise MusicError(429, "provider_rate_limited", "MiniMax Music 请求限流，请稍后重试。")
                    if resp.status in {401, 403}:
                        raise MusicError(503, "provider_auth_failed", "MiniMax Music 鉴权或额度不可用。")
                    if resp.status >= 400:
                        raise MusicError(502, "minimax_error", "MiniMax Music 生成失败。")
                    payload = json.loads(raw)
        except MusicError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise MusicError(504, "music_timeout", "MiniMax Music 响应超时。") from None
        except (aiohttp.ClientError, OSError, ValueError):
            raise MusicError(502, "minimax_error", "MiniMax Music 连接失败。") from None

        base_resp = payload.get("base_resp") if isinstance(payload, dict) else None
        if isinstance(base_resp, dict) and base_resp.get("status_code") not in (None, 0):
            raise MusicError(502, "minimax_rejected", "MiniMax Music 业务接口返回失败。")
        data_obj = payload.get("data") if isinstance(payload, dict) else None
        hex_audio = data_obj.get("audio") if isinstance(data_obj, dict) else None
        if not isinstance(hex_audio, str) or not hex_audio.strip():
            raise MusicError(502, "invalid_audio", "MiniMax Music 未返回有效音频。")
        try:
            audio_bytes = bytes.fromhex(hex_audio.strip())
        except ValueError:
            raise MusicError(502, "invalid_audio", "MiniMax Music 音频十六进制编码无效。") from None
        return MusicAudio(audio_bytes, "audio/mpeg", "minimax", model_id, generated_lyrics=params["lyrics"])

    async def _execute_job(self, owner: str, job_id: str, provider: str, model_id: str, params: dict) -> None:
        try:
            await asyncio.to_thread(self.library.mark_running, owner, job_id)
            if provider == "acestep":
                raw_audio = await self._run_acestep(params, model_id)
            elif provider == "lyria":
                raw_audio = await self._run_lyria(params, model_id)
            elif provider == "minimax":
                raw_audio = await self._run_minimax(params, model_id)
            else:
                raise MusicError(400, "unsupported_provider", "不支持的音乐渠道。")
            normalized, mime, duration = await asyncio.to_thread(
                self._normalize_stereo, raw_audio.data, raw_audio.media_type, params["response_format"]
            )
            final = MusicAudio(
                normalized,
                mime,
                raw_audio.provider,
                raw_audio.model,
                duration_seconds=duration,
                generated_lyrics=raw_audio.generated_lyrics,
            )
            await asyncio.to_thread(self.library.complete_job, owner, job_id, final)
        except MusicError as exc:
            await asyncio.to_thread(self.library.fail_job, owner, job_id, exc.code, exc.message)
        except Exception:
            await asyncio.to_thread(self.library.fail_job, owner, job_id, "internal_error", "音乐生成过程发生异常。")

    async def submit_generation(
        self,
        owner: str,
        *,
        prompt: str,
        model: str | None = None,
        mode: str = "bgm",
        lyrics: str = "",
        language: str = "auto",
        duration_seconds: int = 60,
        bpm: int | None = None,
        response_format: str = "mp3",
        title: str = "",
        seed: int | None = None,
    ) -> dict:
        params = validate_music_request(
            prompt=prompt,
            mode=mode,
            lyrics=lyrics,
            language=language,
            duration_seconds=duration_seconds,
            bpm=bpm,
            response_format=response_format,
            title=title,
            seed=seed,
        )
        provider, model_id = self.resolve_model(model)
        if provider == "acestep":
            probe = await self.probe_acestep_health()
            if not probe["ready"]:
                raise MusicError(
                    503,
                    "model_stopped",
                    "自建 ACE-Step 1.5 当前未启动，请先在 ChatServe 启动推理服务后再生成。",
                )
        if provider == "lyria" and model_id == "lyria-3-clip-preview":
            params["duration_seconds"] = 30
        job = await asyncio.to_thread(
            self.library.create_job,
            owner,
            provider=provider,
            model=model_id,
            mode=params["mode"],
            title=params["title"],
            prompt=params["prompt"],
            lyrics=params["lyrics"],
            language=params["language"],
            duration_seconds=params["duration_seconds"],
            bpm=params["bpm"],
            response_format=params["response_format"],
        )
        task = asyncio.create_task(self._execute_job(owner, job["id"], provider, model_id, params))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def shutdown(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


__all__ = [
    "ACESTEP_DEFAULT_MODEL",
    "DEFAULT_GEMINI_BASE",
    "DEFAULT_MINIMAX_BASE",
    "LYRIA_MODELS",
    "MAX_BPM",
    "MAX_DURATION_SECONDS",
    "MAX_LYRICS_CHARS",
    "MAX_PROMPT_CHARS",
    "MAX_TITLE_CHARS",
    "MIN_BPM",
    "MIN_DURATION_SECONDS",
    "MINIMAX_DEFAULT_MODEL",
    "MUSIC_FORMATS",
    "MUSIC_LANGUAGES",
    "MUSIC_MODES",
    "MusicProviderConfig",
    "MusicService",
    "validate_music_request",
]
