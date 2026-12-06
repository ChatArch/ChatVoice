"""Voice cloning area: voice fronts the clone lab service that runs beside it.

The lab (platform research, cloning workbench, personal voice samples) is a separate
loopback-only service. voice owns login, CSRF and access; this module only forwards a
request that has already been authorised and copies back a bounded set of headers.

    browser ──/clone/<path>──► voice (session, admin, CSRF) ──/<path>──► lab on loopback
"""
from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

PREFIX = "/clone"
MAX_BODY_BYTES = 16 * 1024 * 1024
TIMEOUT_SECONDS = 180.0
SAFE_METHODS = frozenset({"GET", "HEAD"})
METHODS = ("GET", "HEAD", "POST")
REQUEST_HEADERS = ("content-type", "range", "if-none-match", "accept")
RESPONSE_HEADERS = ("content-type", "content-range", "accept-ranges", "etag", "content-disposition", "cache-control")
# The lab's own policy, with framing limited to voice itself.
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                           "media-src 'self' blob: data: https:; connect-src 'self'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'")


class LabUnavailable(Exception):
    """The lab service did not answer."""


@dataclass(frozen=True)
class LabResponse:
    status: int
    headers: dict[str, str]
    body: bytes


def parse_upstream(value: str) -> str:
    """Accept only a loopback http origin: the lab must never be reached across the network from here."""
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"} or parts.path or parts.query or parts.username:
        raise ValueError("CHATVOICE_CLONE_LAB_URL must be a loopback http origin such as http://127.0.0.1:18189")
    return value


def lab_path(path: str) -> str:
    """Path the lab sees for a request under /clone; rejects anything that is not a plain absolute path."""
    path = "/" + (path or "").lstrip("/")
    if "//" in path or "\\" in path or any(part == ".." for part in path.split("/")) or any(ord(char) < 32 for char in path):
        raise ValueError("invalid path")
    return path


def forward_headers(incoming: dict[str, str], public_origin: str) -> dict[str, str]:
    """Headers sent to the lab. Host and Origin are voice's public origin, which the lab checks on writes."""
    host = urlsplit(public_origin).netloc
    headers = {"Host": host, "Origin": public_origin, "User-Agent": "chatvoice-clone-lab/1"}
    lowered = {key.lower(): value for key, value in incoming.items()}
    for name in REQUEST_HEADERS:
        if lowered.get(name):
            headers[name.title()] = lowered[name]
    return headers


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - the lab never redirects; do not follow one
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def forward(upstream: str, method: str, path: str, query: str, headers: dict[str, str], body: bytes | None) -> LabResponse:
    """One blocking request to the lab. Error statuses are returned as they are, not raised."""
    target = upstream + path + ("?" + query if query else "")
    request = urllib.request.Request(target, data=body if body else None, method=method, headers=headers)
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            status, raw_headers, payload = response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        status, raw_headers, payload = error.code, error.headers, error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise LabUnavailable(type(error).__name__) from error
    kept = {name.title(): raw_headers[name] for name in RESPONSE_HEADERS if raw_headers.get(name)}
    kept.setdefault("Cache-Control", "no-store")
    kept["X-Content-Type-Options"] = "nosniff"
    kept["Referrer-Policy"] = "no-referrer"
    kept["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    if method == "HEAD" and raw_headers.get("content-length"):
        kept["Content-Length"] = raw_headers["content-length"]
    return LabResponse(status, kept, b"" if method == "HEAD" else payload)


def access(row, allowed_roles: frozenset[str]) -> tuple[bool, str]:
    """Who may open the area: signed-in administrators only (it holds the owner's own voice samples)."""
    if row is None:
        return False, "login"
    role = row.get("role") if isinstance(row, dict) else (row["role"] if "role" in row.keys() else None)
    return (True, "") if role in allowed_roles else (False, "role")


__all__ = ["CONTENT_SECURITY_POLICY", "LabResponse", "LabUnavailable", "MAX_BODY_BYTES", "METHODS", "PREFIX", "SAFE_METHODS",
           "access", "forward", "forward_headers", "lab_path", "parse_upstream"]
