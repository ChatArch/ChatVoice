"""Model channels: every model integration in one list, with honest health.

A channel is one way to reach a model for one capability (speech recognition,
speech synthesis, meeting notes, titles, realtime voice, voice cloning).
Automatic routing always tries API channels before local ones. Health is only
"available" after a real call succeeded recently; anything older or never
checked is "unverified".
"""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable

CAPABILITIES: tuple[tuple[str, str], ...] = (
    ("asr", "语音识别"),
    ("tts", "语音合成"),
    ("notes", "纪要"),
    ("title", "标题"),
    ("realtime", "实时对话"),
    ("voice-clone", "声音克隆"),
    ("music", "音乐生成"),
)
HEALTH_STATES = ("available", "connected", "idle", "failed", "unverified", "unconfigured", "unintegrated")
LONG_FAILURES = {"entitlement", "authentication", "quota"}


def provider_failure(description: str, status: int | None = None) -> str:
    """Collapse vendor errors to safe categories. Never retain or return the body."""
    lowered = description[:4096].lower()
    if any(code in lowered for code in ("invalidsubscription", "accessdenied.unpurchased", "access to model denied")):
        return "entitlement"
    if status in {401, 403} or "invalidapikey" in lowered:
        return "authentication"
    if status == 402 or "quotaexceeded" in lowered or "insufficient_quota" in lowered:
        return "quota"
    return f"http-{status}" if isinstance(status, int) else "request"


class HealthBook:
    """Results of real calls per channel; fresh successes only count as available."""

    def __init__(self, *, clock: Callable[[], float] = time.time, ok_ttl: float = 300, fail_ttl: float = 60, long_fail_ttl: float = 300) -> None:
        self.clock = clock
        self.ok_ttl = ok_ttl
        self.fail_ttl = fail_ttl
        self.long_fail_ttl = long_fail_ttl
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}

    def record_ok(self, channel_id: str) -> None:
        now = self.clock()
        with self._lock:
            record = self._records.setdefault(channel_id, {})
            record.update(state="available", reason=None, checked_at=now, expires_at=now + self.ok_ttl, last_ok_at=now)

    def record_failure(self, channel_id: str, reason: str = "error") -> None:
        now = self.clock()
        ttl = self.long_fail_ttl if reason in LONG_FAILURES else self.fail_ttl
        with self._lock:
            record = self._records.setdefault(channel_id, {})
            record.update(state="failed", reason=str(reason or "error")[:40], checked_at=now, expires_at=now + ttl)

    def record_check(self, channel_id: str, state: str) -> None:
        """An open session, silence or readiness check cannot certify inference."""
        if state not in {"connected", "idle"}:
            raise ValueError("invalid check state")
        now = self.clock()
        with self._lock:
            record = self._records.setdefault(channel_id, {})
            if state == "connected" and record.get("state") == "available" and now < record["expires_at"]:
                return  # Do not refresh a real success with a weaker check.
            record.update(state=state, reason=None, checked_at=now, expires_at=now + self.fail_ttl)

    def view(self, channel_id: str) -> dict[str, Any]:
        with self._lock:
            record = dict(self._records.get(channel_id) or {})
        state = record.get("state") or "unverified"
        if record.get("expires_at") is not None and self.clock() >= record["expires_at"]:
            state = "unverified"
        return {
            "state": state,
            "reason": record.get("reason") if state == "failed" else None,
            "checked_at": record.get("checked_at"),
            "last_ok_at": record.get("last_ok_at"),
        }


@dataclass
class Channel:
    id: str
    capability: str
    kind: str
    provider: str
    model: str
    label: str
    configured: bool
    auto: bool = True
    order: int | None = None
    active: bool = False
    health: dict[str, Any] = field(default_factory=dict)
    experimental: bool = False
    note: str | None = None
    integrated: bool = True  # False: listed for completeness, no synthesis path in ChatVoice yet

    def to_dict(self) -> dict[str, Any]:
        health = dict(self.health or {"state": "unverified", "reason": None, "checked_at": None, "last_ok_at": None})
        if not self.integrated:
            health = {"state": "unintegrated", "reason": None, "checked_at": None, "last_ok_at": None}
        elif not self.configured:
            health = {**health, "state": "unconfigured", "reason": None}
        return {
            "id": self.id,
            "capability": self.capability,
            "kind": self.kind,
            "provider": self.provider,
            "model": self.model,
            "label": self.label,
            "configured": self.configured and self.integrated,
            "auto": self.auto and self.integrated,
            "order": self.order if self.auto and self.integrated else None,
            "active": bool(self.active and self.configured and self.integrated),
            "health": health,
            "experimental": self.experimental,
            "note": self.note,
        }


def order_api_first(channels: list[Channel]) -> list[Channel]:
    """Number automatic channels per capability: API first, local last, stable otherwise."""

    result: list[Channel] = []
    for capability, _ in CAPABILITIES:
        group = [item for item in channels if item.capability == capability]
        automatic = sorted((item for item in group if item.auto and item.integrated), key=lambda item: item.kind != "api")
        for index, item in enumerate(automatic, start=1):
            item.order = index
        manual = [item for item in group if not (item.auto and item.integrated)]
        result.extend(automatic + manual)
    return result


def provider_from_host(host: str | None) -> str:
    host = (host or "").lower()
    if host.endswith("volces.com") or "volcengine" in host or "bytedance" in host:
        return "火山引擎"
    if "aliyuncs.com" in host or "dashscope" in host:
        return "阿里云百炼"
    if host.startswith("crs.") or ".crs." in host:
        return "CRS"
    if "openai.com" in host:
        return "OpenAI"
    return host or "OpenAI 兼容接口"


__all__ = ["CAPABILITIES", "Channel", "HEALTH_STATES", "HealthBook", "order_api_first", "provider_from_host"]
