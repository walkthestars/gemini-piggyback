"""Bootstrap material handling.

Two inputs cannot be minted by this package yet:
- the bind URL template carrying $httpHeaders (contains the web api key,
  server token and ext-bin client info). You capture it from your own
  browser session; values are session material and must never be
  logged, committed, or printed.
- a captured first-turn preamble (preamble b64 + req key), captured from
  your own page session and stored under captures/ (gitignored).

This module parses and validates those inputs without ever exposing
values in reprs, logs, or error messages.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REQUIRED_HTTP_HEADERS = (
    "x-goog-api-key",
    "x-server-token",
    "x-webchannel-content-type",
    "x-goog-ext-525001261-bin",
)


class BootstrapError(Exception):
    pass


def parse_http_headers(bind_url: str) -> dict[str, str]:
    """Parse $httpHeaders from a bind URL into a name->value dict.

    Values are session material: callers must not log them. Use
    redacted_summary() for diagnostics.
    """
    qs = parse_qs(urlparse(bind_url).query)
    raw_values = qs.get("$httpHeaders")
    if not raw_values:
        raise BootstrapError("bind URL template has no $httpHeaders parameter")
    headers: dict[str, str] = {}
    for line in raw_values[0].splitlines():
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip()
    return headers


def redacted_summary(headers: dict[str, str]) -> dict[str, int]:
    """Name -> value length map, safe to log."""
    return {name: len(value) for name, value in sorted(headers.items())}


def validate_template(headers: dict[str, str]) -> None:
    missing = [name for name in REQUIRED_HTTP_HEADERS if name not in headers]
    if missing:
        raise BootstrapError(f"bind template missing headers: {', '.join(missing)}")


@dataclass(frozen=True)
class CapturedPreamble:
    preamble_b64: str
    req_key: str
    merged_req0_key: str | None = None
    merged_req0_b64: str | None = None
    merged_req1_key: str | None = None

    @property
    def merged_mode(self) -> bool:
        return (
            self.merged_req0_key is not None
            and self.merged_req0_b64 is not None
            and self.merged_req1_key is not None
        )

    def __repr__(self) -> str:  # never leak captured material
        merged_len = len(self.merged_req0_b64) if self.merged_req0_b64 else 0
        return (
            f"CapturedPreamble(preamble_b64=<{len(self.preamble_b64)} chars>, "
            f"req_key={self.req_key!r}, merged_req0_b64=<{merged_len} chars>, "
            f"merged_mode={self.merged_mode})"
        )


def load_captured_preamble(path: str | Path) -> CapturedPreamble:
    """Load {preamble_b64, req_key} JSON captured from your browser session."""
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BootstrapError(f"capture file not found: {p}") from exc
    except (ValueError, OSError) as exc:
        raise BootstrapError(f"capture file unreadable: {p}: {exc}") from exc
    preamble_b64 = data.get("preamble_b64")
    req_key = data.get("req_key")
    if not isinstance(preamble_b64, str) or not preamble_b64:
        raise BootstrapError("capture missing preamble_b64 string")
    if not isinstance(req_key, str) or not req_key.startswith("req0_"):
        raise BootstrapError("capture missing req_key (expected req0_…)")
    merged_req0_key = data.get("merged_req0_key")
    merged_req0_b64 = data.get("merged_req0_b64")
    merged_req1_key = data.get("merged_req1_key")
    has_merged = (
        isinstance(merged_req0_key, str)
        and isinstance(merged_req0_b64, str)
        and isinstance(merged_req1_key, str)
    )
    return CapturedPreamble(
        preamble_b64=preamble_b64,
        req_key=req_key,
        merged_req0_key=merged_req0_key if has_merged else None,
        merged_req0_b64=merged_req0_b64 if has_merged else None,
        merged_req1_key=merged_req1_key if has_merged else None,
    )


def load_cookies(path: str | Path) -> dict[str, str]:
    """Load a Netscape-format cookie file into a name->value dict."""
    p = Path(path)
    cookies: dict[str, str] = {}
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError as exc:
        raise BootstrapError(f"cookie file not found: {p}") from exc
    for line in lines:
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        cookies[parts[5]] = parts[6]
    return cookies
