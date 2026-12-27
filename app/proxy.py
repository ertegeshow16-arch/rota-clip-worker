"""Pluggable egress (proxy) layer for Rota.

Three modes, chosen by the PROXY_MODE env var (default "auto") or overridden per request
with "proxy_mode" (and optionally "proxy_url" for BYO):

  tailscale  local userspace Tailscale SOCKS5 proxy (TAILSCALE_SOCKS5, default socks5://127.0.0.1:1055)
             that exits through any internet-connected device on the tailnet (home PC, Pi, phone...).
  byo        bring-your-own HTTP/HTTPS/SOCKS5 proxy (BYO_PROXY_URL from Secret Manager, or per-request
             proxy_url). Proxy URLs may contain credentials and are NEVER logged or returned.
  direct     direct egress from the container. Optional PO_TOKEN / YTDLP_EXTRACTOR_ARGS for testing.

  auto       tailscale if the local SOCKS5 port is open, else byo if BYO_PROXY_URL is set, else direct.

Per-request proxy_url is disabled unless ALLOW_REQUEST_PROXY_URL=1, because it lets an API caller
make the server open connections to arbitrary hosts.
"""
from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, urlparse

MODES = ("auto", "tailscale", "byo", "direct")
PROXY_SCHEMES = {"http", "https", "socks5", "socks5h", "socks4"}


class ProxyError(Exception):
    """Proxy configuration problem. Message never contains credentials."""


@dataclass
class ProxyChoice:
    mode: str
    url: str | None = None  # secret when it carries credentials
    source: str = "env"
    notes: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.url)

    def public(self) -> dict[str, Any]:
        return {"mode": self.mode, "proxy": redact(self.url), "source": self.source, "notes": self.notes}


def tailscale_socks() -> str:
    return os.environ.get("TAILSCALE_SOCKS5") or os.environ.get("YT_PROXY_URL") or "socks5://127.0.0.1:1055"


def byo_url() -> str | None:
    return os.environ.get("BYO_PROXY_URL") or None


def redact(url: str | None) -> str | None:
    """Return scheme://host:port, dropping any user:password."""
    if not url:
        return None
    try:
        p = urlparse(url)
        host = p.hostname or ""
        port = f":{p.port}" if p.port else ""
        auth = "***@" if (p.username or p.password) else ""
        return f"{p.scheme}://{auth}{host}{port}"
    except Exception:  # noqa: BLE001
        return "<invalid proxy url>"


def scrub(text: str, *urls: str | None) -> str:
    """Remove proxy URLs and their credentials from arbitrary text (errors, logs)."""
    if not text:
        return text
    candidates = [u for u in (*urls, byo_url(), os.environ.get("YT_PROXY_URL")) if u]
    for u in candidates:
        text = text.replace(u, redact(u) or "<proxy>")
        try:
            p = urlparse(u)
            for secret in (p.password, p.username):
                if secret:
                    for variant in {secret, unquote(secret), quote(unquote(secret))}:
                        if len(variant) >= 3:
                            text = text.replace(variant, "***")
        except Exception:  # noqa: BLE001
            pass
    # Generic credentials in any URL-looking token.
    text = re.sub(r"((?:https?|socks5h?|socks4)://)[^\s/@:]+:[^\s/@]+@", r"\1***@", text)
    po = os.environ.get("PO_TOKEN")
    if po and len(po) >= 6:
        text = text.replace(po, "***")
    return text


def port_open(url: str, timeout: float = 1.5) -> bool:
    try:
        p = urlparse(url)
        with socket.create_connection((p.hostname or "127.0.0.1", p.port or 1080), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def validate_proxy_url(url: str) -> str:
    url = url.strip()
    p = urlparse(url)
    if p.scheme.lower() not in PROXY_SCHEMES or not p.hostname:
        raise ProxyError("proxy_url must start with http://, https://, socks5:// or socks5h://")
    return url


def _require_proxy() -> bool:
    return os.environ.get("REQUIRE_PROXY", "0") == "1"


def resolve(mode: str | None = None, proxy_url: str | None = None) -> ProxyChoice:
    requested = (mode or "").strip().lower() or None
    if requested and requested not in MODES:
        raise ProxyError(f"proxy_mode must be one of {', '.join(MODES)}")
    env_mode = (os.environ.get("PROXY_MODE", "auto") or "auto").strip().lower()
    if env_mode not in MODES:
        env_mode = "auto"
    chosen = requested or env_mode
    source = "request" if requested else "env"

    if proxy_url:
        if os.environ.get("ALLOW_REQUEST_PROXY_URL", "0") != "1":
            raise ProxyError("per-request proxy_url is disabled (set ALLOW_REQUEST_PROXY_URL=1 to enable)")
        if chosen in ("tailscale", "direct"):
            raise ProxyError("proxy_url can only be used with proxy_mode 'byo' or 'auto'")
        return ProxyChoice("byo", validate_proxy_url(proxy_url), "request")

    if chosen == "auto":
        ts = tailscale_socks()
        if (os.environ.get("TAILSCALE_ENABLED", "0") == "1" or port_open(ts)) and port_open(ts):
            return ProxyChoice("tailscale", ts, source)
        if byo_url():
            return ProxyChoice("byo", validate_proxy_url(byo_url() or ""), source)
        if _require_proxy():
            raise ProxyError("proxy required (REQUIRE_PROXY=1) but neither Tailscale SOCKS5 nor BYO_PROXY_URL is available")
        notes = []
        if os.environ.get("TAILSCALE_ENABLED", "0") == "1":
            notes.append("Tailscale enabled but local SOCKS5 port is closed; using direct egress")
        return ProxyChoice("direct", None, source, notes)

    if chosen == "tailscale":
        ts = tailscale_socks()
        if not port_open(ts):
            raise ProxyError("Tailscale SOCKS5 proxy is not reachable on this instance")
        return ProxyChoice("tailscale", ts, source)

    if chosen == "byo":
        if not byo_url():
            raise ProxyError("BYO proxy requested but BYO_PROXY_URL is not configured")
        return ProxyChoice("byo", validate_proxy_url(byo_url() or ""), source)

    return ProxyChoice("direct", None, source)


def ytdlp_args(choice: ProxyChoice, po_token: str | None = None) -> list[str]:
    args: list[str] = []
    if choice.url:
        # yt-dlp wants socks5h-style remote DNS for socks5; plain socks5 resolves locally.
        url = choice.url
        if url.startswith("socks5://"):
            url = "socks5h://" + url[len("socks5://"):]
        args += ["--proxy", url]
    extractor = os.environ.get("YTDLP_EXTRACTOR_ARGS", "").strip()
    token = po_token or os.environ.get("PO_TOKEN", "").strip()
    if token and choice.mode == "direct" or (token and not choice.url):
        client = os.environ.get("PO_TOKEN_CLIENT", "mweb")
        po_arg = f"youtube:po_token={client}.gvs+{token}" if "+" not in token else f"youtube:po_token={token}"
        extractor = f"{extractor};{po_arg}" if extractor else po_arg
    if extractor:
        args += ["--extractor-args", extractor]
    return args
