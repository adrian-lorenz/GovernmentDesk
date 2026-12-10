# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""SSRF-Schutz für ausgehende HTTP-Abrufe (Web-Crawler & Redirects).

Blockiert standardmäßig Loopback-, private RFC-1918-, Link-Local- (inkl.
Cloud-Metadata 169.254.169.254), Multicast- und reservierte IP-Bereiche.
Über die Admin-Option ``crawler_allow_private_urls`` können Behörden bei
Bedarf explizit interne Intranet-Quellen freigeben.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata",
    }
)


class UnsafeURLError(ValueError):
    """URL verstößt gegen SSRF-Schutzregeln (Schema oder Ziel-IP unzulässig)."""


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_url_sync(url: str, *, allow_private: bool = False) -> str:
    """Synchrone URL-/IP-/DNS-Prüfung (für Sync-Kontexte oder via ``to_thread``)."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise UnsafeURLError(
            "URL muss mit http:// oder https:// beginnen und einen Host enthalten."
        )

    if allow_private:
        return cleaned

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or host.endswith((".local", ".internal", ".localhost")):
        raise UnsafeURLError(f"Interner Host „{host}“ ist durch den SSRF-Schutz gesperrt.")

    # Direkte IP-Angabe (IPv4 oder IPv6)
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise UnsafeURLError(
                f"Private oder interne IP-Adresse „{literal_ip}“ ist nicht zulässig."
            )
        return cleaned

    # DNS-Auflösung prüfen: jede aufgelöste IP muss öffentlich routbar sein
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Host „{host}“ konnte nicht aufgelöst werden.") from exc

    if not infos:
        raise UnsafeURLError(f"Host „{host}“ liefert keine IP-Adresse.")

    for _family, _type, _proto, _canon, sockaddr in infos:
        addr_str = str(sockaddr[0])
        try:
            resolved = ipaddress.ip_address(addr_str)
        except ValueError:
            continue
        if _is_forbidden_ip(resolved):
            raise UnsafeURLError(
                f"Host „{host}“ löst auf eine interne IP-Adresse auf und ist gesperrt."
            )

    return cleaned


async def assert_safe_url(url: str, *, allow_private: bool = False) -> str:
    """Asynchrone SSRF-Prüfung (DNS-Lookup läuft nicht-blockierend im Thread-Pool)."""
    return await asyncio.to_thread(validate_url_sync, url, allow_private=allow_private)
