# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Eingebettete Rasterbilder in Editor-Dokumenten."""

import base64
import binascii
import io
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 12_000_000
MAX_EDITOR_HTML_BYTES = 8 * 1024 * 1024
_IMAGE_FORMATS = {"data:image/png;base64": "PNG", "data:image/jpeg;base64": "JPEG"}


@dataclass(frozen=True)
class EditorImage:
    content: bytes
    format: str
    width: int
    height: int


def decode_editor_image(source: str) -> EditorImage | None:
    prefix, _, payload = source.partition(",")
    image_format = _IMAGE_FORMATS.get(prefix)
    if not image_format or len(payload) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
        return None
    try:
        data = base64.b64decode(payload, validate=True)
        if len(data) > MAX_IMAGE_BYTES:
            return None
        with Image.open(io.BytesIO(data), formats=[image_format]) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                return None
            image.load()
            return EditorImage(data, image_format, image.width, image.height)
    except (
        binascii.Error,
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        ValueError,
    ):
        return None
