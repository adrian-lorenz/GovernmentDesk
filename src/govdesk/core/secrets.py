# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Verschlüsselung von Geheimnissen und Laufzeit-Konfigurationen für die DB.

Symmetrische Verschlüsselung mit Fernet (AES-128-CBC + HMAC). Der Schlüssel wird
deterministisch aus ``GOVDESK_SECRET_KEY`` abgeleitet — es ist also kein zusätzliches
Schlüsselmanagement nötig, aber: Ändert sich der Secret-Key, sind bereits
verschlüsselte Werte nicht mehr entschlüsselbar (dann Werte neu eintragen).

Ablage-Konvention in JSON-Feldern:
- Zeichenketten: ``{"__enc__": "<token>"}``
- Beliebige JSON-Werte (bool, int, dict, list): ``{"__enc_json__": "<token>"}``

So bleiben Altbestände (Klartext-Werte) abwärtskompatibel lesbar.
"""

import base64
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from govdesk.core.config import get_settings

ENC_MARKER = "__enc__"
ENC_JSON_MARKER = "__enc_json__"


def _fernet() -> Fernet:
    digest = hashlib.sha256(get_settings().secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def seal(plaintext: str) -> dict[str, str]:
    """Geheimnis (String) in die JSON-Ablageform bringen."""
    return {ENC_MARKER: encrypt(plaintext)}


def unseal(value: object) -> object:
    """Umkehrung von :func:`seal`. Nicht-versiegelte Werte werden unverändert
    zurückgegeben (Abwärtskompatibilität mit Klartext-Altbeständen)."""
    if isinstance(value, dict) and ENC_MARKER in value:
        try:
            return decrypt(value[ENC_MARKER])
        except InvalidToken:
            return ""
    return value


def is_sealed(value: object) -> bool:
    """Prüft, ob ein Wert in verschlüsselter Ablageform vorliegt."""
    return isinstance(value, dict) and (ENC_MARKER in value or ENC_JSON_MARKER in value)


def can_unseal(value: object) -> bool:
    """Prüft, ob ein versiegelter Wert mit dem aktuellen GOVDESK_SECRET_KEY lesbar ist."""
    if not isinstance(value, dict):
        return True
    token = value.get(ENC_JSON_MARKER) if ENC_JSON_MARKER in value else value.get(ENC_MARKER)
    if token is None:
        return True
    try:
        decrypt(str(token))
        return True
    except InvalidToken, ValueError, TypeError:
        return False


def seal_value(value: Any) -> dict[str, str] | None:
    """Verschlüsselt beliebige JSON-serialisierbare Konfigurationswerte für ``app_settings``."""
    if value is None:
        return None
    if isinstance(value, str):
        return seal(value)
    return {ENC_JSON_MARKER: encrypt(json.dumps(value, ensure_ascii=False))}


def unseal_value(value: Any) -> Any:
    """Entschlüsselt mit :func:`seal` oder :func:`seal_value` gespeicherte Werte.

    Nicht-versiegelte Altbestände werden unverändert zurückgegeben.
    """
    if isinstance(value, dict):
        if ENC_JSON_MARKER in value:
            try:
                return json.loads(decrypt(value[ENC_JSON_MARKER]))
            except InvalidToken, ValueError, TypeError:
                return None
        if ENC_MARKER in value:
            try:
                return decrypt(value[ENC_MARKER])
            except InvalidToken, TypeError:
                return None
    return value
