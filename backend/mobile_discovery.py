from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from backend.config import local_ip
from backend.mobile_tunnel import is_quick_tunnel_host

logger = logging.getLogger(__name__)

SERVICE_TYPE = "_faceattendance._tcp.local."
SERVICE_NAME = "Face Attendance"
DEFAULT_HTTPS_PORT = 8443
DEFAULT_TUNNEL_PORT = 443


def discovery_hostname() -> str:
    hostname = os.environ.get("MOBILE_DISCOVERY_HOSTNAME") or socket.gethostname()
    hostname = hostname.strip().lower().rstrip(".")
    if hostname.endswith(".local"):
        hostname = hostname[:-6]
    labels = hostname.split(".")
    if not labels or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in labels
    ):
        raise ValueError(
            "MOBILE_DISCOVERY_HOSTNAME must be a DNS hostname without the .local suffix."
        )
    return f"{hostname}.local."


def discovery_port() -> int:
    try:
        port = int(os.environ.get("MOBILE_HTTPS_PORT", str(DEFAULT_HTTPS_PORT)))
    except ValueError as exc:
        raise ValueError("MOBILE_HTTPS_PORT must be a valid TCP port.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("MOBILE_HTTPS_PORT must be between 1 and 65535.")
    return port


def normalize_quick_tunnel_url(value: str) -> str:
    """Return the HTTPS origin of a Cloudflare quick tunnel address."""
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError("The tunnel address is not a valid URL.") from exc
    hostname = (parsed.hostname or "").lower()
    if (
        parsed.scheme.lower() != "https"
        or not is_quick_tunnel_host(hostname)
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "The tunnel address must be an HTTPS origin on trycloudflare.com."
        )
    return f"https://{hostname}"


def discovery_properties(
    hostname: str, port: int, tunnel_url: str | None = None
) -> dict[bytes, bytes]:
    """Build the DNS-SD text record shared with the mobile app."""
    properties = {
        b"api": b"1",
        b"scheme": b"https",
        b"hostname": hostname.rstrip(".").encode("ascii"),
    }
    if tunnel_url:
        properties[b"url"] = normalize_quick_tunnel_url(tunnel_url).encode("ascii")
    return properties


@dataclass
class LocalMobileDiscovery:
    zeroconf: object
    service_info: object

    async def close(self) -> None:
        await self.zeroconf.async_unregister_service(self.service_info)
        await self.zeroconf.async_close()


async def start_local_mobile_discovery(
    tunnel_url: str | None = None,
) -> LocalMobileDiscovery:
    from zeroconf import IPVersion, ServiceInfo
    from zeroconf.asyncio import AsyncZeroconf

    ip_address = ipaddress.IPv4Address(local_ip())
    if ip_address.is_loopback or ip_address.is_unspecified:
        raise OSError("No reachable IPv4 network interface is available for discovery.")

    hostname = discovery_hostname()
    service_name = f"{SERVICE_NAME} ({hostname[:-7]})"
    normalized_tunnel_url = (
        normalize_quick_tunnel_url(tunnel_url) if tunnel_url else None
    )
    port = DEFAULT_TUNNEL_PORT if normalized_tunnel_url else discovery_port()
    info = ServiceInfo(
        SERVICE_TYPE,
        f"{service_name}.{SERVICE_TYPE}",
        addresses=[ip_address.packed],
        port=port,
        properties=discovery_properties(hostname, port, normalized_tunnel_url),
        server=hostname,
    )
    zeroconf = AsyncZeroconf(ip_version=IPVersion.V4Only)
    try:
        await zeroconf.async_register_service(info, allow_name_change=True)
    except Exception:
        await zeroconf.async_close()
        raise

    if normalized_tunnel_url:
        logger.info(
            "Advertising mobile HTTPS service at %s", normalized_tunnel_url
        )
    else:
        logger.info(
            "Advertising mobile HTTPS service at https://%s:%s",
            hostname[:-1],
            info.port,
        )
    return LocalMobileDiscovery(zeroconf, info)


async def close_local_mobile_discovery(
    discovery: LocalMobileDiscovery | None,
) -> None:
    if discovery is not None:
        await discovery.close()
