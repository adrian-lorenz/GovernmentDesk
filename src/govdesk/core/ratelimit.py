# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Rate-Limiting (in-memory) — schützt Auth-, Chat- und API-Endpunkte.

Hinter einem vertrauenswürdigen Reverse-Proxy (``GOVDESK_TRUSTED_PROXY=true``)
wird die Client-IP aus ``X-Forwarded-For`` ausgewertet, sonst direkt die
Socket-Adresse.
"""

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

from govdesk.core.config import get_settings


def client_ip(request: Request) -> str:
    if get_settings().trusted_proxy:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return get_remote_address(request)


limiter = Limiter(key_func=client_ip)
