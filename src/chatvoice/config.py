"Typed ChatEnv configuration for ChatVoice."

import os

from chatenv import BaseEnvConfig, EnvField, EnvStore, get_paths


class ChatVoiceConfig(BaseEnvConfig):
    """ChatVoice ChatEnv configuration.

    ChatVoice uses ChatEnv as the single durable configuration surface.
    Model-provider settings intentionally use service-scoped OpenAI-compatible
    names (`CHATVOICE_OPENAI_API_BASE`, `CHATVOICE_OPENAI_API_KEY`,
    `CHATVOICE_OPENAI_API_MODEL`) so they do not overlap with ChatEnv
    built-in OpenAI provider profiles.
    """

    _title = "ChatVoice Configuration"
    _aliases = ["chatvoice"]
    _storage_dir = "ChatVoice"

    @classmethod
    def test(cls) -> None:
        """Probe explicit text/TTS endpoints; legacy profiles remain schema-only."""

        from click import get_current_context
        from chatenv import EnvStore
        from chatvoice.text_api import probe_text_configuration
        from chatvoice.tts_api import probe_tts_configuration, resolve_tts_settings

        # ChatEnv 0.2.x dispatches test() without loading the selected profile.
        # Reuse its already-resolved store (including --home), not a second parser.
        context = get_current_context(silent=True)
        root_values = context.find_root().obj if context is not None else None
        store = root_values.get("store") if isinstance(root_values, dict) else None
        if isinstance(store, EnvStore):
            cls.load_from_sources(env_values=store.load_active(cls))

        print(f"Testing {cls._title}...")
        values = {field.env_key: field.value for field in cls.get_fields().values()}
        tts_settings = resolve_tts_settings(values)
        results = probe_text_configuration(values)
        if not results and tts_settings is None:
            print("Schema loaded; no independent text endpoint configured (no network test).")
        for purpose in results:
            print(f"Meeting {purpose}: synthetic connectivity test passed.")
        if probe_tts_configuration(values) is not None:
            print("TTS: synthetic connectivity test passed (no audio saved).")

    CHATVOICE_TEOREAD_SOCKET = EnvField(
        "CHATVOICE_TEOREAD_SOCKET", desc="Private TeoRead worker Unix socket (absolute path)."
    )
    CHATVOICE_TEOREAD_OWNER_ID = EnvField(
        "CHATVOICE_TEOREAD_OWNER_ID", desc="Only this account ID can use the worker's private reference voice."
    )
    CHATVOICE_KOKORO_PYTHON = EnvField(
        "CHATVOICE_KOKORO_PYTHON", desc="Absolute interpreter path for optional local Kokoro Chinese synthesis."
    )
    CHATVOICE_TURN_CHAT_ENABLED = EnvField(
        "CHATVOICE_TURN_CHAT_ENABLED", default="0", desc="Enable signed-in turn-based voice chat via CRS Responses."
    )
    CHATVOICE_TTS_API_TYPE = EnvField("CHATVOICE_TTS_API_TYPE", desc="Independent TTS protocol: volcengine, openai or qwen.")
    CHATVOICE_TTS_API_BASE = EnvField("CHATVOICE_TTS_API_BASE", desc="TTS root HTTP API base, or exact ws/wss endpoint for qwen.")
    CHATVOICE_TTS_API_KEY = EnvField("CHATVOICE_TTS_API_KEY", desc="Independent TTS credential; never borrowed from other services.", is_sensitive=True)
    CHATVOICE_TTS_MODEL = EnvField("CHATVOICE_TTS_MODEL", desc="Configured TTS model identifier.")
    CHATVOICE_TTS_RESOURCE_ID = EnvField("CHATVOICE_TTS_RESOURCE_ID", desc="Volcengine protocol resource identifier, distinct from model.")
    CHATVOICE_TTS_VOICES = EnvField("CHATVOICE_TTS_VOICES", desc='JSON list of {id,label} voices; first voice is default.')

    CHATVOICE_ASR_CHANNEL = EnvField(
        "CHATVOICE_ASR_CHANNEL",
        default="auto",
        desc="Default ASR preference: auto, volcengine-plan, doubao-web, funasr-gpu, funasr-cpu, api-server or stub-local.",
    )
    CHATVOICE_ASR_PLAN_TRANSPORT = EnvField("CHATVOICE_ASR_PLAN_TRANSPORT", default="volcengine-ws", desc="Agent Plan ASR transport; only volcengine-ws is allowed.")
    CHATVOICE_ASR_PLAN_BASE = EnvField("CHATVOICE_ASR_PLAN_BASE", default="wss://openspeech.bytedance.com/api/v3/plan/sauc/bigmodel_async", desc="Exact Agent Plan ASR WebSocket endpoint.")
    CHATVOICE_ASR_PLAN_API_KEY = EnvField("CHATVOICE_ASR_PLAN_API_KEY", desc="Dedicated Agent Plan ASR API key.", is_sensitive=True)
    CHATVOICE_ASR_PLAN_MODEL = EnvField("CHATVOICE_ASR_PLAN_MODEL", default="bigmodel", desc="Agent Plan ASR request model name.")
    CHATVOICE_ASR_PLAN_RESOURCE_ID = EnvField("CHATVOICE_ASR_PLAN_RESOURCE_ID", default="volc.seedasr.sauc.duration", desc="Agent Plan ASR resource ID, separate from model.")
    CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED = EnvField("CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED", default="0", desc="Set to 1 only after confirming entitlement and permission for user audio on this service.")
    CHATVOICE_ASR_API_URL = EnvField(
        "CHATVOICE_ASR_API_URL",
        desc="HTTP endpoint for managed or self-hosted ASR API server",
    )
    CHATVOICE_ASR_API_ENGINE = EnvField(
        "CHATVOICE_ASR_API_ENGINE",
        desc="Set qwen3-asr for a loopback /asr endpoint with a read-only /healthz readiness check.",
    )
    CHATVOICE_ASR_API_KEY = EnvField(
        "CHATVOICE_ASR_API_KEY",
        desc="Optional ASR API bearer token",
        is_sensitive=True,
    )
    CHATVOICE_LOCAL_ASR_DEVICES = EnvField(
        "CHATVOICE_LOCAL_ASR_DEVICES",
        default="cpu,gpu",
        desc="Local FunASR devices allowed in the web process: cpu,gpu (default), cpu, gpu or none.",
    )
    CHATVOICE_ASR_PREWARM = EnvField(
        "CHATVOICE_ASR_PREWARM",
        default="1",
        desc="Preload persistent FunASR model during service startup when a FunASR channel is selected.",
    )
    CHATVOICE_FUNASR_ALLOW_SUBPROCESS_WORKER = EnvField(
        "CHATVOICE_FUNASR_ALLOW_SUBPROCESS_WORKER",
        default="0",
        desc="Compatibility/debug only: allow short-lived FunASR subprocess workers that reload models per request. Keep disabled in production.",
    )
    CHATVOICE_HOME = EnvField(
        "CHATVOICE_HOME",
        desc="Override ChatVoice runtime root. Defaults to $CHATARCH_HOME/chatvoice or ~/.chatarch/chatvoice.",
    )
    CHATVOICE_ENV_PROFILE = EnvField(
        "CHATVOICE_ENV_PROFILE",
        desc="Optional named ChatEnv ChatVoice profile to load for this service without changing the global active profile.",
    )
    CHATVOICE_SQLITE_PATH = EnvField(
        "CHATVOICE_SQLITE_PATH",
        desc="Optional explicit SQLite database path under the ChatVoice runtime root.",
    )
    CHATVOICE_PUBLIC_ORIGIN = EnvField(
        "CHATVOICE_PUBLIC_ORIGIN",
        default="http://127.0.0.1:18087",
        desc="Trusted browser origin for account-management CSRF/Host checks, for example https://speakr.example.com.",
    )
    CHATVOICE_CLONE_LAB_URL = EnvField(
        "CHATVOICE_CLONE_LAB_URL",
        desc="Loopback http origin for the clone workbench and one-shot Qwen3-TTS, e.g. http://127.0.0.1:18189.",
    )
    CHATVOICE_CLONE_LAB_ORIGIN = EnvField(
        "CHATVOICE_CLONE_LAB_ORIGIN",
        desc="HTTPS site origin registered in the clone lab's own configuration. Defaults to CHATVOICE_PUBLIC_ORIGIN.",
    )
    CHATVOICE_VOICECLONE_URL = EnvField(
        "CHATVOICE_VOICECLONE_URL",
        desc="Optional legacy sidecar URL for administrators to inspect or delete existing jobs only.",
    )
    CHATVOICE_VOICECLONE_TIMEOUT_SECONDS = EnvField(
        "CHATVOICE_VOICECLONE_TIMEOUT_SECONDS",
        default="180",
        desc="Legacy job cleanup request timeout in seconds.",
    )
    CHATVOICE_SPEECH_CONCURRENCY = EnvField(
        "CHATVOICE_SPEECH_CONCURRENCY",
        default="1",
        desc="Speech requests one account may run at the same time (1-16).",
    )
    CHATVOICE_SPEECH_PER_MINUTE = EnvField(
        "CHATVOICE_SPEECH_PER_MINUTE",
        default="6",
        desc="Speech requests one account may start per minute (1-600).",
    )
    CHATVOICE_SPEECH_ACCOUNT_LIMITS = EnvField(
        "CHATVOICE_SPEECH_ACCOUNT_LIMITS",
        default="",
        desc='Optional JSON object of per-account speech limits, e.g. {"alice": {"concurrency": 4, "per_minute": 30}}.',
    )
    CHATVOICE_MUSIC_ACESTEP_URL = EnvField(
        "CHATVOICE_MUSIC_ACESTEP_URL",
        desc="Loopback http origin for self-hosted ACE-Step 1.5 API server, e.g. http://127.0.0.1:18193.",
    )
    CHATVOICE_MUSIC_ACESTEP_API_KEY = EnvField(
        "CHATVOICE_MUSIC_ACESTEP_API_KEY",
        desc="Optional Bearer token for the loopback ACE-Step 1.5 API server.",
        is_sensitive=True,
    )
    CHATVOICE_MUSIC_ACESTEP_MODEL = EnvField(
        "CHATVOICE_MUSIC_ACESTEP_MODEL",
        default="acestep-v15-turbo",
        desc="Default self-hosted ACE-Step 1.5 DiT checkpoint name.",
    )
    CHATVOICE_MUSIC_GEMINI_BASE = EnvField(
        "CHATVOICE_MUSIC_GEMINI_BASE",
        default="https://generativelanguage.googleapis.com",
        desc="HTTPS origin for Google Gemini Interactions API (v1beta) used by Lyria music models.",
    )
    CHATVOICE_MUSIC_GEMINI_API_KEY = EnvField(
        "CHATVOICE_MUSIC_GEMINI_API_KEY",
        desc="Dedicated Gemini API key for paid-tier Lyria music generation; never borrowed from other services.",
        is_sensitive=True,
    )
    CHATVOICE_MUSIC_GEMINI_ALLOWED = EnvField(
        "CHATVOICE_MUSIC_GEMINI_ALLOWED",
        default="0",
        desc="Set to 1 only after confirming paid-tier billing authorization for Google Lyria music generation.",
    )
    CHATVOICE_MUSIC_MINIMAX_BASE = EnvField(
        "CHATVOICE_MUSIC_MINIMAX_BASE",
        default="https://api.minimaxi.com",
        desc="HTTPS origin for official MiniMax Music API (/v1/music_generation).",
    )
    CHATVOICE_MUSIC_MINIMAX_API_KEY = EnvField(
        "CHATVOICE_MUSIC_MINIMAX_API_KEY",
        desc="Dedicated MiniMax API key for official music generation.",
        is_sensitive=True,
    )
    CHATVOICE_MUSIC_MINIMAX_MODEL = EnvField(
        "CHATVOICE_MUSIC_MINIMAX_MODEL",
        default="music-2.5+",
        desc="Configured MiniMax Music model identifier (e.g. music-2.5+ or minimax-music-v3.0).",
    )
    CHATVOICE_MUSIC_MINIMAX_ALLOWED = EnvField(
        "CHATVOICE_MUSIC_MINIMAX_ALLOWED",
        default="0",
        desc="Set to 1 only after confirming paid authorization for MiniMax Music API.",
    )
    CHATVOICE_MUSIC_CONCURRENCY = EnvField(
        "CHATVOICE_MUSIC_CONCURRENCY",
        default="1",
        desc="Active music generation jobs one account may run concurrently (1-8).",
    )
    CHATVOICE_MUSIC_PER_HOUR = EnvField(
        "CHATVOICE_MUSIC_PER_HOUR",
        default="20",
        desc="Music generation jobs one account may submit per hour (1-240).",
    )
    CHATVOICE_MEETING_NOTES_PROVIDER = EnvField(
        "CHATVOICE_MEETING_NOTES_PROVIDER",
        default="token-plan-chat-completions",
        desc="Meeting-notes backend: token-plan-chat-completions, crs-chat-completions, or crs-responses.",
    )
    CHATVOICE_MEETING_TITLE_PROVIDER = EnvField(
        "CHATVOICE_MEETING_TITLE_PROVIDER",
        default="token-plan-chat-completions",
        desc="Title backend when no independent title endpoint is configured. Explicit crs-responses or crs-chat-completions uses the meeting CRS profile.",
    )
    CHATVOICE_MEETING_NOTES_CRS_PROFILE = EnvField(
        "CHATVOICE_MEETING_NOTES_CRS_PROFILE",
        desc="ChatEnv OpenAI profile name for CRS-backed meeting notes, for example apple.",
    )
    CHATVOICE_MEETING_NOTES_CRS_API_BASE = EnvField(
        "CHATVOICE_MEETING_NOTES_CRS_API_BASE",
        desc="Explicit CRS Responses API base URL. Prefer CHATVOICE_MEETING_NOTES_CRS_PROFILE.",
    )
    CHATVOICE_MEETING_NOTES_CRS_API_KEY = EnvField(
        "CHATVOICE_MEETING_NOTES_CRS_API_KEY",
        desc="Explicit CRS API key for meeting notes. Prefer CHATVOICE_MEETING_NOTES_CRS_PROFILE.",
        is_sensitive=True,
    )
    CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS = EnvField(
        "CHATVOICE_MEETING_NOTES_CRS_DIRECT_MSS",
        desc="Optional TCP maximum segment size (536–1460) for direct HTTPS to trusted CRS on port 443. Leave empty to keep system proxy routing.",
    )
    CHATVOICE_MEETING_NOTES_API_BASE = EnvField(
        "CHATVOICE_MEETING_NOTES_API_BASE",
        desc="Independent meeting-notes chat/completions base; requires its own API key and model.",
    )
    CHATVOICE_MEETING_NOTES_API_KEY = EnvField(
        "CHATVOICE_MEETING_NOTES_API_KEY",
        desc="Independent meeting-notes API key; never borrowed from voice, CRS or global OpenAI.",
        is_sensitive=True,
    )
    CHATVOICE_MEETING_TITLE_API_BASE = EnvField(
        "CHATVOICE_MEETING_TITLE_API_BASE",
        desc="Independent meeting-title chat/completions base; requires its own API key and model.",
    )
    CHATVOICE_MEETING_TITLE_API_KEY = EnvField(
        "CHATVOICE_MEETING_TITLE_API_KEY",
        desc="Independent meeting-title API key; never borrowed from voice, CRS or global OpenAI.",
        is_sensitive=True,
    )
    CHATVOICE_MEETING_NOTES_MODEL = EnvField(
        "CHATVOICE_MEETING_NOTES_MODEL",
        desc="Required for independent meeting notes; otherwise defaults to legacy provider profile or CHATVOICE_OPENAI_API_MODEL.",
    )
    CHATVOICE_MEETING_TITLE_MODEL = EnvField(
        "CHATVOICE_MEETING_TITLE_MODEL",
        desc="Required for independent meeting titles. Defaults to the selected provider's model for legacy routes.",
    )
    CHATVOICE_REALTIME_MODELS = EnvField(
        "CHATVOICE_REALTIME_MODELS",
        desc="Optional comma-separated allowlist for realtime audio models.",
    )
    CHATVOICE_OPENAI_API_BASE = EnvField(
        "CHATVOICE_OPENAI_API_BASE",
        default="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        desc="ChatVoice-scoped OpenAI-compatible model API base URL. Token Plan deployments use this OpenAI-compatible base.",
    )
    CHATVOICE_OPENAI_API_KEY = EnvField(
        "CHATVOICE_OPENAI_API_KEY",
        desc="ChatVoice-scoped OpenAI-compatible model API key. ChatVoice production accepts Token Plan sk-sp keys by default.",
        is_sensitive=True,
    )
    CHATVOICE_OPENAI_API_MODEL = EnvField(
        "CHATVOICE_OPENAI_API_MODEL",
        default="qwen3.7-plus",
        desc="Default ChatVoice-scoped OpenAI-compatible model for text/model-backed tasks.",
    )
    CHATVOICE_COPILOT_ENABLED = EnvField(
        "CHATVOICE_COPILOT_ENABLED",
        default="0",
        desc="Enable internal beta Copilot APIs only; no public web product entry.",
    )
    CHATVOICE_COPILOT_AUTO_PREPARE = EnvField(
        "CHATVOICE_COPILOT_AUTO_PREPARE",
        default="0",
        desc="Opt-in background preparation for live Copilot answers.",
    )
    CHATVOICE_COPILOT_THINKING_MODE = EnvField(
        "CHATVOICE_COPILOT_THINKING_MODE",
        desc="Copilot-only thinking policy: provider-default or ark-disabled (sends thinking.type=disabled). Unknown modes fail closed.",
    )


def load_chatvoice_env_values() -> dict[str, str]:
    """Load the active ChatVoice ChatEnv profile plus process-env overrides."""

    explicit_profile = "CHATVOICE_ENV_PROFILE" in os.environ
    profile_name = os.getenv("CHATVOICE_ENV_PROFILE", "").strip()
    if explicit_profile and not profile_name:
        raise RuntimeError("CHATVOICE_ENV_PROFILE must name a nonempty profile")
    try:
        store = EnvStore(get_paths().envs_dir)
        profile_values = store.load_profile(ChatVoiceConfig, profile_name) if profile_name else store.load_active(ChatVoiceConfig)
        if explicit_profile and not profile_values:
            raise ValueError("Profile is missing or empty")
    except Exception:
        if explicit_profile:
            raise RuntimeError("CHATVOICE_ENV_PROFILE could not be loaded; refusing fallback") from None
        profile_values = {}
    ChatVoiceConfig.load_from_sources(env_values=profile_values)
    loaded: dict[str, str] = {}
    for field in ChatVoiceConfig.get_fields().values():
        value = field.value
        if value is not None:
            value = str(value) if field.env_key.startswith('CHATVOICE_TTS_') else str(value).strip()
            if value:
                loaded[field.env_key] = value
    return loaded


# Backwards-compatible class name for imports/tests from earlier releases.
ChatvoiceConfig = ChatVoiceConfig

__all__ = ["ChatVoiceConfig", "ChatvoiceConfig"]
