"""ASR provider configuration helpers for ChatVoice."""

from __future__ import annotations

import os
from urllib.parse import urlparse

from chatvoice.asr_routing import LOCAL_DEVICES, PlanSettings, local_asr_devices
from chatvoice.config import load_chatvoice_env_values


def configured_api_endpoint() -> str:
    """Return the configured ASR API endpoint without printing credentials."""

    return os.getenv("CHATVOICE_ASR_API_URL", os.getenv("ASR_API_URL", "")).strip()


def default_asr_channel() -> str:
    """Resolve the default ASR provider channel."""

    explicit = os.getenv("CHATVOICE_ASR_CHANNEL", os.getenv("DEFAULT_ASR_CHANNEL", "")).strip()
    if explicit:
        return explicit
    return "auto"


def get_asr_channels() -> dict[str, object]:
    """Return a sanitized ASR channel map.

    ``api-server`` is the preferred production shape: ChatVoice calls an API
    endpoint that may be a managed cloud ASR service or a self-hosted GPU ASR
    server. API keys are represented only as configured/not-configured booleans.
    """

    values = load_chatvoice_env_values()
    endpoint = configured_api_endpoint() or values.get("CHATVOICE_ASR_API_URL", "")
    host = urlparse(endpoint).netloc if endpoint else ""
    plan = PlanSettings.from_mapping(values)
    devices = local_asr_devices(values.get("CHATVOICE_LOCAL_ASR_DEVICES"))
    channels = {
        "auto": {"label": "Auto (prefer Agent Plan)", "engine": "router", "status": "configured"},
        "volcengine-plan": {"label": "Volcengine Agent Plan", "engine": "volcengine-ws", "status": "configured" if plan.configured else "needs-config", "api_key_configured": bool(plan.key), "user_audio_allowed": plan.user_audio_allowed},
        "api-server": {
            "label": "ASR API Server / managed API",
            "engine": "api",
            "status": "ready" if endpoint else "needs-config",
            "url_configured": bool(endpoint),
            "endpoint_host": host or None,
            "api_key_configured": bool(values.get("CHATVOICE_ASR_API_KEY") or os.getenv("ASR_API_KEY", "").strip()),
            "notes": "Recommended production mode. The API endpoint can front a cloud provider or a self-hosted GPU ASR server.",
        },
        "stub-local": {
            "label": "Local contract smoke channel",
            "engine": "stub",
            "status": "ready",
            "device": "cpu",
            "notes": "Starts without GPU or cloud credentials; verifies upload, storage, UI, and service wiring only.",
        },
        "funasr-gpu": {
            "label": "FunASR GPU local worker",
            "engine": "funasr",
            "status": "configured",
            "device": os.getenv("FUNASR_GPU_DEVICE", "cuda:0"),
            "notes": "Compatibility mode: use only when FunASR/torch are installed in the main service process or when an explicit ASR API server is not available. Do not rely on short-lived workers in production.",
        },
        "funasr-cpu": {
            "label": "FunASR CPU local worker",
            "engine": "funasr",
            "status": "configured",
            "device": "cpu",
            "notes": "Runs with CPU PyTorch, FunASR and model files. No GPU is required.",
        },
    }
    for channel, device in LOCAL_DEVICES.items():
        if device not in devices:
            del channels[channel]
    return {"default": values.get("CHATVOICE_ASR_CHANNEL", default_asr_channel()), "local_devices": list(devices), "channels": channels}


__all__ = ["configured_api_endpoint", "default_asr_channel", "get_asr_channels"]
