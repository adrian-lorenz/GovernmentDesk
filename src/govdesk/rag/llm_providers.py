# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Zentrale Registry aller unterstützten LLM-Schnittstellen (Provider).

Alle registrierten Schnittstellen unterstützen Live-Modellabruf (Model Retrieval),
entweder über die native Ollama-API (``GET /api/tags``) oder über die
OpenAI-kompatible Modell-API (``GET /models`` bzw. ``GET /v1/models``).
"""

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

DEFAULT_PROVIDER_ID = "ollama"


@dataclass(frozen=True)
class LLMProviderSpec:
    """Deklarative Beschreibung einer unterstützten LLM-Schnittstelle."""

    id: str
    name: str
    protocol: Literal["ollama", "openai"]
    default_base_url: str
    description: str
    region_badge: str
    website_url: str
    api_key_required: bool
    api_key_label: str = "API-Schlüssel"
    base_url_placeholder: str = ""
    base_url_hint: str = ""
    models_endpoint_hint: str = "GET /v1/models"
    filter_chat_models: bool = False


@dataclass(frozen=True)
class LLMProviderConfig:
    """Aufgelöste Konfiguration einer einzelnen LLM-Schnittstelle."""

    provider_id: str
    base_url: str
    api_key: str | None
    model: str | None

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key and self.api_key.strip())


LLM_PROVIDER_SPECS: tuple[LLMProviderSpec, ...] = (
    LLMProviderSpec(
        id="ollama",
        name="Ollama (lokal)",
        protocol="ollama",
        default_base_url="http://localhost:11434",
        description="Lokale Ollama-Instanz im eigenen Netz (On-Premises).",
        region_badge="Lokal / On-Premises",
        website_url="https://ollama.com",
        api_key_required=False,
        api_key_label="API-Schlüssel (optional)",
        base_url_placeholder="http://192.168.1.10:11434",
        base_url_hint=(
            "Adresse Ihrer lokalen Ollama-Instanz. Modelle werden live über /api/tags abgerufen."
        ),
        models_endpoint_hint="GET /api/tags",
    ),
    LLMProviderSpec(
        id="ollama_cloud",
        name="Ollama Cloud",
        protocol="ollama",
        default_base_url="https://ollama.com",
        description="Gehostete Modelle direkt über die Ollama Cloud API.",
        region_badge="Cloud",
        website_url="https://ollama.com",
        api_key_required=True,
        api_key_label="Ollama Cloud API-Schlüssel",
        base_url_placeholder="https://ollama.com",
        base_url_hint=(
            "Standard-Endpunkt https://ollama.com. "
            "Modelle werden über /api/tags mit Bearer-Token abgerufen."
        ),
        models_endpoint_hint="GET /api/tags",
    ),
    LLMProviderSpec(
        id="mistral",
        name="Mistral Cloud",
        protocol="openai",
        default_base_url="https://api.mistral.ai/v1",
        description="Mistral AI Cloud-API (La Plateforme) — europäische Sprachmodelle.",
        region_badge="EU / Frankreich",
        website_url="https://mistral.ai",
        api_key_required=True,
        api_key_label="Mistral API-Schlüssel",
        base_url_placeholder="https://api.mistral.ai/v1",
        base_url_hint=(
            "OpenAI-kompatibler Endpunkt von Mistral AI. "
            "Chat-Modelle werden live über /v1/models geladen."
        ),
        models_endpoint_hint="GET /v1/models",
        filter_chat_models=True,
    ),
    LLMProviderSpec(
        id="privatemode",
        name="Privatemode.ai",
        protocol="openai",
        default_base_url="https://proxyless-api.privatemode.ai/v1",
        description="Vertrauliche KI-Inferenz mit Confidential Computing (privatemode.ai).",
        region_badge="Confidential AI",
        website_url="https://privatemode.ai",
        api_key_required=True,
        api_key_label="Privatemode API-Schlüssel",
        base_url_placeholder="https://proxyless-api.privatemode.ai/v1",
        base_url_hint=(
            "Proxyless-API oder lokaler Privatemode-Proxy (z. B. http://localhost:8080/v1). "
            "Modelle werden über /v1/models abgerufen."
        ),
        models_endpoint_hint="GET /v1/models",
    ),
    LLMProviderSpec(
        id="trustedtokens",
        name="TrustedTokens",
        protocol="openai",
        default_base_url="https://api.trustedtokens.eu/v1",
        description="Souveränes europäisches Multi-Modell-Gateway (trustedtokens.eu).",
        region_badge="EU / Deutschland",
        website_url="https://trustedtokens.eu",
        api_key_required=True,
        api_key_label="TrustedTokens API-Schlüssel",
        base_url_placeholder="https://api.trustedtokens.eu/v1",
        base_url_hint=(
            "OpenAI-kompatibles Gateway von trustedtokens.eu. "
            "Modelle werden live über /v1/models abgerufen."
        ),
        models_endpoint_hint="GET /v1/models",
    ),
    LLMProviderSpec(
        id="melious",
        name="Melious AI",
        protocol="openai",
        default_base_url="https://api.melious.ai/v1",
        description="Europäische Open-Weight-Inferenzplattform aus Deutschland (melious.ai).",
        region_badge="EU / Deutschland",
        website_url="https://melious.ai/de",
        api_key_required=True,
        api_key_label="Melious API-Schlüssel",
        base_url_placeholder="https://api.melious.ai/v1",
        base_url_hint=(
            "OpenAI-kompatible API von melious.ai. "
            "Verfügbare Modelle werden über /v1/models abgerufen."
        ),
        models_endpoint_hint="GET /v1/models",
    ),
    LLMProviderSpec(
        id="stackit",
        name="STACKIT AI Model Serving",
        protocol="openai",
        default_base_url="https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1",
        description="Datensouveränes AI Model Serving von STACKIT in deutschen Rechenzentren.",
        region_badge="Deutschland",
        website_url="https://www.stackit.de",
        api_key_required=True,
        api_key_label="STACKIT Auth-Token",
        base_url_placeholder="https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1",
        base_url_hint=(
            "STACKIT AI Model Serving Endpunkt (Region bei Bedarf anpassbar). "
            "Modelle über /v1/models."
        ),
        models_endpoint_hint="GET /v1/models",
    ),
    LLMProviderSpec(
        id="hetzner",
        name="Hetzner AI Inference",
        protocol="openai",
        default_base_url="https://inference.hetzner.com/v1",
        description="Hetzner AI Inference API mit Open-Weight-Modellen in EU-Rechenzentren.",
        region_badge="EU / DE & FI",
        website_url="https://www.hetzner.com",
        api_key_required=True,
        api_key_label="Hetzner Inference-Token",
        base_url_placeholder="https://inference.hetzner.com/v1",
        base_url_hint=(
            "OpenAI-kompatible Inference-API von Hetzner (oder eigener GPU-Server). "
            "Modelle über /v1/models."
        ),
        models_endpoint_hint="GET /v1/models",
    ),
    LLMProviderSpec(
        id="openai",
        name="Benutzerdefiniert (OpenAI-kompatibel)",
        protocol="openai",
        default_base_url="",
        description=(
            "Beliebiger OpenAI-kompatibler Endpunkt (z. B. vLLM, Teuken, LiteLLM, eigener Proxy)."
        ),
        region_badge="Benutzerdefiniert",
        website_url="",
        api_key_required=False,
        api_key_label="API-Schlüssel (optional)",
        base_url_placeholder="https://llm.example.de/v1",
        base_url_hint=(
            "Basis-URL inkl. API-Version (z. B. /v1). Modelle werden über /models abgerufen."
        ),
        models_endpoint_hint="GET /models",
    ),
)

_SPECS_BY_ID: dict[str, LLMProviderSpec] = {spec.id: spec for spec in LLM_PROVIDER_SPECS}


def all_provider_specs() -> tuple[LLMProviderSpec, ...]:
    """Alle registrierten LLM-Schnittstellen in Anzeige-Reihenfolge."""
    return LLM_PROVIDER_SPECS


def is_known_provider(provider_id: str | None) -> bool:
    return bool(provider_id and provider_id in _SPECS_BY_ID)


def normalize_provider_id(provider_id: str | None) -> str:
    """Validiert eine Provider-ID und fällt bei unbekannten Werten auf Ollama zurück."""
    if provider_id:
        cleaned = provider_id.strip().lower()
        if cleaned in _SPECS_BY_ID:
            return cleaned
    return DEFAULT_PROVIDER_ID


def get_provider_spec(provider_id: str | None) -> LLMProviderSpec:
    return _SPECS_BY_ID[normalize_provider_id(provider_id)]


def validate_http_url(url: str) -> str:
    """Prüft, ob eine Endpunkt-URL ein gültiges http(s)-Schema und einen Host besitzt."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("Keine Endpunkt-URL angegeben.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Endpunkt-URL muss mit http:// oder https:// beginnen.")
    return cleaned


def normalize_ollama_base_url(base_url: str) -> str:
    """Normalisiert Ollama-URLs (entfernt versehentliche /api-, /api/tags- oder /v1-Suffixe)."""
    cleaned = base_url.strip().rstrip("/")
    for suffix in ("/api/tags", "/api/chat", "/api/generate", "/api", "/v1/models", "/v1"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    return cleaned


def normalize_openai_base_url(base_url: str) -> str:
    """Normalisiert OpenAI-kompatible Basis-URLs (entfernt Endpunkt-Pfade wie /models)."""
    cleaned = base_url.strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    return cleaned


def is_local_url(url: str) -> bool:
    """Erkennt lokale Adressen (z. B. lokaler Privatemode-Proxy ohne Remote-Auth)."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "http" or host in {"localhost", "127.0.0.1", "::1"}
