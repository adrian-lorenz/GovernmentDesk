# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Laufzeit-Konfiguration in der Tabelle app_settings (Fernet-verschlüsselt).

Umgebungsvariablen (``core.config.Settings``) liefern nur noch Bootstrap-Werte
(``GOVDESK_DATABASE_URL``, ``GOVDESK_SECRET_KEY``, ``GOVDESK_DATA_DIR``) sowie
Initial-/Fallback-Werte. Alle Laufzeit- und Dienst-Einstellungen können über den
Einrichtungs-Wizard bzw. ``/admin/settings`` verschlüsselt in der DB gepflegt
werden und haben Vorrang vor ``.env``.
"""

from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from govdesk.core.config import Settings, get_settings
from govdesk.core.secrets import can_unseal, is_sealed, seal, seal_value, unseal_value
from govdesk.db.models import AppSetting
from govdesk.rag.llm_providers import (
    DEFAULT_PROVIDER_ID,
    LLMProviderConfig,
    LLMProviderSpec,
    all_provider_specs,
    get_provider_spec,
    normalize_provider_id,
)

LLM_PROVIDERS_SETTING_KEY = "llm_providers"
_BLOB_SETTING_KEYS = ("branding_logo_data",)
_SETTINGS_CACHE_TTL_SECONDS = 5.0
_settings_cache: tuple[float, dict[str, Any]] | None = None


def invalidate_settings_cache() -> None:
    """Leert den In-Memory-Cache nach Einstellungsänderungen."""
    global _settings_cache
    _settings_cache = None


async def get_setting(db: AsyncSession, key: str, default: Any = None) -> Any:
    result = await db.execute(select(AppSetting.value).where(AppSetting.key == key))
    row = result.scalar_one_or_none()
    return default if row is None else row


async def set_setting(db: AsyncSession, key: str, value: Any) -> None:
    stmt = pg_insert(AppSetting).values(key=key, value=value)
    stmt = stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value})
    await db.execute(stmt)
    invalidate_settings_cache()


async def set_encrypted_setting(db: AsyncSession, key: str, value: Any) -> None:
    """Speichert einen Konfigurationswert Fernet-verschlüsselt in ``app_settings``."""
    await set_setting(db, key, seal_value(value))


async def get_all_settings(db: AsyncSession, *, include_blobs: bool = False) -> dict[str, Any]:
    """Lädt ``app_settings`` ohne große Binär-Blobs (z. B. Logo-Base64) mit kurzem TTL-Cache."""
    global _settings_cache
    now = monotonic()
    if not include_blobs and _settings_cache is not None:
        cached_at, cached_data = _settings_cache
        if now - cached_at < _SETTINGS_CACHE_TTL_SECONDS:
            return dict(cached_data)

    query = select(AppSetting.key, AppSetting.value)
    if not include_blobs:
        query = query.where(AppSetting.key.notin_(_BLOB_SETTING_KEYS))
    result = await db.execute(query)
    data = {key: value for key, value in result.all()}
    if not include_blobs:
        _settings_cache = (now, dict(data))
    return data


def _read_value(stored: dict[str, Any], key: str, default: Any = None) -> Any:
    if key not in stored or stored[key] is None:
        return default
    unsealed = unseal_value(stored[key])
    return default if unsealed is None else unsealed


def _read_str(stored: dict[str, Any], key: str, default: str = "") -> str:
    val = _read_value(stored, key, None)
    if val is None:
        return default
    cleaned = str(val).strip()
    return cleaned or default


def _read_optional_str(stored: dict[str, Any], key: str, default: str | None = None) -> str | None:
    if key not in stored:
        return default
    val = unseal_value(stored[key])
    if val is None:
        return None
    cleaned = str(val).strip()
    return cleaned or None


def _read_bool(stored: dict[str, Any], key: str, default: bool) -> bool:
    val = _read_value(stored, key, None)
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes", "ja", "on"}
    return bool(val)


def _read_int(
    stored: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int = 100_000,
) -> int:
    val = _read_value(stored, key, None)
    if val is None:
        return default
    try:
        parsed = int(val)
    except TypeError, ValueError:
        return default
    return max(minimum, min(parsed, maximum))


def _unseal_secret(value: Any) -> str | None:
    if value is None:
        return None
    raw = unseal_value(value)
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned or None
    return None


def _seal_optional(secret: str | None) -> dict[str, str] | None:
    if not secret or not secret.strip():
        return None
    return seal(secret.strip())


@dataclass(frozen=True)
class RuntimeConfig:
    """Effektive Laufzeit-Konfiguration (verschlüsselte DB-Werte mit .env-Fallback)."""

    ollama_base_url: str
    ollama_api_key: str | None
    default_llm_model: str
    embedding_model: str
    reranker_url: str
    reranker_enabled: bool
    setup_completed: bool
    # Aktive LLM-Schnittstelle (ollama, ollama_cloud, mistral, privatemode,
    # trustedtokens, melious, stackit, hetzner, openai).
    llm_provider: str
    openai_base_url: str | None
    openai_api_key: str | None
    openai_model: str | None
    # OCR beim Einbetten: Bilddateien und PDF-Seiten ohne Textebene (Scans)
    # per Vision-Modell (Ollama) auslesen.
    ocr_enabled: bool
    ocr_model: str
    # Plattformweite Freigabe für Profile, die RAG vollständig überspringen.
    model_chat_enabled: bool
    # Plattformweite Freigabe für Bild- und Dokument-Anhänge direkt im Chat.
    chat_attachments_enabled: bool = True
    # Gespeicherte Konfiguration je registrierter LLM-Schnittstelle.
    llm_providers: dict[str, LLMProviderConfig] = field(default_factory=dict)
    # Infrastruktur, Sicherheit, OIDC & Features (alle verschlüsselt in DB pflegbar)
    qdrant_url: str = "http://localhost:6333"
    embedding_dimensions: int = 1024
    cookie_secure: bool = True
    session_idle_hours: int = 8
    session_max_days: int = 7
    oidc_enabled: bool = False
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    local_login_enabled: bool = True
    enable_doc_convert: bool = False
    crawler_allow_private_urls: bool = False
    # Schlüssel, die aktuell verschlüsselt aus der DB geladen wurden
    encrypted_keys: frozenset[str] = field(default_factory=frozenset)
    # Schlüssel, die mit dem aktuellen GOVDESK_SECRET_KEY nicht entschlüsselt werden konnten
    undecryptable_keys: frozenset[str] = field(default_factory=frozenset)

    @property
    def active_provider_spec(self) -> LLMProviderSpec:
        return get_provider_spec(self.llm_provider)

    @property
    def has_oidc_client_secret(self) -> bool:
        return bool(self.oidc_client_secret and self.oidc_client_secret.strip())

    def provider_config(self, provider_id: str) -> LLMProviderConfig:
        pid = normalize_provider_id(provider_id)
        if pid in self.llm_providers:
            return self.llm_providers[pid]
        spec = get_provider_spec(pid)
        if pid == "ollama":
            return LLMProviderConfig(
                provider_id="ollama",
                base_url=self.ollama_base_url,
                api_key=self.ollama_api_key,
                model=self.default_llm_model,
            )
        if pid == "openai":
            return LLMProviderConfig(
                provider_id="openai",
                base_url=self.openai_base_url or "",
                api_key=self.openai_api_key,
                model=self.openai_model,
            )
        return LLMProviderConfig(
            provider_id=pid,
            base_url=spec.default_base_url,
            api_key=None,
            model=None,
        )

    def active_llm_config(self) -> LLMProviderConfig:
        return self.provider_config(self.llm_provider)

    @property
    def chat_model(self) -> str:
        """Standard-Chatmodell des aktiven Providers."""
        active = self.active_llm_config()
        if active.model:
            return active.model
        if self.llm_provider != DEFAULT_PROVIDER_ID and self.openai_model:
            return self.openai_model
        return self.default_llm_model


def build_runtime_config(stored: dict[str, Any], env: Settings | None = None) -> RuntimeConfig:
    """Baut eine :class:`RuntimeConfig` aus DB-Settings (entschlüsselt) und .env-Fallback."""
    env = env or get_settings()

    encrypted_keys = frozenset(k for k, v in stored.items() if is_sealed(v))
    undecryptable_keys = frozenset(
        k for k, v in stored.items() if is_sealed(v) and not can_unseal(v)
    )

    ollama_base_url = _read_str(stored, "ollama_base_url", env.ollama_base_url)
    ollama_api_key = _read_optional_str(stored, "ollama_api_key", env.ollama_api_key)
    default_llm_model = _read_str(stored, "default_llm_model", env.default_llm_model)

    legacy_openai_base_url = _read_optional_str(stored, "openai_base_url", None)
    legacy_openai_api_key = _read_optional_str(stored, "openai_api_key", None)
    legacy_openai_model = _read_optional_str(stored, "openai_model", None)

    raw_providers = unseal_value(stored.get(LLM_PROVIDERS_SETTING_KEY))
    stored_providers = raw_providers if isinstance(raw_providers, dict) else {}

    providers: dict[str, LLMProviderConfig] = {}
    for spec in all_provider_specs():
        base_url = spec.default_base_url
        api_key: str | None = None
        model: str | None = None

        if spec.id == "ollama":
            base_url = ollama_base_url
            api_key = ollama_api_key
            model = default_llm_model
        elif spec.id == "openai":
            base_url = legacy_openai_base_url or ""
            api_key = legacy_openai_api_key
            model = legacy_openai_model

        entry = stored_providers.get(spec.id)
        if isinstance(entry, dict):
            entry_url = str(entry.get("base_url") or "").strip()
            if entry_url:
                base_url = entry_url
            elif spec.id == "openai" and "base_url" in entry:
                base_url = ""
            if "api_key" in entry:
                api_key = _unseal_secret(entry.get("api_key"))
            if "model" in entry:
                model = str(entry.get("model") or "").strip() or None

        providers[spec.id] = LLMProviderConfig(
            provider_id=spec.id,
            base_url=base_url,
            api_key=api_key,
            model=model,
        )

    active_id = normalize_provider_id(_read_optional_str(stored, "llm_provider", "ollama"))
    active_cfg = providers[active_id]
    openai_cfg = active_cfg if active_id != DEFAULT_PROVIDER_ID else providers["openai"]

    return RuntimeConfig(
        ollama_base_url=ollama_base_url,
        ollama_api_key=ollama_api_key,
        default_llm_model=default_llm_model,
        embedding_model=_read_str(stored, "embedding_model", env.embedding_model),
        reranker_url=_read_str(stored, "reranker_url", env.reranker_url),
        reranker_enabled=_read_bool(stored, "reranker_enabled", True),
        setup_completed=_read_bool(stored, "setup_completed", False),
        llm_provider=active_id,
        openai_base_url=openai_cfg.base_url or None,
        openai_api_key=openai_cfg.api_key,
        openai_model=openai_cfg.model,
        ocr_enabled=_read_bool(stored, "ocr_enabled", False),
        ocr_model=_read_str(stored, "ocr_model", "glm-ocr:latest"),
        model_chat_enabled=_read_bool(stored, "model_chat_enabled", False),
        chat_attachments_enabled=_read_bool(stored, "chat_attachments_enabled", True),
        llm_providers=providers,
        qdrant_url=_read_str(stored, "qdrant_url", env.qdrant_url),
        embedding_dimensions=_read_int(
            stored, "embedding_dimensions", env.embedding_dimensions, minimum=64, maximum=8192
        ),
        cookie_secure=_read_bool(stored, "cookie_secure", env.cookie_secure),
        session_idle_hours=_read_int(
            stored, "session_idle_hours", env.session_idle_hours, minimum=1, maximum=720
        ),
        session_max_days=_read_int(
            stored, "session_max_days", env.session_max_days, minimum=1, maximum=365
        ),
        oidc_enabled=_read_bool(stored, "oidc_enabled", env.oidc_enabled),
        oidc_issuer=_read_optional_str(stored, "oidc_issuer", env.oidc_issuer),
        oidc_client_id=_read_optional_str(stored, "oidc_client_id", env.oidc_client_id),
        oidc_client_secret=_read_optional_str(stored, "oidc_client_secret", env.oidc_client_secret),
        local_login_enabled=_read_bool(stored, "local_login_enabled", env.local_login_enabled),
        enable_doc_convert=_read_bool(stored, "enable_doc_convert", env.enable_doc_convert),
        crawler_allow_private_urls=_read_bool(stored, "crawler_allow_private_urls", False),
        encrypted_keys=encrypted_keys,
        undecryptable_keys=undecryptable_keys,
    )


async def get_runtime_config(db: AsyncSession) -> RuntimeConfig:
    stored = await get_all_settings(db)
    return build_runtime_config(stored)


async def save_llm_provider_config(
    db: AsyncSession,
    provider_id: str,
    *,
    base_url: str,
    api_key: str,
    clear_api_key: bool,
    model: str,
) -> LLMProviderConfig:
    """Speichert die Konfiguration einer LLM-Schnittstelle verschlüsselt in ``app_settings``.

    Bestehende Konfigurationen anderer Schnittstellen bleiben unverändert erhalten.
    """
    pid = normalize_provider_id(provider_id)
    spec = get_provider_spec(pid)
    cfg = await get_runtime_config(db)
    existing = cfg.provider_config(pid)

    raw_existing = unseal_value(await get_setting(db, LLM_PROVIDERS_SETTING_KEY))
    providers_map: dict[str, dict[str, Any]] = (
        {k: dict(v) for k, v in raw_existing.items() if isinstance(v, dict)}
        if isinstance(raw_existing, dict)
        else {}
    )

    cleaned_url = base_url.strip() or spec.default_base_url
    cleaned_model = model.strip() or None
    cleaned_key = api_key.strip()

    stored_key: dict[str, str] | None
    if clear_api_key:
        stored_key = None
        effective_key: str | None = None
    elif cleaned_key:
        stored_key = _seal_optional(cleaned_key)
        effective_key = cleaned_key
    else:
        stored_key = _seal_optional(existing.api_key)
        effective_key = existing.api_key

    providers_map[pid] = {
        "base_url": cleaned_url,
        "api_key": stored_key,
        "model": cleaned_model,
    }

    await set_encrypted_setting(db, LLM_PROVIDERS_SETTING_KEY, providers_map)
    await set_encrypted_setting(db, "llm_provider", pid)

    if pid == "ollama" and cleaned_model:
        await set_encrypted_setting(db, "default_llm_model", cleaned_model)
    elif pid == "openai":
        await set_encrypted_setting(db, "openai_base_url", cleaned_url or None)
        await set_setting(db, "openai_api_key", stored_key)
        await set_encrypted_setting(db, "openai_model", cleaned_model)

    return LLMProviderConfig(
        provider_id=pid,
        base_url=cleaned_url,
        api_key=effective_key,
        model=cleaned_model,
    )


async def save_oidc_settings(
    db: AsyncSession,
    *,
    oidc_enabled: bool,
    oidc_issuer: str,
    oidc_client_id: str,
    oidc_client_secret: str,
    clear_oidc_secret: bool,
    local_login_enabled: bool,
) -> None:
    """Speichert OIDC- und Anmelde-Einstellungen Fernet-verschlüsselt in ``app_settings``."""
    cfg = await get_runtime_config(db)
    # Sicherheitsnetz: ohne aktiviertes OIDC darf die lokale Anmeldung nicht ausgesperrt werden.
    effective_local = True if not oidc_enabled else local_login_enabled

    await set_encrypted_setting(db, "oidc_enabled", oidc_enabled)
    await set_encrypted_setting(db, "oidc_issuer", oidc_issuer.strip() or None)
    await set_encrypted_setting(db, "oidc_client_id", oidc_client_id.strip() or None)
    if clear_oidc_secret:
        await set_setting(db, "oidc_client_secret", None)
    elif oidc_client_secret.strip():
        await set_encrypted_setting(db, "oidc_client_secret", oidc_client_secret.strip())
    elif cfg.oidc_client_secret:
        await set_encrypted_setting(db, "oidc_client_secret", cfg.oidc_client_secret)
    await set_encrypted_setting(db, "local_login_enabled", effective_local)


async def save_system_env_settings(
    db: AsyncSession,
    *,
    qdrant_url: str | None = None,
    reranker_url: str | None = None,
    reranker_enabled: bool | None = None,
    embedding_model: str | None = None,
    embedding_dimensions: int | None = None,
    cookie_secure: bool | None = None,
    session_idle_hours: int | None = None,
    session_max_days: int | None = None,
    enable_doc_convert: bool | None = None,
    crawler_allow_private_urls: bool | None = None,
) -> None:
    """Speichert Infrastruktur-, Session- und Feature-Optionen verschlüsselt in ``app_settings``."""
    if qdrant_url is not None and qdrant_url.strip():
        await set_encrypted_setting(db, "qdrant_url", qdrant_url.strip())
    if reranker_url is not None and reranker_url.strip():
        await set_encrypted_setting(db, "reranker_url", reranker_url.strip())
    if reranker_enabled is not None:
        await set_encrypted_setting(db, "reranker_enabled", reranker_enabled)
    if embedding_model is not None and embedding_model.strip():
        await set_encrypted_setting(db, "embedding_model", embedding_model.strip())
    if embedding_dimensions is not None:
        await set_encrypted_setting(
            db, "embedding_dimensions", max(64, min(int(embedding_dimensions), 8192))
        )
    if cookie_secure is not None:
        await set_encrypted_setting(db, "cookie_secure", cookie_secure)
    if session_idle_hours is not None:
        await set_encrypted_setting(
            db, "session_idle_hours", max(1, min(int(session_idle_hours), 720))
        )
    if session_max_days is not None:
        await set_encrypted_setting(db, "session_max_days", max(1, min(int(session_max_days), 365)))
    if enable_doc_convert is not None:
        await set_encrypted_setting(db, "enable_doc_convert", enable_doc_convert)
    if crawler_allow_private_urls is not None:
        await set_encrypted_setting(db, "crawler_allow_private_urls", crawler_allow_private_urls)
