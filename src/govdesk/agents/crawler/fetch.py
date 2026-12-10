# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""HTTP-Abruf mit SSRF-Prüfung (inkl. Redirect-Hops), Größen-Cap und Timeout."""

from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from govdesk import __version__
from govdesk.core.net import assert_safe_url

USER_AGENT = f"GovDeskCrawler/{__version__} (+https://gitlab.opencode.de/govdesk)"
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 20.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class FetchResult:
    url: str  # finale URL nach Redirects
    status_code: int
    content: bytes
    content_type: str


def new_client() -> httpx.AsyncClient:
    # Redirects werden bewusst in fetch_page() Hop für Hop geprüft (SSRF-Schutz).
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=TIMEOUT_SECONDS,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "de"},
    )


async def fetch_page(
    client: httpx.AsyncClient,
    url: str,
    *,
    allow_private: bool = False,
) -> FetchResult:
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        await assert_safe_url(current_url, allow_private=allow_private)
        async with client.stream("GET", current_url) as response:
            if response.status_code in _REDIRECT_STATUSES:
                location = response.headers.get("location")
                if not location:
                    return FetchResult(
                        url=str(response.url),
                        status_code=response.status_code,
                        content=b"",
                        content_type=response.headers.get("content-type", ""),
                    )
                current_url = urljoin(str(response.url), location)
                continue

            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise ValueError(f"Antwort größer als {MAX_RESPONSE_BYTES // (1024 * 1024)} MB")
                chunks.append(chunk)
            return FetchResult(
                url=str(response.url),
                status_code=response.status_code,
                content=b"".join(chunks),
                content_type=response.headers.get("content-type", ""),
            )
    raise ValueError(f"Zu viele Weiterleitungen (> {MAX_REDIRECTS})")
