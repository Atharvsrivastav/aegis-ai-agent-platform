"""SSRF-safe URL validation, DNS pinning, and outbound HTTP dispatch for alert webhooks."""

from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import http.client

_CONNECT_TIMEOUT_SECONDS = 3.0
_READ_TIMEOUT_SECONDS = 5.0
_MAX_RESPONSE_BYTES = 16 * 1024
_ALLOWED_SCHEME = "https"
_ALLOWED_PORT = 443


class WebhookSSRFError(ValueError):
    """Raised when a webhook destination fails SSRF safety validation."""


@dataclass(frozen=True)
class ValidatedWebhookTarget:
    """Validated HTTPS webhook target pinned to a single safe resolved IP address."""

    url: str
    hostname: str
    port: int
    path_and_query: str
    pinned_ip: str


@dataclass(frozen=True)
class WebhookHttpResult:
    """Outcome of a single outbound webhook HTTP POST attempt."""

    http_status: int | None
    error_code: str | None
    error_message: str | None
    duration_ms: int
    retryable: bool


def _is_forbidden_ip(ip_str: str) -> bool:
    """Return True if an IPv4 or IPv6 address (incl. IPv4-mapped) is non-public/unsafe."""
    addr = ipaddress.ip_address(ip_str)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def parse_webhook_url(url: str) -> tuple[str, int, str]:
    """Validate URL scheme, credentials, hostname, and port; return (host, port, path)."""
    if not url or len(url) > 512:
        raise WebhookSSRFError("Webhook URL must be 1..512 characters.")
    parsed = urlsplit(url)
    if parsed.scheme.lower() != _ALLOWED_SCHEME:
        raise WebhookSSRFError("Only https:// webhook URLs are allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise WebhookSSRFError("Embedded credentials in webhook URLs are forbidden.")
    hostname = parsed.hostname
    if not hostname:
        raise WebhookSSRFError("Webhook URL must include a valid hostname.")
    port = parsed.port if parsed.port is not None else _ALLOWED_PORT
    if port != _ALLOWED_PORT:
        raise WebhookSSRFError("Only port 443 is allowed for webhook URLs.")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return hostname, port, path


def resolve_and_validate_webhook_target(
    url: str,
    *,
    resolver: Any = socket.getaddrinfo,
) -> ValidatedWebhookTarget:
    """Resolve hostname and verify every returned IP is public; pin to the first safe IP."""
    hostname, port, path_and_query = parse_webhook_url(url)

    # Reject literal forbidden IP addresses directly without DNS
    try:
        ipaddress.ip_address(hostname)
        if _is_forbidden_ip(hostname):
            raise WebhookSSRFError("Webhook destination IP address is forbidden.")
        return ValidatedWebhookTarget(
            url=url,
            hostname=hostname,
            port=port,
            path_and_query=path_and_query,
            pinned_ip=hostname,
        )
    except ValueError as exc:
        if isinstance(exc, WebhookSSRFError):
            raise

    try:
        infos = resolver(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise WebhookSSRFError(f"DNS resolution failed for webhook host: {exc}") from exc

    resolved_ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        ip_str = str(sockaddr[0])
        if _is_forbidden_ip(ip_str):
            raise WebhookSSRFError("Webhook hostname resolves to a forbidden IP address.")
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)

    if not resolved_ips:
        raise WebhookSSRFError("Webhook hostname did not resolve to any IP address.")

    return ValidatedWebhookTarget(
        url=url,
        hostname=hostname,
        port=port,
        path_and_query=path_and_query,
        pinned_ip=resolved_ips[0],
    )


def _create_pinned_tls_socket(
    pinned_ip: str, port: int, server_hostname: str, timeout: float
) -> ssl.SSLSocket:
    """Open a TCP socket to pinned_ip and wrap with TLS using the original SNI hostname."""
    raw_sock = socket.create_connection((pinned_ip, port), timeout=timeout)
    raw_sock.settimeout(_READ_TIMEOUT_SECONDS)
    ctx = ssl.create_default_context()
    return ctx.wrap_socket(raw_sock, server_hostname=server_hostname)


def send_webhook_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    *,
    resolver: Any = socket.getaddrinfo,
) -> WebhookHttpResult:
    """Send an SSRF-safe HTTPS POST pinned to the validated IP with no redirect following."""
    start = time.monotonic()
    try:
        target = resolve_and_validate_webhook_target(url, resolver=resolver)
    except WebhookSSRFError as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        return WebhookHttpResult(
            http_status=None,
            error_code="ssrf_blocked",
            error_message=str(exc)[:256],
            duration_ms=elapsed_ms,
            retryable=False,
        )

    conn: http.client.HTTPConnection | None = None
    try:
        tls_sock = _create_pinned_tls_socket(
            target.pinned_ip, target.port, target.hostname, _CONNECT_TIMEOUT_SECONDS
        )
        conn = http.client.HTTPConnection(
            target.hostname, target.port, timeout=_READ_TIMEOUT_SECONDS
        )
        conn.sock = tls_sock
        req_headers = {
            **headers,
            "Host": target.hostname,
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }
        conn.request("POST", target.path_and_query, body=body, headers=req_headers)
        resp = conn.getresponse()
        resp.read(_MAX_RESPONSE_BYTES)
        status = int(resp.status)
        elapsed_ms = int((time.monotonic() - start) * 1000)

        if 200 <= status < 300:
            return WebhookHttpResult(
                http_status=status,
                error_code=None,
                error_message=None,
                duration_ms=elapsed_ms,
                retryable=False,
            )
        if 300 <= status < 400:
            return WebhookHttpResult(
                http_status=status,
                error_code="redirect_not_allowed",
                error_message=f"Webhook returned redirect HTTP {status}.",
                duration_ms=elapsed_ms,
                retryable=False,
            )
        if status in (408, 429) or status >= 500:
            return WebhookHttpResult(
                http_status=status,
                error_code=f"http_{status}",
                error_message=f"Transient webhook failure HTTP {status}.",
                duration_ms=elapsed_ms,
                retryable=True,
            )
        return WebhookHttpResult(
            http_status=status,
            error_code=f"http_{status}",
            error_message=f"Terminal webhook failure HTTP {status}.",
            duration_ms=elapsed_ms,
            retryable=False,
        )
    except (TimeoutError, socket.timeout) as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        return WebhookHttpResult(
            http_status=None,
            error_code="timeout",
            error_message=str(exc)[:256] or "Webhook request timed out.",
            duration_ms=elapsed_ms,
            retryable=True,
        )
    except OSError as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        return WebhookHttpResult(
            http_status=None,
            error_code="network_error",
            error_message=str(exc)[:256],
            duration_ms=elapsed_ms,
            retryable=True,
        )
    finally:
        if conn is not None:
            conn.close()
