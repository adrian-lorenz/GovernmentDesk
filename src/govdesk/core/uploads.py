# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Begrenztes Einlesen von Datei-Uploads (Schutz gegen RAM-DoS)."""

from fastapi import UploadFile

_CHUNK_SIZE = 1024 * 1024  # 1 MiB


class UploadTooLargeError(ValueError):
    """Hochgeladene Datei überschreitet das zulässige Größenlimit."""


async def read_upload_limited(upload: UploadFile, max_bytes: int) -> bytes:
    """Liest ein :class:`UploadFile` stückweise bis maximal ``max_bytes``.

    Bricht sofort mit :class:`UploadTooLargeError` ab, sobald das Limit
    überschritten wird — ohne die gesamte Datei unbegrenzt in den RAM zu laden.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            limit_mb = max(1, max_bytes // (1024 * 1024))
            raise UploadTooLargeError(f"Datei größer als {limit_mb} MB")
        chunks.append(chunk)
    return b"".join(chunks)
