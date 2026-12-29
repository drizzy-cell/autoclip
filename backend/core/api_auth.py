"""Global API token authentication middleware for non-loopback and token-protected deployments.

Policy:
  - Health checks and non-``/api/`` routes (static SPA assets, docs) pass through.
  - ``OPTIONS`` CORS preflight requests pass through.
  - If ``AUTOCLIP_API_TOKEN`` is configured: every ``/api/*`` request (except health endpoints)
    must supply a matching ``Authorization: Bearer <token>`` or ``X-AutoClip-Token: <token>``
    header (constant-time ``hmac.compare_digest``). Missing/invalid tokens receive ``401``.
  - If ``AUTOCLIP_API_TOKEN`` is unset:
    - Loopback peers (``127.0.0.1``, ``::1``, ``localhost``, ``testclient``, or any loopback IP)
      are allowed seamlessly (desktop app, local CLI, and TestClient suites).
    - Non-loopback peers fail closed with ``403`` unless ``AUTOCLIP_ALLOW_UNAUTHENTICATED_LAN=1``
      is explicitly opted into.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import time
import ipaddress
import os
import re
import socket
import struct
from urllib.parse import parse_qs

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_PUBLIC_API_PATHS = frozenset({
    "/api/v1/health",
    "/api/v1/health/",
    "/api/v1/system/health",
})
# Read-only public template preview media (<video src> / <img src> cannot attach custom headers).
_TEMPLATE_PREVIEW_ASSET_RE = re.compile(
    r"^/api/v1/studio/templates/[a-z0-9][a-z0-9_-]{0,63}/assets/(?:preview\.mp4|preview\.webm|poster\.webp)$"
)


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers") or ():
        if key == name:
            return value.decode("latin-1").strip()
    return ""


def _is_loopback_ip_str(raw: str) -> bool:
    host = raw.strip().lower().strip("[]")
    if "%" in host:
        host = host.split("%", 1)[0]
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped.is_loopback
    return addr.is_loopback


def is_loopback_client(scope: Scope) -> bool:
    """Return True when the direct TCP peer is loopback (or Starlette TestClient)."""
    client = scope.get("client")
    if not client or not isinstance(client, (tuple, list)) or not client[0]:
        return False
    return _is_loopback_ip_str(str(client[0]))


def _has_non_loopback_forwarded_client(scope: Scope) -> bool:
    """Return True when reverse-proxy forwarding headers indicate a non-loopback origin client."""
    xff = _header(scope, b"x-forwarded-for")
    if xff:
        first_hop = xff.split(",", 1)[0].strip()
        if first_hop and not _is_loopback_ip_str(first_hop):
            return True
    x_real_ip = _header(scope, b"x-real-ip")
    return bool(x_real_ip and not _is_loopback_ip_str(x_real_ip))


def _in_docker_container() -> bool:
    return (os.getenv("AUTOCLIP_IN_DOCKER") or "").strip() == "1" or os.path.exists("/.dockerenv")


def _parse_proc_net_route_gateway(route_text: str) -> str | None:
    """Extract the IPv4 default gateway address from Linux ``/proc/net/route`` content."""
    for line in route_text.splitlines()[1:]:
        fields = line.strip().split()
        if len(fields) < 4:
            continue
        destination, gateway_hex, flags_hex = fields[1], fields[2], fields[3]
        if destination != "00000000":
            continue
        try:
            flags = int(flags_hex, 16)
            gw_int = int(gateway_hex, 16)
        except ValueError:
            continue
        # RTF_GATEWAY (0x2) marks an active gateway route.
        if not (flags & 0x2) or gw_int == 0:
            continue
        return socket.inet_ntoa(struct.pack("<L", gw_int))
    return None


@functools.lru_cache(maxsize=1)
def _docker_bridge_gateway_ip() -> str | None:
    """Return this container's unique default bridge gateway IP (process-cached)."""
    try:
        with open("/proc/net/route", encoding="utf-8") as fh:
            return _parse_proc_net_route_gateway(fh.read())
    except OSError:
        return None


def _is_docker_host_loopback(scope: Scope) -> bool:
    """Allow host-to-container traffic arriving strictly from this container's Docker default gateway."""
    if not _in_docker_container():
        return False
    gateway_ip = _docker_bridge_gateway_ip()
    if not gateway_ip:
        return False
    client = scope.get("client")
    if not client or not isinstance(client, (tuple, list)) or not client[0]:
        return False
    peer = str(client[0]).strip().lower().strip("[]")
    return peer == gateway_ip


def _extract_presented_token(scope: Scope, *, allow_query: bool = False) -> str:
    auth = _header(scope, b"authorization")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    hdr = _header(scope, b"x-autoclip-token")
    if hdr or not allow_query:
        return hdr
    qs = scope.get("query_string") or b""
    if not qs:
        return ""
    try:
        vals = parse_qs(qs.decode("latin-1"), keep_blank_values=False).get("token")
        return (vals[0] or "").strip() if vals else ""
    except Exception:
        return ""



def _valid_media_grant(scope: Scope, path: str, secret: str) -> bool:
    """Validate a short-lived, path-bound, read-only native-media grant."""
    if scope["type"] != "http" or str(scope.get("method") or "GET").upper() not in ("GET", "HEAD"):
        return False
    qs = scope.get("query_string") or b""
    try:
        values = parse_qs(qs.decode("latin-1"), keep_blank_values=False).get("media_grant")
        token = (values[0] or "").strip() if values else ""
        encoded, supplied_sig = token.split(".")
        raw = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
        expiry_text, granted_path = raw.decode("utf-8").split("\n", 1)
        expiry = int(expiry_text)
    except (ValueError, UnicodeError, TypeError):
        return False
    now = int(time.time())
    if granted_path != path or expiry < now or expiry > now + 300:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    try:
        supplied = base64.b64decode(
            supplied_sig + "=" * (-len(supplied_sig) % 4),
            altchars=b"-_",
            validate=True,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(expected, supplied)


def create_media_grant(path: str, secret: str, *, ttl_seconds: int = 120) -> str:
    """Create a URL-safe grant scoped to one API path for at most five minutes."""
    if not path.startswith("/api/") or "?" in path or "#" in path:
        raise ValueError("media grant path must be an exact API path")
    if not 1 <= int(ttl_seconds) <= 300:
        raise ValueError("media grant lifetime must be between 1 and 300 seconds")
    raw = f"{int(time.time()) + int(ttl_seconds)}\n{path}".encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    signature = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    sig = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return f"{encoded}.{sig}"


def _is_template_preview_asset_read(scope: Scope, path: str) -> bool:
    return (
        scope["type"] == "http"
        and str(scope.get("method") or "GET").upper() in ("GET", "HEAD")
        and bool(_TEMPLATE_PREVIEW_ASSET_RE.fullmatch(path))
    )


class ApiTokenAuthMiddleware:
    """Pure ASGI authentication guard protecting all ``/api/*`` endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        if not path.startswith("/api/") or path in _PUBLIC_API_PATHS:
            await self.app(scope, receive, send)
            return

        if scope["type"] == "http" and str(scope.get("method") or "GET").upper() == "OPTIONS":
            await self.app(scope, receive, send)
            return

        is_loopback = (
            (is_loopback_client(scope) or _is_docker_host_loopback(scope))
            and not _has_non_loopback_forwarded_client(scope)
        )
        is_preview_media = _is_template_preview_asset_read(scope, path)
        if is_preview_media and is_loopback:
            await self.app(scope, receive, send)
            return

        configured_token = (os.getenv("AUTOCLIP_API_TOKEN") or "").strip()
        require_token = (os.getenv("AUTOCLIP_REQUIRE_API_TOKEN") or "").strip().lower() in {
            "1", "true", "yes", "on",
        }
        if configured_token or require_token:
            if configured_token and _valid_media_grant(scope, path, configured_token):
                await self.app(scope, receive, send)
                return
            presented = _extract_presented_token(scope, allow_query=is_preview_media)
            if not configured_token or not presented or not hmac.compare_digest(presented, configured_token):
                await self._reject(
                    scope,
                    receive,
                    send,
                    status_code=401,
                    detail="需要有效的 API 访问令牌",
                    error_code="authentication",
                )
                return
            await self.app(scope, receive, send)
            return

        if is_loopback:
            await self.app(scope, receive, send)
            return

        if (os.getenv("AUTOCLIP_ALLOW_UNAUTHENTICATED_LAN") or "").strip() == "1":
            await self.app(scope, receive, send)
            return

        await self._reject(
            scope,
            receive,
            send,
            status_code=403,
            detail="非本机访问需配置 AUTOCLIP_API_TOKEN 环境变量",
            error_code="permission_denied",
        )

    async def _reject(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        status_code: int,
        detail: str,
        error_code: str,
    ) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = JSONResponse(
            status_code=status_code,
            content={"detail": detail, "error_code": error_code},
            headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
        )
        await response(scope, receive, send)
