from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import http.client
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from collections.abc import Mapping
from urllib.parse import urlparse

import aiohttp
import dashscope
from chatenv import EnvStore, OpenAIConfig, get_paths
from dashscope.audio.tts_v2 import AudioFormat, SpeechSynthesizer
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.concurrency import iterate_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.datastructures import UploadFile as StarletteUploadFile

from chatvoice import __version__
from chatvoice import todo_markdown
from chatvoice import clone_lab, kokoro_tts, text_api, tts_api, voice_library
from chatvoice.speech_service import MODELS as SPEECH_MODELS, SpeechAudio, SpeechError, SpeechService
from chatvoice.web import teoread
from chatvoice.web.clone_upload import read_reference_form
from chatvoice.audio_library import AudioLibrary
from chatvoice.music_library import MusicLibrary, MusicSampleLibrary
from chatvoice.music_service import MusicProviderConfig, MusicService
from chatvoice.web.music_routes import install_music_routes
from chatvoice.web.speech_routes import SpeechLimits, install_speech_routes, parse_speech_limits
import dataclasses
from chatvoice.asr_routing import AsrRouter, AsrUnavailable, PlanSettings, PLAN_CHANNEL, local_asr_devices
from chatvoice.model_channels import CAPABILITIES, Channel, HealthBook, order_api_first, provider_failure, provider_from_host
from chatvoice.volc_plan_asr import PlanError, PlanStream
from chatvoice.doubao_web_asr import DOUBAO_CHANNEL, DoubaoError, DoubaoStream
from chatvoice.copilot import context as copilot_context
from chatvoice.copilot.materials import MaterialParseError, parse_material_bytes
from chatvoice.config import load_chatvoice_env_values as _load_chatvoice_env_values
from chatvoice.paths import state_paths
from chatlogin import AccessDenied, StoreFull
from chatvoice.web.auth_adapter import AuthAdapter, initialize_chatvoice_managed_schema
from pydantic import AliasChoices, BaseModel, Field
from chatlogin.security import safe_next
from chatvoice.web.login_ui import install_login_ui
from chatvoice.web.user_management import install_user_management
from chatvoice.web.upload_limits import AudioUploadLimits

try:
    import websockets
except Exception:  # pragma: no cover
    websockets = None

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


_CHATVOICE_ENV = _load_chatvoice_env_values()


def _env_value(*names: str, default: str = "") -> str:
    for name in names:
        if os.getenv(name):
            return os.environ[name].strip()
        value = _CHATVOICE_ENV.get(name)
        if value:
            return value.strip()
    return default


def _env_bool(*names: str, default: bool = False) -> bool:
    raw = _env_value(*names, default="1" if default else "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


_RUNTIME_PATHS = state_paths()
RUNTIME_ROOT = _RUNTIME_PATHS.root
PROJECT_ROOT = RUNTIME_ROOT
STATIC_DIR = Path(_env_value("CHATVOICE_STATIC_DIR", default=str(Path(__file__).resolve().parent / "static"))).expanduser()
TOKEN_PLAN_TTS_WS = "wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference"
TOKEN_PLAN_REALTIME_WS = "wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime"
REALTIME_MODEL = "qwen-audio-3.0-realtime-plus"
TTS_MODEL = "qwen-audio-3.0-tts-plus"
DEFAULT_VOICE = "longanlingxin"
KOKORO_PYTHON = _env_value("CHATVOICE_KOKORO_PYTHON")
TURN_CHAT_ENABLED = _env_bool("CHATVOICE_TURN_CHAT_ENABLED")
_TURN_LIMITS = SpeechLimits(speech_concurrency=1, speech_per_minute=10)
FUNASR_MODEL = _env_value("FUNASR_MODEL", default="iic/SenseVoiceSmall")
FUNASR_GPU_DEVICE = _env_value("FUNASR_GPU_DEVICE", default="cuda:0")
ASR_PREWARM = _env_bool("CHATVOICE_ASR_PREWARM", default=True)
ALLOW_FUNASR_SUBPROCESS_WORKER = _env_bool("CHATVOICE_FUNASR_ALLOW_SUBPROCESS_WORKER", "ALLOW_FUNASR_SUBPROCESS_WORKER")
ASR_API_URL = _env_value("CHATVOICE_ASR_API_URL", "ASR_API_URL").strip()
QWEN_ASR = (_env_value("CHATVOICE_ASR_API_ENGINE") == "qwen3-asr"
            and bool(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/asr", ASR_API_URL)))
ASR_API_KEY = _env_value("CHATVOICE_ASR_API_KEY", "ASR_API_KEY").strip()
TEOREAD_SOCKET = _env_value("CHATVOICE_TEOREAD_SOCKET")
TEOREAD_OWNER_ID = _env_value("CHATVOICE_TEOREAD_OWNER_ID")
ASR_API_TIMEOUT_SECONDS = float(_env_value("CHATVOICE_ASR_API_TIMEOUT_SECONDS", default="120"))
VOICECLONE_API_URL = _env_value("CHATVOICE_VOICECLONE_URL", "VOICECLONE_API_URL").strip().rstrip("/")
VOICECLONE_API_TIMEOUT_SECONDS = float(_env_value("CHATVOICE_VOICECLONE_TIMEOUT_SECONDS", default="180"))
# Per-account speech limits; an invalid value stops startup instead of silently
# falling back. Account overrides are keyed by account name.
SPEECH_LIMITS = parse_speech_limits(
    _env_value("CHATVOICE_SPEECH_CONCURRENCY", default="1"),
    _env_value("CHATVOICE_SPEECH_PER_MINUTE", default="6"),
    _env_value("CHATVOICE_SPEECH_ACCOUNT_LIMITS", default=""),
)
# The clone lab (platforms, workbench, personal samples) runs beside voice on loopback; voice fronts it at /clone.
CLONE_LAB_URL = clone_lab.parse_upstream(_env_value("CHATVOICE_CLONE_LAB_URL"))
PUBLIC_ORIGIN = _env_value("CHATVOICE_PUBLIC_ORIGIN", default="http://127.0.0.1:18087").rstrip("/")
# The origin the lab is configured to answer for (it accepts exact https origins only); normally voice's own.
CLONE_LAB_ORIGIN = _env_value("CHATVOICE_CLONE_LAB_ORIGIN", default=PUBLIC_ORIGIN).rstrip("/")
DEFAULT_ASR_CHANNEL = _env_value("CHATVOICE_ASR_CHANNEL", "DEFAULT_ASR_CHANNEL").strip() or "auto"
# One record of real call results for every model channel (ASR, TTS, text, realtime, cloning).
_CHANNEL_HEALTH = HealthBook()
_ASR_ROUTER = AsrRouter(PlanSettings.from_mapping({
    name: _env_value(name) for name in (
        "CHATVOICE_ASR_PLAN_TRANSPORT", "CHATVOICE_ASR_PLAN_BASE", "CHATVOICE_ASR_PLAN_API_KEY",
        "CHATVOICE_ASR_PLAN_MODEL", "CHATVOICE_ASR_PLAN_RESOURCE_ID", "CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED",
    )
}), api_server_configured=bool(ASR_API_URL), health=_CHANNEL_HEALTH,
    default_channel=DEFAULT_ASR_CHANNEL, local_devices=local_asr_devices(_env_value("CHATVOICE_LOCAL_ASR_DEVICES")))
_PROBE_LOCK = threading.Lock()
_PROBE_LAST: dict[tuple[str, str], float] = {}
_PROBE_WORKERS = threading.BoundedSemaphore(3)
MEETING_NOTES_MODEL = _env_value("CHATVOICE_MEETING_NOTES_MODEL", "CHATVOICE_OPENAI_API_MODEL", default="qwen3.7-plus")
MEETING_TITLE_MODEL = _env_value("CHATVOICE_MEETING_TITLE_MODEL", default="qwen3.6-flash")
MEETING_NOTES_PROVIDER = _env_value("CHATVOICE_MEETING_NOTES_PROVIDER", default="token-plan-chat-completions").strip().lower()
MEETING_TITLE_PROVIDER = _env_value("CHATVOICE_MEETING_TITLE_PROVIDER", default="token-plan-chat-completions").strip().lower()
MEETING_NOTES_CRS_PROFILE = _env_value("CHATVOICE_MEETING_NOTES_CRS_PROFILE").strip()
MEETING_NOTES_CRS_API_BASE = _env_value("CHATVOICE_MEETING_NOTES_CRS_API_BASE").strip().rstrip("/")
MEETING_NOTES_CRS_API_KEY = _env_value("CHATVOICE_MEETING_NOTES_CRS_API_KEY").strip()
ALLOWED_ASR_STREAM_SAMPLE_RATES = {8000, 16000, 24000, 48000}
MIN_ASR_STREAM_CHUNK_SECONDS = 0.5
MAX_ASR_STREAM_CHUNK_SECONDS = 10.0
MAX_ASR_STREAM_FRAME_BYTES = 256 * 1024
MAX_ASR_STREAM_JSON_FRAME_BYTES = 384 * 1024
MAX_ASR_STREAM_BUFFER_SECONDS = 20.0
ASR_STREAM_CONTEXT_SECONDS = 45.0
GUEST_ASR_STREAM_SECONDS = 10 * 60
ACCOUNT_ASR_STREAM_SECONDS = 2 * 60 * 60
MAX_ASR_STREAM_CHUNKS_PER_RECEIVE = 2
MAX_ASR_STREAM_CHUNKS_PER_CONNECTION = 20_000
SERVICE_STARTED_AT = time.time()
SERVICE_STARTED_MONOTONIC = time.monotonic()
REALTIME_CHANNEL_ID = "realtime-token-plan"
VOICECLONE_CHANNEL_ID = "voice-clone-qwen3"
VOICECLONE_PROVIDER, VOICECLONE_MODEL = SPEECH_MODELS["qwen3-tts"]
COSY_CHANNEL_ID = "voice-clone-cosyvoice3"
CLONE_LAB_CHANNEL_ID = "clone-lab"

def _prewarm_channel() -> str | None:
    for channel in ("funasr-gpu", "funasr-cpu"):
        if DEFAULT_ASR_CHANNEL in {"auto", channel} and _ASR_ROUTER.enabled(channel):
            return channel
    return None


ASR_CHANNELS: dict[str, dict[str, Any]] = {
    "auto": {"label": "自动（优先 Agent Plan）", "engine": "router", "status": "ready"},
    PLAN_CHANNEL: {"label": "火山 Agent Plan", "engine": "volcengine-ws", "status": "configured" if _ASR_ROUTER.settings.configured else "needs-config", "api_key_configured": bool(_ASR_ROUTER.settings.key), "user_audio_allowed": _ASR_ROUTER.settings.user_audio_allowed},
    DOUBAO_CHANNEL: {
        "label": "豆包网页 ASR（实验）", "engine": "doubao-web", "status": "experimental",
        "experimental": True, "requires_api_key": False, "sample_rates": [16000],
        "notes": "音频发送到豆包服务端；无需 API Key。非官方网页协议，可能失效；只用于手动选择，不参与自动回退。",
    },
    "api-server": {
        "label": "自托管 Qwen3-ASR" if QWEN_ASR else "ASR API Server / managed API",
        "engine": "qwen3-asr" if QWEN_ASR else "api",
        "status": "ready" if ASR_API_URL else "needs-config",
        "url_configured": bool(ASR_API_URL),
        "endpoint_host": urlparse(ASR_API_URL).netloc if ASR_API_URL else None,
        "api_key_configured": bool(ASR_API_KEY),
        "notes": "推荐生产通道：后端通过 HTTP API 调用云 ASR 或自建 GPU ASR server。",
    },
    "funasr-gpu": {
        "label": "FunASR GPU（CUDA PyTorch + SenseVoiceSmall）",
        "engine": "funasr",
        "device": FUNASR_GPU_DEVICE,
        "status": "persistent-prewarm" if ASR_PREWARM and _prewarm_channel() == "funasr-gpu" else "on-demand",
        "notes": "在本地 GPU 运行。可选择预热或首次识别时加载。",
    },
    "funasr-cpu": {
        "label": "FunASR CPU",
        "engine": "funasr",
        "device": "cpu",
        "status": "persistent-prewarm" if ASR_PREWARM and _prewarm_channel() == "funasr-cpu" else "on-demand",
        "notes": "可独立用于本地 CPU 转写，也可用于自动回退。",
    },
    "stub-local": {
        "label": "本地合同通道（无模型，用于体验/回归）",
        "engine": "stub",
        "device": "cpu",
        "status": "ready",
        "notes": "用于打通上传/录音/公网 smoke；不代表识别质量。",
    },
}

app = FastAPI(title="ChatVoice", version=__version__)
logger = logging.getLogger("chatvoice")
ASR_CHANNELS = {key: value for key, value in ASR_CHANNELS.items() if _ASR_ROUTER.enabled(key)}
_ASR_PREWARM_STATUS = "pending" if ASR_PREWARM else "disabled"
_FUNASR_MODELS: dict[tuple[str, str], Any] = {}
_FUNASR_MODEL_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_FUNASR_CACHE_LOCK = threading.Lock()
_ASR_HEALTH_LOCK = threading.Lock()
_ASR_HEALTH: dict[str, Any] = {
    "inflight": 0,
    "last_started_at": None,
    "last_success_at": None,
    "last_error_at": None,
    "last_channel": None,
    "last_elapsed_ms": None,
    "last_text_chars": None,
    "last_error_type": None,
    "last_error_message": None,
}
MEETING_DB_PATH = _RUNTIME_PATHS.database_path
_MEETING_DB_LOCK = threading.Lock()
AUTH_COOKIE_NAME = "meeting_session"
AUTH_SESSION_DAYS = 30
COPILOT_ENABLED = _env_bool("CHATVOICE_COPILOT_ENABLED")
COPILOT_AUTO_PREPARE = _env_bool("CHATVOICE_COPILOT_AUTO_PREPARE")
COPILOT_THINKING_MODE = _env_value("CHATVOICE_COPILOT_THINKING_MODE", default="provider-default").strip().lower()
MAX_COPILOT_MATERIAL_BYTES = 2 * 1024 * 1024
COPILOT_MATERIAL_ENVELOPE_BYTES = 64 * 1024
COPILOT_JSON_REQUEST_BYTES = 1024 * 1024
MAX_COPILOT_MATERIALS = 12
MAX_COPILOT_TEXT_CHARS = 120_000
COPILOT_TOTAL_CONTENT_BUDGET_CHARS = copilot_context.LIVE_CONTEXT_BUDGET_CHARS
COPILOT_MAX_TOKENS = 384
COPILOT_SSE_MAX_LINE_BYTES = 16 * 1024
COPILOT_SSE_MAX_EVENT_BYTES = 12 * 1024
COPILOT_SSE_MAX_STREAM_BYTES = 128 * 1024
COPILOT_SSE_MAX_EVENTS = 128
COPILOT_OUTPUT_MAX_CHARS = 16_000
COPILOT_OUTPUT_MAX_BYTES = 48 * 1024
COPILOT_PROVIDER_READ_TIMEOUT_SECONDS = 15
COPILOT_STREAM_DEADLINE_SECONDS = 60
PASSWORD_ITERATIONS = 310_000
MAX_MEETING_TAGS = 24
MAX_MEETING_TAG_LENGTH = 40
MEETING_TAG_FORBIDDEN_CHARS = set('<>"`\\')
MEETING_AUDIO_DIR = _RUNTIME_PATHS.data_dir / "meeting-audio"
# Copied TTS Lab release (listening samples); never part of git or the wheel.
VOICE_LIBRARY_DIR = _RUNTIME_PATHS.data_dir / "voice-library"
MUSIC_SAMPLES_DIR = _RUNTIME_PATHS.data_dir / "music-samples"
AUDIO_UPLOAD_TEMP_DIR = _RUNTIME_PATHS.temp_dir / "audio-uploads"
MAX_RETAINED_AUDIO_BYTES = 128 * 1024 * 1024
MAX_IMPORTED_AUDIO_BYTES = 128 * 1024 * 1024
ASR_SINGLE_REQUEST_BYTES = 12 * 1024 * 1024
MEETING_IMPORT_TIMEOUT_SECONDS = 900
AUDIO_UPLOAD_CHUNK_BYTES = 1024 * 1024
AUDIO_UPLOAD_ENVELOPE_BYTES = 64 * 1024
SUPPORTED_AUDIO_TYPES: dict[str, tuple[str, str]] = {
    "wav": (".wav", "audio/wav"),
    "mp3": (".mp3", "audio/mpeg"),
    "webm": (".webm", "audio/webm"),
    "ogg": (".ogg", "audio/ogg"),
    "mp4": (".m4a", "audio/mp4"),
    "flac": (".flac", "audio/flac"),
}
def _upload_request_limit(path: str) -> int:
    if path == '/api/teoread':
        return 4096
    if path == '/api/copilot/materials':
        return MAX_COPILOT_MATERIAL_BYTES + COPILOT_MATERIAL_ENVELOPE_BYTES
    if path in {'/api/copilot/answer/stream', '/api/copilot/prepare'}:
        return COPILOT_JSON_REQUEST_BYTES
    return (MAX_RETAINED_AUDIO_BYTES if path.endswith('/audio') else MAX_IMPORTED_AUDIO_BYTES) + AUDIO_UPLOAD_ENVELOPE_BYTES


app.add_middleware(AudioUploadLimits, limit_for_path=_upload_request_limit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1", "http://localhost", "http://127.0.0.1:18087", "http://localhost:18087"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)


class TTSRequest(BaseModel):
    save: bool = Field(default=False, strict=True)
    text: str = Field(..., min_length=1, max_length=800)
    voice: str | None = Field(None, min_length=1, max_length=80, pattern=r'^[\x20-\x7e]+$')
    format: str = Field("mp3", pattern="^(mp3|wav)$")
    channel: str | None = Field(None, min_length=1, max_length=80, pattern=r"^[a-z0-9-]+$")


class MeetingNotesRequest(BaseModel):
    transcript: str = Field(..., min_length=1, max_length=20000)
    instruction: str = Field("输出中文会议纪要：先给实时摘要，再给润色修复后的逐段记录、待办、风险和未决问题。", max_length=1000)
    model: str | None = Field(default=None, max_length=120)


class MeetingNotesChatMessage(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    text: str = Field(..., min_length=1, max_length=4000)


class TodoGenerateRequest(BaseModel):
    summary: str = Field(..., min_length=1, max_length=20000, pattern=r"\S")


class TodoReviseRequest(BaseModel):
    summary: str = Field("", max_length=20000)
    current_todo: str = Field(..., min_length=1, max_length=20000, pattern=r"\S")
    instruction: str = Field(..., min_length=1, max_length=2000, pattern=r"\S")
    messages: list[MeetingNotesChatMessage] = Field(default_factory=list, max_length=12)


class _TodoModelRequest(MeetingNotesRequest):
    # Internal composition of individually bounded summary/Todo/history fields.
    transcript: str = Field(..., min_length=1, max_length=100000)
    instruction: str = Field(..., max_length=6000)


class MeetingNotesReviseRequest(BaseModel):
    transcript: str = Field(..., min_length=1, max_length=20000)
    current_summary: str = Field(..., min_length=1, max_length=20000)
    instruction: str = Field(..., min_length=1, max_length=2000)
    messages: list[MeetingNotesChatMessage] = Field(default_factory=list, max_length=40)
    model: str | None = Field(default=None, max_length=120)


class MeetingTitleRequest(BaseModel):
    transcript: str = Field(..., min_length=1, max_length=4000)
    model: str | None = Field(default=None, max_length=120)


class StoredTranscriptSegment(BaseModel):
    speaker: str = Field("说话人 1", max_length=80)
    time: str = Field("00:00", max_length=20)
    text: str = Field(..., min_length=1, max_length=5000)


class MeetingRecordInput(BaseModel):
    title: str = Field("新录音", max_length=120)
    created_at: str = Field(..., min_length=1, max_length=64)
    updated_at: str = Field(..., min_length=1, max_length=64)
    duration_seconds: int = Field(0, ge=0, le=24 * 60 * 60)
    tags: list[str] = Field(default_factory=list, max_length=MAX_MEETING_TAGS)
    transcript_segments: list[StoredTranscriptSegment] = Field(default_factory=list, max_length=10000)
    summary_title: str = Field("", max_length=500)
    summary_content: str = Field("", max_length=20000)
    summary_customized: bool = False
    summary_chat_messages: list[MeetingNotesChatMessage] = Field(default_factory=list, max_length=100)
    todo_markdown: str = Field("", max_length=20000)
    todo_chat_messages: list[MeetingNotesChatMessage] = Field(default_factory=list, max_length=100)
    audio_retention: bool = False
    meeting_mode: str | None = Field(default=None, pattern="^(recognition|recording)$")
    expected_generation: int | None = Field(default=None, ge=0)
    expected_updated_at: str | None = Field(default=None, min_length=1, max_length=64)
    capture_token: str = Field(default="", max_length=180)


class MeetingCaptureStartRequest(BaseModel):
    meeting_mode: str = Field(..., pattern="^(recognition|recording)$")
    capture_token: str = Field(..., min_length=8, max_length=180, pattern="^[A-Za-z0-9_-]+$")


class MeetingCaptureResumeRequest(MeetingCaptureStartRequest):
    expected_generation: int = Field(..., ge=0)
    expected_updated_at: str = Field(..., min_length=1, max_length=64)
    recover: bool = Field(default=False, strict=True)


class MeetingCaptureFinishRequest(BaseModel):
    capture_token: str = Field(..., min_length=8, max_length=180, pattern="^[A-Za-z0-9_-]+$")


class StoredConversationMessage(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    text: str = Field(..., min_length=1, max_length=5000)


class TurnMessage(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    text: str = Field(..., min_length=1, max_length=500)


class TurnRequest(BaseModel):
    messages: list[TurnMessage] = Field(..., min_length=1, max_length=7)


class ConversationRecordInput(BaseModel):
    title: str = Field("新对话", max_length=120)
    model: str = Field(REALTIME_MODEL, min_length=1, max_length=120)
    voice: str = Field(DEFAULT_VOICE, min_length=1, max_length=80)
    created_at: str = Field(..., min_length=1, max_length=64)
    updated_at: str = Field(..., min_length=1, max_length=64)
    messages: list[StoredConversationMessage] = Field(default_factory=list, max_length=200)


class AccountCredentials(BaseModel):
    account: str = Field(..., min_length=3, max_length=80, validation_alias=AliasChoices("account", "username"))
    password: str = Field(..., min_length=8, max_length=128)
    next: str = Field("/", max_length=2048)


class ApiTokenCreateRequest(BaseModel):
    name: str = Field("automation", min_length=1, max_length=80)
    expires_days: int | None = Field(default=None, ge=1, le=365)
    scopes: list[str] = Field(default_factory=lambda: ["read:meetings", "read:conversations"], max_length=12)


class CopilotAnswerRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    transcript: str = Field("", max_length=50000)
    instructions: str = Field("", max_length=2000)
    answer_style: str = Field("简短中文，可直接在会中念出。", max_length=800)
    request_id: str = Field(..., min_length=1, max_length=120)
    transcript_revision: int = Field(0, ge=0)
    material_revision: int = Field(0, ge=0)


class CopilotPrepareRequest(CopilotAnswerRequest):
    pass


def _read_profile() -> dict[str, str]:
    """Return ChatVoice's active ChatEnv/process configuration.

    Canonical model settings use OpenAI-compatible names only. The process
    environment can override the active ChatEnv profile for one-shot service
    sessions, but ChatVoice no longer reads package-local dotenv files or
    Qwen/DashScope-specific key variables.
    """

    return dict(_CHATVOICE_ENV)


def _is_token_plan_key(key: str) -> bool:
    return key.strip().startswith("sk-sp")


def _token_plan_key() -> str:
    profile = _read_profile()
    key = (profile.get("CHATVOICE_OPENAI_API_KEY") or "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="系统音色未配置模型 Key：请在 ChatEnv ChatVoice profile 设置 Token Plan 的 CHATVOICE_OPENAI_API_KEY（sk-sp...）。")
    if not _is_token_plan_key(key):
        raise HTTPException(status_code=503, detail="系统音色拒绝使用非 Token Plan Key：CHATVOICE_OPENAI_API_KEY 必须是 sk-sp...，避免按量扣费。")
    return key


def _token_plan_base() -> str:
    profile = _read_profile()
    return profile.get("CHATVOICE_OPENAI_API_BASE", "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1").rstrip("/")


def _independent_text_values() -> dict[str, str]:
    return {
        f"CHATVOICE_MEETING_{purpose}_{suffix}": _env_value(f"CHATVOICE_MEETING_{purpose}_{suffix}")
        for purpose in ("NOTES", "TITLE")
        for suffix in ("API_BASE", "API_KEY", "MODEL")
    }


def _independent_text_settings(purpose: str, req_model: str | None = None):
    try:
        return text_api.resolve_text_settings(_independent_text_values(), purpose, req_model=req_model)
    except text_api.TextConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


def _meeting_text_provider(purpose: str) -> str:
    if text_api.text_status(_independent_text_values(), purpose) is not None:
        return "chat-completions"
    provider = (MEETING_NOTES_PROVIDER if purpose == "notes" else MEETING_TITLE_PROVIDER) or "token-plan-chat-completions"
    if provider in {"token-plan", "chat-completions", "token-plan-chat-completions"}:
        return "token-plan-chat-completions"
    if provider in {"crs", "crs-chat", "crs-chat-completions"}:
        return "crs-chat-completions"
    if provider in {"crs-responses", "openai-responses"}:
        return "crs-responses"
    raise HTTPException(status_code=503, detail=f"Unsupported CHATVOICE_MEETING_{purpose.upper()}_PROVIDER")


def _meeting_notes_provider() -> str:
    return _meeting_text_provider("notes")


def _is_trusted_crs_base(base: str) -> bool:
    try:
        url = urlparse(base)
        return bool(url.scheme == "https" and url.hostname and url.hostname.startswith("crs.")
                    and url.hostname.endswith(".wzhecnu.cn") and url.username is None
                    and url.password is None and url.port in (None, 443) and not url.query and not url.fragment)
    except ValueError:
        return False


def _meeting_notes_crs_settings(req_model: str | None = None, require_key: bool = True, *, purpose: str = "notes") -> dict[str, Any]:
    profile_values: dict[str, str] = {}
    profile_name = MEETING_NOTES_CRS_PROFILE
    if profile_name:
        profile_values = EnvStore(get_paths().envs_dir).load_profile(OpenAIConfig, profile_name)
        if not profile_values and require_key:
            raise HTTPException(status_code=503, detail=f"CRS profile not found: {profile_name}")
    base = (MEETING_NOTES_CRS_API_BASE or profile_values.get("OPENAI_API_BASE") or "").strip().rstrip("/")
    key = (MEETING_NOTES_CRS_API_KEY or profile_values.get("OPENAI_API_KEY") or "").strip()
    explicit_model = _env_value(f"CHATVOICE_MEETING_{purpose.upper()}_MODEL").strip()
    default_model = MEETING_NOTES_MODEL if purpose == "notes" else MEETING_TITLE_MODEL
    model = req_model or explicit_model or profile_values.get("OPENAI_API_MODEL") or default_model
    if base and not _is_trusted_crs_base(base):
        raise HTTPException(status_code=503, detail="Meeting notes CRS provider refuses non-CRS API base")
    if require_key and (not base or not key):
        raise HTTPException(status_code=503, detail="Meeting notes CRS provider is missing API base or key")
    return {"base": base, "key": key, "model": model, "profile": profile_name, "base_host": urlparse(base).netloc if base else None}


def _meeting_notes_model(req_model: str | None = None) -> str:
    independent = _independent_text_settings("notes", req_model)
    if independent is not None:
        return independent.model
    if req_model:
        return req_model
    if _meeting_notes_provider() in {"crs-chat-completions", "crs-responses"}:
        return str(_meeting_notes_crs_settings(require_key=False)["model"])
    profile = _read_profile()
    return profile.get("CHATVOICE_MEETING_NOTES_MODEL") or profile.get("CHATVOICE_OPENAI_API_MODEL") or MEETING_NOTES_MODEL


def _meeting_title_model(req_model: str | None = None) -> str:
    independent = text_api.text_status(_independent_text_values(), "title")
    if independent is not None:
        return req_model or independent["model"] or ""
    if req_model:
        return req_model
    if _meeting_text_provider("title").startswith("crs-"):
        return str(_meeting_notes_crs_settings(require_key=False, purpose="title")["model"])
    profile = _read_profile()
    return profile.get("CHATVOICE_MEETING_TITLE_MODEL") or profile.get("CHATVOICE_OPENAI_API_MODEL") or MEETING_TITLE_MODEL


def _utc_timestamp(epoch: float | None = None) -> str:
    return datetime.fromtimestamp(epoch or time.time(), tz=timezone.utc).isoformat()


def _record_asr_started(channel: str) -> None:
    with _ASR_HEALTH_LOCK:
        _ASR_HEALTH["inflight"] = int(_ASR_HEALTH.get("inflight") or 0) + 1
        _ASR_HEALTH["last_started_at"] = _utc_timestamp()
        _ASR_HEALTH["last_channel"] = channel


def _record_asr_success(channel: str, elapsed_ms: int, text_chars: int) -> None:
    if channel == PLAN_CHANNEL:
        _ASR_ROUTER.mark_available(speech_verified=text_chars > 0)
    elif channel in ASR_CHANNELS and channel not in {"auto", "stub-local"}:
        _ASR_ROUTER.mark_available(channel=channel)
    with _ASR_HEALTH_LOCK:
        _ASR_HEALTH["inflight"] = max(0, int(_ASR_HEALTH.get("inflight") or 0) - 1)
        _ASR_HEALTH["last_success_at"] = _utc_timestamp()
        _ASR_HEALTH["last_channel"] = channel
        _ASR_HEALTH["last_elapsed_ms"] = elapsed_ms
        _ASR_HEALTH["last_text_chars"] = text_chars
        _ASR_HEALTH["last_error_type"] = None
        _ASR_HEALTH["last_error_message"] = None


def _record_asr_error(channel: str, exc: Exception) -> None:
    # Only channel-level failures change a channel's shown health; bad input does not.
    if channel in ASR_CHANNELS and isinstance(exc, (PlanError, DoubaoError, ApiServerAsrError, FunasrUnavailableError)):
        _CHANNEL_HEALTH.record_failure(channel, str(getattr(exc, "reason", "") or "error"))
    with _ASR_HEALTH_LOCK:
        _ASR_HEALTH["inflight"] = max(0, int(_ASR_HEALTH.get("inflight") or 0) - 1)
        _ASR_HEALTH["last_error_at"] = _utc_timestamp()
        _ASR_HEALTH["last_channel"] = channel
        _ASR_HEALTH["last_error_type"] = type(exc).__name__
        _ASR_HEALTH["last_error_message"] = "识别通道失败；请检查配置或稍后重试。"


def _asr_health_summary() -> dict[str, Any]:
    with _FUNASR_CACHE_LOCK:
        warm_models = [f"{model}@{device}" for model, device in _FUNASR_MODELS]
    with _ASR_HEALTH_LOCK:
        recent = dict(_ASR_HEALTH)
    last_error_at = recent.get("last_error_at")
    last_success_at = recent.get("last_success_at")
    routing = _ASR_ROUTER.status(DEFAULT_ASR_CHANNEL)
    actual = routing["actual"]
    device = {"funasr-cpu": "cpu", "funasr-gpu": FUNASR_GPU_DEVICE}.get(actual)
    if recent.get("inflight"):
        status = "processing"
    elif actual is None or (actual == "api-server" and not ASR_API_URL):
        status = "unavailable"
    elif _ASR_PREWARM_STATUS == "failed" and not last_success_at:
        status = "degraded"
    elif last_error_at and (not last_success_at or str(last_error_at) > str(last_success_at)):
        status = "degraded"
    elif (actual != "stub-local" and f"{FUNASR_MODEL}@{device}" not in warm_models
          and _ASR_ROUTER.channel_health(actual)["state"] != "available"):
        status = "unverified"
    else:
        status = "ready"
    return {
        "status": status,
        "default_channel": DEFAULT_ASR_CHANNEL,
        "model": "Qwen3-ASR" if QWEN_ASR and actual == "api-server" else FUNASR_MODEL,
        "local_devices": list(_ASR_ROUTER.local_devices),
        "prewarm_status": _ASR_PREWARM_STATUS,
        "device": device,
        "funasr_model_warm": bool(warm_models),
        "warm_models": warm_models,
        "recent": recent,
        "channels": ASR_CHANNELS,
        "routing": routing,
        "user_message": (
            "No eligible ASR channel. Check your selection or server configuration."
            if status == "unavailable"
            else "ASR is currently processing audio. The first model load can take about a minute."
            if status == "processing"
            else "ASR recently failed; check last_error_type/message."
            if status == "degraded"
            else "An ASR route is configured but inference is not verified."
            if status == "unverified"
            else "ASR is ready."
        ),
    }


def _database_health_summary() -> dict[str, Any]:
    if not MEETING_DB_PATH.exists():
        parent_ready = MEETING_DB_PATH.parent.exists() and os.access(MEETING_DB_PATH.parent, os.W_OK)
        return {"ok": parent_ready, "status": "not-yet-created", "path": str(MEETING_DB_PATH)}
    try:
        connection = sqlite3.connect(f"file:{MEETING_DB_PATH}?mode=ro", uri=True, timeout=2)
        try:
            connection.execute("SELECT 1").fetchone()
        finally:
            connection.close()
    except Exception as exc:
        return {"ok": False, "status": "error", "error_type": type(exc).__name__, "message": str(exc)[:180]}
    return {"ok": True, "status": "ready", "path": str(MEETING_DB_PATH)}


def _meeting_notes_status() -> dict[str, Any]:
    independent = text_api.text_status(_independent_text_values(), "notes")
    if independent is not None:
        return independent
    provider = _meeting_notes_provider()
    status = {"provider": provider, "model": _meeting_notes_model()}
    if provider in {"crs-chat-completions", "crs-responses"}:
        settings = _meeting_notes_crs_settings(require_key=False)
        status.update(
            {
                "crs_profile": settings["profile"],
                "base_host": settings["base_host"],
                "key_configured": bool(settings["key"]),
            }
        )
    return status


def _meeting_title_status() -> dict[str, Any]:
    independent = text_api.text_status(_independent_text_values(), "title")
    if independent is not None:
        return independent
    provider = _meeting_text_provider("title")
    if provider.startswith("crs-"):
        settings = _meeting_notes_crs_settings(require_key=False, purpose="title")
        return {
            "provider": provider, "model": settings["model"], "base_host": settings["base_host"],
            "key_configured": bool(settings["key"]), "configured": bool(settings["key"] and settings["base"]),
        }
    profile = _read_profile()
    key = profile.get("CHATVOICE_OPENAI_API_KEY", "")
    return {
        "provider": "token-plan-chat-completions", "model": _meeting_title_model(),
        "base_host": urlparse(_token_plan_base()).hostname,
        "key_configured": bool(key), "configured": bool(key and _is_token_plan_key(key)),
    }


def _tts_values() -> dict[str, str]:
    return {f'CHATVOICE_TTS_{name}': os.environ.get(f'CHATVOICE_TTS_{name}', _CHATVOICE_ENV.get(f'CHATVOICE_TTS_{name}', ''))
            for name in tts_api.FIELDS}


def _voice_library() -> "voice_library.Library | None":
    return voice_library.load_library(VOICE_LIBRARY_DIR)


def _tts_settings():
    """Independent TTS settings plus voice-library voices the same channel and model can speak.

    The library default voice (for example 云舟 2.0) goes first, so it is also
    the default when a request names no voice.
    """
    settings = tts_api.resolve_tts_settings(_tts_values())
    library = _voice_library() if settings is not None else None
    if library is None:
        return settings
    known = {voice_id for voice_id, _ in settings.voices}
    merged = list(settings.voices) + [(voice_id, label) for voice_id, label, _ in
                                      library.synth_voices(provider=settings.provider, model=settings.model) if voice_id not in known]
    default = library.default_voice(voice_id for voice_id, _ in merged)
    if default:
        merged.sort(key=lambda item: item[0] != default)
    return dataclasses.replace(settings, voices=tuple(merged))


def _kokoro_status() -> dict[str, Any]:
    configured = kokoro_tts.configured(KOKORO_PYTHON)
    return {"provider": "kokoro", "model": kokoro_tts.MODEL, "configured": configured,
            "key_configured": False, "base_host": None, "max_chars": kokoro_tts.MAX_CHARS,
            "voices": [{"id": voice, "label": ("女声 " if voice.startswith("zf") else "男声 ") + voice[-3:]}
                       for voice in kokoro_tts.VOICES] if configured else [],
            "default_voice": kokoro_tts.VOICES[0] if configured else None}


def _tts_status() -> dict[str, Any]:
    return _kokoro_status() if KOKORO_PYTHON else _cloud_tts_status()


def _cloud_tts_status() -> dict[str, Any]:
    independent = tts_api.tts_status(_tts_values())
    if independent is not None:
        if independent.get('configured'):
            settings = _tts_settings()
            independent = {**independent, 'voices': [{'id': voice_id, 'label': label} for voice_id, label in settings.voices],
                           'default_voice': settings.voices[0][0]}
        return independent
    key = (_read_profile().get('CHATVOICE_OPENAI_API_KEY') or '').strip()
    return {'provider': 'qwen', 'base_host': urlparse(TOKEN_PLAN_TTS_WS).hostname, 'model': TTS_MODEL,
            'key_configured': bool(key), 'configured': bool(key and _is_token_plan_key(key)),
            'voices': [{'id': DEFAULT_VOICE, 'label': '龙安灵心'}, {'id': 'longanlufeng', 'label': '龙安鲁风'}],
            'default_voice': DEFAULT_VOICE}


def _safe_profile_summary() -> dict[str, Any]:
    profile = _read_profile()
    key = (profile.get("CHATVOICE_OPENAI_API_KEY") or "").strip()
    base = profile.get("CHATVOICE_OPENAI_API_BASE", "")
    parsed = urlparse(base) if base else None
    token_plan_key = _is_token_plan_key(key) if key else False
    return {
        "profile": "ChatEnv ChatVoice active profile + process env override",
        "chatenv_storage": "ChatVoice",
        "base_host": parsed.netloc if parsed else None,
        "base_path": parsed.path if parsed else None,
        "key_present": bool(key),
        "token_plan_key": token_plan_key,
        "voice_cloning_configured": _clone_configured(),
        "voice_cloning_provider": VOICECLONE_PROVIDER,
        "api_keys": {
            "asr_api_key_configured": bool(ASR_API_KEY),
            "model_api_key_configured": bool(key),
            "model_api_key_is_token_plan": token_plan_key,
            "voice_cloning_key_configured": False,
        },
        "asr_api": {
            "url_configured": bool(ASR_API_URL),
            "endpoint_host": urlparse(ASR_API_URL).netloc if ASR_API_URL else None,
            "api_key_configured": bool(ASR_API_KEY),
        },
        "voiceclone_api": {
            "url_configured": _clone_configured(),
            "mode": "qwen3-one-shot",
            "requires_reference_text": True,
        },
        "tts_model": _tts_status()['model'],
        "tts": _tts_status(),
        "audio_channels": _audio_channels(),
        "meeting_notes": _meeting_notes_status(),
        "meeting_title": _meeting_title_status(),
        "meeting_title_model": _meeting_title_model(),
        "realtime_model": REALTIME_MODEL,
        "asr_channels": ASR_CHANNELS,
        "asr_default_channel": DEFAULT_ASR_CHANNEL,
        "asr_health": _asr_health_summary(),
        "asr_contract": "multi-channel raw_text + corrected_text + public-board event",
        "tts_websocket_url_shape": TOKEN_PLAN_TTS_WS.replace("token-plan.cn-beijing.maas.aliyuncs.com", "[HOST]"),
        "realtime_websocket_url_shape": (TOKEN_PLAN_REALTIME_WS + "?model=" + REALTIME_MODEL).replace(
            "token-plan.cn-beijing.maas.aliyuncs.com", "[HOST]"
        ),
    }


_MODELS_CACHE: dict[str, Any] = {"at": None, "value": None}
MODELS_CACHE_SECONDS = 600
MODELS_LIST_TIMEOUT_SECONDS = 5


def _fetch_models() -> dict[str, Any]:
    # The provider's model list changes rarely; listing it on every page load made
    # /api/status take 5-20 seconds. Successful lists are reused for 10 minutes.
    cached_at = _MODELS_CACHE["at"]
    if cached_at is not None and time.monotonic() - cached_at < MODELS_CACHE_SECONDS:
        return dict(_MODELS_CACHE["value"])
    failed_at = _MODELS_CACHE.get("failed_at")
    if failed_at is not None and time.monotonic() - failed_at < 60:
        raise RuntimeError("model list unavailable (retrying in a minute)")
    key = _token_plan_key()
    url = _token_plan_base() + "/models"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": "qwen-audio-demo/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=MODELS_LIST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        _MODELS_CACHE["failed_at"] = time.monotonic()
        raise
    ids = [item.get("id") for item in payload.get("data", []) if isinstance(item, dict)]
    result = {"count": len(ids), "model_ids": ids}
    _MODELS_CACHE.update(at=time.monotonic(), value=dict(result))
    return result


def _realtime_model_allowed(model: str) -> bool:
    if not re.fullmatch(r"qwen-audio-[A-Za-z0-9._-]*realtime[A-Za-z0-9._-]*", model):
        return False
    configured = [value.strip() for value in _env_value("CHATVOICE_REALTIME_MODELS").split(",") if value.strip()]
    return not configured or model in configured


def _realtime_model_label(model: str) -> str:
    known = {"qwen-audio-3.0-realtime-plus": "Qwen Audio 3.0 Realtime Plus"}
    return known.get(model, model.replace("qwen-audio-", "Qwen Audio ").replace("-realtime-", " Realtime ").title())


def _available_realtime_models() -> list[dict[str, str]]:
    model_ids = _fetch_models().get("model_ids", [])
    available = [model for model in model_ids if isinstance(model, str) and _realtime_model_allowed(model)]
    if not available:
        available = [REALTIME_MODEL]
    return [{"id": model, "label": _realtime_model_label(model)} for model in dict.fromkeys(available)]


def _tts_blocking(req: TTSRequest) -> dict[str, Any]:
    if req.channel == kokoro_tts.CHANNEL or (not req.channel and KOKORO_PYTHON):
        started = time.monotonic()
        voice = req.voice or kokoro_tts.VOICES[0]
        audio = kokoro_tts.synthesize(KOKORO_PYTHON, req.text, voice, req.format)
        return {"audio": audio, "provider": "kokoro", "model": kokoro_tts.MODEL, "voice": voice,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "sha256_12": hashlib.sha256(audio).hexdigest()[:12]}
    if req.channel == "tts-token-plan":
        return _legacy_tts_blocking(req)
    settings = _tts_settings()
    if settings is not None:
        return tts_api.synthesize(settings, req.text, voice=req.voice, format=req.format)
    return _legacy_tts_blocking(req)


def _legacy_tts_blocking(req: TTSRequest) -> dict[str, Any]:
    key = _token_plan_key()
    dashscope.api_key = key
    dashscope.base_websocket_api_url = TOKEN_PLAN_TTS_WS
    audio_format = AudioFormat.MP3_22050HZ_MONO_256KBPS if req.format == "mp3" else AudioFormat.WAV_24000HZ_MONO_16BIT
    started = time.time()
    synthesizer = SpeechSynthesizer(model=TTS_MODEL, voice=req.voice or DEFAULT_VOICE, format=audio_format)
    audio = synthesizer.call(req.text)
    if not audio:
        raise RuntimeError("TTS returned empty audio")
    return {
        "audio": audio,
        "elapsed_ms": round((time.time() - started) * 1000),
        "request_id": getattr(synthesizer, "get_last_request_id", lambda: None)(),
        "first_package_delay_ms": getattr(synthesizer, "get_first_package_delay", lambda: None)(),
        "sha256_12": hashlib.sha256(audio).hexdigest()[:12],
    }


install_login_ui(app, STATIC_DIR)


@app.get("/", response_class=HTMLResponse)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/copilot", response_class=HTMLResponse)
def copilot_page() -> FileResponse:
    # Explicit beta API opt-in must not reopen a public web product.
    raise HTTPException(status_code=404, detail="会中助手为内部 beta，暂不提供网页入口")


@app.get("/assets/transcript-state.js")
def transcript_state_asset() -> FileResponse:
    return FileResponse(STATIC_DIR / "transcript-state.js", media_type="text/javascript")


@app.get("/assets/mobile-audio.js")
def mobile_audio_asset() -> FileResponse:
    return FileResponse(STATIC_DIR / "mobile-audio.js", media_type="text/javascript")


@app.head("/")
def index_head() -> Response:
    return Response(status_code=200, media_type="text/html")


@app.get("/api/status")
def status(models: bool = True) -> JSONResponse:
    result = _safe_profile_summary()
    if not models:
        # The web page does not need the provider model list; skip the slow upstream call.
        return JSONResponse(result)
    try:
        result["models"] = _fetch_models()
        result["models_ok"] = True
    except Exception as exc:  # keep status page usable if listing fails
        result["models_ok"] = False
        result["models_error"] = type(exc).__name__ + ": " + str(exc)[:300]
    return JSONResponse(result)


@app.get("/api/heartbeat")
def heartbeat() -> JSONResponse:
    database = _database_health_summary()
    asr = _asr_health_summary()
    # Optional inference channels have separate health. A provider outage must
    # never take a healthy web process out of rotation.
    ok = bool(database.get("ok"))
    return JSONResponse(
        {
            "ok": ok,
            "service": "chatvoice",
            "version": __version__,
            "timestamp": _utc_timestamp(),
            "uptime_seconds": round(time.monotonic() - SERVICE_STARTED_MONOTONIC, 3),
            "database": database,
            "asr": asr,
        }
    )


def _require_copilot_enabled() -> None:
    if not COPILOT_ENABLED:
        raise HTTPException(status_code=404, detail="会中助手未启用")


def _copilot_material_payload(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["material_id"],
        "filename": row["filename"],
        "content_type": row["content_type"],
        "preview": row["preview"],
        "byte_size": row["byte_size"],
        "created_at": row["created_at"],
    }


def _copilot_material_revision(connection: sqlite3.Connection, owner_id: str) -> int:
    row = connection.execute("SELECT count(*), coalesce(max(created_at), '') FROM copilot_materials WHERE owner_id = ?", (owner_id,)).fetchone()
    return abs(hash((row[0], row[1]))) % 1_000_000_000


@app.get("/api/copilot/status")
def copilot_status() -> JSONResponse:
    return JSONResponse({
        "enabled": COPILOT_ENABLED,
        "auto_prepare": COPILOT_AUTO_PREPARE,
        "thinking_mode": COPILOT_THINKING_MODE or "provider-default",
        "material_limits": {
            "max_count": MAX_COPILOT_MATERIALS,
            "max_bytes": MAX_COPILOT_MATERIAL_BYTES,
            "max_text_chars": MAX_COPILOT_TEXT_CHARS,
            "supported": sorted(["txt", "md", "markdown", "pdf", "docx"]),
        },
    })


@app.get("/api/copilot/materials")
def copilot_list_materials(request: Request) -> JSONResponse:
    _require_copilot_enabled()
    auth = _auth_row(request)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT * FROM copilot_materials WHERE owner_id = ? ORDER BY created_at DESC",
            (auth["user_id"],),
        ).fetchall()
        revision = _copilot_material_revision(connection, auth["user_id"])
    return JSONResponse({"materials": [_copilot_material_payload(row) for row in rows], "material_revision": revision})


@app.post("/api/copilot/materials")
async def copilot_upload_material(request: Request) -> JSONResponse:
    _require_copilot_enabled()
    auth = _auth_row(request)
    _require_csrf(request, auth)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="材料必须使用 multipart/form-data 上传")
    form = await request.form()
    try:
        file = form.get("file")
        if not isinstance(file, StarletteUploadFile):
            raise HTTPException(status_code=422, detail="缺少材料文件")
        filename = Path(file.filename or "material.txt").name[:160]
        data = await file.read(MAX_COPILOT_MATERIAL_BYTES + 1)
        if not data:
            raise HTTPException(status_code=400, detail="材料为空")
        if len(data) > MAX_COPILOT_MATERIAL_BYTES:
            raise HTTPException(status_code=413, detail="材料过大")
        try:
            text = parse_material_bytes(filename, data, text_cap=MAX_COPILOT_TEXT_CHARS)
        except MaterialParseError as exc:
            raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from None
        preview = text[:500]
        material_id = "mat_" + secrets.token_urlsafe(12)
        with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
            count = connection.execute("SELECT count(*) FROM copilot_materials WHERE owner_id = ?", (auth["user_id"],)).fetchone()[0]
            if count >= MAX_COPILOT_MATERIALS:
                raise HTTPException(status_code=400, detail=f"材料最多保留 {MAX_COPILOT_MATERIALS} 份")
            connection.execute(
                """
                INSERT INTO copilot_materials (owner_id, material_id, filename, content_type, text, preview, byte_size, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (auth["user_id"], material_id, filename, file.content_type or "application/octet-stream", text, preview, len(data), _iso_utc()),
            )
            connection.commit()
            row = connection.execute("SELECT * FROM copilot_materials WHERE owner_id = ? AND material_id = ?", (auth["user_id"], material_id)).fetchone()
            revision = _copilot_material_revision(connection, auth["user_id"])
        return JSONResponse({"material": _copilot_material_payload(row), "material_revision": revision})
    finally:
        await form.close()


@app.delete("/api/copilot/materials/{material_id}")
def copilot_delete_material(material_id: str, request: Request) -> JSONResponse:
    _require_copilot_enabled()
    auth = _auth_row(request)
    _require_csrf(request, auth)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        result = connection.execute(
            "DELETE FROM copilot_materials WHERE owner_id = ? AND material_id = ?",
            (auth["user_id"], material_id),
        )
        if result.rowcount < 1:
            raise HTTPException(status_code=404, detail="material not found")
        connection.commit()
        revision = _copilot_material_revision(connection, auth["user_id"])
    return JSONResponse({"deleted": True, "material_revision": revision})


def _copilot_documents(owner_id: str) -> tuple[list[copilot_context.MaterialDocument], int]:
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT material_id, filename, text FROM copilot_materials WHERE owner_id = ? ORDER BY created_at DESC",
            (owner_id,),
        ).fetchall()
        revision = _copilot_material_revision(connection, owner_id)
    docs = [copilot_context.MaterialDocument(row["material_id"], row["filename"], row["text"]) for row in rows]
    return docs, revision


def _copilot_messages(
    req: CopilotAnswerRequest,
    owner_id: str,
    *,
    total_budget: int | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, Any]], int]:
    total_budget = COPILOT_TOTAL_CONTENT_BUDGET_CHARS if total_budget is None else total_budget
    if not isinstance(total_budget, int) or total_budget <= 0:
        raise HTTPException(status_code=422, detail="会中助手上下文预算无效")
    system = copilot_context.LIVE_SYSTEM_PROMPT
    if len(system) >= total_budget:
        raise HTTPException(status_code=422, detail="会中助手上下文预算不足以保留当前问题")
    docs, material_revision = _copilot_documents(owner_id)
    snippets = copilot_context.retrieve_material_snippets(req.question + "\n" + req.transcript, docs)
    transcript_lines = [("会议", line.strip()) for line in req.transcript.splitlines() if line.strip()]
    directives = [req.answer_style]
    if req.instructions.strip():
        directives.append(req.instructions.strip())
    try:
        prompt = copilot_context.build_live_prompt(
            {
                # Instructions are present once as explicit directives; do not
                # duplicate them as pre-meeting context in the model request.
                "directives": directives,
                "documents": [(item.filename, item.text) for item in snippets],
                "lines": transcript_lines,
            },
            req.question,
            budget=total_budget - len(system),
        )
    except copilot_context.ContextBudgetError as exc:
        raise HTTPException(status_code=422, detail="会中助手上下文预算不足以保留当前问题") from exc
    evidence = [{"id": item.source_id, "filename": item.filename, "text": item.text, "score": item.score} for item in snippets]
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    if sum(len(message["content"]) for message in messages) > total_budget:
        raise HTTPException(status_code=422, detail="会中助手上下文超过安全预算")
    return messages, evidence, material_revision


async def _copilot_request_is_active(request: Request, owner_id: str) -> bool:
    try:
        if await request.is_disconnected():
            return False
        row = _auth_row(request, required=False)
        return row is not None and row["user_id"] == owner_id
    except Exception:
        return False


async def _watch_copilot_request(request: Request, owner_id: str, invalidated: threading.Event):
    """Invalidate a blocked provider read independently of response deltas."""
    try:
        while not invalidated.is_set():
            if not await _copilot_request_is_active(request, owner_id):
                return
            await asyncio.sleep(.02)
    finally:
        invalidated.set()


async def _copilot_answer_stream(req: CopilotAnswerRequest, request: Request, owner_id: str):
    provider = None
    watcher = None
    invalidated = threading.Event()
    try:
        if COPILOT_THINKING_MODE not in {"provider-default", "ark-disabled"}:
            raise HTTPException(status_code=503, detail="Invalid CHATVOICE_COPILOT_THINKING_MODE")
        settings = _independent_text_settings("notes", None)
        if settings is None:
            raise HTTPException(status_code=503, detail="会中助手需要配置会议纪要文本模型")
        messages, evidence, material_revision = _copilot_messages(req, owner_id)
        if not await _copilot_request_is_active(request, owner_id):
            invalidated.set()
            return
        watcher = asyncio.create_task(_watch_copilot_request(request, owner_id, invalidated))
        yield _sse_message("meta", {
            "request_id": req.request_id,
            "transcript_revision": req.transcript_revision,
            "material_revision": material_revision,
            "evidence": evidence,
            "thinking_mode": COPILOT_THINKING_MODE or "provider-default",
        })
        received = False
        provider = text_api.stream_text(
            settings,
            messages,
            timeout=COPILOT_PROVIDER_READ_TIMEOUT_SECONDS,
            thinking_mode=COPILOT_THINKING_MODE,
            max_tokens=COPILOT_MAX_TOKENS,
            max_line_bytes=COPILOT_SSE_MAX_LINE_BYTES,
            max_event_bytes=COPILOT_SSE_MAX_EVENT_BYTES,
            max_stream_bytes=COPILOT_SSE_MAX_STREAM_BYTES,
            max_events=COPILOT_SSE_MAX_EVENTS,
            max_output_chars=COPILOT_OUTPUT_MAX_CHARS,
            max_output_bytes=COPILOT_OUTPUT_MAX_BYTES,
            deadline=time.monotonic() + COPILOT_STREAM_DEADLINE_SECONDS,
            should_continue=lambda: not invalidated.is_set(),
        )
        async for delta in iterate_in_threadpool(provider):
            if not await _copilot_request_is_active(request, owner_id):
                invalidated.set()
                return
            received = received or bool(delta.strip())
            yield _sse_message("delta", {"text": delta})
        if not await _copilot_request_is_active(request, owner_id):
            invalidated.set()
            return
        if not received:
            yield _sse_message("error", {"message": "模型没有返回可用回答"})
            return
        yield _sse_message("done", {"request_id": req.request_id, "completion_marker": "copilot.answer.done", "model": settings.model})
    except HTTPException as exc:
        if await _copilot_request_is_active(request, owner_id):
            yield _sse_message("error", {"message": "会中助手暂时不可用，请检查配置或稍后重试。", "status": exc.status_code})
    except text_api.TextRequestError:
        if await _copilot_request_is_active(request, owner_id):
            yield _sse_message("error", {"message": "模型回答未完成，请重试。"})
    except asyncio.CancelledError:
        invalidated.set()
        raise
    except Exception as exc:
        logger.warning("Copilot stream failed: %s", type(exc).__name__)
        if await _copilot_request_is_active(request, owner_id):
            yield _sse_message("error", {"message": "会中助手请求失败，请重试。"})
    finally:
        invalidated.set()
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
        if provider is not None:
            try:
                provider.close()
            except Exception:
                pass


@app.post("/api/copilot/answer/stream")
async def copilot_answer_stream(req: CopilotAnswerRequest, request: Request) -> StreamingResponse:
    _require_copilot_enabled()
    auth = _auth_row(request)
    _require_csrf(request, auth)
    _independent_text_settings("notes", None)
    return StreamingResponse(
        _copilot_answer_stream(req, request, auth["user_id"]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.post("/api/copilot/prepare")
async def copilot_prepare(req: CopilotPrepareRequest, request: Request) -> StreamingResponse:
    _require_copilot_enabled()
    auth = _auth_row(request)
    _require_csrf(request, auth)
    if not COPILOT_AUTO_PREPARE:
        raise HTTPException(status_code=409, detail="后台准备未启用")
    _independent_text_settings("notes", None)
    return StreamingResponse(
        _copilot_answer_stream(req, request, auth["user_id"]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


def _turn_chat_enabled() -> bool:
    return TURN_CHAT_ENABLED and _meeting_notes_provider() == "crs-responses"


@app.get("/api/realtime/models")
def realtime_models(request: Request) -> JSONResponse:
    turn_enabled = _turn_chat_enabled()
    login_required = turn_enabled and not _auth_row(request, required=False)
    if turn_enabled:
        # Never block local recording on external model discovery. Advertise
        # configured native choices alongside the signed-in local option.
        ids = [v.strip() for v in _env_value("CHATVOICE_REALTIME_MODELS").split(",")]
        ids += (_MODELS_CACHE.get("value") or {}).get("model_ids", [])
        ids.append(REALTIME_MODEL)
        models = [{"id": item, "label": _realtime_model_label(item)} for item in dict.fromkeys(ids)
                  if isinstance(item, str) and _realtime_model_allowed(item)]
    else:
        try:
            models = _available_realtime_models()
        except Exception as exc:
            logger.warning("Realtime model discovery failed: %s", type(exc).__name__)
            models = []
    if not models:
        models = [{"id": REALTIME_MODEL, "label": _realtime_model_label(REALTIME_MODEL)}]
    default_model = REALTIME_MODEL if any(item["id"] == REALTIME_MODEL for item in models) else models[0]["id"]
    actual = _local_segment_route()
    if turn_enabled and not login_required:
        models.insert(0, {"id": "turn-chat", "label": "分轮对话 · 本地识别 + CRS"})
        default_model = "turn-chat"
    return JSONResponse({"default": default_model, "models": models, "turn_login_required": login_required,
                         "turn_asr": actual, "http_segments": actual is not None,
                         "realtime_failure": _CHANNEL_HEALTH.view(REALTIME_CHANNEL_ID)["reason"]},
                        headers={"Cache-Control": "private, no-store"})



@app.post("/api/realtime/turn")
def conversation_turn(req: TurnRequest, request: Request) -> JSONResponse:
    """One bounded account-scoped text turn. No audio or client-selected model."""
    auth = _auth_row(request)
    _require_csrf(request, auth)
    if not _turn_chat_enabled():
        raise HTTPException(404, "分轮对话未启用")
    if req.messages[-1].role != "user" or any(not item.text.strip() for item in req.messages):
        raise HTTPException(400, "请提供有效的发言内容")
    messages = [{"role": "system", "content": "你是语音对话助手。直接回答最后一个问题，使用简短自然的中文口语。最多三句话，控制在一百字以内，不要使用 Markdown。"}]
    messages.extend({"role": item.role, "content": item.text.strip()} for item in req.messages)
    with _TURN_LIMITS.admit(str(auth["user_id"]), "speech"):
        try:
            _, pieces, _ = _meeting_notes_responses_request(messages, None, 30, "chatvoice-turn-chat/0.1")
            reply = "".join(pieces).strip()
            if not reply:
                raise ValueError("empty response")
        except Exception as exc:
            _CHANNEL_HEALTH.record_failure("turn-chat", _channel_failure_reason(exc))
            raise HTTPException(502, "对话暂时没有收到回答，请稍后重试") from None
    _CHANNEL_HEALTH.record_ok("turn-chat")
    return JSONResponse({"text": reply[:500]}, headers={"Cache-Control": "private, no-store"})


def _validated_record_key(value: str, label: str) -> str:
    normalized = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", normalized):
        raise HTTPException(status_code=400, detail=f"invalid {label}")
    return normalized


def _normalize_meeting_tag_value(value: object) -> str:
    normalized = " ".join(str(value or "").strip().split())
    if not normalized or normalized.casefold() == "none":
        return ""
    if len(normalized) > MAX_MEETING_TAG_LENGTH:
        raise HTTPException(status_code=400, detail=f"meeting tag must be {MAX_MEETING_TAG_LENGTH} characters or fewer")
    if any(char in MEETING_TAG_FORBIDDEN_CHARS for char in normalized):
        raise HTTPException(status_code=400, detail="meeting tag contains unsupported characters")
    return normalized.casefold() if normalized.isascii() else normalized


def _normalize_meeting_tags(values: list[str] | tuple[str, ...] | None) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        tag = _normalize_meeting_tag_value(raw)
        if not tag:
            continue
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tag)
        if len(tags) > MAX_MEETING_TAGS:
            raise HTTPException(status_code=400, detail=f"meeting tags are limited to {MAX_MEETING_TAGS} values")
    return tags


def _meeting_tags_from_row(row: sqlite3.Row) -> list[str]:
    if "tags_json" not in row.keys():
        return []
    try:
        raw = json.loads(row["tags_json"])
        return _normalize_meeting_tags(raw if isinstance(raw, list) else [])
    except Exception:
        return []


def _normalized_account(value: str) -> str:
    account = value.strip().casefold()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.+@-]{2,79}", account):
        raise HTTPException(status_code=400, detail="账号需为 3–80 位字母、数字或 @ . _ + -")
    return account


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat()


def _password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)


def provision_managed_account(account: str, password: str, display_name: str | None = None) -> dict[str, str]:
    """Create an invited account from trusted server-side tooling; never exposed as an HTTP route."""
    normalized = _normalized_account(account)
    if not 8 <= len(password) <= 128:
        raise ValueError("password must be 8-128 characters")
    name = (display_name or normalized.split("@", 1)[0]).strip()
    if not 1 <= len(name) <= 256:
        raise ValueError("display name must be 1-256 characters")
    from chatlogin.credentials import hash_password
    from chatlogin.identity import Role
    password_hash = hash_password(password)
    now = _utc_now().timestamp()
    user_id = "usr_" + secrets.token_urlsafe(18)
    try:
        with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
            connection.execute(
                "INSERT INTO chatlogin_managed_users "
                "(account_instance, user_id, username, username_key, display_name, role, enabled, deleted, "
                "password_salt, password_digest, password_iterations, auth_revision, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, 0, ?, ?)",
                (
                    "chatvoice", user_id, normalized, normalized, name, Role.USER.value,
                    password_hash.salt, password_hash.digest, password_hash.iterations, now, now,
                ),
            )
            connection.commit()
    except sqlite3.IntegrityError as exc:
        raise ValueError("account already exists") from exc
    return {"id": user_id, "account": normalized, "display_name": name}


def _meeting_db() -> sqlite3.Connection:
    MEETING_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(MEETING_DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY,
            account TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            password_salt BLOB NOT NULL,
            password_hash BLOB NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            csrf_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES accounts(id) ON DELETE CASCADE
        )
        """
    )
    initialize_chatvoice_managed_schema(connection)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS api_tokens (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            name TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            token_prefix TEXT NOT NULL,
            scopes_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            last_used_at TEXT,
            expires_at TEXT,
            revoked_at TEXT,
            FOREIGN KEY (owner_id) REFERENCES accounts(id) ON DELETE CASCADE
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS meeting_records (
            owner_id TEXT NOT NULL,
            meeting_id TEXT NOT NULL,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            duration_seconds INTEGER NOT NULL DEFAULT 0,
            transcript_json TEXT NOT NULL DEFAULT '[]',
            summary_title TEXT NOT NULL DEFAULT '',
            summary_content TEXT NOT NULL DEFAULT '',
            summary_customized INTEGER NOT NULL DEFAULT 0,
            summary_chat_json TEXT NOT NULL DEFAULT '[]',
            preview TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (owner_id, meeting_id)
        )
        """
    )
    meeting_columns = {row[1] for row in connection.execute("PRAGMA table_info(meeting_records)").fetchall()}
    if "summary_customized" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN summary_customized INTEGER NOT NULL DEFAULT 0")
    if "summary_chat_json" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN summary_chat_json TEXT NOT NULL DEFAULT '[]'")
    if "tags_json" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'")
    if "todo_markdown" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN todo_markdown TEXT NOT NULL DEFAULT ''")
    if "todo_chat_json" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN todo_chat_json TEXT NOT NULL DEFAULT '[]'")
    if "audio_retention" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN audio_retention INTEGER NOT NULL DEFAULT 0")
    if "import_token" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN import_token TEXT NOT NULL DEFAULT ''")
    if "audio_generation" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN audio_generation INTEGER NOT NULL DEFAULT 0")
    needs_mode_migration = not {"meeting_mode", "mode_locked", "capture_state", "capture_token"}.issubset(meeting_columns)
    if "meeting_mode" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN meeting_mode TEXT NOT NULL DEFAULT ''")
    if "mode_locked" not in meeting_columns:
        # Existing meetings must fail closed: migration never makes old records blank.
        connection.execute("ALTER TABLE meeting_records ADD COLUMN mode_locked INTEGER NOT NULL DEFAULT 1")
    if "capture_state" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN capture_state TEXT NOT NULL DEFAULT 'finished'")
    if "capture_token" not in meeting_columns:
        connection.execute("ALTER TABLE meeting_records ADD COLUMN capture_token TEXT NOT NULL DEFAULT ''")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS meeting_audio_assets (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            meeting_id TEXT NOT NULL,
            storage_key TEXT NOT NULL UNIQUE,
            media_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            source TEXT NOT NULL,
            created_at TEXT NOT NULL,
            upload_token TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            UNIQUE (owner_id, meeting_id, upload_token),
            FOREIGN KEY (owner_id, meeting_id)
                REFERENCES meeting_records(owner_id, meeting_id) ON DELETE CASCADE
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS meeting_audio_owner_meeting "
        "ON meeting_audio_assets(owner_id, meeting_id, created_at)"
    )
    # Historical media stays in place. Segment rows are created only when a
    # meeting is continued, including the prior token so it cannot be reused.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS meeting_capture_segments (
            owner_id TEXT NOT NULL,
            meeting_id TEXT NOT NULL,
            generation INTEGER NOT NULL,
            capture_token TEXT NOT NULL,
            upload_token TEXT,
            PRIMARY KEY (owner_id, meeting_id, generation),
            UNIQUE (owner_id, meeting_id, capture_token),
            FOREIGN KEY (owner_id, meeting_id)
                REFERENCES meeting_records(owner_id, meeting_id) ON DELETE CASCADE
        )
        """
    )
    if needs_mode_migration:
        connection.execute(
            """UPDATE meeting_records
            SET meeting_mode = CASE
              WHEN audio_retention = 1 OR EXISTS (
                SELECT 1 FROM meeting_audio_assets AS audio
                WHERE audio.owner_id = meeting_records.owner_id
                  AND audio.meeting_id = meeting_records.meeting_id
              ) THEN 'recording' ELSE 'recognition' END
            WHERE meeting_mode NOT IN ('recognition', 'recording')"""
        )
        connection.execute(
            """UPDATE meeting_records
            SET meeting_mode = 'recording', audio_retention = 1, mode_locked = 1,
                capture_state = CASE WHEN capture_state = 'blank' THEN 'finished' ELSE capture_state END
            WHERE meeting_mode = 'recognition' AND EXISTS (
            SELECT 1 FROM meeting_audio_assets AS audio
            WHERE audio.owner_id = meeting_records.owner_id
              AND audio.meeting_id = meeting_records.meeting_id
            )"""
        )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS meeting_import_requests (
            owner_id TEXT NOT NULL,
            import_token TEXT NOT NULL,
            meeting_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK (status IN ('pending', 'completed', 'cancelled', 'failed')),
            created_at TEXT NOT NULL,
            PRIMARY KEY (owner_id, import_token)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS conversation_records (
            owner_id TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            title TEXT NOT NULL,
            model TEXT NOT NULL,
            voice TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            messages_json TEXT NOT NULL DEFAULT '[]',
            preview TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (owner_id, conversation_id)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS copilot_materials (
            owner_id TEXT NOT NULL,
            material_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            content_type TEXT NOT NULL,
            text TEXT NOT NULL,
            preview TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (owner_id, material_id),
            FOREIGN KEY (owner_id) REFERENCES accounts(id) ON DELETE CASCADE
        )
        """
    )
    connection.commit()
    return connection


_AUTH = AuthAdapter(
    lambda: _meeting_db(), lambda: _MEETING_DB_LOCK,
    lambda: _utc_now().timestamp(), ttl=AUTH_SESSION_DAYS * 24 * 60 * 60,
)
_USER_MANAGEMENT = install_user_management(
    app,
    connect=lambda: _meeting_db(),
    lock=lambda: _MEETING_DB_LOCK,
    clock=lambda: _utc_now().timestamp(),
    login_ui=app.state.login_ui,
    cookie_name=AUTH_COOKIE_NAME,
    ttl=AUTH_SESSION_DAYS * 24 * 60 * 60,
    origin=_env_value("CHATVOICE_PUBLIC_ORIGIN", default="http://127.0.0.1:18087"),
)


def _auth_row(request: Request, *, required: bool = True) -> Mapping[str, Any] | None:
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    if not token:
        if required:
            raise HTTPException(status_code=401, detail="请先登录")
        return None
    row = _AUTH.resolve_row(token)
    if row is None and required:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return row


def _require_csrf(request: Request, auth: Mapping[str, Any]) -> None:
    try:
        _AUTH.check_csrf(auth, request.headers.get("X-CSRF-Token", ""))
    except AccessDenied as exc:
        raise HTTPException(status_code=403, detail="无效的请求令牌") from exc


def _auth_payload(row: Mapping[str, Any], csrf_token: str | None = None) -> dict[str, Any]:
    role = row.get("role") if isinstance(row, dict) else (row["role"] if "role" in row.keys() else None)
    payload: dict[str, Any] = {
        "authenticated": True,
        "user": {
            "id": row["user_id"] if "user_id" in row.keys() else row["id"],
            "account": row["account"],
            "display_name": row["display_name"],
            **({"role": role} if role else {}),
        },
    }
    if csrf_token is not None:
        payload["csrf_token"] = csrf_token
    return payload


def _set_auth_cookie(response: JSONResponse, request: Request, token: str) -> None:
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip()
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=AUTH_SESSION_DAYS * 24 * 60 * 60,
        httponly=True,
        secure=request.url.scheme == "https" or forwarded_proto == "https",
        samesite="lax",
        path="/",
    )


@app.post("/api/auth/register")
def register() -> JSONResponse:
    raise HTTPException(status_code=403, detail="账号仅由管理员创建，暂不开放注册")


@app.post("/api/auth/login")
def login(credentials: AccountCredentials, request: Request) -> JSONResponse:
    account = _normalized_account(credentials.account)
    try:
        issued = _AUTH.login(account, credentials.password)
    except StoreFull as exc:
        raise HTTPException(status_code=503, detail="登录会话容量已满，请稍后重试") from exc
    if issued is None:
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    row = _AUTH.resolve_row(issued.token)
    if row is None:
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    payload = _auth_payload(row, row["csrf_token"])
    payload["next"] = safe_next(credentials.next)
    response = JSONResponse(payload)
    _set_auth_cookie(response, request, issued.token)
    return response


@app.get("/api/auth/session")
def auth_session(request: Request) -> JSONResponse:
    row = _auth_row(request, required=False)
    return JSONResponse(_auth_payload(row, row["csrf_token"]) if row else {"authenticated": False})


@app.post("/api/auth/logout")
def logout(request: Request) -> JSONResponse:
    row = _auth_row(request)
    _require_csrf(request, row)
    _AUTH.logout(request.cookies.get(AUTH_COOKIE_NAME))
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(AUTH_COOKIE_NAME, path="/")
    return response


API_TOKEN_SCOPES = {
    "read:meetings",
    "read:conversations",
    "speech:generate",
    "voices:read",
    "voices:write",
    "audio:read",
    "audio:write",
    "music:read",
    "music:generate",
    "music:write",
}
API_TOKEN_PREFIX = "cv_"


def _api_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_api_token_scopes(scopes: list[str] | tuple[str, ...] | None) -> list[str]:
    raw = ["read:meetings", "read:conversations"] if scopes is None else list(scopes)
    normalized: list[str] = []
    for scope in raw:
        value = str(scope or "").strip()
        if value not in API_TOKEN_SCOPES:
            raise HTTPException(status_code=400, detail=f"unsupported token scope: {value}")
        if value not in normalized:
            normalized.append(value)
    if not normalized:
        raise HTTPException(status_code=400, detail="at least one token scope is required")
    return normalized


def _api_token_payload(row: sqlite3.Row) -> dict[str, Any]:
    try:
        scopes = json.loads(row["scopes_json"])
    except Exception:
        scopes = []
    return {
        "id": row["id"],
        "name": row["name"],
        "prefix": row["token_prefix"],
        "scopes": scopes,
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "expires_at": row["expires_at"],
        "revoked_at": row["revoked_at"],
    }


def _create_api_token(connection: sqlite3.Connection, owner_id: str, request: ApiTokenCreateRequest) -> dict[str, Any]:
    fields_set = request.model_fields_set if hasattr(request, "model_fields_set") else getattr(request, "__fields_set__", set())
    requested_scopes = request.scopes if "scopes" in fields_set else None
    scopes = _normalize_api_token_scopes(requested_scopes)
    raw_token = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = _utc_now()
    expires_at = _iso_utc(now + timedelta(days=request.expires_days)) if request.expires_days else None
    token_id = "tok_" + secrets.token_urlsafe(12)
    connection.execute(
        """
        INSERT INTO api_tokens (id, owner_id, name, token_hash, token_prefix, scopes_json, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            token_id,
            owner_id,
            request.name.strip(),
            _api_token_hash(raw_token),
            raw_token[len(API_TOKEN_PREFIX): len(API_TOKEN_PREFIX) + 8],
            json.dumps(scopes, ensure_ascii=False),
            _iso_utc(now),
            expires_at,
        ),
    )
    row = connection.execute("SELECT * FROM api_tokens WHERE id = ?", (token_id,)).fetchone()
    return {"token": raw_token, "token_info": _api_token_payload(row)}


def _api_token_auth_row(request: Request, *, scope: str) -> sqlite3.Row:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.startswith(API_TOKEN_PREFIX):
        raise HTTPException(status_code=401, detail="missing API token")
    token_hash = _api_token_hash(token.strip())
    now = _utc_now()
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        account_columns = {column[1] for column in connection.execute("PRAGMA table_info(accounts)").fetchall()}
        account_select = "a.account, a.display_name"
        account_select += ", a.role AS account_role" if "role" in account_columns else ", 'user' AS account_role"
        if {"enabled", "deleted"}.issubset(account_columns):
            account_select += ", a.enabled AS account_enabled, a.deleted AS account_deleted"
        row = connection.execute(
            f"""
            SELECT t.*, {account_select}
            FROM api_tokens AS t JOIN accounts AS a ON a.id = t.owner_id
            WHERE t.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="invalid API token")
        if row["revoked_at"]:
            raise HTTPException(status_code=401, detail="revoked API token")
        if "account_deleted" in row.keys() and (bool(row["account_deleted"]) or not bool(row["account_enabled"])):
            raise HTTPException(status_code=401, detail="disabled API token owner")
        if row["expires_at"] and datetime.fromisoformat(row["expires_at"]) <= now:
            raise HTTPException(status_code=401, detail="expired API token")
        try:
            scopes = json.loads(row["scopes_json"])
        except Exception:
            scopes = []
        if scope not in scopes:
            raise HTTPException(status_code=403, detail="API token scope is not allowed")
        connection.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (_iso_utc(now), row["id"]))
        connection.commit()
    return row


def _validated_token_id(value: str) -> str:
    normalized = str(value or "").strip()
    if not re.fullmatch(r"tok_[A-Za-z0-9_-]{8,80}", normalized):
        raise HTTPException(status_code=400, detail="invalid token id")
    return normalized


@app.get("/api/tokens")
def list_api_tokens(request: Request) -> JSONResponse:
    owner_id = _auth_row(request)["user_id"]
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT * FROM api_tokens WHERE owner_id = ? ORDER BY created_at DESC LIMIT 100",
            (owner_id,),
        ).fetchall()
    return JSONResponse({"tokens": [_api_token_payload(row) for row in rows]}, headers={"Cache-Control": "no-store"})


@app.post("/api/tokens")
def create_api_token(token_request: ApiTokenCreateRequest, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        payload = _create_api_token(connection, auth["user_id"], token_request)
        connection.commit()
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@app.delete("/api/tokens/{token_id}")
def revoke_api_token(token_id: str, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    record_id = _validated_token_id(token_id)
    now = _iso_utc()
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        cursor = connection.execute(
            "UPDATE api_tokens SET revoked_at = COALESCE(revoked_at, ?) WHERE owner_id = ? AND id = ?",
            (now, auth["user_id"], record_id),
        )
        connection.commit()
    return JSONResponse({"revoked": cursor.rowcount > 0, "id": record_id}, headers={"Cache-Control": "no-store"})


_SPEECH_SERVICE: SpeechService | None = None
_SPEECH_SERVICE_LOCK = threading.Lock()


async def _speech_cloud(input: str, voice: str, response_format: str) -> SpeechAudio:
    """Explicit cloud selection only: never fall back to another billed provider."""
    try:
        settings = _tts_settings()
        if settings is None or settings.provider != "volcengine":
            raise SpeechError(503, "cloud_unavailable", "云舟语音服务尚未配置")
        result = await asyncio.to_thread(tts_api.synthesize, settings, input, voice=voice, format=response_format)
    except tts_api.TTSConfigurationError:
        raise SpeechError(503, "cloud_unavailable", tts_api.CONFIG_ERROR) from None
    except tts_api.TTSRequestError:
        raise SpeechError(502, "cloud_failed", tts_api.REQUEST_ERROR) from None
    return SpeechAudio(result["audio"], "audio/mpeg" if response_format == "mp3" else "audio/wav", settings.model, voice, provider="volcengine")


def _speech_service() -> SpeechService:
    global _SPEECH_SERVICE
    with _SPEECH_SERVICE_LOCK:
        if _SPEECH_SERVICE is None:
            try:
                settings = _tts_settings()
            except tts_api.TTSConfigurationError:
                settings = None
            voices = [{"id": voice_id, "name": label} for voice_id, label in settings.voices] if settings is not None and settings.provider == "volcengine" else []
            _SPEECH_SERVICE = SpeechService(CLONE_LAB_URL, RUNTIME_ROOT / "speech", lab_origin=CLONE_LAB_ORIGIN,
                                            cloud_adapter=_speech_cloud, cloud_voices=voices)
        return _SPEECH_SERVICE


def _audio_library() -> AudioLibrary:
    return AudioLibrary(RUNTIME_ROOT / "speech" / "generated")


install_speech_routes(app, authenticate=lambda request, **kw: _api_token_auth_row(request, **kw),
                      service_factory=lambda: _speech_service(), library_factory=lambda: _audio_library(),
                      session_auth=_auth_row, require_csrf=_require_csrf, **SPEECH_LIMITS)


_MUSIC_SERVICE: MusicService | None = None
_MUSIC_SERVICE_LOCK = threading.Lock()


def _music_config() -> MusicProviderConfig:
    keys = (
        "CHATVOICE_MUSIC_ACESTEP_URL",
        "CHATVOICE_MUSIC_ACESTEP_API_KEY",
        "CHATVOICE_MUSIC_ACESTEP_MODEL",
        "CHATVOICE_MUSIC_GEMINI_BASE",
        "CHATVOICE_MUSIC_GEMINI_API_KEY",
        "CHATVOICE_MUSIC_GEMINI_ALLOWED",
        "CHATVOICE_MUSIC_MINIMAX_BASE",
        "CHATVOICE_MUSIC_MINIMAX_API_KEY",
        "CHATVOICE_MUSIC_MINIMAX_MODEL",
        "CHATVOICE_MUSIC_MINIMAX_ALLOWED",
    )
    return MusicProviderConfig.from_env_map({key: _env_value(key) for key in keys})


def _music_library() -> MusicLibrary:
    return MusicLibrary(RUNTIME_ROOT / "music")


def _music_samples() -> MusicSampleLibrary:
    return MusicSampleLibrary(MUSIC_SAMPLES_DIR)


def _music_service() -> MusicService:
    global _MUSIC_SERVICE
    with _MUSIC_SERVICE_LOCK:
        if _MUSIC_SERVICE is None:
            _MUSIC_SERVICE = MusicService(_music_config(), _music_library(), runtime_root=RUNTIME_ROOT / "music")
        return _MUSIC_SERVICE


def _music_limit_int(key: str, default: int, maximum: int) -> int:
    raw = _env_value(key, default=str(default)).strip()
    if raw.isdigit() and 1 <= int(raw) <= maximum:
        return int(raw)
    return default


install_music_routes(
    app,
    authenticate=lambda request, **kw: _api_token_auth_row(request, **kw),
    service_factory=lambda: _music_service(),
    library_factory=lambda: _music_library(),
    samples_factory=lambda: _music_samples(),
    session_auth=_auth_row,
    require_csrf=_require_csrf,
    concurrency=_music_limit_int("CHATVOICE_MUSIC_CONCURRENCY", 1, 8),
    per_hour=_music_limit_int("CHATVOICE_MUSIC_PER_HOUR", 20, 240),
)


def _ensure_private_directory(path: Path) -> Path:
    if path.is_symlink():
        raise RuntimeError("audio storage directory must not be a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path.resolve()


def _detect_audio_type(header: bytes) -> tuple[str, str, str] | None:
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        kind = "wav"
    elif header.startswith(b"\x1aE\xdf\xa3"):
        kind = "webm"
    elif header.startswith(b"OggS"):
        kind = "ogg"
    elif header.startswith(b"fLaC"):
        kind = "flac"
    elif len(header) >= 12 and header[4:8] == b"ftyp":
        kind = "mp4"
    elif header.startswith(b"ID3") or (len(header) >= 2 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0):
        kind = "mp3"
    else:
        return None
    extension, media_type = SUPPORTED_AUDIO_TYPES[kind]
    return kind, extension, media_type


def _declared_audio_type_allowed(declared: str, detected: str) -> bool:
    normalized = str(declared or "").split(";", 1)[0].strip().lower()
    if not normalized or normalized == "application/octet-stream":
        return True
    aliases = {
        "wav": {"audio/wav", "audio/wave", "audio/x-wav"},
        "mp3": {"audio/mpeg", "audio/mp3"},
        "webm": {"audio/webm", "video/webm"},
        "ogg": {"audio/ogg", "application/ogg"},
        "mp4": {"audio/mp4", "audio/x-m4a", "video/mp4"},
        "flac": {"audio/flac", "audio/x-flac"},
    }
    return normalized in aliases[detected]


async def _stage_audio_upload(file: UploadFile, *, max_bytes: int) -> dict[str, Any]:
    temp_root = _ensure_private_directory(AUDIO_UPLOAD_TEMP_DIR)
    fd, name = tempfile.mkstemp(prefix=".meeting-audio-", dir=str(temp_root))
    path = Path(name)
    size = 0
    digest = hashlib.sha256()
    header = bytearray()
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as output:
            while True:
                chunk = await file.read(AUDIO_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(status_code=413, detail=f"audio file exceeds {max_bytes // (1024 * 1024)} MiB limit")
                if len(header) < 64:
                    header.extend(chunk[: 64 - len(header)])
                digest.update(chunk)
                output.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="audio file is empty")
        detected = _detect_audio_type(bytes(header))
        if detected is None:
            raise HTTPException(status_code=415, detail="unsupported or invalid audio container")
        kind, extension, media_type = detected
        if not _declared_audio_type_allowed(file.content_type or "", kind):
            raise HTTPException(status_code=415, detail="declared content type does not match audio container")
        return {
            "path": path,
            "size_bytes": size,
            "sha256": digest.hexdigest(),
            "extension": extension,
            "media_type": media_type,
        }
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _audio_storage_path(storage_key: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}\.(?:wav|mp3|webm|ogg|m4a|flac)", str(storage_key or "")):
        raise RuntimeError("invalid meeting audio storage key")
    root = _ensure_private_directory(MEETING_AUDIO_DIR)
    target = (root / storage_key).resolve()
    if target.parent != root:
        raise RuntimeError("meeting audio path escaped storage root")
    return target


def _remove_audio_files(storage_keys: list[str] | tuple[str, ...]) -> None:
    for storage_key in storage_keys:
        try:
            _audio_storage_path(storage_key).unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Meeting audio cleanup failed type=%s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="录音文件清理失败，请检查存储权限后重试") from None


def _meeting_audio_rows(connection: sqlite3.Connection, owner_id: str, meeting_id: str) -> list[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM meeting_audio_assets WHERE owner_id = ? AND meeting_id = ? ORDER BY created_at, rowid",
        (owner_id, meeting_id),
    ).fetchall()


def _audio_asset_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    meeting_id = row["meeting_id"]
    audio_id = row["id"]
    base = f"/api/meetings/{meeting_id}/audio/{audio_id}"
    return {
        "id": audio_id,
        "media_type": row["media_type"],
        "size_bytes": row["size_bytes"],
        "source": row["source"],
        "created_at": row["created_at"],
        "stream_url": base,
        "download_url": base + "/download",
    }


def _meeting_row_payload(
    row: sqlite3.Row,
    include_content: bool,
    *,
    audio_assets: list[sqlite3.Row] | tuple[sqlite3.Row, ...] | None = None,
) -> dict[str, Any]:
    meeting_mode = row["meeting_mode"] if "meeting_mode" in row.keys() and row["meeting_mode"] in {"recognition", "recording"} else (
        "recording" if "audio_retention" in row.keys() and bool(row["audio_retention"]) else "recognition"
    )
    payload: dict[str, Any] = {
        "id": row["meeting_id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "duration_seconds": row["duration_seconds"],
        "tags": _meeting_tags_from_row(row),
        "preview": row["preview"],
        "audio_retention": meeting_mode == "recording",
        "audio_generation": int(row["audio_generation"]) if "audio_generation" in row.keys() else 0,
        "meeting_mode": meeting_mode,
        "mode_locked": bool(row["mode_locked"]) if "mode_locked" in row.keys() else True,
        "capture_state": row["capture_state"] if "capture_state" in row.keys() else "finished",
    }
    if include_content:
        try:
            payload["transcript_segments"] = json.loads(row["transcript_json"])
        except Exception:
            payload["transcript_segments"] = []
        payload["summary_title"] = row["summary_title"]
        payload["summary_content"] = row["summary_content"]
        payload["summary_customized"] = bool(row["summary_customized"])
        try:
            payload["summary_chat_messages"] = json.loads(row["summary_chat_json"])
        except Exception:
            payload["summary_chat_messages"] = []
        payload["todo_markdown"] = row["todo_markdown"] if "todo_markdown" in row.keys() else ""
        try:
            messages = json.loads(row["todo_chat_json"]) if "todo_chat_json" in row.keys() else []
            payload["todo_chat_messages"] = messages if isinstance(messages, list) else []
        except (TypeError, ValueError):
            payload["todo_chat_messages"] = []
        payload["audio_assets"] = [_audio_asset_payload(asset) for asset in (audio_assets or [])]
    return payload


def _conversation_row_payload(row: sqlite3.Row, include_content: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": row["conversation_id"],
        "title": row["title"],
        "model": row["model"],
        "voice": row["voice"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "preview": row["preview"],
    }
    if include_content:
        try:
            payload["messages"] = json.loads(row["messages_json"])
        except Exception:
            payload["messages"] = []
    return payload


@app.get("/api/meetings")
def list_meetings(request: Request) -> JSONResponse:
    owner_id = _auth_row(request)["user_id"]
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? ORDER BY updated_at DESC LIMIT 100",
            (owner_id,),
        ).fetchall()
    return JSONResponse({"meetings": [_meeting_row_payload(row, False) for row in rows]})


@app.get("/api/meetings/{meeting_id}")
def get_meeting(meeting_id: str, request: Request) -> JSONResponse:
    owner_id = _auth_row(request)["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        row = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
            (owner_id, record_id),
        ).fetchone()
        audio_assets = _meeting_audio_rows(connection, owner_id, record_id) if row is not None else []
    if row is None:
        raise HTTPException(status_code=404, detail="meeting not found")
    return JSONResponse(_meeting_row_payload(row, True, audio_assets=audio_assets))


def _check_meeting_version(row: sqlite3.Row, generation: int | None, updated_at: str | None) -> None:
    # An unversioned client only knows the original capture. A continuation
    # or clear fences off earlier tabs even when they omit both preconditions.
    if row["audio_generation"] != (generation if generation is not None else 0):
        raise HTTPException(409, "录音已在其他窗口续录或清空，请重新打开会议")
    if updated_at is not None and updated_at != row["updated_at"]:
        raise HTTPException(409, "会议内容已更新，请重新打开会议")


@app.put("/api/meetings/{meeting_id}")
def upsert_meeting(meeting_id: str, record: MeetingRecordInput, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    segments = [segment.model_dump() for segment in record.transcript_segments]
    summary_chat_messages = [message.model_dump() for message in record.summary_chat_messages]
    tags = _normalize_meeting_tags(record.tags)
    preview = " ".join(segment["text"] for segment in segments)[:120]
    content_started = bool(segments) or record.duration_seconds > 0
    mode_locked = content_started or bool(record.summary_content.strip() or summary_chat_messages
                                          or record.todo_markdown.strip() or record.todo_chat_messages)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
            (owner_id, record_id),
        ).fetchone()
        versioned = record.expected_generation is not None or record.expected_updated_at is not None
        if existing is None and (request.headers.get("if-match") == "*" or versioned):
            raise HTTPException(status_code=412, detail="该会议已删除，不能再次写入")
        if existing is not None:
            _check_meeting_version(existing, record.expected_generation, record.expected_updated_at)
            if existing["capture_state"] == "started" and (
                not record.capture_token or record.capture_token != existing["capture_token"]
            ):
                raise HTTPException(409, "录音由其他窗口持有，请先确认接续录音")
        requested_mode = record.meeting_mode if "meeting_mode" in record.model_fields_set else None
        if "audio_retention" in record.model_fields_set:
            legacy_mode = "recording" if record.audio_retention else "recognition"
            if requested_mode is not None and requested_mode != legacy_mode:
                raise HTTPException(status_code=409, detail="会议模式字段互相冲突")
            requested_mode = legacy_mode
        if existing is not None:
            current_mode = existing["meeting_mode"]
            existing_locked = bool(existing["mode_locked"]) or any(
                str(existing[name] or "").strip() not in {"", "[]"}
                for name in ("summary_content", "summary_chat_json", "todo_markdown", "todo_chat_json")
            )
            if requested_mode is not None and existing_locked and requested_mode != current_mode:
                raise HTTPException(status_code=409, detail="会议模式已锁定，不能切换纯识别与录音识别")
            mode_locked = mode_locked or existing_locked
            selected_mode = requested_mode or current_mode
        else:
            selected_mode = requested_mode or "recognition"
        connection.execute(
            """
            INSERT INTO meeting_records (
                owner_id, meeting_id, title, created_at, updated_at, duration_seconds,
                transcript_json, summary_title, summary_content, summary_customized,
                summary_chat_json, tags_json, preview, audio_retention, meeting_mode,
                mode_locked, capture_state, capture_token
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '')
            ON CONFLICT(owner_id, meeting_id) DO UPDATE SET
                title = excluded.title,
                updated_at = excluded.updated_at,
                duration_seconds = excluded.duration_seconds,
                transcript_json = excluded.transcript_json,
                summary_title = excluded.summary_title,
                summary_content = excluded.summary_content,
                summary_customized = excluded.summary_customized,
                summary_chat_json = excluded.summary_chat_json,
                tags_json = excluded.tags_json,
                preview = excluded.preview,
                audio_retention = excluded.audio_retention,
                meeting_mode = excluded.meeting_mode,
                mode_locked = MAX(meeting_records.mode_locked, excluded.mode_locked),
                capture_state = CASE WHEN meeting_records.capture_state = 'blank' AND excluded.capture_state = 'finished'
                    THEN 'finished' ELSE meeting_records.capture_state END
            """,
            (
                owner_id,
                record_id,
                record.title.strip() or "新录音",
                record.created_at,
                _iso_utc() if record.expected_updated_at == record.updated_at else record.updated_at,
                record.duration_seconds,
                json.dumps(segments, ensure_ascii=False),
                record.summary_title,
                record.summary_content,
                int(record.summary_customized),
                json.dumps(summary_chat_messages, ensure_ascii=False),
                json.dumps(tags, ensure_ascii=False),
                preview,
                int(selected_mode == "recording"),
                selected_mode,
                # Saved notes/Todo lock the mode, but do not end a not-yet-started capture.
                # A genuinely blank meeting can switch "keep recording" on and off.
                int(mode_locked),
                "finished" if content_started else "blank",
            ),
        )
        # Older clients do not know these fields: omission must preserve Todo.
        if "todo_markdown" in record.model_fields_set:
            connection.execute(
                "UPDATE meeting_records SET todo_markdown = ? WHERE owner_id = ? AND meeting_id = ?",
                (record.todo_markdown, owner_id, record_id),
            )
        if "todo_chat_messages" in record.model_fields_set:
            connection.execute(
                "UPDATE meeting_records SET todo_chat_json = ? WHERE owner_id = ? AND meeting_id = ?",
                (json.dumps([message.model_dump() for message in record.todo_chat_messages], ensure_ascii=False), owner_id, record_id),
            )
        row = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
            (owner_id, record_id),
        ).fetchone()
        audio_assets = _meeting_audio_rows(connection, owner_id, record_id)
        connection.commit()
    return JSONResponse(_meeting_row_payload(row, True, audio_assets=audio_assets))


@app.post("/api/meetings/{meeting_id}/capture/start")
def start_meeting_capture(meeting_id: str, capture: MeetingCaptureStartRequest, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    token = _validated_record_key(capture.capture_token, "capture token")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="meeting not found")
        if row["capture_state"] == "started" and row["capture_token"] == token and row["meeting_mode"] == capture.meeting_mode:
            assets = _meeting_audio_rows(connection, owner_id, record_id)
            return JSONResponse({"meeting": _meeting_row_payload(row, True, audio_assets=assets), "duplicate": True})
        if row["capture_state"] != "blank":
            raise HTTPException(status_code=409, detail="此会议已有录音过程，请重新打开会议后选择继续录音")
        if row["meeting_mode"] != capture.meeting_mode:
            raise HTTPException(status_code=409, detail="会议模式与开始请求不一致")
        connection.execute(
            "UPDATE meeting_records SET mode_locked = 1, capture_state = 'started', capture_token = ? WHERE owner_id = ? AND meeting_id = ?",
            (token, owner_id, record_id),
        )
        row = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)
        ).fetchone()
        assets = _meeting_audio_rows(connection, owner_id, record_id)
        connection.commit()
    return JSONResponse({"meeting": _meeting_row_payload(row, True, audio_assets=assets), "duplicate": False})


@app.post("/api/meetings/{meeting_id}/capture/resume")
def resume_meeting_capture(meeting_id: str, capture: MeetingCaptureResumeRequest, request: Request) -> JSONResponse:
    """Claim another segment without resetting the meeting or replacing any audio."""
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    token = _validated_record_key(capture.capture_token, "capture token")
    key = (owner_id, record_id)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        select = "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?"
        row = connection.execute(select, key).fetchone()
        if row is None:
            raise HTTPException(404, "meeting not found")
        if row["meeting_mode"] != capture.meeting_mode:
            raise HTTPException(409, "续录必须沿用原会议的录音模式")
        generation = capture.expected_generation + 1
        duplicate = (row["capture_state"] == "started" and row["capture_token"] == token
                     and row["audio_generation"] == generation)
        if not duplicate:
            _check_meeting_version(row, capture.expected_generation, capture.expected_updated_at)
            if row["capture_state"] == "started" and not capture.recover:
                raise HTTPException(409, "录音可能仍在其他窗口进行，请确认后再接续")
            if row["capture_state"] not in {"started", "finished"}:
                raise HTTPException(409, "空白会议请直接开始录音")
            previous = row["capture_token"]
            if previous:
                connection.execute(
                    """INSERT OR IGNORE INTO meeting_capture_segments (owner_id, meeting_id, generation, capture_token)
                       VALUES (?, ?, ?, ?)""", (*key, row["audio_generation"], previous),
                )
            try:
                connection.execute(
                    """INSERT INTO meeting_capture_segments (owner_id, meeting_id, generation, capture_token)
                       VALUES (?, ?, ?, ?)""", (*key, generation, token),
                )
            except sqlite3.IntegrityError:
                raise HTTPException(409, "续录需要新的录音标识") from None
            connection.execute(
                """UPDATE meeting_records
                   SET mode_locked = 1, capture_state = 'started', capture_token = ?, audio_generation = ?
                   WHERE owner_id = ? AND meeting_id = ?""", (token, generation, *key),
            )
            row = connection.execute(select, key).fetchone()
        assets = _meeting_audio_rows(connection, *key)
        connection.commit()
    return JSONResponse({"meeting": _meeting_row_payload(row, True, audio_assets=assets), "duplicate": duplicate})


@app.post("/api/meetings/{meeting_id}/capture/finish")
def finish_meeting_capture(meeting_id: str, capture: MeetingCaptureFinishRequest, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    token = _validated_record_key(capture.capture_token, "capture token")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="meeting not found")
        if row["capture_token"] != token or row["capture_state"] not in {"started", "finished"}:
            raise HTTPException(status_code=409, detail="录音收尾与当前会议不匹配")
        duplicate = row["capture_state"] == "finished"
        if not duplicate:
            connection.execute(
                "UPDATE meeting_records SET capture_state = 'finished' WHERE owner_id = ? AND meeting_id = ?",
                (owner_id, record_id),
            )
            row = connection.execute(
                "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)
            ).fetchone()
        assets = _meeting_audio_rows(connection, owner_id, record_id)
        connection.commit()
    return JSONResponse({"meeting": _meeting_row_payload(row, True, audio_assets=assets), "duplicate": duplicate})


@app.delete("/api/meetings/{meeting_id}")
def delete_meeting(meeting_id: str, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        storage_keys = [
            row["storage_key"]
            for row in _meeting_audio_rows(connection, owner_id, record_id)
        ]
        _remove_audio_files(storage_keys)
        cursor = connection.execute(
            "DELETE FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
            (owner_id, record_id),
        )
        connection.commit()
    return JSONResponse({"deleted": cursor.rowcount > 0, "id": record_id})


def _owned_audio_asset(owner_id: str, meeting_id: str, audio_id: str) -> sqlite3.Row:
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        row = connection.execute(
            """
            SELECT audio.* FROM meeting_audio_assets AS audio
            JOIN meeting_records AS meeting
              ON meeting.owner_id = audio.owner_id AND meeting.meeting_id = audio.meeting_id
            WHERE audio.owner_id = ? AND audio.meeting_id = ? AND audio.id = ?
            """,
            (owner_id, meeting_id, audio_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="meeting audio not found")
    return row


def _check_audio_upload(connection: sqlite3.Connection, owner_id: str, record_id: str,
                        token: str, upload: str, generation: int) -> sqlite3.Row | None:
    """Check before staging, then again in the write transaction after the await."""
    key = (owner_id, record_id)
    meeting = connection.execute(
        """SELECT audio_retention, audio_generation, meeting_mode, capture_state, capture_token
           FROM meeting_records WHERE owner_id = ? AND meeting_id = ?""", key,
    ).fetchone()
    if meeting is None:
        raise HTTPException(404, "meeting not found")
    _check_meeting_version(meeting, generation, None)
    if meeting["capture_token"] != token:
        raise HTTPException(409, "录音文件不属于当前会议的录音过程")
    if meeting["meeting_mode"] != "recording" or not meeting["audio_retention"]:
        raise HTTPException(409, "纯识别会议不保存或回放原始录音")
    segment = connection.execute(
        """SELECT upload_token FROM meeting_capture_segments
           WHERE owner_id = ? AND meeting_id = ? AND generation = ?""", (*key, generation),
    ).fetchone()
    duplicate = connection.execute(
        "SELECT * FROM meeting_audio_assets WHERE owner_id = ? AND meeting_id = ? AND upload_token = ?",
        (*key, upload),
    ).fetchone()
    if duplicate is not None:
        if segment is not None and segment["upload_token"] != upload:
            raise HTTPException(409, "上传标识已用于其他录音段")
        return duplicate
    if meeting["capture_state"] != "started":
        raise HTTPException(409, "录音文件不属于当前会议的录音过程")
    # Original captures, including pre-upgrade ones, have no segment row.
    if segment is None:
        occupied = connection.execute(
            "SELECT 1 FROM meeting_audio_assets WHERE owner_id = ? AND meeting_id = ? LIMIT 1", key,
        ).fetchone()
    else:
        occupied = segment["upload_token"]
    if occupied:
        raise HTTPException(409, "本段录音已保存，请勿重复上传")
    return None


@app.post("/api/meetings/{meeting_id}/audio")
async def finalize_meeting_audio(
    meeting_id: str,
    request: Request,
    file: UploadFile = File(...),
    upload_token: str = Form(...),
    capture_token: str = Form(...),
    generation: int = Form(0, ge=0),
) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    finalize_token = _validated_record_key(upload_token, "audio upload token")
    owned_capture_token = _validated_record_key(capture_token, "capture token")

    upload = (owner_id, record_id, owned_capture_token, finalize_token, generation)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        duplicate = _check_audio_upload(connection, *upload)
        if duplicate is not None:
            return JSONResponse({"audio": _audio_asset_payload(duplicate), "duplicate": True})

    staged = await _stage_audio_upload(file, max_bytes=MAX_RETAINED_AUDIO_BYTES)
    final_path: Path | None = None
    committed = False
    try:
        with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            duplicate = _check_audio_upload(connection, *upload)
            if duplicate is not None:
                return JSONResponse({"audio": _audio_asset_payload(duplicate), "duplicate": True})

            audio_id = "audio_" + secrets.token_urlsafe(12)
            storage_key = audio_id + staged["extension"]
            final_path = _audio_storage_path(storage_key)
            os.replace(staged["path"], final_path)
            final_path.chmod(0o600)
            try:
                connection.execute(
                    """
                    INSERT INTO meeting_audio_assets (
                        id, owner_id, meeting_id, storage_key, media_type, size_bytes,
                        source, created_at, upload_token, sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, 'recording', ?, ?, ?)
                    """,
                    (
                        audio_id,
                        owner_id,
                        record_id,
                        storage_key,
                        staged["media_type"],
                        staged["size_bytes"],
                        _iso_utc(),
                        finalize_token,
                        staged["sha256"],
                    ),
                )
                connection.execute(
                    """UPDATE meeting_capture_segments SET upload_token = ?
                       WHERE owner_id = ? AND meeting_id = ? AND generation = ?""",
                    (finalize_token, owner_id, record_id, generation),
                )
                connection.commit()
                committed = True
            except BaseException:
                connection.rollback()
                final_path.unlink(missing_ok=True)
                raise
            asset = connection.execute(
                "SELECT * FROM meeting_audio_assets WHERE id = ?",
                (audio_id,),
            ).fetchone()
        return JSONResponse({"audio": _audio_asset_payload(asset), "duplicate": False}, status_code=201)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Meeting recording storage failed type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="原始录音存储暂不可用，请重新打开会议核对保存状态或检查存储权限") from None
    finally:
        Path(staged["path"]).unlink(missing_ok=True)
        if final_path is not None and not committed:
            final_path.unlink(missing_ok=True)


def _meeting_audio_response(meeting_id: str, audio_id: str, request: Request, *, download: bool) -> StreamingResponse:
    owner_id = _auth_row(request)["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    asset_id = _validated_record_key(audio_id, "audio id")
    row = _owned_audio_asset(owner_id, record_id, asset_id)
    path = _audio_storage_path(row["storage_key"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="meeting audio file is unavailable")
    extension = Path(row["storage_key"]).suffix
    filename = f"meeting-{record_id}-{asset_id}{extension}"

    async def chunks():
        with path.open("rb") as audio_file:
            while True:
                chunk = audio_file.read(AUDIO_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk
                await asyncio.sleep(0)

    return StreamingResponse(
        chunks(),
        media_type=row["media_type"],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Length": str(path.stat().st_size),
            "Content-Disposition": f"{'attachment' if download else 'inline'}; filename=\"{filename}\"",
        },
    )


@app.get("/api/meetings/{meeting_id}/audio/{audio_id}")
def stream_meeting_audio(meeting_id: str, audio_id: str, request: Request) -> StreamingResponse:
    return _meeting_audio_response(meeting_id, audio_id, request, download=False)


@app.get("/api/meetings/{meeting_id}/audio/{audio_id}/download")
def download_meeting_audio(meeting_id: str, audio_id: str, request: Request) -> StreamingResponse:
    return _meeting_audio_response(meeting_id, audio_id, request, download=True)


@app.delete("/api/meetings/{meeting_id}/audio")
def delete_meeting_audio(meeting_id: str, request: Request, expected_generation: int | None = None,
                         expected_updated_at: str | None = None) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        meeting = connection.execute(
            "SELECT audio_generation, updated_at FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
            (owner_id, record_id),
        ).fetchone()
        if meeting is None:
            raise HTTPException(status_code=404, detail="meeting not found")
        _check_meeting_version(meeting, expected_generation, expected_updated_at)
        rows = _meeting_audio_rows(connection, owner_id, record_id)
        _remove_audio_files([row["storage_key"] for row in rows])
        next_generation = int(meeting["audio_generation"]) + 1
        connection.execute(
            """UPDATE meeting_records SET audio_generation = ?,
               capture_state = CASE WHEN capture_state = 'started' THEN 'finished' ELSE capture_state END
               WHERE owner_id = ? AND meeting_id = ?""", (next_generation, owner_id, record_id),
        )
        connection.execute(
            "DELETE FROM meeting_audio_assets WHERE owner_id = ? AND meeting_id = ?",
            (owner_id, record_id),
        )
        connection.commit()
    return JSONResponse({"deleted": len(rows), "id": record_id, "audio_generation": next_generation})


@app.get("/api/conversations")
def list_conversations(request: Request) -> JSONResponse:
    owner_id = _auth_row(request)["user_id"]
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT * FROM conversation_records WHERE owner_id = ? ORDER BY updated_at DESC LIMIT 100",
            (owner_id,),
        ).fetchall()
    return JSONResponse({"conversations": [_conversation_row_payload(row, False) for row in rows]})


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request) -> JSONResponse:
    owner_id = _auth_row(request)["user_id"]
    record_id = _validated_record_key(conversation_id, "conversation id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        row = connection.execute(
            "SELECT * FROM conversation_records WHERE owner_id = ? AND conversation_id = ?",
            (owner_id, record_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return JSONResponse(_conversation_row_payload(row, True))


@app.put("/api/conversations/{conversation_id}")
def upsert_conversation(conversation_id: str, record: ConversationRecordInput, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(conversation_id, "conversation id")
    messages = [message.model_dump() for message in record.messages]
    preview = next((message["text"] for message in reversed(messages) if message["text"].strip()), "")[:120]
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        if request.headers.get("if-match") == "*":
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT 1 FROM conversation_records WHERE owner_id = ? AND conversation_id = ?",
                (owner_id, record_id),
            ).fetchone()
            if existing is None:
                raise HTTPException(status_code=412, detail="该对话已删除，不能再次写入")
        connection.execute(
            """
            INSERT INTO conversation_records (
                owner_id, conversation_id, title, model, voice, created_at, updated_at, messages_json, preview
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, conversation_id) DO UPDATE SET
                title = excluded.title,
                model = excluded.model,
                voice = excluded.voice,
                updated_at = excluded.updated_at,
                messages_json = excluded.messages_json,
                preview = excluded.preview
            """,
            (
                owner_id,
                record_id,
                record.title.strip() or "新对话",
                record.model,
                record.voice,
                record.created_at,
                record.updated_at,
                json.dumps(messages, ensure_ascii=False),
                preview,
            ),
        )
        connection.commit()
        row = connection.execute(
            "SELECT * FROM conversation_records WHERE owner_id = ? AND conversation_id = ?",
            (owner_id, record_id),
        ).fetchone()
    return JSONResponse(_conversation_row_payload(row, True))


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(conversation_id, "conversation id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        cursor = connection.execute(
            "DELETE FROM conversation_records WHERE owner_id = ? AND conversation_id = ?",
            (owner_id, record_id),
        )
        connection.commit()
    return JSONResponse({"deleted": cursor.rowcount > 0, "id": record_id})


@app.get("/api/data/meetings")
def data_meetings(request: Request) -> JSONResponse:
    token_row = _api_token_auth_row(request, scope="read:meetings")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? ORDER BY updated_at DESC LIMIT 200",
            (token_row["owner_id"],),
        ).fetchall()
    return JSONResponse({"meetings": [_meeting_row_payload(row, False) for row in rows]})


@app.get("/api/data/meetings/{meeting_id}")
def data_meeting(meeting_id: str, request: Request) -> JSONResponse:
    token_row = _api_token_auth_row(request, scope="read:meetings")
    record_id = _validated_record_key(meeting_id, "meeting id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        row = connection.execute(
            "SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
            (token_row["owner_id"], record_id),
        ).fetchone()
        audio_assets = _meeting_audio_rows(connection, token_row["owner_id"], record_id) if row is not None else []
    if row is None:
        raise HTTPException(status_code=404, detail="meeting not found")
    return JSONResponse(_meeting_row_payload(row, True, audio_assets=audio_assets))


@app.get("/api/data/conversations")
def data_conversations(request: Request) -> JSONResponse:
    token_row = _api_token_auth_row(request, scope="read:conversations")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        rows = connection.execute(
            "SELECT * FROM conversation_records WHERE owner_id = ? ORDER BY updated_at DESC LIMIT 200",
            (token_row["owner_id"],),
        ).fetchall()
    return JSONResponse({"conversations": [_conversation_row_payload(row, False) for row in rows]})


@app.get("/api/data/conversations/{conversation_id}")
def data_conversation(conversation_id: str, request: Request) -> JSONResponse:
    token_row = _api_token_auth_row(request, scope="read:conversations")
    record_id = _validated_record_key(conversation_id, "conversation id")
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        row = connection.execute(
            "SELECT * FROM conversation_records WHERE owner_id = ? AND conversation_id = ?",
            (token_row["owner_id"], record_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return JSONResponse(_conversation_row_payload(row, True))


def _save_session_audio(request: Request, auth: Mapping[str, Any], audio: SpeechAudio) -> str:
    """Persist only an explicitly requested result, never input text or reference data."""
    current = _auth_row(request)
    _require_csrf(request, current)
    if current["user_id"] != auth["user_id"]:
        raise HTTPException(403, "账号已变更，请重新生成。")
    try:
        return _audio_library().save(str(auth["user_id"]), audio)["id"]
    except SpeechError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


def _teoread_allowed(auth: Mapping[str, Any] | None) -> bool:
    if not auth or not TEOREAD_OWNER_ID or str(auth["user_id"]) != TEOREAD_OWNER_ID:
        return False
    try:
        return Path(TEOREAD_SOCKET).is_absolute() and Path(TEOREAD_SOCKET).is_socket()
    except (OSError, ValueError):
        return False


@app.get("/api/teoread")
def teoread_status(request: Request) -> JSONResponse:
    # Checking the socket file must not wake the inference process.
    available = _teoread_allowed(_auth_row(request, required=False))
    body = {"enabled": True, "voice": "我的声音", "max_chars": teoread.MAX_CHARS} if available else {"enabled": False}
    return JSONResponse(body, headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})


@app.post("/api/teoread")
async def teoread_speech(req: teoread.TeoReadRequest, request: Request) -> Response:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    if not _teoread_allowed(auth):
        raise HTTPException(404, "潮读未启用")
    owner = str(auth["user_id"])
    started = time.monotonic()
    with app.state.speech_limits.admit(owner, "speech", auth["account"]):
        try:
            if req.save:
                await asyncio.to_thread(_audio_library().check_quota, owner)
            audio = await teoread.synthesize(TEOREAD_SOCKET, req)
        except SpeechError as exc:
            raise HTTPException(exc.status, exc.message) from None
        current = _auth_row(request)
        _require_csrf(request, current)
        if current["user_id"] != auth["user_id"]:
            raise HTTPException(403, "账号已变更，请重新生成。")
        headers = {
            "Cache-Control": "private, no-store", "X-TTS-Channel": "teoread",
            "X-TTS-Model": "TeoRead TTS", "X-TTS-Voice": req.mode,
            "X-Audio-Bytes": str(len(audio.data)),
            "X-Elapsed-Ms": str(round((time.monotonic() - started) * 1000)),
            "Content-Disposition": f'inline; filename="teoread-{req.mode}.wav"',
        }
        if req.save:
            headers["X-Audio-Id"] = await asyncio.to_thread(_save_session_audio, request, auth, audio)
    return Response(audio.data, media_type=audio.media_type, headers=headers)


@app.post("/api/tts")
async def tts(req: TTSRequest, request: Request) -> Response:
    auth = None
    if req.save:
        auth = _auth_row(request)
        _require_csrf(request, auth)
        try:
            await asyncio.to_thread(_audio_library().check_quota, str(auth["user_id"]))
        except SpeechError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None
    text = " ".join(req.text.split())
    if not text:
        raise HTTPException(status_code=400, detail="text is empty")
    channel_id = req.channel or _tts_channel_id()
    if req.channel is not None:
        selected = next((item for item in _audio_channels()["channels"] if item["id"] == req.channel), None)
        if selected is None or selected["capability"] != "tts":
            raise HTTPException(status_code=400, detail="未知的语音合成渠道")
        if not selected["selectable"]:
            raise HTTPException(status_code=503, detail=selected["reason"] or "语音合成渠道不可用")
        allowed = {voice["id"] for voice in selected["voices"]}
        if req.voice is not None and req.voice not in allowed:
            raise HTTPException(status_code=400, detail="音色不属于所选渠道")
    safe_req = TTSRequest(text=text, voice=req.voice, format=req.format, channel=req.channel)
    try:
        result = await asyncio.to_thread(_tts_blocking, safe_req)
    except kokoro_tts.KokoroError as exc:
        if exc.status >= 500:
            _CHANNEL_HEALTH.record_failure(channel_id, exc.reason)
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    except tts_api.TTSConfigurationError:
        raise HTTPException(status_code=503, detail=tts_api.CONFIG_ERROR) from None
    except HTTPException:
        raise
    except Exception as exc:
        reason = _channel_failure_reason(exc)
        _CHANNEL_HEALTH.record_failure(channel_id, reason)
        detail = ("当前合成渠道未开通或套餐已到期，请选择其他渠道。" if reason == "entitlement"
                  else tts_api.REQUEST_ERROR)
        raise HTTPException(status_code=502, detail=detail) from None
    _CHANNEL_HEALTH.record_ok(channel_id)
    media_type = "audio/mpeg" if req.format == "mp3" else "audio/wav"
    suffix = "mp3" if req.format == "mp3" else "wav"
    headers = {
        "X-TTS-Channel": channel_id,
        "X-TTS-Provider": result.get('provider', 'qwen'),
        "X-TTS-Model": result.get('model', TTS_MODEL),
        "X-TTS-Voice": result.get('voice', req.voice or DEFAULT_VOICE),
        "X-Audio-Bytes": str(len(result["audio"])),
        "X-Audio-Sha256-12": str(result.get("sha256_12") or ""),
        "X-Elapsed-Ms": str(result.get("elapsed_ms") or ""),
        "Content-Disposition": f'inline; filename="tts.{suffix}"',
    }
    if 'provider' not in result:
        request_id = str(result.get('request_id') or '')
        headers.update({'X-Qwen-Model': TTS_MODEL, 'X-Qwen-Voice': req.voice or DEFAULT_VOICE,
                        'X-Qwen-Request-Id': request_id if tts_api._header(request_id) else ''})
    if auth is not None:
        audio = SpeechAudio(result["audio"], media_type, headers["X-TTS-Model"],
                            headers["X-TTS-Voice"], headers["X-TTS-Provider"])
        headers["X-Audio-Id"] = await asyncio.to_thread(_save_session_audio, request, auth, audio)
    headers["Cache-Control"] = "no-store"
    return Response(content=result["audio"], media_type=media_type, headers=headers)


def _clone_configured() -> bool:
    # This is a configuration signal, not a health check of the on-demand GPU.
    if not CLONE_LAB_URL:
        return False
    try:
        lab, origin = urlparse(CLONE_LAB_URL), urlparse(CLONE_LAB_ORIGIN)
        return bool(lab.port and not lab.fragment and origin.scheme == "https" and origin.hostname
                    and not origin.username and not origin.password and origin.path in {"", "/"}
                    and not origin.query and not origin.fragment)
    except ValueError:
        return False


def _clone_channels() -> list[dict[str, Any]]:
    configured = _clone_configured()
    health = _CHANNEL_HEALTH.view(VOICECLONE_CHANNEL_ID)
    if not configured:
        health = {**health, "state": "unconfigured", "reason": None}
    return [{"id": VOICECLONE_CHANNEL_ID, "capability": "voiceclone", "label": "一次性声音克隆 · Qwen3-TTS",
             "provider": "自建服务", "model": VOICECLONE_MODEL, "kind": "local", "configured": configured,
             "selectable": configured, "reason": "" if configured else "未配置自建 Qwen3-TTS 服务",
             "voices": [{"id": "clone", "label": "参考音克隆"}], "default_voice": "clone",
             "requires_reference_text": True, "health": health}]


@app.get("/api/voice-clone/status")
async def voice_clone_status() -> JSONResponse:
    configured = _clone_configured()
    return JSONResponse({"configured": configured, "ok": configured, "mode": "qwen3-one-shot",
                         "status": "configured" if configured else "not-configured",
                         "engine": VOICECLONE_MODEL, "provider": VOICECLONE_PROVIDER,
                         "requires_reference_text": True, "channels": _clone_channels(),
                         "default_channel": VOICECLONE_CHANNEL_ID}, headers={"Cache-Control": "no-store"})


@app.post("/api/voice-clone/speech")
async def voice_clone_speech(request: Request) -> Response:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    # Share the token API's per-account budget and in-flight guard. Authenticate
    # before reading any audio and never proxy arbitrary lab requests or voices.
    with request.app.state.speech_limits.admit(str(auth["user_id"]), "speech"):
        text, reference, prompt, save, language = await read_reference_form(request)
        if not _clone_configured():
            raise HTTPException(503, "未配置自建 Qwen3-TTS 服务。")
        if save:
            try:
                await asyncio.to_thread(_audio_library().check_quota, str(auth["user_id"]))
            except SpeechError as exc:
                raise HTTPException(exc.status, exc.message) from None
        try:
            audio = await _speech_service().synthesize_once(text, reference, prompt, consent=True, language=language)
        except SpeechError as exc:
            if exc.status >= 500:
                _CHANNEL_HEALTH.record_failure(VOICECLONE_CHANNEL_ID, exc.code)
            headers = {"Cache-Control": "no-store"}
            if exc.status == 429:
                headers["Retry-After"] = "2"
            raise HTTPException(exc.status, exc.message, headers=headers) from None
        _CHANNEL_HEALTH.record_ok(VOICECLONE_CHANNEL_ID)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                   "X-TTS-Channel": VOICECLONE_CHANNEL_ID, "X-TTS-Provider": audio.provider,
                   "X-TTS-Model": audio.model}
        if save:
            headers["X-Audio-Id"] = await asyncio.to_thread(_save_session_audio, request, auth, audio)
        return Response(audio.data, media_type=audio.media_type, headers=headers)


@app.post("/api/voice-cloning/create")
@app.get("/api/voice-cloning/list")
def retired_voice_enrollment() -> Response:
    raise HTTPException(410, "旧版音色登记已下线。一次性克隆请使用 /api/voice-clone/speech。")


@app.post("/api/voice-clone/jobs")
async def retired_clone_create(request: Request) -> Response:
    _require_csrf(request, _auth_row(request))
    raise HTTPException(410, "IndexTTS 任务已停止创建。请使用 /api/voice-clone/speech。")


@app.get("/api/voice-clone/jobs/{job_id}/audio")
async def retired_clone_audio(job_id: str, request: Request) -> Response:
    _auth_row(request)
    # Legacy job IDs are not bound to user accounts. Do not disclose recordings.
    raise HTTPException(410, "旧版临时音频已停止提供。")


def _legacy_clone_job(method: str, job_id: str) -> dict[str, Any]:
    """Drain pre-existing jobs only. Never relay user data, audio or upstream errors."""
    if method not in {"GET", "DELETE"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id):
        raise HTTPException(400, "无效的旧任务。")
    if not VOICECLONE_API_URL:
        raise HTTPException(410, "旧版声音克隆服务已下线。")
    request = urllib.request.Request(f"{VOICECLONE_API_URL}/v1/jobs/{job_id}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=VOICECLONE_API_TIMEOUT_SECONDS) as response:
            if method == "DELETE":
                return {"job_id": job_id, "deleted": True}
            status = json.loads(response.read(65536)).get("status")
            if not isinstance(status, str) or not re.fullmatch(r"[a-zA-Z_-]{1,32}", status):
                raise ValueError
            return {"job_id": job_id, "status": status}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise HTTPException(404, "未找到旧任务。") from None
        raise HTTPException(502, "旧版服务请求失败。") from None
    except (OSError, ValueError, AttributeError):
        raise HTTPException(502, "旧版服务请求失败。") from None


@app.get("/api/voice-clone/jobs/{job_id}")
@app.delete("/api/voice-clone/jobs/{job_id}")
async def legacy_clone_cleanup(job_id: str, request: Request) -> JSONResponse:
    auth, allowed, reason = _clone_lab_access(request)
    if not allowed:
        raise HTTPException(401 if reason == "login" else 403, "仅管理员可清理旧任务。")
    if request.method == "DELETE":
        _require_csrf(request, auth)
    result = await asyncio.to_thread(_legacy_clone_job, request.method, job_id)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


class _CrsDirectHandler(urllib.request.HTTPSHandler):
    """Opt-in per-connection MSS for paths where full-sized packets stall."""

    def __init__(self, context: ssl.SSLContext, mss: int):
        super().__init__(context=context)
        self.mss = mss

    def _connect(self, address, timeout, source_address=None):
        host, port = address
        if port != 443 or not _is_trusted_crs_base(f"https://{host}"):
            raise OSError("Untrusted CRS endpoint")
        last_error = OSError("No CRS addresses")
        for family, kind, proto, _, remote in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, self.mss)
                if source_address:
                    sock.bind(source_address)
                sock.connect(remote)
                return sock
            except OSError as exc:
                sock.close()
                last_error = exc
        raise last_error

    def https_open(self, req):
        def connection(host, **kwargs):
            conn = http.client.HTTPSConnection(host, context=self._context, **kwargs)
            # Keep HTTPSConnection's standard SNI and certificate checks.
            conn._create_connection = self._connect
            return conn
        return self.do_open(connection, req)


def _open_crs_request(request: urllib.request.Request, timeout: float):
    if not _is_trusted_crs_base(request.full_url):
        raise HTTPException(status_code=503, detail="Untrusted CRS endpoint")
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    mss = _env_value("CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS")
    if mss:
        if not (re.fullmatch(r"[0-9]{3,4}", mss) and 536 <= int(mss) <= 1460 and hasattr(socket, "TCP_MAXSEG")):
            raise HTTPException(status_code=503, detail="Invalid or unsupported CRS TCP maximum segment size")
        opener = urllib.request.build_opener(text_api._NoRedirect(), urllib.request.ProxyHandler({}), _CrsDirectHandler(context, int(mss)))
    else:
        opener = urllib.request.build_opener(text_api._NoRedirect(), urllib.request.HTTPSHandler(context=context))
    try:
        return opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise text_api._http_failure(exc) from None
    except OSError:
        raise text_api.TextRequestError("CRS connection failed", reason="network") from None


def _responses_stream_events(request: urllib.request.Request, timeout: float):
    responses = request.full_url.endswith("/responses")
    with _open_crs_request(request, timeout) as response:
        for raw_line in response:
            line = raw_line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                if responses:
                    break
                return
            if not data:
                continue
            try:
                event = json.loads(data)
            except ValueError:
                raise text_api.TextRequestError("Invalid CRS response", reason="protocol") from None
            if not isinstance(event, dict):
                raise text_api.TextRequestError("Invalid CRS response", reason="protocol")
            error = _responses_event_error(event)
            if error:
                raise text_api.TextRequestError("CRS generation failed", reason=provider_failure(error))
            yield event
            if responses and event.get("type") == "response.completed":
                return
    raise text_api.TextRequestError("Incomplete CRS response", reason="protocol")


def _responses_event_delta(event: dict[str, Any]) -> str:
    if event.get("type") == "response.output_text.delta" and isinstance(event.get("delta"), str):
        return event["delta"]
    return ""


def _responses_event_error(event: dict[str, Any]) -> str | None:
    if event.get("type") not in {"response.failed", "response.incomplete", "error"} and "error" not in event:
        return None
    error = event.get("error") or event.get("response") or event
    if isinstance(error, dict):
        message = error.get("message") or error.get("detail") or error.get("status") or json.dumps(error, ensure_ascii=False)
        return str(message)[:700]
    return str(error)[:700]


def _chat_completion_event_delta(event: dict[str, Any]) -> str:
    choices = event.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    choice = choices[0] if isinstance(choices[0], dict) else {}
    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    return str(delta.get("content") or message.get("content") or "")


def _meeting_notes_chat_completions_request(messages: list[dict[str, str]], req_model: str | None, timeout: float, user_agent: str) -> tuple[str, list[str], Any]:
    settings = _meeting_notes_crs_settings(req_model=req_model)
    payload = {"model": settings["model"], "messages": messages, "stream": True}
    request = urllib.request.Request(
        settings["base"] + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings['key']}", "Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": user_agent},
        method="POST",
    )
    pieces: list[str] = []
    usage: Any = None
    for event in _responses_stream_events(request, timeout=timeout):
        delta = _chat_completion_event_delta(event)
        if delta:
            pieces.append(delta)
        if event.get("usage"):
            usage = event.get("usage")
    return settings["model"], pieces, usage


def _meeting_notes_responses_request(messages: list[dict[str, str]], req_model: str | None, timeout: float, user_agent: str) -> tuple[str, list[str], Any]:
    settings = _meeting_notes_crs_settings(req_model=req_model)
    payload = {"model": settings["model"], "input": messages, "stream": True}
    request = urllib.request.Request(
        settings["base"] + "/responses",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings['key']}", "Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": user_agent},
        method="POST",
    )
    pieces: list[str] = []
    usage: Any = None
    for event in _responses_stream_events(request, timeout=timeout):
        delta = _responses_event_delta(event)
        if delta:
            pieces.append(delta)
        if event.get("type") == "response.completed" and isinstance(event.get("response"), dict):
            usage = event["response"].get("usage")
    return settings["model"], pieces, usage


def _meeting_notes_blocking(req: MeetingNotesRequest) -> dict[str, Any]:
    independent = _independent_text_settings("notes", req.model)
    provider = _meeting_notes_provider()
    messages = [
        {"role": "system", "content": "你是会议纪要实时整理助手，只输出中文结构化结果。"},
        {"role": "user", "content": req.instruction + "\n\n转写文本：\n" + req.transcript},
    ]
    if independent is not None:
        return {"provider": "chat-completions", **text_api.complete_text(independent, messages)}
    if provider == "crs-chat-completions":
        model, pieces, usage = _meeting_notes_chat_completions_request(messages, req.model, 80, "chatvoice-meeting-notes-crs/0.1")
        content = "".join(pieces).strip()
        if not content:
            raise RuntimeError("CRS chat completions returned empty meeting notes")
        return {"model": model, "provider": provider, "content": content, "raw_usage": usage}
    if provider == "crs-responses":
        model, pieces, usage = _meeting_notes_responses_request(messages, req.model, 80, "chatvoice-meeting-notes-crs/0.1")
        content = "".join(pieces).strip()
        if not content:
            raise RuntimeError("CRS Responses returned empty meeting notes")
        return {"model": model, "provider": provider, "content": content, "raw_usage": usage}
    key = _token_plan_key()
    model = _meeting_notes_model(req.model)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
    }
    request = urllib.request.Request(
        _token_plan_base() + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "qwen-audio-demo-meeting-notes/0.1"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=80) as response:
        body = json.loads(response.read().decode("utf-8"))
    content = ""
    try:
        content = body["choices"][0]["message"]["content"]
    except Exception:
        content = json.dumps(body, ensure_ascii=False)[:4000]
    return {"model": model, "provider": provider, "content": content, "raw_usage": body.get("usage")}


@app.post("/api/meeting-notes/polish")
async def meeting_notes_polish(req: MeetingNotesRequest) -> JSONResponse:
    channel_id = _text_channel_id("notes")
    try:
        result = await asyncio.to_thread(_meeting_notes_blocking, req)
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        _CHANNEL_HEALTH.record_failure(channel_id, f"http-{exc.code}")
        detail = exc.read().decode("utf-8", "replace")[:700]
        raise HTTPException(status_code=502, detail={"error_type": "HTTPError", "status": exc.code, "message": detail}) from exc
    except Exception as exc:
        _CHANNEL_HEALTH.record_failure(channel_id, _text_failure_reason(exc))
        raise HTTPException(status_code=502, detail={"error_type": type(exc).__name__, "message": str(exc)[:700]}) from exc
    _CHANNEL_HEALTH.record_ok(channel_id)
    return JSONResponse(result)


def _todo_model_call(*, transcript: str, instruction: str) -> dict[str, Any]:
    channel_id = _text_channel_id("notes")
    try:
        result = _meeting_notes_blocking(_TodoModelRequest(transcript=transcript, instruction=instruction))
    except HTTPException:
        raise
    except Exception as exc:
        _CHANNEL_HEALTH.record_failure(channel_id, _text_failure_reason(exc))
        raise
    _CHANNEL_HEALTH.record_ok(channel_id)
    return result


def _todo_result(action, *args) -> JSONResponse:
    try:
        return JSONResponse(action(*args, _todo_model_call))
    except todo_markdown.TodoModelError as exc:
        detail = "会议摘要模型尚未配置完整" if exc.status_code == 503 else "Todo 模型请求失败，请稍后重试"
        raise HTTPException(status_code=exc.status_code, detail=detail) from None
    except ValueError:
        raise HTTPException(status_code=502, detail="模型没有返回有效的 Markdown Todo，请重试") from None


@app.post("/api/meeting-notes/todo")
def meeting_todo_generate(req: TodoGenerateRequest) -> JSONResponse:
    return _todo_result(todo_markdown.generate_todo, req.summary)


@app.post("/api/meeting-notes/todo/revise")
def meeting_todo_revise(req: TodoReviseRequest) -> JSONResponse:
    return _todo_result(todo_markdown.revise_todo, req.summary, req.current_todo, req.instruction, [m.model_dump() for m in req.messages])


def _sse_message(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _meeting_notes_revision_stream(req: MeetingNotesReviseRequest):
    independent = _independent_text_settings("notes", req.model)
    provider = _meeting_notes_provider()
    model = _meeting_notes_model(req.model)
    system_prompt = """你是会议纪要画布编辑助手。你同时维护一份纪要画布，并用简短中文回复用户。

只能使用会议转写、当前纪要和用户明确提供的信息，不得补造姓名、日期、结论或行动项。如果用户只是提问而没有要求修改，原样保留当前纪要，并依据已有内容回答。

输出必须严格使用下面两个标记，不能使用代码围栏，也不能在第一个标记前输出任何内容：
[[[CANVAS]]]
这里输出修改后的完整纪要正文，使用清晰的 Markdown；即使只修改一小处，也必须返回完整版本。
[[[REPLY]]]
这里用一到三句话说明本次做了什么，或回答用户的问题。"""
    history = [
        {"role": message.role, "content": message.text}
        for message in req.messages[-12:]
    ]
    context = (
        "会议转写：\n"
        + req.transcript
        + "\n\n当前纪要画布：\n"
        + req.current_summary
        + "\n\n本轮要求：\n"
        + req.instruction
    )
    messages = [{"role": "system", "content": system_prompt}, *history, {"role": "user", "content": context}]
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "enable_thinking": False,
        "stream": True,
    }
    yield _sse_message("meta", {"model": model, "provider": provider})
    try:
        if independent is not None:
            for delta in text_api.stream_text(independent, messages):
                yield _sse_message("delta", {"text": delta})
            _CHANNEL_HEALTH.record_ok(_text_channel_id("notes"))
            yield _sse_message("done", {"model": independent.model, "provider": "chat-completions"})
            return
        if provider in {"crs-chat-completions", "crs-responses"}:
            settings = _meeting_notes_crs_settings(req_model=req.model)
            if provider == "crs-chat-completions":
                crs_payload = {"model": settings["model"], "messages": messages, "stream": True}
                endpoint = "/chat/completions"
                delta_reader = _chat_completion_event_delta
                empty_message = "CRS chat completions 没有返回可用的纪要内容"
            else:
                crs_payload = {"model": settings["model"], "input": messages, "stream": True}
                endpoint = "/responses"
                delta_reader = _responses_event_delta
                empty_message = "CRS Responses 没有返回可用的纪要内容"
            upstream_request = urllib.request.Request(
                settings["base"] + endpoint,
                data=json.dumps(crs_payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {settings['key']}",
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                    "User-Agent": "chatvoice-meeting-canvas-crs/0.1",
                },
                method="POST",
            )
            received_content = False
            for event in _responses_stream_events(upstream_request, timeout=120):
                delta = delta_reader(event)
                if delta:
                    received_content = True
                    yield _sse_message("delta", {"text": delta})
            if not received_content:
                raise text_api.TextRequestError(empty_message, reason="protocol")
            _CHANNEL_HEALTH.record_ok(_text_channel_id("notes"))
            yield _sse_message("done", {"model": settings["model"], "provider": provider})
            return
        key = _token_plan_key()
        upstream_request = urllib.request.Request(
            _token_plan_base() + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": "speakr-meeting-canvas/0.1",
            },
            method="POST",
        )
        received_content = False
        with urllib.request.urlopen(upstream_request, timeout=120) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    body = json.loads(data)
                    delta = body.get("choices", [{}])[0].get("delta", {}).get("content") or ""
                except Exception:
                    continue
                if delta:
                    received_content = True
                    yield _sse_message("delta", {"text": delta})
        if not received_content:
            yield _sse_message("error", {"message": "模型没有返回可用的纪要内容"})
            return
        _CHANNEL_HEALTH.record_ok(_text_channel_id("notes"))
        yield _sse_message("done", {"model": model, "provider": provider})
    except urllib.error.HTTPError as exc:
        _CHANNEL_HEALTH.record_failure(_text_channel_id("notes"), f"http-{exc.code}")
        detail = exc.read().decode("utf-8", "replace")[:700]
        yield _sse_message("error", {"message": f"上游服务返回 {exc.code}", "detail": detail})
    except Exception as exc:
        _CHANNEL_HEALTH.record_failure(_text_channel_id("notes"), _text_failure_reason(exc))
        yield _sse_message("error", {"message": str(exc)[:700] or type(exc).__name__})


@app.post("/api/meeting-notes/revise/stream")
def meeting_notes_revise_stream(req: MeetingNotesReviseRequest) -> StreamingResponse:
    # Configuration failures must be HTTP 503 before streaming headers are sent.
    _independent_text_settings("notes", req.model)
    return StreamingResponse(
        _meeting_notes_revision_stream(req),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


def _normalize_meeting_title(value: str) -> str:
    title = str(value or "").strip().splitlines()[0].strip()
    title = re.sub(r"^(?:会议)?标题\s*[:：]\s*", "", title)
    title = title.strip(" `#*\"'《》【】[]（）()")
    title = re.sub(r"[。！？!?；;，,：:]+$", "", title).strip()
    title = title.strip(" `#*\"'《》【】[]（）()")
    title = re.sub(r"\s+", " ", title)
    return title[:28] or "新录音"


def _meeting_title_blocking(req: MeetingTitleRequest) -> dict[str, Any]:
    independent = _independent_text_settings("title", req.model)
    model = _meeting_title_model(req.model)
    transcript = " ".join(req.transcript.split())[:2400]
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是会议标题编辑。根据转写生成一个具体、自然的中文标题。硬性限制为8到18个汉字，超过18个即不合格；只保留核心主题和动作，例如‘实时转写与标题生成优化’。不要书名号、引号、句号、解释或‘会议标题’前缀，只输出标题。",
            },
            {"role": "user", "content": transcript},
        ],
        "temperature": 0.1,
        "max_tokens": 64,
        "enable_thinking": False,
    }
    if independent is not None:
        result = text_api.complete_text(independent, payload["messages"], timeout=30, max_tokens=64)
        return {"model": result["model"], "title": _normalize_meeting_title(result["content"]), "raw_usage": result["raw_usage"]}
    provider = _meeting_text_provider("title")
    if provider.startswith("crs-"):
        generate = _meeting_notes_responses_request if provider == "crs-responses" else _meeting_notes_chat_completions_request
        model, pieces, usage = generate(payload["messages"], model, 30, "chatvoice-meeting-title-crs/0.1")
        title = "".join(pieces).strip()
        if not title:
            raise text_api.TextRequestError("CRS returned an empty meeting title", reason="protocol")
        return {"model": model, "title": _normalize_meeting_title(title), "raw_usage": usage}
    key = _token_plan_key()
    request = urllib.request.Request(
        _token_plan_base() + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "qwen-audio-demo-meeting-title/0.1"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.loads(response.read().decode("utf-8"))
    try:
        content = body["choices"][0]["message"]["content"]
    except Exception as exc:
        raise RuntimeError("meeting title model returned an invalid response") from exc
    return {"model": model, "title": _normalize_meeting_title(content), "raw_usage": body.get("usage")}


@app.post("/api/meeting-title")
async def meeting_title(req: MeetingTitleRequest) -> JSONResponse:
    transcript = " ".join(req.transcript.split())
    if not transcript:
        raise HTTPException(status_code=400, detail="transcript is empty")
    safe_req = MeetingTitleRequest(transcript=transcript, model=req.model)
    channel_id = _text_channel_id("title")
    try:
        result = await asyncio.to_thread(_meeting_title_blocking, safe_req)
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        _CHANNEL_HEALTH.record_failure(channel_id, f"http-{exc.code}")
        detail = exc.read().decode("utf-8", "replace")[:700]
        raise HTTPException(status_code=502, detail={"error_type": "HTTPError", "status": exc.code, "message": detail}) from exc
    except Exception as exc:
        _CHANNEL_HEALTH.record_failure(channel_id, _text_failure_reason(exc))
        raise HTTPException(status_code=502, detail={"error_type": type(exc).__name__, "message": str(exc)[:700]}) from exc
    _CHANNEL_HEALTH.record_ok(channel_id)
    return JSONResponse(result)


def _collapse_text(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _simple_chinese_correction(raw_text: str) -> str:
    """Tiny local post-process so raw/corrected UI works before LLM correction is wired."""
    text = _collapse_text(raw_text)
    for filler in ("呃", "嗯", "啊", "额"):
        text = text.replace(filler, "")
    text = text.replace(" ,", "，").replace(" .", "。")
    if text and text[-1] not in "。！？.!?":
        text += "。"
    return text or raw_text


def normalize_asr_result(channel: str, raw_text: str, corrected_text: str | None = None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = _collapse_text(raw_text)
    corrected = _collapse_text(corrected_text or "") or _simple_chinese_correction(raw)
    return {
        "channel": channel,
        "raw_text": raw,
        "corrected_text": corrected,
        "meta": meta or {},
        "board_event": {
            "demo_event": "transcript.delta",
            "role": "user",
            "phase": "final",
            "text": corrected,
            "raw_text": raw,
            "source_type": f"asr.{channel}",
        },
    }


def _write_upload_to_temp(audio_bytes: bytes, filename: str) -> Path:
    suffix = Path(filename or "audio.wav").suffix or ".wav"
    temp_dir = PROJECT_ROOT / "playground" / "asr-temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="qwen-demo-asr-", suffix=suffix, dir=str(temp_dir))
    path = Path(name)
    handle = None
    try:
        handle = os.fdopen(fd, "wb")
        with handle:
            handle.write(audio_bytes)
    except BaseException:
        if handle is None:
            try:
                os.close(fd)
            except OSError:
                pass
        path.unlink(missing_ok=True)
        raise
    return path


def _cleanup_asr_temp_file(path: Path | None) -> None:
    if path is None:
        return
    try:
        resolved = path.resolve()
        temp_root = (PROJECT_ROOT / "playground" / "asr-temp").resolve()
        if temp_root in resolved.parents or resolved == temp_root:
            resolved.unlink(missing_ok=True)
    except Exception:
        pass


def _convert_to_wav_if_needed(path: Path) -> Path:
    if path.suffix.lower() == ".wav":
        return path
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return path
    out = path.with_suffix(".wav")
    subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", "16000", str(out)],
        check=True,
        timeout=45,
    )
    return out


def _stub_asr(audio_bytes: bytes, filename: str) -> dict[str, Any]:
    seconds: float | None = None
    if filename.lower().endswith(".wav"):
        temp_path: Path | None = None
        try:
            temp_path = _write_upload_to_temp(audio_bytes, filename)
            with wave.open(str(temp_path), "rb") as wf:
                seconds = round(wf.getnframes() / float(wf.getframerate()), 3)
        except Exception:
            seconds = None
        finally:
            _cleanup_asr_temp_file(temp_path)
    text = "这是本地合同通道：音频已上传，ASR 多渠道页面和公屏链路已打通。"
    return normalize_asr_result("stub-local", text, text, {"engine": "stub", "audio_bytes": len(audio_bytes), "seconds": seconds})


def _strip_sensevoice_tags(text: str) -> str:
    """Remove SenseVoice control tags like <|zh|><|NEUTRAL|><|Speech|><|withitn|>."""
    return _collapse_text(re.sub(r"<\|[^|>]+\|>", "", text or ""))


def _extract_funasr_text(result: Any) -> str:
    if isinstance(result, str):
        return _strip_sensevoice_tags(result)
    if isinstance(result, dict):
        for key in ("text", "raw_text"):
            value = result.get(key)
            if isinstance(value, str) and value:
                return _strip_sensevoice_tags(value)
        sentence_info = result.get("sentence_info")
        if isinstance(sentence_info, list):
            parts = [str(x.get("text", "")) for x in sentence_info if isinstance(x, dict)]
            return _strip_sensevoice_tags("".join(parts))
    if isinstance(result, list):
        return _strip_sensevoice_tags("".join(_extract_funasr_text(item) for item in result))
    return ""


def _funasr_worker_python(device: str) -> Path | None:
    candidates: list[Path] = []
    env_venv = os.getenv("ASR_GPU_VENV", "").strip()
    if str(device).startswith("cuda"):
        if env_venv:
            candidates.append(Path(env_venv).expanduser() / "bin" / "python")
        candidates.append(PROJECT_ROOT / ".venv-asr-gpu-cu121" / "bin" / "python")
        candidates.append(PROJECT_ROOT / ".venv-asr-gpu" / "bin" / "python")
    candidates.append(PROJECT_ROOT / ".venv-asr" / "bin" / "python")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _get_cached_funasr_model(model_name: str, device: str) -> tuple[Any, threading.Lock]:
    """Load one in-process model per device and serialize inference on it."""
    cache_root = RUNTIME_ROOT / "model-cache"
    os.environ.setdefault("MODELSCOPE_CACHE", str(cache_root / "modelscope"))
    os.environ.setdefault("HF_HOME", str(cache_root / "huggingface"))
    os.environ.setdefault("TRANSFORMERS_CACHE", str(cache_root / "transformers"))
    key = (model_name, device)
    with _FUNASR_CACHE_LOCK:
        model_lock = _FUNASR_MODEL_LOCKS.setdefault(key, threading.Lock())
    # A cold model load can take minutes. Keep the global health/discovery
    # lock free and serialize initialization and inference per model instead.
    with model_lock:
        with _FUNASR_CACHE_LOCK:
            model = _FUNASR_MODELS.get(key)
        if model is None:
            from funasr import AutoModel  # type: ignore

            started = time.monotonic()
            logger.info("FunASR model loading model=%s device=%s", model_name, device)
            model = AutoModel(model=model_name, device=device, disable_update=True)
            with _FUNASR_CACHE_LOCK:
                _FUNASR_MODELS[key] = model
            logger.info(
                "FunASR model ready model=%s device=%s elapsed_ms=%d",
                model_name,
                device,
                round((time.monotonic() - started) * 1000),
            )
    return model, model_lock


def _prewarm_asr_if_configured() -> dict[str, Any]:
    """Load the default persistent ASR model during service startup when configured."""

    if not ASR_PREWARM:
        return {"prewarmed": False, "reason": "CHATVOICE_ASR_PREWARM disabled"}
    channel = _prewarm_channel()
    if channel is None:
        return {"prewarmed": False, "reason": "no local channel selected"}
    device = FUNASR_GPU_DEVICE if channel == "funasr-gpu" else "cpu"
    started = time.monotonic()
    _get_cached_funasr_model(FUNASR_MODEL, device)
    elapsed_ms = round((time.monotonic() - started) * 1000)
    logger.info("FunASR startup prewarm complete channel=%s model=%s device=%s elapsed_ms=%d", DEFAULT_ASR_CHANNEL, FUNASR_MODEL, device, elapsed_ms)
    return {"prewarmed": True, "channel": DEFAULT_ASR_CHANNEL, "model": FUNASR_MODEL, "device": device, "elapsed_ms": elapsed_ms}


@app.on_event("startup")
def _startup_prewarm_asr() -> None:
    global _ASR_PREWARM_STATUS
    try:
        result = _prewarm_asr_if_configured()
        _ASR_PREWARM_STATUS = "skipped" if ASR_PREWARM else "disabled"
        if result.get("prewarmed"):
            _ASR_PREWARM_STATUS = "ready"
            logger.info("ASR persistent model prewarmed: %s", result)
    except Exception as exc:
        _ASR_PREWARM_STATUS = "failed"
        channel = _prewarm_channel()
        if channel:
            _ASR_ROUTER.mark_failure("unavailable", channel=channel)
        logger.warning("Optional ASR prewarm failed: %s", type(exc).__name__)


def _funasr_asr(audio_bytes: bytes, filename: str, channel: str, device: str) -> dict[str, Any]:
    _ASR_ROUTER.validate_channel(channel)
    source_path = _write_upload_to_temp(audio_bytes, filename)
    try:
        wav_path = _convert_to_wav_if_needed(source_path)
        model_name = FUNASR_MODEL
        started = time.time()
        model_loaded = False
        try:
            model, model_lock = _get_cached_funasr_model(model_name, device)
            model_loaded = True
            with model_lock:
                result = model.generate(input=str(wav_path), language="zh", use_itn=True)
            raw_text = _extract_funasr_text(result)
            meta = {
                "engine": "funasr",
                "model": model_name,
                "device": device,
                "channel": channel,
                "elapsed_ms": round((time.time() - started) * 1000),
            }
        except Exception as inproc_exc:
            worker_python = _funasr_worker_python(device)
            worker = Path(os.getenv("CHATVOICE_FUNASR_WORKER", str(PACKAGE_ROOT / "scripts" / "funasr_worker.py"))).expanduser()
            if not ALLOW_FUNASR_SUBPROCESS_WORKER:
                raise (RuntimeError if model_loaded else FunasrUnavailableError)(
                    f"Persistent FunASR model is not available in the ChatVoice service process for {channel}. "
                    "Install CUDA PyTorch/FunASR into the main service venv or configure CHATVOICE_ASR_CHANNEL=api-server. "
                    "The short-lived subprocess worker is disabled by default because it reloads the GPU model per request/chunk and causes repeated cold starts. "
                    "Set CHATVOICE_FUNASR_ALLOW_SUBPROCESS_WORKER=1 only for explicit debugging/compatibility. "
                    f"In-process error: {type(inproc_exc).__name__}: {str(inproc_exc)[:200]}"
                ) from inproc_exc
            if worker_python is None:
                raise RuntimeError(
                    f"FunASR {channel} worker is not ready. Create .venv-asr-gpu with CUDA PyTorch/FunASR "
                    f"for funasr-gpu, or choose stub-local for contract smoke. In-process error: {type(inproc_exc).__name__}: {str(inproc_exc)[:200]}"
                ) from inproc_exc
            proc = subprocess.run(
                [str(worker_python), str(worker), str(wav_path), "--model", model_name, "--device", device],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=240,
            )
            json_lines = [line for line in proc.stdout.splitlines() if line.strip().startswith("{")]
            try:
                payload = json.loads(json_lines[-1] if json_lines else "{}")
            except Exception as exc:
                raise RuntimeError(f"FunASR worker returned non-JSON output: {proc.stdout[:300]} {proc.stderr[:300]}") from exc
            if proc.returncode != 0 or not payload.get("ok"):
                raise RuntimeError(f"FunASR worker failed: {payload.get('error_type')}: {payload.get('message')}") from inproc_exc
            raw_text = str(payload.get("text") or "")
            meta = dict(payload.get("meta") or {})
            meta.update({"channel": channel, "device": meta.get("device") or device, "elapsed_ms": meta.get("elapsed_ms") or round((time.time() - started) * 1000)})
        if not any(char.isalnum() for char in raw_text):
            raw_text = ""
        meta["speech_detected"] = bool(raw_text)
        return normalize_asr_result(channel, raw_text, _simple_chinese_correction(raw_text), meta)
    finally:
        try:
            if 'wav_path' in locals() and wav_path != source_path:
                _cleanup_asr_temp_file(wav_path)
        finally:
            _cleanup_asr_temp_file(source_path)


def _multipart_form_data(fields: dict[str, str], file_field: str, filename: str, file_bytes: bytes, content_type: str = "application/octet-stream") -> tuple[bytes, str]:
    boundary = "----chatvoice-asr-" + secrets.token_hex(12)
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")
    safe_filename = Path(filename or "audio.wav").name.replace('"', "")
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_filename}"\r\n'.encode("utf-8"))
    chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), boundary


def _extract_api_asr_text(payload: Any) -> tuple[str, str]:
    if isinstance(payload, dict):
        for key in ("corrected_text", "text", "transcript", "raw_text"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                corrected = payload.get("corrected_text") if isinstance(payload.get("corrected_text"), str) else value
                raw = payload.get("raw_text") if isinstance(payload.get("raw_text"), str) else value
                return str(raw), str(corrected)
        data = payload.get("data")
        if isinstance(data, dict):
            return _extract_api_asr_text(data)
        result = payload.get("result")
        if isinstance(result, dict):
            return _extract_api_asr_text(result)
    return "", ""


def _api_server_asr(audio_bytes: bytes, filename: str, *, timeout: float | None = None) -> dict[str, Any]:
    if not ASR_API_URL:
        raise ValueError("CHATVOICE_ASR_API_URL is required when channel=api-server")
    body, boundary = _multipart_form_data(
        {"filename": filename or "audio.wav", "response_format": "json"},
        "file",
        filename or "audio.wav",
        audio_bytes,
    )
    headers = {
        "Accept": "application/json",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "User-Agent": f"ChatVoice/{__version__} ASR API client",
    }
    if ASR_API_KEY:
        headers["Authorization"] = f"Bearer {ASR_API_KEY}"
    request = urllib.request.Request(ASR_API_URL, data=body, headers=headers, method="POST")
    started = time.time()
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, msg, headers, newurl):
            return None
    try:
        # A loopback-only recognition worker must not inherit an external HTTP proxy.
        opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
                  if QWEN_ASR else urllib.request.build_opener(NoRedirect))
        with opener.open(request, timeout=ASR_API_TIMEOUT_SECONDS if timeout is None else timeout) as response:
            payload = json.loads(response.read(5_000_000).decode("utf-8"))
            status_code = response.status
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            raise ApiServerAsrError("authentication", f"ASR API server returned HTTP {exc.code}") from None
        if exc.code == 429:
            raise ApiServerAsrError("quota", f"ASR API server returned HTTP {exc.code}") from None
        if exc.code >= 500 or exc.code in {404, 408}:
            raise ApiServerAsrError("network", f"ASR API server returned HTTP {exc.code}") from None
        raise RuntimeError(f"ASR API server returned HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ApiServerAsrError("timeout" if isinstance(exc, TimeoutError) else "network") from None
    raw_text, corrected_text = _extract_api_asr_text(payload)
    meta = {
        "engine": "api",
        "channel": "api-server",
        "endpoint_host": urlparse(ASR_API_URL).netloc,
        "status_code": status_code,
        "elapsed_ms": round((time.time() - started) * 1000),
    }
    return normalize_asr_result("api-server", raw_text, corrected_text or raw_text, meta)


def _funasr_cpu_asr(audio_bytes: bytes, filename: str) -> dict[str, Any]:
    return _funasr_asr(audio_bytes, filename, "funasr-cpu", "cpu")


def _funasr_gpu_asr(audio_bytes: bytes, filename: str) -> dict[str, Any]:
    return _funasr_asr(audio_bytes, filename, "funasr-gpu", FUNASR_GPU_DEVICE)


class ASRTemporaryStorageError(RuntimeError):
    """A large-upload temporary copy failed before any provider call."""


class ApiServerAsrError(RuntimeError):
    """The HTTP ASR channel itself failed (network, auth, quota, server error)."""

    def __init__(self, reason: str, message: str | None = None):
        self.reason = reason
        super().__init__(message or f"ASR API server unavailable: {reason}")


class FunasrUnavailableError(RuntimeError):
    """The FunASR model could not be loaded on this device (not an input problem)."""

    reason = "unavailable"


def _transcribe_large_audio(channel: str, audio_bytes: bytes, filename: str, correct: bool = True,
                            cancelled=None) -> dict[str, Any]:
    from chatvoice.asr_chunks import transcribe_file
    try:
        source = _write_upload_to_temp(audio_bytes, filename)
    except OSError:
        raise ASRTemporaryStorageError("large audio temporary copy failed") from None
    try:
        chunk_meta: dict[str, Any] = {}
        channels_used: list[str] = []
        def provider(data: bytes, index: int):
            result = transcribe_audio_bytes(channel, data, f"chunk-{index}.wav", correct)
            chunk_meta.update(result.get("meta") or {})
            actual = str((result.get("meta") or {}).get("actual_channel") or result.get("channel") or channel)
            if actual not in channels_used:
                channels_used.append(actual)
            return result
        result = transcribe_file(source, provider, cancelled=cancelled, max_seconds=MEETING_IMPORT_TIMEOUT_SECONDS)
        chunk_meta["channels_used"] = channels_used
        if len(channels_used) > 1:
            chunk_meta["actual_channel"] = "mixed"
        return normalize_asr_result(str(chunk_meta.get("actual_channel") or channel), result["raw_text"], result["corrected_text"], {
            **chunk_meta, "chunked": True, "chunks": result["chunks"], "seconds": result["seconds"],
        })
    finally:
        _cleanup_asr_temp_file(source)


async def _recognize_plan_pcm(pcm: bytes, sample_rate: int = 16000, *, verify_speech: bool = True) -> str:
    stream = PlanStream(_ASR_ROUTER.settings, sample_rate=sample_rate)
    latest = ""
    try:
        first = await stream.start()
        if first.text:
            latest = first.text
        await stream.send_pcm(pcm)
        await stream.finish()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            response = await stream.receive(timeout=min(10, max(0.1, deadline - time.monotonic())))
            if response.text:
                latest = response.text
            if response.terminal:
                if not response.valid_terminal:
                    raise PlanError("protocol")
                _ASR_ROUTER.mark_available(speech_verified=verify_speech and bool(latest.strip()))
                return latest
        raise PlanError("timeout")
    finally:
        await stream.close()


def _plan_asr(audio_bytes: bytes, filename: str) -> dict[str, Any]:
    # Existing upload limits still apply. Decode only a bounded WAV window here;
    # other containers use the existing sequential ffmpeg splitter.
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as decoded:
            if decoded.getnchannels() == 1 and decoded.getsampwidth() == 2 and decoded.getframerate() in ALLOWED_ASR_STREAM_SAMPLE_RATES:
                pcm = decoded.readframes(decoded.getnframes())
                if len(pcm) > ASR_SINGLE_REQUEST_BYTES:
                    raise ValueError("Plan window exceeds ASR limit")
                text = asyncio.run(_recognize_plan_pcm(pcm, decoded.getframerate()))
                return normalize_asr_result(PLAN_CHANNEL, text, text, {"engine": "volcengine-ws"})
    except (wave.Error, EOFError):
        pass
    from chatvoice.asr_chunks import transcribe_file
    source = _write_upload_to_temp(audio_bytes, filename)
    try:
        result = transcribe_file(source, lambda chunk, index: _plan_asr(chunk, f"plan-{index}.wav"))
        return normalize_asr_result(PLAN_CHANNEL, result["raw_text"], result["corrected_text"], {"engine": "volcengine-ws", "chunks": result["chunks"]})
    finally:
        _cleanup_asr_temp_file(source)


async def _recognize_doubao_pcm(pcm: bytes) -> str:
    stream = DoubaoStream(sample_rate=16000)
    try:
        await stream.start()
        await stream.send_pcm(pcm)
        await stream.finish()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            response = await stream.receive(timeout=min(15, max(0.1, deadline - time.monotonic())))
            if response.terminal:
                if not response.valid_terminal:
                    raise DoubaoError("protocol")
                return response.text
        raise DoubaoError("timeout")
    finally:
        await stream.close()


def _doubao_asr(audio_bytes: bytes, filename: str) -> dict[str, Any]:
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as decoded:
            if (decoded.getnchannels(), decoded.getsampwidth(), decoded.getframerate()) == (1, 2, 16000) and decoded.getnframes() <= 30 * 16000:
                pcm = decoded.readframes(decoded.getnframes())
                if not pcm or len(pcm) != decoded.getnframes() * 2:
                    raise ValueError("invalid or empty PCM16 WAV")
                text = asyncio.run(_recognize_doubao_pcm(pcm))
                return normalize_asr_result(DOUBAO_CHANNEL, text, text, {"engine": "doubao-web", "experimental": True, "completion": "SessionFinished"})
    except (wave.Error, EOFError):
        pass
    from chatvoice.asr_chunks import transcribe_file
    source = _write_upload_to_temp(audio_bytes, filename)
    try:
        result = transcribe_file(source, lambda chunk, index: _doubao_asr(chunk, f"doubao-{index}.wav"))
        return normalize_asr_result(DOUBAO_CHANNEL, result["raw_text"], result["corrected_text"], {"engine": "doubao-web", "experimental": True, "chunks": result["chunks"]})
    finally:
        _cleanup_asr_temp_file(source)


def _run_asr_channel(actual: str, audio_bytes: bytes, filename: str) -> dict[str, Any]:
    if actual == PLAN_CHANNEL:
        return _plan_asr(audio_bytes, filename)
    if actual == "stub-local":
        return _stub_asr(audio_bytes, filename)
    if actual == "api-server":
        return _api_server_asr(audio_bytes, filename)
    if actual == DOUBAO_CHANNEL:
        return _doubao_asr(audio_bytes, filename)
    if actual == "funasr-gpu":
        return _funasr_gpu_asr(audio_bytes, filename)
    if actual == "funasr-cpu":
        return _funasr_cpu_asr(audio_bytes, filename)
    raise ValueError("unknown ASR channel")


def transcribe_audio_bytes(channel: str, audio_bytes: bytes, filename: str, correct: bool = True) -> dict[str, Any]:
    if not audio_bytes:
        raise ValueError("empty audio upload")
    if len(audio_bytes) > MAX_IMPORTED_AUDIO_BYTES:
        raise ValueError("audio upload exceeds 128 MiB limit")
    route = _ASR_ROUTER.resolve(channel)
    if QWEN_ASR and route.actual == "api-server":
        # A compressed recording can exceed the recognizer's time limit even
        # below the normal byte cutoff. The splitter returns short PCM WAVs.
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
                split = wav.getnframes() > 60 * wav.getframerate()
        except (wave.Error, EOFError):
            split = True
        if split:
            return _transcribe_large_audio(channel, audio_bytes, filename, correct)
    if len(audio_bytes) > ASR_SINGLE_REQUEST_BYTES:
        return _transcribe_large_audio(channel, audio_bytes, filename, correct)
    actual = route.actual
    fallback_reason = _ASR_ROUTER.effective_fallback(route)
    tried: set[str] = set()
    while True:
        tried.add(actual)
        try:
            result = _run_asr_channel(actual, audio_bytes, filename)
            break
        except (PlanError, ApiServerAsrError, FunasrUnavailableError) as exc:
            # Channel-level failure: back off this channel and, in auto, try the
            # next one (API first, then local). Bad input is not rerouted.
            _ASR_ROUTER.mark_failure(exc.reason, channel=actual)
            if route.selected != "auto":
                raise
            if fallback_reason is None:
                fallback_reason = exc.reason
            following = _ASR_ROUTER.resolve("auto").actual
            if following in tried:
                raise
            actual = following
    if actual == PLAN_CHANNEL:
        result["meta"].update({"selected_channel": route.selected, "actual_channel": actual, "fallback_reason": None})
        return result
    if actual != "stub-local":
        _ASR_ROUTER.mark_available(channel=actual)
    result.setdefault("meta", {}).update({"selected_channel": route.selected, "actual_channel": actual, "fallback_reason": fallback_reason})
    if not correct:
        result["corrected_text"] = result["raw_text"]
        result["board_event"]["text"] = result["raw_text"]
    return result


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


class AsrStreamSession:
    def __init__(
        self,
        channel: str = DEFAULT_ASR_CHANNEL,
        sample_rate: int = 16000,
        chunk_seconds: float = 4.0,
        max_connection_seconds: int = GUEST_ASR_STREAM_SECONDS,
    ) -> None:
        self.channel = self._validate_channel(channel or DEFAULT_ASR_CHANNEL)
        self.selected_channel = channel or DEFAULT_ASR_CHANNEL
        self.fallback_reason: str | None = None
        self.sample_rate = self._validate_sample_rate(16000 if sample_rate is None else sample_rate)
        if self.channel == DOUBAO_CHANNEL and self.sample_rate != 16000:
            raise ValueError("Doubao web ASR requires sample_rate=16000")
        self.chunk_seconds = self._validate_chunk_seconds(chunk_seconds)
        self.max_connection_seconds = max(GUEST_ASR_STREAM_SECONDS, int(max_connection_seconds))
        self.buffer = bytearray()
        self.history = bytearray()
        self.chunk_index = 0
        self.window_index = 1
        self.total_pcm_bytes = 0
        self.pending_message: dict[str, Any] | None = None
        self.last_revision_total_bytes = 0
        self.revision_text_delivered = False

    @staticmethod
    def _validate_channel(channel: str) -> str:
        _ASR_ROUTER.validate_channel(channel)
        return channel

    @staticmethod
    def _validate_sample_rate(sample_rate: int) -> int:
        try:
            value = int(sample_rate)
        except Exception as exc:
            raise ValueError("sample_rate must be one of 8000, 16000, 24000, 48000") from exc
        if value not in ALLOWED_ASR_STREAM_SAMPLE_RATES:
            raise ValueError("sample_rate must be one of 8000, 16000, 24000, 48000")
        return value

    @staticmethod
    def _validate_chunk_seconds(chunk_seconds: float | int | str | None) -> float:
        try:
            value = float(4.0 if chunk_seconds is None else chunk_seconds)
        except Exception as exc:
            raise ValueError("chunk_seconds must be a number") from exc
        if not math.isfinite(value):
            raise ValueError("chunk_seconds must be finite")
        return max(MIN_ASR_STREAM_CHUNK_SECONDS, min(value, MAX_ASR_STREAM_CHUNK_SECONDS))

    @property
    def chunk_bytes(self) -> int:
        return int(self.sample_rate * self.chunk_seconds * 2)

    @property
    def max_buffer_bytes(self) -> int:
        return int(self.sample_rate * MAX_ASR_STREAM_BUFFER_SECONDS * 2)

    @property
    def max_total_bytes(self) -> int:
        return int(self.sample_rate * self.max_connection_seconds * 2)

    @property
    def context_seconds(self) -> float:
        # Doubao web can withhold every hypothesis until EndASR. Close short
        # windows before its 15s read deadline, even for uninterrupted speech.
        if self.channel == "api-server" and QWEN_ASR:
            return 7.0
        return 6.0 if self.channel == DOUBAO_CHANNEL else ASR_STREAM_CONTEXT_SECONDS

    @property
    def context_bytes(self) -> int:
        return int(self.sample_rate * self.context_seconds * 2)

    @property
    def should_rotate_window(self) -> bool:
        if len(self.history) >= self.context_bytes:
            return True
        if self.channel != DOUBAO_CHANNEL and not (self.channel == "api-server" and QWEN_ASR):
            return False
        if len(self.history) < 3 * self.sample_rate * 2:
            return False
        # Prefer a quiet 100 ms boundary after 3 s. The threshold only chooses
        # where to split, never which samples to send.
        import struct
        samples = self.sample_rate // 10
        tail = self.history[-samples * 2:]
        return sum(value * value for value, in struct.iter_unpack("<h", tail)) <= samples * 180 ** 2

    def append_pcm16(self, chunk: bytes) -> None:
        if not isinstance(chunk, (bytes, bytearray)):
            raise ValueError("audio chunk must be PCM16 bytes")
        if not chunk:
            return
        if len(chunk) > MAX_ASR_STREAM_FRAME_BYTES:
            raise ValueError(f"audio frame too large for demo; max {MAX_ASR_STREAM_FRAME_BYTES} bytes")
        if len(chunk) % 2:
            raise ValueError("audio chunk must contain whole PCM16 samples")
        if self.total_pcm_bytes + len(chunk) > self.max_total_bytes:
            raise ValueError(f"recording segment reached its {self.max_connection_seconds // 60}-minute limit")
        if len(self.buffer) + len(chunk) > self.max_buffer_bytes:
            raise ValueError(f"stream buffer too large for demo; max {MAX_ASR_STREAM_BUFFER_SECONDS:g}s buffered")
        self.buffer.extend(chunk)
        self.history.extend(chunk)
        self.total_pcm_bytes += len(chunk)

    def append_base64_pcm16(self, audio_b64: str) -> None:
        if len(audio_b64 or "") > MAX_ASR_STREAM_JSON_FRAME_BYTES:
            raise ValueError(f"base64 audio frame too large for demo; max {MAX_ASR_STREAM_JSON_FRAME_BYTES} chars")
        try:
            decoded = base64.b64decode(audio_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("audio must be strict base64-encoded PCM16") from exc
        self.append_pcm16(decoded)

    def _next_chunk_index(self) -> int:
        if self.chunk_index >= MAX_ASR_STREAM_CHUNKS_PER_CONNECTION:
            raise ValueError(f"too many ASR chunks for demo; max {MAX_ASR_STREAM_CHUNKS_PER_CONNECTION}")
        self.chunk_index += 1
        return self.chunk_index

    def pop_ready_wavs(self, max_chunks: int = MAX_ASR_STREAM_CHUNKS_PER_RECEIVE) -> list[tuple[int, bytes]]:
        out: list[tuple[int, bytes]] = []
        while len(self.buffer) >= self.chunk_bytes and len(out) < max(0, int(max_chunks)):
            pcm = bytes(self.buffer[: self.chunk_bytes])
            del self.buffer[: self.chunk_bytes]
            out.append((self._next_chunk_index(), pcm16_to_wav_bytes(pcm, self.sample_rate)))
        return out

    def commit_wav(self) -> tuple[int, bytes] | None:
        if not self.buffer:
            return None
        pcm = bytes(self.buffer)
        self.buffer.clear()
        return self._next_chunk_index(), pcm16_to_wav_bytes(pcm, self.sample_rate)

    def pop_ready_revision_wav(self) -> tuple[int, bytes] | None:
        """Re-decode the full session when another interval becomes available."""
        if self.channel == "api-server" and QWEN_ASR:
            # Feed a complete short utterance once. Repeatedly re-decoding
            # an expanding 45s window can put inference minutes behind live audio.
            if not self.should_rotate_window:
                return None
        elif len(self.history) - self.last_revision_total_bytes < self.chunk_bytes:
            return None
        self.last_revision_total_bytes = len(self.history)
        self.buffer.clear()
        return self._next_chunk_index(), pcm16_to_wav_bytes(bytes(self.history), self.sample_rate)

    def commit_revision_wav(self) -> tuple[int, bytes] | None:
        if not self.history:
            return None
        self.last_revision_total_bytes = len(self.history)
        self.buffer.clear()
        return self._next_chunk_index(), pcm16_to_wav_bytes(bytes(self.history), self.sample_rate)

    def rotate_window(self) -> None:
        self.buffer.clear()
        self.history.clear()
        self.last_revision_total_bytes = 0
        self.revision_text_delivered = False
        self.window_index += 1


async def _send_asr_processing_heartbeat(
    client: WebSocket,
    session: AsrStreamSession,
    index: int,
    started: float,
    final: bool,
) -> None:
    while True:
        await asyncio.sleep(8)
        await client.send_json(
            {
                "demo_event": "asr.stream.heartbeat",
                "channel": session.channel,
                "chunk_index": index,
                "final": final,
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "asr_health": _asr_health_summary(),
                "message": "识别仍在处理；首次 GPU 模型加载可能需要约 1 分钟。",
            }
        )


async def _send_asr_stream_result(client: WebSocket, session: AsrStreamSession, index: int, wav_bytes: bytes, final: bool = False) -> None:
    started = time.monotonic()
    original_channel = session.channel
    heartbeat_task: asyncio.Task[None] | None = None
    _record_asr_started(session.channel)
    logger.info(
        "ASR stream chunk started channel=%s index=%d audio_bytes=%d final=%s",
        session.channel,
        index,
        len(wav_bytes),
        final,
    )
    try:
        asr_health = _asr_health_summary()
        worker = QWEN_ASR and session.channel == "api-server"
        await client.send_json(
            {
                "demo_event": "asr.stream.processing",
                "channel": session.channel,
                "chunk_index": index,
                "final": final,
                "audio_bytes": len(wav_bytes),
                "model_warm": None if worker else asr_health.get("funasr_model_warm"),
                "message": ("Qwen3-ASR 正在识别本段…" if worker else
                            "首次加载识别模型中，可能需要约 1 分钟。" if not asr_health.get("funasr_model_warm")
                            else "正在识别音频片段…"),
            }
        )
        heartbeat_task = asyncio.create_task(_send_asr_processing_heartbeat(client, session, index, started, final))
        while True:
            try:
                result = await asyncio.to_thread(transcribe_audio_bytes, session.channel, wav_bytes, f"stream-chunk-{index}.wav", True)
                break
            except (PlanError, ApiServerAsrError, FunasrUnavailableError) as exc:
                if session.selected_channel != "auto" or session.revision_text_delivered:
                    raise
                order = _ASR_ROUTER.auto_order()
                # Continue only forward: never replay a local revision through a
                # recovered cloud channel, or retry experimental/manual routes.
                following = [channel for channel in order[order.index(session.channel) + 1:]
                             if _ASR_ROUTER._skip_reason(channel) is None]
                if not following:
                    raise
                session.fallback_reason = session.fallback_reason or exc.reason
                session.channel = following[0]
    except Exception as exc:
        _record_asr_error(session.channel, exc)
        with suppress(Exception):
            await client.send_json(
                {
                    "demo_event": "asr.stream.error",
                    "error_type": type(exc).__name__,
                    "message": f"识别服务异常：{type(exc).__name__}。请稍后重试或切换 ASR 通道。",
                    "asr_health": _asr_health_summary(),
                }
            )
        raise
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
    result["stream"] = {
        "chunk_index": index,
        "revision": index,
        "revision_scope": "window",
        "replace": True,
        "final": final,
        "sample_rate": session.sample_rate,
        "window_index": session.window_index,
    }
    result.setdefault("meta", {}).update({
        "selected_channel": session.selected_channel,
        "actual_channel": result.get("channel", session.channel),
        "fallback_reason": session.fallback_reason or result.get("meta", {}).get("fallback_reason"),
    })
    result["board_event"]["phase"] = "final" if final else "partial"
    result["board_event"]["source_type"] = f"asr.stream.{session.channel}"
    result["board_event"]["item_id"] = f"asr-stream-{index}"
    elapsed_ms = round((time.monotonic() - started) * 1000)
    _record_asr_success(session.channel, elapsed_ms, len(str(result.get("corrected_text") or "")))
    if session.channel != original_channel:
        await client.send_json({"demo_event": "asr.stream.started", "channel": session.channel,
                                "selected_channel": session.selected_channel, "fallback_reason": session.fallback_reason,
                                "sample_rate": session.sample_rate, "chunk_seconds": session.chunk_seconds,
                                "max_connection_seconds": session.max_connection_seconds})
    await client.send_json({"demo_event": "asr.stream.result", "result": result, "board_event": result["board_event"]})
    session.revision_text_delivered = session.revision_text_delivered or bool(
        str(result.get("corrected_text") or result.get("raw_text") or "").strip())
    logger.info(
        "ASR stream chunk completed channel=%s index=%d text_chars=%d elapsed_ms=%d final=%s",
        session.channel,
        index,
        len(str(result.get("corrected_text") or "")),
        elapsed_ms,
        final,
    )


async def _close_asr_stream_policy(client: WebSocket, message: str, code: int = 1008) -> None:
    await client.send_json({"demo_event": "asr.stream.error", "message": message})
    await client.close(code=code, reason=message[:120])


async def _finish_asr_stream_at_limit(client: WebSocket, session: AsrStreamSession) -> None:
    committed = session.commit_revision_wav()
    if committed is not None:
        await _send_asr_stream_result(client, session, committed[0], committed[1], final=True)
    await client.send_json({
        "demo_event": "asr.stream.done",
        "final": True,
        "limit_reached": True,
        "max_connection_seconds": session.max_connection_seconds,
    })


async def _run_plan_stream(client: WebSocket, session: AsrStreamSession, selected: str) -> AsrStreamSession | None:
    """Serve a native cloud route; only auto Plan may recover locally before text."""
    cloud_channel = session.channel
    is_plan = cloud_channel == PLAN_CHANNEL
    cloud_engine = "volcengine-ws" if is_plan else "doubao-web"
    plan: PlanStream | DoubaoStream | None = None
    incoming: asyncio.Task | None = None
    upstream: asyncio.Task | None = None
    accepted_text = False
    current_text = ""
    closing: str | None = None
    limit_reached = False
    window_bytes = 0
    capture_started: float | None = None
    inflight = False
    result_index = 0
    started = time.monotonic()

    async def open_window() -> None:
        nonlocal plan, upstream, started, capture_started, inflight
        started = time.monotonic()
        _record_asr_started(cloud_channel)
        inflight = True
        if is_plan:
            plan = PlanStream(_ASR_ROUTER.settings, sample_rate=session.sample_rate)
        else:
            # Include upstream handshake/close time in the recording clock.
            # A long pause must not give the next window unlimited credit.
            capture_started = started if capture_started is None else max(capture_started, started - 2)
            plan = DoubaoStream(sample_rate=session.sample_rate, capture_started=capture_started)
        first = await plan.start()
        if first.terminal:
            raise PlanError("protocol")
        upstream = asyncio.create_task(plan.receive(timeout=15))

    async def emit(text: str, *, final: bool) -> None:
        nonlocal accepted_text, current_text, result_index
        if text:
            if not final and text == current_text:
                return
            current_text = text
            accepted_text = True
            if is_plan:
                session.history.clear()
        elif not final:
            return
        result_index += 1
        result = normalize_asr_result(cloud_channel, current_text, current_text, {
            "engine": cloud_engine, "selected_channel": selected,
            "actual_channel": cloud_channel, "fallback_reason": None,
        })
        result["stream"] = {
            "chunk_index": result_index, "revision": result_index,
            "revision_scope": "window", "replace": True, "final": final,
            "sample_rate": session.sample_rate, "window_index": session.window_index,
        }
        item_id = f"asr-plan-{session.window_index}" if is_plan else f"asr-{cloud_channel}-{session.window_index}"
        result["board_event"].update({"phase": "final" if final else "partial", "source_type": f"asr.stream.{cloud_channel}", "item_id": item_id})
        await client.send_json({"demo_event": "asr.stream.result", "result": result, "board_event": result["board_event"]})

    try:
        while True:
            # While EndASR is in flight, rely on WebSocket backpressure. The
            # next frame (including an immediate resume or Finish after Pause)
            # stays in order instead of being mistaken for a second commit.
            if incoming is None and not closing:
                incoming = asyncio.create_task(client.receive())
            active = {task for task in (incoming, upstream) if task is not None}
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            if upstream in done:
                response = upstream.result()
                upstream = None
                if response.terminal and (not closing or not response.valid_terminal):
                    raise PlanError("protocol")
                if response.text or response.terminal:
                    await emit(response.text, final=response.terminal)
                if response.terminal:
                    if is_plan:
                        _ASR_ROUTER.mark_available(speech_verified=bool(current_text.strip()))
                    _record_asr_success(cloud_channel, round((time.monotonic() - started) * 1000), len(current_text))
                    inflight = False
                    await plan.close()
                    plan = None
                    if closing == "finish":
                        await client.send_json({"demo_event": "asr.stream.done", "final": True, "limit_reached": limit_reached,
                                                "max_connection_seconds": session.max_connection_seconds, "window_index": session.window_index})
                        return None
                    session.rotate_window()
                    if capture_started is not None:
                        capture_started += window_bytes / (2 * session.sample_rate)
                    window_bytes = 0
                    current_text = ""
                    closing = None
                    await client.send_json({"demo_event": "asr.stream.done", "final": False, "rollover": True, "window_index": session.window_index})
                else:
                    upstream = asyncio.create_task(plan.receive(timeout=15))
            if incoming in done:
                message = incoming.result()
                if message.get("type") == "websocket.disconnect":
                    return None
                incoming = None
                data: bytes | None = None
                if message.get("bytes") is not None:
                    data = message["bytes"]
                elif message.get("text") is not None:
                    if len(message["text"]) > MAX_ASR_STREAM_JSON_FRAME_BYTES:
                        raise ValueError("JSON frame too large")
                    try:
                        payload = json.loads(message["text"])
                    except (TypeError, ValueError):
                        raise ValueError("invalid ASR JSON") from None
                    if not isinstance(payload, dict):
                        raise ValueError("invalid ASR JSON")
                    kind = payload.get("type")
                    if kind == "asr.stream.append":
                        audio_b64 = payload.get("audio")
                        if not isinstance(audio_b64, str) or len(audio_b64) > MAX_ASR_STREAM_JSON_FRAME_BYTES:
                            raise ValueError("invalid ASR audio frame")
                        try:
                            data = base64.b64decode(audio_b64, validate=True)
                        except (binascii.Error, ValueError):
                            raise ValueError("invalid ASR audio frame") from None
                    elif kind in {"asr.stream.commit", "asr.stream.finish"}:
                        closing = "finish" if kind == "asr.stream.finish" else "commit"
                        if plan is None:
                            if closing == "finish":
                                await client.send_json({"demo_event": "asr.stream.done", "final": True, "window_index": session.window_index})
                                return None
                            session.rotate_window()
                            closing = None
                            await client.send_json({"demo_event": "asr.stream.done", "final": False, "rollover": True, "window_index": session.window_index})
                        else:
                            await plan.finish()
                    else:
                        raise ValueError("unknown ASR stream message type")
                if data is not None:
                    if len(data) > MAX_ASR_STREAM_FRAME_BYTES or len(data) % 2:
                        raise ValueError("invalid PCM16 frame")
                    if not data:
                        continue
                    if session.total_pcm_bytes + len(data) > session.max_total_bytes:
                        if plan is not None and not closing:
                            closing = "finish"
                            limit_reached = True
                            await plan.finish()
                            continue
                        raise ValueError("recording segment reached its limit")
                    if not accepted_text and len(session.history) + len(data) > session.max_buffer_bytes:
                        raise PlanError("timeout")
                    session.append_pcm16(data)
                    session.buffer.clear()
                    if is_plan and accepted_text:
                        session.history.clear()
                    if plan is None:
                        await open_window()
                    await plan.send_pcm(data)
                    window_bytes += len(data)
                    if window_bytes >= session.context_bytes or (not is_plan and session.should_rotate_window):
                        closing = "commit"
                        await plan.finish()
    except ValueError:
        await client.send_json({"demo_event": "asr.stream.error", "message": "音频帧或本段录音时长超出限制，请在原会议继续录音。"})
        return None
    except (PlanError, DoubaoError) as exc:
        reason = exc.reason
        if is_plan:
            _ASR_ROUTER.mark_failure(reason)
        _record_asr_error(cloud_channel, exc)
        inflight = False
        if is_plan and selected == "auto" and not accepted_text:
            # Next channel in the automatic order (API first, then local).
            try:
                next_channel = _ASR_ROUTER.resolve("auto").actual
            except AsrUnavailable as missing:
                await client.send_json({"demo_event": "asr.stream.error", "message": str(missing)})
                return None
            local = AsrStreamSession(channel=next_channel, sample_rate=session.sample_rate,
                                     chunk_seconds=session.chunk_seconds, max_connection_seconds=session.max_connection_seconds)
            local.total_pcm_bytes = session.total_pcm_bytes
            local.window_index = session.window_index
            local.selected_channel = "auto"
            local.fallback_reason = reason
            # Upstream failure can race with the pending client read. Preserve
            # an already-consumed frame (especially Finish) for the new route.
            if incoming is not None:
                incoming.cancel()
                with suppress(asyncio.CancelledError):
                    local.pending_message = await incoming
                incoming = None
            recovery = bytes(session.history)
            if recovery:
                await _send_asr_stream_result(client, local, local._next_chunk_index(), pcm16_to_wav_bytes(recovery, session.sample_rate), final=True)
            if closing == "finish":
                await client.send_json({"demo_event": "asr.stream.done", "final": True, "limit_reached": limit_reached,
                                        "max_connection_seconds": session.max_connection_seconds, "window_index": local.window_index})
                return None
            if recovery:
                local.window_index += 1
                local.revision_text_delivered = False
                await client.send_json({"demo_event": "asr.stream.done", "final": False, "rollover": True, "window_index": local.window_index})
            await client.send_json({"demo_event": "asr.stream.started", "channel": local.channel, "selected_channel": "auto", "fallback_reason": reason,
                                    "sample_rate": session.sample_rate, "chunk_seconds": session.chunk_seconds,
                                    "max_connection_seconds": session.max_connection_seconds})
            return local
        await client.send_json({"demo_event": "asr.stream.error", "channel": cloud_channel, "fallback_reason": reason,
                                "message": "云端识别中断，已显示的文字已保留。请在原会议继续录音，或选择本地通道重试。"})
        return None
    finally:
        if inflight:
            # A disconnected recorder or malformed client frame is not an
            # upstream outage, but its open window is no longer processing.
            with _ASR_HEALTH_LOCK:
                _ASR_HEALTH["inflight"] = max(0, int(_ASR_HEALTH.get("inflight") or 0) - 1)
        pending_tasks = [task for task in (incoming, upstream) if task is not None]
        for task in pending_tasks:
            task.cancel()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        if plan is not None:
            await plan.close()


@app.websocket("/ws/asr/stream")
async def asr_stream(client: WebSocket) -> None:
    await client.accept()
    authenticated = _auth_row(client, required=False) is not None
    stream_mode = "account" if authenticated else "guest"
    max_connection_seconds = ACCOUNT_ASR_STREAM_SECONDS if authenticated else GUEST_ASR_STREAM_SECONDS
    # Allow clients to select another enabled channel if the saved server
    # default was disabled. Do not accept audio until they do so.
    needs_choice = DEFAULT_ASR_CHANNEL not in ASR_CHANNELS
    session = AsrStreamSession(channel="auto" if needs_choice else DEFAULT_ASR_CHANNEL,
                               max_connection_seconds=max_connection_seconds)
    await client.send_json({
        "demo_event": "asr.stream.ready",
        "channel": None if needs_choice else session.channel,
        "sample_rate": session.sample_rate,
        "chunk_seconds": session.chunk_seconds,
        "stream_mode": stream_mode,
        "max_connection_seconds": max_connection_seconds,
        "context_seconds": session.context_seconds,
    })
    try:
        while True:
            if session.pending_message is not None:
                message, session.pending_message = session.pending_message, None
            else:
                message = await client.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                if needs_choice:
                    await _close_asr_stream_policy(client, "请先选择已启用的语音识别通道", 1008)
                    break
                try:
                    session.append_pcm16(message["bytes"])
                except ValueError as exc:
                    if str(exc).startswith("recording segment reached"):
                        await _finish_asr_stream_at_limit(client, session)
                    else:
                        await _close_asr_stream_policy(client, str(exc), 1009)
                    break
            elif message.get("text") is not None:
                if len(message["text"]) > MAX_ASR_STREAM_JSON_FRAME_BYTES:
                    await _close_asr_stream_policy(client, f"JSON frame too large for demo; max {MAX_ASR_STREAM_JSON_FRAME_BYTES} chars", 1009)
                    break
                try:
                    payload = json.loads(message["text"])
                except Exception:
                    await client.send_json({"demo_event": "asr.stream.error", "message": "expected JSON text or PCM16 bytes"})
                    continue
                msg_type = payload.get("type")
                if msg_type == "asr.stream.start":
                    try:
                        route = _ASR_ROUTER.resolve(str(payload.get("channel") or DEFAULT_ASR_CHANNEL))
                        session = AsrStreamSession(
                            channel=route.actual,
                            sample_rate=payload.get("sample_rate", 16000),
                            chunk_seconds=payload.get("chunk_seconds", 4.0),
                            max_connection_seconds=max_connection_seconds,
                        )
                        session.selected_channel = route.selected
                        session.fallback_reason = _ASR_ROUTER.effective_fallback(route)
                        needs_choice = False
                    except (TypeError, ValueError) as exc:
                        await _close_asr_stream_policy(client, str(exc), 1008)
                        break
                    logger.info(
                        "ASR stream session started channel=%s sample_rate=%d chunk_seconds=%.2f",
                        session.channel,
                        session.sample_rate,
                        session.chunk_seconds,
                    )
                    await client.send_json({
                        "demo_event": "asr.stream.started",
                        "channel": session.channel,
                        "selected_channel": session.selected_channel,
                        "fallback_reason": session.fallback_reason,
                        "sample_rate": session.sample_rate,
                        "chunk_seconds": session.chunk_seconds,
                        "stream_mode": stream_mode,
                        "max_connection_seconds": max_connection_seconds,
                        "context_seconds": session.context_seconds,
                    })
                    if session.channel in {PLAN_CHANNEL, DOUBAO_CHANNEL}:
                        replacement = await _run_plan_stream(client, session, route.selected)
                        if replacement is None:
                            break
                        session = replacement
                    continue
                if needs_choice:
                    await _close_asr_stream_policy(client, "请先选择已启用的语音识别通道", 1008)
                    break
                if msg_type == "asr.stream.append":
                    try:
                        session.append_base64_pcm16(str(payload.get("audio") or ""))
                    except ValueError as exc:
                        if str(exc).startswith("recording segment reached"):
                            await _finish_asr_stream_at_limit(client, session)
                        else:
                            await _close_asr_stream_policy(client, str(exc), 1009)
                        break
                elif msg_type in {"asr.stream.commit", "asr.stream.finish"}:
                    try:
                        committed = session.commit_revision_wav()
                        if committed is not None:
                            await _send_asr_stream_result(client, session, committed[0], committed[1], final=True)
                        if msg_type == "asr.stream.commit":
                            session.rotate_window()
                    except ValueError as exc:
                        await _close_asr_stream_policy(client, str(exc), 1009)
                        break
                    await client.send_json({
                        "demo_event": "asr.stream.done",
                        "final": msg_type == "asr.stream.finish",
                        "rollover": msg_type == "asr.stream.commit",
                        "window_index": session.window_index,
                    })
                    if msg_type == "asr.stream.finish":
                        break
                    continue
                else:
                    await client.send_json({"demo_event": "asr.stream.error", "message": "unknown ASR stream message type"})
                    continue
            try:
                revision_wav = session.pop_ready_revision_wav()
                if revision_wav is not None:
                    rollover = session.should_rotate_window
                    await _send_asr_stream_result(client, session, revision_wav[0], revision_wav[1], final=rollover)
                    if rollover:
                        session.rotate_window()
                        await client.send_json({
                            "demo_event": "asr.stream.done",
                            "final": False,
                            "rollover": True,
                            "window_index": session.window_index,
                        })
            except ValueError as exc:
                await _close_asr_stream_policy(client, str(exc), 1009)
                break
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("ASR stream failed: %s", type(exc).__name__)
        try:
            await client.send_json({"demo_event": "asr.stream.error", "error_type": type(exc).__name__, "message": "stream ASR failed; retry with a smaller chunk or stub-local"})
        except Exception:
            pass
    finally:
        try:
            await client.close()
        except Exception:
            pass


_TTS_PROVIDERS = {"volcengine": "火山引擎", "openai": "OpenAI 兼容接口", "qwen": "阿里云百炼"}


def _text_failure_reason(exc: BaseException) -> str:
    if isinstance(exc, text_api.TextRequestError):
        return exc.reason
    status = getattr(exc, "status", None)
    return f"http-{status}" if isinstance(status, int) else "request"


def _tts_channel_id() -> str:
    """The configured default for /api/tts. Explicit channel choices always win."""
    if KOKORO_PYTHON:
        return kokoro_tts.CHANNEL
    independent = tts_api.tts_status(_tts_values())
    if independent is not None:
        return f"tts-{independent.get('provider') or 'api'}"
    return "tts-token-plan"


def _text_channel_id(purpose: str) -> str:
    try:
        provider = _meeting_text_provider(purpose)
    except HTTPException:
        return f"{purpose}-unsupported"
    if provider == "chat-completions":
        return f"{purpose}-api"
    if provider.startswith("crs-"):
        return f"{purpose}-crs"
    return f"{purpose}-token-plan"


def _token_plan_ready() -> bool:
    key = (_read_profile().get("CHATVOICE_OPENAI_API_KEY") or "").strip()
    return bool(key) and _is_token_plan_key(key)


def _asr_model_channels(active_asr: str | None) -> list[Channel]:
    plan = _ASR_ROUTER.settings
    funasr_model = FUNASR_MODEL.rsplit("/", 1)[-1]
    with _FUNASR_CACHE_LOCK:
        warm = {device for _, device in _FUNASR_MODELS}
    api_host = urlparse(ASR_API_URL).hostname if ASR_API_URL else None
    items = [
        Channel(PLAN_CHANNEL, "asr", "api", "火山引擎", "Seed ASR 流式", "火山语音识别",
                configured=plan.configured and plan.user_audio_allowed,
                note=None if plan.user_audio_allowed or not plan.configured else "未开启用户音频"),
        Channel("api-server", "asr", "api", "自建服务" if QWEN_ASR else provider_from_host(api_host) if api_host else "HTTP 接口",
                "Qwen3-ASR" if QWEN_ASR else "HTTP ASR", "自托管 Qwen3-ASR" if QWEN_ASR else "语音识别 API",
                configured=_ASR_ROUTER.api_server_configured),
        Channel("funasr-gpu", "asr", "local", "FunASR", funasr_model, "本地 GPU", configured=True,
                note="模型已加载" if FUNASR_GPU_DEVICE in warm else None),
        Channel("funasr-cpu", "asr", "local", "FunASR", funasr_model, "本地 CPU（调试兜底）", configured=True,
                note="模型已加载" if "cpu" in warm else None),
        Channel(DOUBAO_CHANNEL, "asr", "api", "豆包网页", "豆包识别", "豆包网页", configured=True,
                auto=False, experimental=True, note="短段自动出字，无需手动暂停"),
    ]
    items = [item for item in items if _ASR_ROUTER.enabled(item.id)]
    for item in items:
        item.health = _ASR_ROUTER.channel_health(item.id)
        item.active = item.id == active_asr
    return items


def _tts_model_channels() -> list[Channel]:
    items: list[Channel] = []
    independent = tts_api.tts_status(_tts_values())
    if independent is not None:
        provider = independent.get("provider") or "api"
        items.append(Channel(f"tts-{provider}", "tts", "api", _TTS_PROVIDERS.get(provider, provider), str(independent.get("model") or "—"),
                             "语音合成", configured=bool(independent.get("configured"))))
    items.append(Channel("tts-token-plan", "tts", "api", "阿里云百炼", TTS_MODEL, "系统音色（百炼）", configured=_token_plan_ready()))
    items.append(Channel(kokoro_tts.CHANNEL, "tts", "local", "Kokoro", kokoro_tts.MODEL, "Kokoro",
                         configured=kokoro_tts.configured(KOKORO_PYTHON), integrated=bool(KOKORO_PYTHON),
                         auto=bool(KOKORO_PYTHON), note=f"中文合成，最多 {kokoro_tts.MAX_CHARS} 字" if KOKORO_PYTHON else None))
    items.append(Channel("tts-edge", "tts", "api", "Microsoft Edge", "Edge 在线语音", "Edge", configured=False, auto=False, integrated=False))
    active = _tts_channel_id()
    for item in items:
        item.active = item.id == active
        if KOKORO_PYTHON:
            item.auto = item.active
    return items


def _audio_channels() -> dict[str, Any]:
    """Public synthesis/clone catalog; listing configuration never probes a provider."""
    independent = tts_api.tts_status(_tts_values())
    current = _cloud_tts_status()
    entries: list[dict[str, Any]] = []
    for channel in _tts_model_channels():
        channel.health = _CHANNEL_HEALTH.view(channel.id)
        item = channel.to_dict()
        if channel.id == kokoro_tts.CHANNEL:
            local = _kokoro_status()
            voices, default_voice = local["voices"], local["default_voice"]
            item["max_chars"] = local["max_chars"]
        elif channel.id == "tts-token-plan":
            voices = [{"id": DEFAULT_VOICE, "label": "龙安灵心"}, {"id": "longanlufeng", "label": "龙安鲁风"}]
            default_voice = DEFAULT_VOICE
        elif independent is not None and channel.id == f"tts-{independent.get('provider') or 'api'}":
            voices = current.get("voices") or []
            default_voice = current.get("default_voice")
        else:
            voices, default_voice = [], None
        selectable = bool(item["configured"] and voices)
        reason = "" if selectable else "渠道尚未接入" if not channel.integrated else "语音合成渠道未配置或配置不完整"
        entries.append({**item, "selectable": selectable, "reason": reason, "voices": voices, "default_voice": default_voice,
                        "provider_id": "qwen" if channel.id == "tts-token-plan" else channel.id.removeprefix("tts-"),
                        "requires_reference_text": False})
    entries.extend(_clone_channels())
    active = _tts_channel_id()
    # A partial explicit configuration fails closed. Keep its channel selected
    # so the user sees the problem instead of silently switching credentials.
    default = active if any(item["id"] == active for item in entries) else next((item["id"] for item in entries if item["selectable"]), active)
    return {"default_channel": default, "channels": entries}


@app.get("/api/audio/channels")
def audio_channels() -> JSONResponse:
    return JSONResponse(_audio_channels())


def _text_model_channel(purpose: str) -> Channel:
    label = "纪要" if purpose == "notes" else "标题"
    channel_id = _text_channel_id(purpose)
    independent = text_api.text_status(_independent_text_values(), purpose)
    if independent is not None:
        return Channel(channel_id, purpose, "api", provider_from_host(independent.get("base_host")), str(independent.get("model") or "—"),
                       f"{label}模型", configured=bool(independent.get("configured")), active=True)
    if channel_id == f"{purpose}-crs":
        try:
            settings = _meeting_notes_crs_settings(require_key=False, purpose=purpose)
        except HTTPException:
            return Channel(channel_id, purpose, "api", "CRS", "—", f"{label}模型", configured=False, note="提供方设置无效")
        return Channel(channel_id, purpose, "api", "CRS", str(settings["model"]), f"{label}模型",
                       configured=bool(settings["key"] and settings["base"]), active=True)
    if channel_id == f"{purpose}-unsupported":
        return Channel(channel_id, purpose, "api", "未知", "—", f"{label}模型", configured=False, note="提供方设置无效")
    model = _meeting_notes_model() if purpose == "notes" else _meeting_title_model()
    return Channel(channel_id, purpose, "api", "阿里云百炼", model, f"{label}模型", configured=_token_plan_ready(), active=True)


def _music_model_channels() -> list[Channel]:
    try:
        cfg = _music_config()
    except ValueError:
        cfg = MusicProviderConfig()
    gemini_ready = bool(cfg.gemini_api_key and cfg.gemini_allowed)
    minimax_ready = bool(cfg.minimax_api_key and cfg.minimax_allowed)
    return [
        Channel(
            "music-acestep",
            "music",
            "local",
            "自建服务",
            cfg.acestep_model,
            "自托管音乐 (ACE-Step 1.5)",
            configured=bool(cfg.acestep_url),
            auto=False,
            active=bool(cfg.acestep_url),
            note="内网 GPU 按需启停，MIT 协议零 API 费用",
        ),
        Channel(
            "music-lyria",
            "music",
            "api",
            "Google Gemini",
            "lyria-4 / lyria-3.5",
            "Google Lyria 官方音乐",
            configured=gemini_ready,
            auto=False,
            active=gemini_ready,
            note="需 Paid Tier Key 与 CHATVOICE_MUSIC_GEMINI_ALLOWED=1",
        ),
        Channel(
            "music-minimax",
            "music",
            "api",
            "MiniMax",
            cfg.minimax_model,
            "MiniMax 官方音乐",
            configured=minimax_ready,
            auto=False,
            active=minimax_ready,
            note="国内直连官方 API，需 Key 与 CHATVOICE_MUSIC_MINIMAX_ALLOWED=1",
        ),
    ]


def _model_channels() -> dict[str, Any]:
    active_asr = _ASR_ROUTER.status(DEFAULT_ASR_CHANNEL)["actual"]
    notes = _text_model_channel("notes")
    channels = _asr_model_channels(active_asr) + _tts_model_channels() + _music_model_channels() + [
        notes,
        _text_model_channel("title"),
        Channel(REALTIME_CHANNEL_ID, "realtime", "api", "阿里云百炼", REALTIME_MODEL, "实时语音", configured=_token_plan_ready(), active=True),
        Channel(VOICECLONE_CHANNEL_ID, "voice-clone", "local", "自建服务", VOICECLONE_MODEL, "一次性声音克隆",
                configured=_clone_configured(), active=True, note="需先启动 Qwen3-TTS 推理服务"),
        Channel(COSY_CHANNEL_ID, "voice-clone", "local", "自建服务", SPEECH_MODELS["cosyvoice3"][1], "CosyVoice",
                configured=_clone_configured(), auto=False, note="从工作台或语音 API 使用"),
        Channel(CLONE_LAB_CHANNEL_ID, "voice-clone", "local", "声音克隆区", "云平台与自建模型", "克隆工作台",
                configured=bool(CLONE_LAB_URL), auto=False, note="在“声音克隆”里选择平台"),
    ]
    if notes.id == "notes-crs" and _turn_chat_enabled():
        channels.append(Channel("turn-chat", "realtime", "api", "CRS", notes.model, "分轮对话",
                                configured=notes.configured, auto=False, note="语音输入复用识别渠道"))
    for item in channels:
        if item.capability != "asr":
            item.health = _CHANNEL_HEALTH.view(item.id)
    ordered = order_api_first(channels)
    return {
        "capabilities": [{"id": key, "label": label} for key, label in CAPABILITIES],
        "channels": [{**item.to_dict(), "probe_requires_confirmation": item.kind == "api" and not (QWEN_ASR and item.id == "api-server")}
                     for item in ordered],
        "routing": {"asr": {"default": DEFAULT_ASR_CHANNEL, "order": _ASR_ROUTER.auto_order(), "active": active_asr,
                            "manual_only": [DOUBAO_CHANNEL]}},
        "health_ttl_seconds": _CHANNEL_HEALTH.ok_ttl,
    }


@app.get("/api/channels")
def model_channels() -> JSONResponse:
    """Every model channel, API before local, with health from real calls only."""
    return JSONResponse(_model_channels())


@app.get("/api/voice-library")
def voice_library_index() -> JSONResponse:
    """Listening samples of every voice; voices the TTS channel can speak link to synthesis."""
    library = _voice_library()
    if library is None:
        return JSONResponse({"available": False})
    synth_channels = {}
    synth = []
    for channel in _audio_channels()["channels"]:
        if channel["capability"] != "tts" or not channel["selectable"]:
            continue
        allowed = {voice["id"] for voice in channel["voices"]}
        for voice_id, _, variant_id in library.synth_voices(provider=channel["provider_id"], model=channel["model"]):
            if voice_id in allowed:
                synth_channels[variant_id] = channel["id"]
                synth.append(voice_id)
    return JSONResponse(library.payload(synth_voice_ids=synth, default_voice_id=library.default_voice(synth),
                                        audio_base="/api/voice-library/audio", synth_channels=synth_channels))


@app.get("/api/voice-library/audio/{name:path}")
def voice_library_audio(name: str, download: bool = False) -> FileResponse:
    """Read-only clip files listed in the library manifest; Range requests are supported."""
    library = _voice_library()
    path = library.resolve(name) if library is not None else None
    if path is None:
        raise HTTPException(status_code=404, detail="not found")
    headers = {"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"}
    if download:
        return FileResponse(path, media_type=voice_library.media_type(path), filename=f"voice-{path.name}", headers=headers)
    return FileResponse(path, media_type=voice_library.media_type(path), headers=headers)


def _clone_lab_access(request: Request) -> tuple[Mapping[str, Any] | None, bool, str]:
    from chatlogin.identity import Role

    row = _auth_row(request, required=False)
    allowed, reason = clone_lab.access(row, frozenset({Role.ADMIN.value, Role.OWNER.value}))
    return row, allowed, reason


@app.get("/api/clone-lab/status")
def clone_lab_status(request: Request) -> JSONResponse:
    """Whether the voice cloning area can be opened by this visitor. reason: login | role | ''."""
    _, allowed, reason = _clone_lab_access(request)
    return JSONResponse({"configured": bool(CLONE_LAB_URL), "allowed": allowed, "reason": reason}, headers={"Cache-Control": "no-store"})


@app.api_route(clone_lab.PREFIX, methods=list(clone_lab.METHODS))
@app.api_route(clone_lab.PREFIX + "/{path:path}", methods=list(clone_lab.METHODS))
async def clone_lab_proxy(request: Request, path: str = "") -> Response:
    """Voice cloning area. Signed-in administrators only; writes need the session's CSRF token."""
    no_store = {"Cache-Control": "no-store"}
    if not CLONE_LAB_URL:
        raise HTTPException(status_code=404, detail="not found")
    row, allowed, reason = _clone_lab_access(request)
    if not allowed:
        message = "请先登录" if reason == "login" else "声音克隆仅管理员可用"
        return JSONResponse({"ok": False, "error": message, "reason": reason}, status_code=401 if reason == "login" else 403, headers=no_store)
    assert row is not None
    if path == "auth/session" and request.method == "GET":
        return JSONResponse({"authenticated": True, "csrf_token": row["csrf_token"]}, headers=no_store)
    if request.method not in clone_lab.SAFE_METHODS:
        _require_csrf(request, row)
    try:
        target = clone_lab.lab_path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid path") from None
    body = b""
    if request.method not in clone_lab.SAFE_METHODS:
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > clone_lab.MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > clone_lab.MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="request too large")
            chunks.append(chunk)
        body = b"".join(chunks)
    headers = clone_lab.forward_headers(dict(request.headers), CLONE_LAB_ORIGIN)
    is_action = request.method == "POST" and target == "/api/action"
    try:
        result = await asyncio.to_thread(clone_lab.forward, CLONE_LAB_URL, request.method, target, request.url.query, headers, body)
    except clone_lab.LabUnavailable:
        if is_action:
            _CHANNEL_HEALTH.record_failure(CLONE_LAB_CHANNEL_ID, "network")
        return JSONResponse({"ok": False, "error": "声音克隆服务暂时不可用，请稍后重试"}, status_code=503, headers=no_store)
    if is_action:
        # Health only from real platform calls made in the workbench, never from page loads.
        if result.status == 200 and result.body[:64].lstrip().startswith(b'{"ok":true'):
            _CHANNEL_HEALTH.record_ok(CLONE_LAB_CHANNEL_ID)
        else:
            _CHANNEL_HEALTH.record_failure(CLONE_LAB_CHANNEL_ID, "job")
    return Response(result.body, status_code=result.status, headers=result.headers)


def _local_segment_route() -> str | None:
    actual = _ASR_ROUTER.status("auto")["actual"]
    if actual in {"funasr-cpu", "funasr-gpu"} or (actual == "api-server" and QWEN_ASR):
        return actual
    return None


@app.get("/api/asr/channels")
def asr_channels(request: Request) -> JSONResponse:
    authenticated = _auth_row(request, required=False) is not None
    return JSONResponse({
        "default": DEFAULT_ASR_CHANNEL,
        "local_devices": list(_ASR_ROUTER.local_devices),
        "channels": ASR_CHANNELS,
        "routing": _ASR_ROUTER.status(DEFAULT_ASR_CHANNEL),
        "stream_policy": {
            "mode": "account" if authenticated else "guest",
            "max_connection_seconds": ACCOUNT_ASR_STREAM_SECONDS if authenticated else GUEST_ASR_STREAM_SECONDS,
            "context_seconds": ASR_STREAM_CONTEXT_SECONDS,
            "pause_counts_toward_limit": False,
            "can_continue_existing_meeting": True,
            "http_segments": _local_segment_route() is not None,
            "segment_channel": _local_segment_route(),
        },
    })


def _require_asr_channel(channel: str) -> None:
    try:
        _ASR_ROUTER.validate_channel(channel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/asr/health")
async def asr_health(selected: str = "auto") -> JSONResponse:
    """Read cached/configured status only; never contacts the upstream service."""
    _require_asr_channel(selected)
    return JSONResponse(_ASR_ROUTER.status(selected))


async def _probe_plan_asr() -> dict[str, bool]:
    # An explicit short silence request verifies terminal inference/entitlement.
    # It cannot prove that speech recognition is functional for spoken words.
    await _recognize_plan_pcm(b"\0\0" * 3200, verify_speech=False)
    return {"functional": True, "speech_verified": False}


def _limit_channel_probe(owner: str, channel_id: str) -> None:
    now = time.monotonic()
    key = (owner, channel_id)
    with _PROBE_LOCK:
        for stale, checked in list(_PROBE_LAST.items()):
            if now - checked >= 60:
                del _PROBE_LAST[stale]
        if key in _PROBE_LAST:
            raise HTTPException(status_code=429, detail="每个渠道每分钟可检测一次")
        _PROBE_LAST[key] = now


@app.post("/api/asr/health/probe")
async def probe_asr_health(request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    _limit_channel_probe(str(auth["user_id"]), PLAN_CHANNEL)
    result = await _check_plan()
    return JSONResponse({**_ASR_ROUTER.status(DEFAULT_ASR_CHANNEL), "probe": result})


async def _check_plan() -> dict[str, bool]:
    if not _ASR_ROUTER.settings.configured:
        _ASR_ROUTER.mark_failure("configuration")
        return {"functional": False, "speech_verified": False}
    if not _ASR_ROUTER.settings.user_audio_allowed:
        raise HTTPException(status_code=403, detail="尚未确认套餐计费与使用许可，主动探测未启用")
    try:
        result = await asyncio.wait_for(_probe_plan_asr(), timeout=8)
        if not result.get("functional"):
            raise PlanError("protocol")
        _ASR_ROUTER.mark_available(speech_verified=False)
    except asyncio.TimeoutError:
        _ASR_ROUTER.mark_failure("timeout")
        result = {"functional": False, "speech_verified": False}
    except PlanError as exc:
        _ASR_ROUTER.mark_failure(exc.reason)
        result = {"functional": False, "speech_verified": False}
    except Exception:
        _ASR_ROUTER.mark_failure("protocol")
        result = {"functional": False, "speech_verified": False}
    return result


def _channel_failure_reason(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    if isinstance(exc, (tts_api.TTSRequestError, kokoro_tts.KokoroError, text_api.TextRequestError,
                        DoubaoError, PlanError, ApiServerAsrError)):
        return exc.reason
    if isinstance(exc, FunasrUnavailableError):
        return "unavailable"
    if isinstance(exc, urllib.error.HTTPError):
        return provider_failure("", exc.code)
    if isinstance(exc, (OSError, aiohttp.ClientError)):
        return "network"
    return provider_failure(str(exc))


async def _local_health_json(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6), trust_env=False) as client:
        async with client.get(url, headers=headers, allow_redirects=False) as response:
            if response.status != 200:
                raise ConnectionError("service unavailable")
            body = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > 16384:
                    raise ValueError("invalid response")
    return json.loads(body)


async def _check_clone(channel_id: str) -> str:
    # Only the lab knows the managed model endpoints. A working lab page
    # cannot certify that its separate inference processes are running.
    path = "/api/health" if channel_id == CLONE_LAB_CHANNEL_ID else "/api/managed-health"
    headers = clone_lab.forward_headers({}, CLONE_LAB_ORIGIN)
    payload = await _local_health_json(CLONE_LAB_URL + path, headers)
    if channel_id == CLONE_LAB_CHANNEL_ID:
        if payload.get("ok") is not True:
            raise ConnectionError("lab unavailable")
        return "connected"
    provider = VOICECLONE_PROVIDER if channel_id == VOICECLONE_CHANNEL_ID else SPEECH_MODELS["cosyvoice3"][0]
    ready = payload[provider]["ready"]
    if not isinstance(ready, bool):
        raise ValueError("invalid readiness")
    return "connected" if ready else "idle"


async def _check_realtime() -> str:
    if not _realtime_model_allowed(REALTIME_MODEL):
        raise PlanError("configuration")
    upstream = await _connect_upstream(f"{TOKEN_PLAN_REALTIME_WS}?model={REALTIME_MODEL}", _token_plan_key())
    try:
        # An upstream can accept the socket, then deny model access only
        # after the first session.update. Do not submit user input or audio.
        configured = False
        for _ in range(6):
            event = json.loads(await upstream.recv())
            if event.get("type") == "error" or event.get("code") or event.get("error"):
                reason = provider_failure(str(event))
                raise PlanError(reason if reason != "request" else "protocol")
            if event.get("type") == "session.created" and not configured:
                await upstream.send(json.dumps({"type": "session.update", "session": {
                    "modalities": ["text", "audio"], "voice": "longanqian",
                    "input_audio_format": "pcm", "output_audio_format": "pcm", "max_history_turns": 20,
                    "turn_detection": {"type": "server_vad", "threshold": 0.5, "silence_duration_ms": 700},
                }}))
                configured = True
            elif configured and event.get("type") == "session.updated":
                return "connected"
        raise PlanError("protocol")
    finally:
        with suppress(Exception):
            await asyncio.wait_for(upstream.close(), 2)


def _check_blocking_channel(channel_id: str, capability: str, request: Request) -> str:
    # Keep the slot until the actual blocking call exits, even after a timeout.
    if not _PROBE_WORKERS.acquire(blocking=False):
        raise HTTPException(429, "其他渠道正在检测，请稍后再试")
    try:
        if capability == "asr":
            if channel_id == "funasr-gpu":
                with _FUNASR_CACHE_LOCK:
                    if (FUNASR_MODEL, FUNASR_GPU_DEVICE) not in _FUNASR_MODELS:
                        return "idle"
            recognize = {"funasr-gpu": _funasr_gpu_asr, "funasr-cpu": _funasr_cpu_asr, "api-server": _api_server_asr}
            recognize[channel_id](pcm16_to_wav_bytes(bytes(16000)), "silence.wav")
            return "connected"
        if capability == "tts":
            req = (TTSRequest(text="你好，语音测试。", channel=channel_id, voice=kokoro_tts.VOICES[0], format="wav")
                   if channel_id == kokoro_tts.CHANNEL else TTSRequest(text="测试", channel=channel_id))
            result = _tts_blocking(req)
            if not tts_api._valid_audio(result["audio"], req.format):
                raise ValueError("invalid audio")
        elif channel_id == "turn-chat":
            # Use the same account limits and response checks as a regular turn.
            conversation_turn(TurnRequest(messages=[TurnMessage(role="user", text="请只回复测试二字。")]), request)
        elif capability == "notes":
            result = _meeting_notes_blocking(MeetingNotesRequest(transcript="今天测试录音。", instruction="只回复测试二字。"))
            if not result.get("content", "").strip():
                raise ValueError("empty response")
        elif capability == "title":
            result = _meeting_title_blocking(MeetingTitleRequest(transcript="测试会议讨论如何优化语音录制。"))
            if not result.get("title", "").strip():
                raise ValueError("empty response")
        else:
            raise ValueError("unsupported capability")
        return "available"
    finally:
        _PROBE_WORKERS.release()


async def _check_channel(channel_id: str, capability: str, request: Request) -> str:
    if channel_id == "turn-chat":
        actual = _ASR_ROUTER.status("auto")["actual"]
        if actual not in {"funasr-cpu", "funasr-gpu"} and not (actual == "api-server" and QWEN_ASR):
            raise PlanError("configuration")
    if channel_id == "api-server" and QWEN_ASR:
        ready = (await _local_health_json(ASR_API_URL.removesuffix("/asr") + "/healthz"))["ready"]
        if not isinstance(ready, bool):
            raise ValueError("invalid readiness")
        return "connected" if ready else "idle"
    if channel_id == DOUBAO_CHANNEL:
        await _recognize_doubao_pcm(bytes(16000))
        return "connected"
    if capability == "voice-clone":
        return await _check_clone(channel_id)
    if channel_id == REALTIME_CHANNEL_ID:
        return await _check_realtime()
    return await asyncio.to_thread(_check_blocking_channel, channel_id, capability, request)


@app.post("/api/channels/{channel_id}/probe")
async def probe_model_channel(channel_id: str, request: Request, confirm: bool = False) -> JSONResponse:
    """One server-owned test, using neither browser recordings nor fallback routes."""
    auth = _auth_row(request)
    _require_csrf(request, auth)
    channel = next((item for item in _model_channels()["channels"] if item["id"] == channel_id), None)
    if not channel:
        raise HTTPException(404, "未知渠道")
    if channel_id == CLONE_LAB_CHANNEL_ID and not _clone_lab_access(request)[1]:
        raise HTTPException(403, "工作台仅管理员可检测")
    if not channel["configured"]:
        raise HTTPException(409, "渠道未接入或未配置")
    if channel["probe_requires_confirmation"] and not confirm:
        raise HTTPException(400, "请先确认本次外部请求")
    _limit_channel_probe(str(auth["user_id"]), channel_id)
    if channel_id == PLAN_CHANNEL:
        await _check_plan()
        health = _ASR_ROUTER.channel_health(channel_id)
    else:
        try:
            state = await asyncio.wait_for(_check_channel(channel_id, channel["capability"], request),
                                           timeout={"funasr-cpu": 60, "tts-kokoro": 30, "turn-chat": 32}.get(channel_id, 20))
            if state == "available":
                _CHANNEL_HEALTH.record_ok(channel_id)
            else:
                _CHANNEL_HEALTH.record_check(channel_id, state)
        except HTTPException as exc:
            if exc.status_code in (401, 403):
                raise HTTPException(exc.status_code, "请重新登录后再检测") from None
            if exc.status_code == 429:
                raise HTTPException(429, "渠道正忙，请稍后再试") from None
            if channel_id != "turn-chat" or exc.status_code != 502:
                _CHANNEL_HEALTH.record_failure(channel_id, "configuration" if exc.status_code == 503 else "request")
        except Exception as exc:
            _CHANNEL_HEALTH.record_failure(channel_id, _channel_failure_reason(exc))
        health = _CHANNEL_HEALTH.view(channel_id)
    return JSONResponse({"id": channel_id, "health": health}, headers={"Cache-Control": "no-store"})


def _import_duration(staged: dict[str, Any], audio: bytes, result: dict[str, Any]) -> int:
    """Use the decoded duration where possible so continuation timestamps start after the source."""
    if staged["extension"] == ".wav":
        with suppress(wave.Error, EOFError, ZeroDivisionError):
            with wave.open(io.BytesIO(audio), "rb") as decoded:
                return math.ceil(decoded.getnframes() / decoded.getframerate())
    meta = result.get("meta")
    seconds = meta.get("seconds") if isinstance(meta, dict) else None
    if isinstance(seconds, (float, int)) and 0 < seconds <= 86400:
        return math.ceil(seconds)
    # A provider may omit timing for a short compressed file. Preserve import
    # support on hosts without ffprobe or inputs with no usable duration.
    probe = shutil.which("ffprobe")
    if probe:
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            value = subprocess.check_output(
                [probe, "-v", "error", "-protocol_whitelist", "file", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(staged["path"])],
                timeout=4, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            seconds = float(value)
            if 0 < seconds <= 86400:
                return math.ceil(seconds)
    return 0


@app.post("/api/meetings/{meeting_id}/import")
async def import_meeting_audio(
    meeting_id: str,
    request: Request,
    file: UploadFile = File(...),
    import_token: str = Form(...),
    retain_audio: bool | None = Form(None),
    channel: str = Form(DEFAULT_ASR_CHANNEL),
    correct: bool = Form(True),
) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    record_id = _validated_record_key(meeting_id, "meeting id")
    token = _validated_record_key(import_token, "import token")
    _require_asr_channel(channel)
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        previous = connection.execute(
            "SELECT * FROM meeting_import_requests WHERE owner_id = ? AND import_token = ?",
            (owner_id, token),
        ).fetchone()
        if previous is not None:
            if previous["status"] != "completed" or previous["meeting_id"] != record_id:
                raise HTTPException(status_code=409, detail="导入已取消、失败或仍在处理中，请勿重复提交")
            row = connection.execute("SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)).fetchone()
            if row is None:
                raise HTTPException(status_code=409, detail="这次导入的会议已删除")
            assets = _meeting_audio_rows(connection, owner_id, record_id)
            return JSONResponse({"meeting": _meeting_row_payload(row, True, audio_assets=assets), "duplicate": True})
        if connection.execute("SELECT 1 FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)).fetchone():
            raise HTTPException(status_code=409, detail="会议已存在，导入不会覆盖已有会议")
        connection.execute(
            "INSERT INTO meeting_import_requests (owner_id, import_token, meeting_id, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
            (owner_id, token, record_id, _iso_utc()),
        )
        connection.commit()

    staged: dict[str, Any] | None = None
    final_path: Path | None = None
    committed = False
    started = time.monotonic()
    try:
        staged = await _stage_audio_upload(file, max_bytes=MAX_IMPORTED_AUDIO_BYTES)
        audio_bytes = Path(staged["path"]).read_bytes()
        _record_asr_started(channel)
        try:
            from chatvoice.asr_chunks import AudioProcessingCancelled
            def cancelled():
                with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
                    row = connection.execute("SELECT status FROM meeting_import_requests WHERE owner_id = ? AND import_token = ?", (owner_id, token)).fetchone()
                    return row is None or row["status"] != "pending"
            def recognize():
                if len(audio_bytes) > ASR_SINGLE_REQUEST_BYTES:
                    return _transcribe_large_audio(channel, audio_bytes, "import" + staged["extension"], correct, cancelled=cancelled)
                return transcribe_audio_bytes(channel, audio_bytes, "import" + staged["extension"], correct)
            result = await asyncio.wait_for(
                asyncio.to_thread(recognize),
                MEETING_IMPORT_TIMEOUT_SECONDS,
            )
        except AsrUnavailable as exc:
            _record_asr_error(channel, exc)
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except AudioProcessingCancelled:
            _record_asr_error(channel, RuntimeError("meeting audio import cancelled"))
            raise HTTPException(status_code=409, detail="导入已取消，未建立会议") from None
        except asyncio.TimeoutError:
            _record_asr_error(channel, RuntimeError("meeting audio import timed out"))
            raise HTTPException(status_code=504, detail="语音识别超时，未建立会议，请换用较短的音频") from None
        except ASRTemporaryStorageError:
            _record_asr_error(channel, RuntimeError("meeting audio temporary storage failed"))
            raise HTTPException(status_code=507, detail="导入临时存储失败，未建立会议，请检查可用空间") from None
        except Exception as exc:
            _record_asr_error(channel, RuntimeError("meeting audio import provider failed"))
            logger.warning("Meeting import provider failed type=%s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="导入语音识别失败，未建立会议，请检查识别通道") from None
        text = (result.get("corrected_text") or result.get("raw_text")) if isinstance(result, dict) else None
        if not isinstance(text, str) or not text.strip():
            _record_asr_error(channel, RuntimeError("meeting audio import returned no text"))
            raise HTTPException(status_code=502, detail="音频未识别出文字，未建立会议")
        text = text.strip()
        _record_asr_success(str(result.get("channel") or channel), round((time.monotonic() - started) * 1000), len(text))
        now = _iso_utc()
        filename = re.split(r"[\\/]", file.filename or "导入录音")[-1]
        title = Path(filename).stem.strip()[:100] or "导入录音"
        segments = [{"speaker": "说话人 1", "time": "00:00", "text": text[offset:offset + 5000]} for offset in range(0, len(text), 5000)]
        duration = await asyncio.to_thread(_import_duration, staged, audio_bytes, result)
        with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
            current = connection.execute("SELECT status FROM meeting_import_requests WHERE owner_id = ? AND import_token = ?", (owner_id, token)).fetchone()
            if current is None or current["status"] != "pending":
                raise HTTPException(status_code=409, detail="导入已取消，未建立会议")
            if connection.execute("SELECT 1 FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)).fetchone():
                raise HTTPException(status_code=409, detail="会议已存在，导入不会覆盖已有会议")
            try:
                connection.execute(
                    """INSERT INTO meeting_records (owner_id, meeting_id, title, created_at, updated_at,
                    duration_seconds, transcript_json, preview, audio_retention, import_token,
                    meeting_mode, mode_locked, capture_state, capture_token)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'recording', 1, 'finished', ?)""",
                    (owner_id, record_id, title, now, now, duration, json.dumps(segments, ensure_ascii=False), text[:120], token, token),
                )
                audio_id = "audio_" + secrets.token_urlsafe(12)
                storage_key = audio_id + staged["extension"]
                final_path = _audio_storage_path(storage_key)
                os.replace(staged["path"], final_path)
                final_path.chmod(0o600)
                connection.execute(
                    """INSERT INTO meeting_audio_assets (id, owner_id, meeting_id, storage_key,
                    media_type, size_bytes, source, created_at, upload_token, sha256)
                    VALUES (?, ?, ?, ?, ?, ?, 'import', ?, ?, ?)""",
                    (audio_id, owner_id, record_id, storage_key, staged["media_type"], staged["size_bytes"], now, token, staged["sha256"]),
                )
                connection.execute("UPDATE meeting_import_requests SET status = 'completed' WHERE owner_id = ? AND import_token = ?", (owner_id, token))
                connection.commit()
                committed = True
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute("SELECT * FROM meeting_records WHERE owner_id = ? AND meeting_id = ?", (owner_id, record_id)).fetchone()
            assets = _meeting_audio_rows(connection, owner_id, record_id)
        asr_meta = result.get("meta") or {}
        safe_asr = {"selected_channel": channel, "actual_channel": result.get("channel"),
                    "fallback_reason": asr_meta.get("fallback_reason")}
        return JSONResponse({"meeting": _meeting_row_payload(row, True, audio_assets=assets), "asr": safe_asr, "duplicate": False}, status_code=201)
    except BaseException as exc:
        if not committed:
            with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
                connection.execute("UPDATE meeting_import_requests SET status = 'failed' WHERE owner_id = ? AND import_token = ? AND status = 'pending'", (owner_id, token))
                connection.commit()
        if isinstance(exc, (OSError, sqlite3.Error)):
            logger.warning("Meeting import storage failed type=%s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="录音存储暂不可用，未建立会议，请检查存储权限") from None
        raise
    finally:
        if staged is not None:
            Path(staged["path"]).unlink(missing_ok=True)
        if final_path is not None and not committed:
            final_path.unlink(missing_ok=True)
        await file.close()


@app.delete("/api/meeting-imports/{import_token}")
def cancel_meeting_import(import_token: str, request: Request) -> JSONResponse:
    auth = _auth_row(request)
    _require_csrf(request, auth)
    owner_id = auth["user_id"]
    token = _validated_record_key(import_token, "import token")
    storage_keys: list[str] = []
    with _MEETING_DB_LOCK, closing(_meeting_db()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM meeting_import_requests WHERE owner_id = ? AND import_token = ?", (owner_id, token)).fetchone()
        if row is not None and row["status"] == "completed":
            current = connection.execute(
                "SELECT import_token, audio_generation FROM meeting_records WHERE owner_id = ? AND meeting_id = ?",
                (owner_id, row["meeting_id"]),
            ).fetchone()
            # An old cancel request must not touch a replacement meeting's files.
            if current is not None and current["import_token"] == token:
                if current["audio_generation"] > 0:
                    raise HTTPException(409, "该会议已续录或清空，不能再取消原导入")
                storage_keys = [asset["storage_key"] for asset in _meeting_audio_rows(connection, owner_id, row["meeting_id"])]
                _remove_audio_files(storage_keys)
                connection.execute("DELETE FROM meeting_records WHERE owner_id = ? AND meeting_id = ? AND import_token = ?", (owner_id, row["meeting_id"], token))
        connection.execute(
            """INSERT INTO meeting_import_requests (owner_id, import_token, status, created_at)
            VALUES (?, ?, 'cancelled', ?) ON CONFLICT(owner_id, import_token) DO UPDATE SET status = 'cancelled'""",
            (owner_id, token, _iso_utc()),
        )
        connection.commit()
    return JSONResponse({"cancelled": True})


# Mobile browsers can reach ordinary HTTPS on networks that stall a WebSocket
# upgrade. This path accepts only short PCM16 clips and server-owned recognizers.
_SEGMENT_MAX_BYTES = 8 * 16000 * 2
_SEGMENT_TIMEOUT = 25.0
_SEGMENT_WORKERS = threading.BoundedSemaphore(4)


async def _read_segment(request: Request) -> bytes:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
        raise HTTPException(415, "请发送 16 kHz 单声道 PCM16 音频")
    size = request.headers.get("content-length")
    if size is not None:
        if not size.isascii() or not size.isdigit() or len(size) > 18:
            raise HTTPException(400, "音频长度无效")
        if int(size) > _SEGMENT_MAX_BYTES:
            raise HTTPException(413, "每段最多 8 秒")
    pcm = bytearray()
    async for chunk in request.stream():
        if len(pcm) + len(chunk) > _SEGMENT_MAX_BYTES:
            raise HTTPException(413, "每段最多 8 秒")
        pcm.extend(chunk)
    if not pcm or len(pcm) % 2 or (size is not None and int(size) != len(pcm)):
        raise HTTPException(400, "音频缺失或 PCM16 帧不完整")
    return bytes(pcm)


def _segment_text(channel: str, pcm: bytes) -> str:
    if channel == "api-server" and QWEN_ASR:
        # Leave time for the managed worker to switch to its local standby.
        result = _api_server_asr(pcm16_to_wav_bytes(pcm), "segment.wav", timeout=min(22, ASR_API_TIMEOUT_SECONDS))
        return result["corrected_text"].strip()
    if channel not in {"funasr-cpu", "funasr-gpu"}:
        raise AsrUnavailable("需要本地识别服务")
    # Feed the in-process recognizer in memory. The file upload helpers and
    # optional subprocess worker are deliberately not used for microphone PCM.
    try:
        import numpy as np  # type: ignore  # Installed with optional FunASR.
        model, lock = _get_cached_funasr_model(FUNASR_MODEL, "cpu" if channel == "funasr-cpu" else FUNASR_GPU_DEVICE)
    except Exception:
        raise FunasrUnavailableError("local recognizer unavailable") from None
    samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    with lock:
        result = model.generate(input=samples, language="zh", use_itn=True)
    text = _extract_funasr_text(result)
    return _simple_chinese_correction(text) if any(c.isalnum() for c in text) else ""


def _segment_worker(channel: str, pcm: bytes) -> str:
    if not _SEGMENT_WORKERS.acquire(blocking=False):
        raise HTTPException(503, "识别服务繁忙，请稍后重试")
    try:
        return _segment_text(channel, pcm)
    finally:
        # Cancelling the waiting coroutine does not stop an in-flight thread.
        _SEGMENT_WORKERS.release()


@app.post("/api/asr/segment")
async def asr_segment(request: Request, channel: str = "auto") -> JSONResponse:
    """Like the microphone WebSocket, admit both guests and signed-in users."""
    # Never call resolve("auto"): it may send audio to a configured cloud API.
    candidates = [name for name in _ASR_ROUTER.auto_order()
                  if name in {"funasr-gpu", "funasr-cpu"} or
                  (name == "api-server" and QWEN_ASR and _ASR_ROUTER.api_server_configured)]
    if channel != "auto":
        if channel not in candidates:
            raise HTTPException(400, "所选通道不支持本地分段识别")
        candidates = [channel]
    if not candidates:
        raise HTTPException(503, "未启用本地识别服务")
    try:
        pcm = await asyncio.wait_for(_read_segment(request), timeout=8)
    except ClientDisconnect:
        raise HTTPException(400, "音频上传中断") from None
    except asyncio.TimeoutError:
        raise HTTPException(408, "音频上传超时") from None
    deadline = time.monotonic() + _SEGMENT_TIMEOUT
    silent = not any(pcm)
    fallback = None
    for actual in candidates:
        if channel == "auto":
            skip = _ASR_ROUTER._skip_reason(actual)
            if skip:
                fallback = fallback or skip
                continue
        if silent:
            # An all-zero capture does not verify that inference works.
            text = ""
            break
        started = time.monotonic()
        _record_asr_started(actual)
        try:
            text = await asyncio.wait_for(
                asyncio.to_thread(_segment_worker, actual, pcm), timeout=deadline - started,
            )
        except (ApiServerAsrError, FunasrUnavailableError) as exc:
            _record_asr_error(actual, exc)
            _ASR_ROUTER.mark_failure(exc.reason, channel=actual)
            if channel != "auto":
                raise HTTPException(503, "所选识别服务暂不可用") from None
            fallback = fallback or exc.reason
            continue
        except asyncio.TimeoutError as exc:
            _record_asr_error(actual, exc)
            _ASR_ROUTER.mark_failure("timeout", channel=actual)
            raise HTTPException(504, "本段识别超时，请重试") from None
        except asyncio.CancelledError:
            with _ASR_HEALTH_LOCK:
                _ASR_HEALTH["inflight"] = max(0, _ASR_HEALTH["inflight"] - 1)
            raise
        except HTTPException as exc:
            _record_asr_error(actual, exc)
            raise
        except Exception as exc:
            _record_asr_error(actual, exc)
            raise HTTPException(502, "本段识别失败，请重试") from None
        _record_asr_success(actual, round((time.monotonic() - started) * 1000), len(text))
        break
    else:
        raise HTTPException(503, "暂无可用的本地识别服务")
    return JSONResponse({"text": text, "channel": actual, "fallback_reason": fallback},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/asr")
async def asr_upload(
    file: UploadFile = File(...),
    channel: str = Form(DEFAULT_ASR_CHANNEL),
    correct: bool = Form(True),
) -> JSONResponse:
    _require_asr_channel(channel)
    started = time.monotonic()
    _record_asr_started(channel)
    try:
        audio_bytes = await file.read(MAX_IMPORTED_AUDIO_BYTES + 1)
        result = await asyncio.to_thread(transcribe_audio_bytes, channel, audio_bytes, file.filename or "audio.wav", correct)
    except AsrUnavailable as exc:
        _record_asr_error(channel, exc)
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ValueError as exc:
        _record_asr_error(channel, exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        _record_asr_error(channel, exc)
        logger.warning("ASR upload failed type=%s", type(exc).__name__)
        raise HTTPException(status_code=502, detail={"error_type": type(exc).__name__, "message": "识别服务失败；请检查通道配置或稍后重试"}) from None
    _record_asr_success(str(result.get("channel") or channel), round((time.monotonic() - started) * 1000), len(str(result.get("corrected_text") or "")))
    return JSONResponse(result)


async def _connect_upstream(url: str, key: str):
    if websockets is None:
        raise RuntimeError("websockets package is not installed")
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "qwen-audio-demo-realtime-proxy/0.1"}
    try:
        return await websockets.connect(url, additional_headers=headers, ping_interval=20, ping_timeout=20, max_size=8_000_000)
    except TypeError:
        return await websockets.connect(url, extra_headers=headers, ping_interval=20, ping_timeout=20, max_size=8_000_000)


def _event_text(event: dict[str, Any], field_order: tuple[str, ...] = ("delta", "transcript", "text")) -> tuple[str, str | None]:
    """Return text-like content from a Qwen Realtime event without exposing binary/audio payloads."""
    for field in field_order:
        value = event.get(field)
        if isinstance(value, str) and value:
            return value, field
    for container_key in ("part", "content", "item", "response"):
        container = event.get(container_key)
        if isinstance(container, dict):
            for field in field_order:
                value = container.get(field)
                if isinstance(value, str) and value:
                    return value, f"{container_key}.{field}"
    return "", None


def extract_realtime_transcript_events(event: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize Qwen Realtime transcript/text events for the browser public board.

    The raw Realtime stream remains available in the debug event log, but the UI
    should not force users to read JSON. This function extracts the events called
    out in the official docs, including:
    - conversation.item.input_audio_transcription.completed -> user transcript
    - response.audio_transcript.delta/done -> assistant transcript
    - response.text.delta / response.output_text.delta -> assistant text
    - conversation.item.ambient_audio_transcription.delta/completed -> ambient text
    """
    event_type = event.get("type")
    if not isinstance(event_type, str):
        return []

    mapping: dict[str, tuple[str, str, tuple[str, ...]]] = {
        "conversation.item.input_audio_transcription.delta": ("user", "delta", ("delta", "transcript", "text")),
        "conversation.item.input_audio_transcription.completed": ("user", "final", ("transcript", "text", "delta")),
        "conversation.item.ambient_audio_transcription.delta": ("ambient", "delta", ("text", "delta", "transcript")),
        "conversation.item.ambient_audio_transcription.completed": ("ambient", "final", ("text", "transcript", "delta")),
        "response.audio_transcript.delta": ("assistant", "delta", ("delta", "transcript", "text")),
        "response.audio_transcript.done": ("assistant", "final", ("transcript", "text", "delta")),
        "response.text.delta": ("assistant", "delta", ("delta", "text", "transcript")),
        "response.text.done": ("assistant", "final", ("text", "transcript", "delta")),
        "response.output_text.delta": ("assistant", "delta", ("delta", "text", "transcript")),
        "response.output_text.done": ("assistant", "final", ("text", "transcript", "delta")),
    }
    if event_type in mapping:
        role, phase, fields = mapping[event_type]
        text, source_field = _event_text(event, fields)
        if text:
            return [
                {
                    "demo_event": "transcript.delta",
                    "role": role,
                    "phase": phase,
                    "text": text,
                    "source_type": event_type,
                    "source_field": source_field,
                    "item_id": event.get("item_id") or event.get("item", {}).get("id") if isinstance(event.get("item"), dict) else event.get("item_id"),
                    "response_id": event.get("response_id") or event.get("response", {}).get("id") if isinstance(event.get("response"), dict) else event.get("response_id"),
                }
            ]
        return []

    if event_type in {"conversation.item.created", "response.output_item.done"}:
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        role = item.get("role") or event.get("role") or "unknown"
        normalized_role = "assistant" if role in {"assistant", "ai"} else "user" if role == "user" else "unknown"
        out: list[dict[str, Any]] = []
        content = item.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                text = part.get("transcript") or part.get("text")
                if isinstance(text, str) and text:
                    out.append(
                        {
                            "demo_event": "transcript.delta",
                            "role": normalized_role,
                            "phase": "final",
                            "text": text,
                            "source_type": event_type,
                            "source_field": "item.content.transcript/text",
                            "item_id": item.get("id") or event.get("item_id"),
                            "response_id": event.get("response_id"),
                        }
                    )
        return out

    return []


def _redact_event_for_browser_log(event: dict[str, Any]) -> dict[str, Any]:
    """Keep debug logs readable by omitting huge base64 audio deltas."""
    if event.get("type") == "response.audio.delta" and isinstance(event.get("delta"), str):
        safe = dict(event)
        safe["delta"] = f"<audio b64 omitted, length={len(event['delta'])}>"
        return safe
    return event


@app.websocket("/ws/realtime")
async def realtime_proxy(client: WebSocket) -> None:
    await client.accept()
    requested_model = client.query_params.get("model", REALTIME_MODEL).strip()
    if not _realtime_model_allowed(requested_model):
        await client.send_json({"demo_event": "proxy.error", "message": "不支持的实时模型"})
        await client.close(code=1008)
        return
    upstream_url = f"{TOKEN_PLAN_REALTIME_WS}?model={requested_model}"
    upstream = None
    try:
        try:
            key = _token_plan_key()
            upstream = await _connect_upstream(upstream_url, key)
        except HTTPException:
            _CHANNEL_HEALTH.record_failure(REALTIME_CHANNEL_ID, "configuration")
            await client.send_json({"demo_event": "proxy.error", "message": "实时模型未配置，请在设置中检查渠道。"})
            return
        except Exception:
            _CHANNEL_HEALTH.record_failure(REALTIME_CHANNEL_ID, "network")
            raise
        await client.send_json({"demo_event": "proxy.connected", "upstream": "token-plan-api-ws-v1-realtime", "model": requested_model})

        async def upstream_to_client() -> None:
            async for message in upstream:
                if isinstance(message, bytes):
                    await client.send_json({"demo_event": "upstream.binary", "bytes": len(message)})
                    continue
                try:
                    event = json.loads(message)
                except (ValueError, TypeError):
                    event = None
                # Token Plan may reject an established session with a flat
                # code/message object, rather than an OpenAI-style error event.
                if (not isinstance(event, dict) or not event.get("type") or event["type"] == "error"
                        or event.get("error") or (event["type"] == "response.done"
                            and (event.get("response") or {}).get("status") == "failed")):
                    messages = {
                        "AccessDenied.Unpurchased": "当前实时模型套餐未开通或已失效，请检查套餐权限；不会自动转按量付费。",
                        "InvalidApiKey": "实时服务鉴权失败，请检查服务端配置。",
                        "QuotaExceeded": "实时服务额度已用尽，请检查套餐；不会自动转按量付费。",
                    }
                    reason = provider_failure(str(event))
                    safe_code = {"entitlement": "AccessDenied.Unpurchased", "authentication": "InvalidApiKey",
                                 "quota": "QuotaExceeded"}.get(reason, "UpstreamError")
                    _CHANNEL_HEALTH.record_failure(REALTIME_CHANNEL_ID, "protocol" if reason == "request" else reason)
                    await client.send_json({"demo_event": "proxy.error", "error_type": safe_code,
                                            "message": messages.get(safe_code, "实时服务返回错误，请检查服务端配置和套餐状态。")})
                    return
                if isinstance(event, dict) and event.get("type") == "session.updated":
                    _CHANNEL_HEALTH.record_check(REALTIME_CHANNEL_ID, "connected")
                elif isinstance(event, dict) and event.get("type") == "response.audio.delta" and event.get("delta"):
                    _CHANNEL_HEALTH.record_ok(REALTIME_CHANNEL_ID)
                for transcript_event in extract_realtime_transcript_events(event):
                    await client.send_json(transcript_event)
                if event.get("type") == "response.audio.delta" and isinstance(event.get("delta"), str):
                    await client.send_json(
                        {
                            "demo_event": "audio.delta",
                            "audio": event["delta"],
                            "response_id": event.get("response_id"),
                            "item_id": event.get("item_id"),
                            "sample_rate": 24000,
                        }
                    )
                await client.send_json({"demo_event": "upstream.event", "event": _redact_event_for_browser_log(event)})

        async def client_to_upstream() -> None:
            while True:
                message = await client.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("text") is not None:
                    if len(message["text"]) > MAX_ASR_STREAM_JSON_FRAME_BYTES:
                        await client.send_json({"demo_event": "proxy.error", "message": "realtime message is too large"})
                        continue
                    await upstream.send(message["text"])
                elif message.get("bytes") is not None:
                    if len(message["bytes"]) > MAX_ASR_STREAM_FRAME_BYTES:
                        await client.send_json({"demo_event": "proxy.error", "message": "realtime binary frame is too large"})
                        continue
                    await upstream.send(message["bytes"])

        done, pending = await asyncio.wait(
            {asyncio.create_task(upstream_to_client()), asyncio.create_task(client_to_upstream())},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, WebSocketDisconnect):
                raise exc
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await client.send_json({"demo_event": "proxy.error", "error_type": "ConnectionError",
                                    "message": "实时服务连接异常，请稍后重试或在设置中检测渠道。"})
        except Exception:
            pass
    finally:
        if upstream is not None:
            await upstream.close()
        try:
            await client.close()
        except Exception:
            pass
