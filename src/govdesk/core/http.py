# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Geteilter HTTP-Connection-Pool (httpx.AsyncClient) für LLM- und Reranker-Calls.

Vermeidet pro Request neue TCP-/TLS-Handshakes gegenüber Cloud-LLM-Endpunkten
und lokalen Diensten. Wird beim App-Shutdown über ``close_http_client()`` sauber
geschlossen.
"""

import httpx

_client: httpx.AsyncClient | None = None


def get_http_client() -> httpx.AsyncClient:
    """Liefert einen langlebigen, gepoolten ``httpx.AsyncClient``."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            timeout=httpx.Timeout(120.0, connect=15.0),
        )
    return _client


async def close_http_client() -> None:
    """Schließt den geteilten HTTP-Client (App-/Worker-Shutdown)."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
