"""Provider-neutral ASR selection and cached, non-billable status."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable, Mapping

from chatvoice.model_channels import HealthBook


PLAN_CHANNEL = "volcengine-plan"
PLAN_ENDPOINT = "wss://openspeech.bytedance.com/api/v3/plan/sauc/bigmodel_async"
PLAN_RESOURCE = "volc.seedasr.sauc.duration"
CHANNELS = {"auto", PLAN_CHANNEL, "doubao-web", "funasr-gpu", "funasr-cpu", "api-server", "stub-local"}
# Automatic routing: API channels first, local models as the fallback.
# Doubao web is experimental and manual-only; stub-local is a test channel.
AUTO_ORDER = (PLAN_CHANNEL, "api-server", "funasr-gpu", "funasr-cpu")
LOCAL_DEVICES = {"funasr-cpu": "cpu", "funasr-gpu": "gpu"}
FAILURE_REASONS = {"configuration", "permission", "entitlement", "authentication", "quota", "network", "timeout", "protocol"}


class AsrUnavailable(ValueError):
    """No automatic channel is configured, permitted and out of backoff."""


def local_asr_devices(raw: str | None) -> tuple[str, ...]:
    """Fail closed on typos. An omitted setting retains both legacy devices."""
    value = (raw or "cpu,gpu").strip().lower()
    if value == "none":
        return ()
    devices = tuple(part.strip() for part in value.split(","))
    if not set(devices) <= {"cpu", "gpu"} or len(set(devices)) != len(devices):
        raise ValueError("CHATVOICE_LOCAL_ASR_DEVICES must be cpu,gpu, cpu, gpu or none")
    return devices


@dataclass(frozen=True)
class PlanSettings:
    transport: str
    base: str
    key: str
    model: str
    resource_id: str
    user_audio_allowed: bool

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> "PlanSettings":
        get = lambda name, default="": str(values.get(name, default) or "").strip()
        return cls(
            transport=get("CHATVOICE_ASR_PLAN_TRANSPORT", "volcengine-ws"),
            base=get("CHATVOICE_ASR_PLAN_BASE", PLAN_ENDPOINT),
            key=get("CHATVOICE_ASR_PLAN_API_KEY"),
            model=get("CHATVOICE_ASR_PLAN_MODEL", "bigmodel"),
            resource_id=get("CHATVOICE_ASR_PLAN_RESOURCE_ID", PLAN_RESOURCE),
            user_audio_allowed=get("CHATVOICE_ASR_PLAN_USER_AUDIO_ALLOWED").lower() in {"1", "true", "yes"},
        )

    @property
    def configured(self) -> bool:
        # Exact allowlist prevents a Plan key from reaching a paid endpoint or redirect target.
        return bool(self.key) and self.transport == "volcengine-ws" and self.base == PLAN_ENDPOINT and self.model == "bigmodel" and self.resource_id == PLAN_RESOURCE


@dataclass(frozen=True)
class Route:
    selected: str
    actual: str
    fallback_reason: str | None = None


class AsrRouter:
    def __init__(self, settings: PlanSettings, *, clock: Callable[[], float] = time.time,
                 api_server_configured: bool = False, health: HealthBook | None = None,
                 local_devices: tuple[str, ...] = ("cpu", "gpu"), default_channel: str = "auto") -> None:
        self.default_channel = default_channel
        self.local_devices = local_devices
        self.settings = settings
        self.clock = clock
        self.api_server_configured = api_server_configured
        self.health = health or HealthBook(clock=clock)
        self.state = "unknown"
        self.reason: str | None = None
        self.checked_at: float | None = None
        self.expires_at: float | None = None
        # Channel-level backoff for the other automatic channels: channel -> (reason, until).
        self.backoff: dict[str, tuple[str, float]] = {}

    def _state(self) -> str:
        if self.expires_at is not None and self.clock() >= self.expires_at:
            return "stale"
        return self.state

    def mark_failure(self, reason: str, *, channel: str = PLAN_CHANNEL) -> None:
        if channel != PLAN_CHANNEL:
            reason = str(reason or "protocol")[:40]
            ttl = 300 if reason in {"entitlement", "authentication", "quota", "unavailable"} else 60
            self.backoff[channel] = (reason, self.clock() + ttl)
            self.health.record_failure(channel, reason)
            return
        self.reason = reason if reason in FAILURE_REASONS else "protocol"
        self.state = "unavailable"
        self.checked_at = self.clock()
        self.expires_at = self.checked_at + (300 if self.reason in {"entitlement", "authentication", "quota"} else 60)
        self.health.record_failure(PLAN_CHANNEL, self.reason)

    def mark_available(self, *, speech_verified: bool = False, channel: str = PLAN_CHANNEL) -> None:
        if channel != PLAN_CHANNEL:
            self.backoff.pop(channel, None)
            self.health.record_ok(channel)
            return
        self.state = "healthy"
        self.reason = None
        self.checked_at = self.clock()
        self.expires_at = self.checked_at + 300
        if speech_verified:
            self.health.record_ok(PLAN_CHANNEL)
        else:
            self.health.record_check(PLAN_CHANNEL, "connected")

    def enabled(self, channel: str) -> bool:
        return channel not in LOCAL_DEVICES or LOCAL_DEVICES[channel] in self.local_devices

    def validate_channel(self, channel: str) -> None:
        if channel not in CHANNELS:
            raise ValueError("unknown ASR channel")
        if not self.enabled(channel):
            raise ValueError("当前服务未启用此本地识别通道，请重新选择")

    def auto_order(self) -> list[str]:
        return [channel for channel in AUTO_ORDER if self.enabled(channel)]

    def _plan_skip_reason(self) -> str | None:
        if not self.settings.configured:
            return "configuration"
        if not self.settings.user_audio_allowed:
            return "permission"
        if self._state() == "unavailable":
            return self.reason or "protocol"
        return None

    def _skip_reason(self, channel: str) -> str | None:
        """Why automatic routing passes over a channel right now (None = usable)."""
        if channel == PLAN_CHANNEL:
            return self._plan_skip_reason()
        if channel == "api-server" and not self.api_server_configured:
            return "configuration"
        backoff = self.backoff.get(channel)
        if backoff and self.clock() < backoff[1]:
            return backoff[0]
        return None

    def resolve(self, preference: str | None) -> Route:
        selected = preference or "auto"
        self.validate_channel(selected)
        if selected != "auto" and selected != PLAN_CHANNEL:
            return Route(selected, selected)
        plan_reason = self._plan_skip_reason()
        if selected == PLAN_CHANNEL:
            if plan_reason:
                raise ValueError(f"Plan ASR unavailable: {plan_reason}")
            return Route(selected, PLAN_CHANNEL)
        if not plan_reason:
            return Route("auto", PLAN_CHANNEL)
        for channel in self.auto_order()[1:]:
            if self._skip_reason(channel) is None:
                return Route("auto", channel, plan_reason)
        raise AsrUnavailable("暂无可用的自动识别通道，请检查识别服务或在设置中选择通道")

    def effective_fallback(self, route: Route) -> str | None:
        """Report failures of enabled channels, omitting intentionally unused providers."""
        if route.selected != "auto" or route.fallback_reason not in {"configuration", "permission"}:
            return route.fallback_reason
        for candidate in self.auto_order():
            if candidate == route.actual:
                break
            reason = self._skip_reason(candidate)
            if reason and reason not in {"configuration", "permission"}:
                return reason
        return None

    def channel_health(self, channel: str) -> dict[str, object]:
        """Display health: only a fresh real call counts as available."""
        if channel != PLAN_CHANNEL:
            return self.health.view(channel)
        state = self._state()
        recorded = self.health.view(channel)
        view = {"state": "unverified", "reason": None, "checked_at": self.checked_at, "last_ok_at": recorded.get("last_ok_at")}
        if state == "healthy":
            if recorded["state"] == "available":
                return recorded
            view["state"] = "connected"
        elif state == "unavailable":
            view.update(state="failed", reason=self.reason)
        return view

    def status(self, selected: str = "auto") -> dict[str, object]:
        try:
            route = self.resolve(selected)
            actual, fallback = route.actual, self.effective_fallback(route)
            if actual == "api-server" and not self.api_server_configured:
                actual, fallback = None, "configuration"
        except AsrUnavailable:
            actual, fallback = None, "unavailable"
        except ValueError:
            actual, fallback = None, self._plan_skip_reason() if selected == PLAN_CHANNEL else "disabled"
        return {
            "local_devices": list(self.local_devices),
            "selected": selected,
            "default": self.default_channel,
            "actual": actual,
            "fallback_reason": fallback,
            "plan": {
                "configured": self.settings.configured,
                "user_audio_allowed": self.settings.user_audio_allowed,
                "state": self._state(),
                "reason": self.reason,
                "checked_at": self.checked_at,
                "expires_at": self.expires_at,
                "ttl_seconds": max(0, round(self.expires_at - self.clock())) if self.expires_at is not None else 0,
                "functional": self._state() == "healthy",
                "speech_verified": self.channel_health(PLAN_CHANNEL)["state"] == "available",
            },
        }
