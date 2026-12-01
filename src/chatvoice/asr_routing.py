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
FAILURE_REASONS = {"configuration", "permission", "entitlement", "authentication", "quota", "network", "timeout", "protocol"}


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
                 api_server_configured: bool = False, health: HealthBook | None = None) -> None:
        self.settings = settings
        self.clock = clock
        self.api_server_configured = api_server_configured
        self.health = health or HealthBook(clock=clock)
        self.state = "unknown"
        self.reason: str | None = None
        self.checked_at: float | None = None
        self.expires_at: float | None = None
        self.speech_verified = False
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
        self.speech_verified = False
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
        self.speech_verified = self.speech_verified or speech_verified
        self.health.record_ok(PLAN_CHANNEL)

    def auto_order(self) -> list[str]:
        return list(AUTO_ORDER)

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
        if selected not in CHANNELS:
            raise ValueError("unknown ASR channel")
        if selected != "auto" and selected != PLAN_CHANNEL:
            return Route(selected, selected)
        plan_reason = self._plan_skip_reason()
        if selected == PLAN_CHANNEL:
            if plan_reason:
                raise ValueError(f"Plan ASR unavailable: {plan_reason}")
            return Route(selected, PLAN_CHANNEL)
        if not plan_reason:
            return Route("auto", PLAN_CHANNEL)
        # The last local channel is always tried: there is nothing after it.
        for channel in AUTO_ORDER[1:-1]:
            if self._skip_reason(channel) is None:
                return Route("auto", channel, plan_reason)
        return Route("auto", AUTO_ORDER[-1], plan_reason)

    def channel_health(self, channel: str) -> dict[str, object]:
        """Display health: only a fresh real call counts as available."""
        if channel != PLAN_CHANNEL:
            return self.health.view(channel)
        state = self._state()
        recorded = self.health.view(channel)
        view = {"state": "unverified", "reason": None, "checked_at": self.checked_at, "last_ok_at": recorded.get("last_ok_at")}
        if state == "healthy":
            view["state"] = "available"
        elif state == "unavailable":
            view.update(state="failed", reason=self.reason)
        return view

    def status(self, selected: str = "auto") -> dict[str, object]:
        try:
            route = self.resolve(selected)
            actual, fallback = route.actual, route.fallback_reason
        except ValueError:
            actual, fallback = selected, self.reason or ("configuration" if not self.settings.configured else "permission")
        return {
            "selected": selected,
            "default": "auto",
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
                "speech_verified": self.speech_verified and self._state() == "healthy",
            },
        }
