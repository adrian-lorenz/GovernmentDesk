# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""LLM-Provider (Chat-Streaming & Live-Modellabruf):
Ollama (lokal & Cloud), Mistral Cloud, Privatemode.ai, TrustedTokens,
Melious AI, STACKIT AI Model Serving, Hetzner AI Inference sowie
benutzerdefinierte OpenAI-kompatible Endpunkte."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import ollama

from govdesk.core.app_settings import RuntimeConfig
from govdesk.core.http import get_http_client
from govdesk.rag.llm_providers import (
    DEFAULT_PROVIDER_ID,
    LLM_PROVIDER_SPECS,
    LLMProviderConfig,
    LLMProviderSpec,
    all_provider_specs,
    get_provider_spec,
    is_known_provider,
    is_local_url,
    normalize_ollama_base_url,
    normalize_openai_base_url,
    normalize_provider_id,
    validate_http_url,
)

__all__ = [
    "DEFAULT_PROVIDER_ID",
    "LLM_PROVIDER_SPECS",
    "LLMModelInfo",
    "LLMProvider",
    "LLMProviderConfig",
    "LLMProviderSpec",
    "ModelRetrievalResult",
    "OllamaLLMProvider",
    "OpenAICompatProvider",
    "all_provider_specs",
    "build_llm_provider",
    "get_provider_spec",
    "is_known_provider",
    "llm_provider_from_config",
    "normalize_provider_id",
    "retrieve_models",
]

_MODEL_LIST_TIMEOUT = 15.0


@dataclass(frozen=True)
class LLMModelInfo:
    """Ein vom LLM-Provider abgerufenes Modell inkl. optionaler Metadaten."""

    id: str
    owned_by: str | None = None
    context_length: int | None = None
    parameter_size: str | None = None

    @property
    def display_label(self) -> str:
        extras: list[str] = []
        if self.parameter_size:
            extras.append(self.parameter_size)
        if self.context_length and self.context_length > 0:
            if self.context_length >= 1000:
                extras.append(f"{self.context_length // 1000}k Kontext")
            else:
                extras.append(f"{self.context_length} Kontext")
        if extras:
            return f"{self.id} ({', '.join(extras)})"
        return self.id


@dataclass(frozen=True)
class ModelRetrievalResult:
    """Ergebnis eines Live-Modellabrufs (Verbindungstest + verfügbare Modelle)."""

    ok: bool
    models: list[LLMModelInfo]
    detail: str
    error: str | None = None

    @property
    def model_ids(self) -> list[str]:
        return [m.id for m in self.models]


class LLMProvider(Protocol):
    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]: ...

    async def complete(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.2,
    ) -> str: ...

    async def list_models(self) -> list[str]: ...

    async def list_model_infos(self) -> list[LLMModelInfo]: ...


def _format_ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bereitet Nachrichten inkl. optionaler Base64-Bilder für die native Ollama-API auf."""
    formatted: list[dict[str, Any]] = []
    for msg in messages:
        entry: dict[str, Any] = {
            "role": str(msg.get("role") or "user"),
            "content": str(msg.get("content") or ""),
        }
        raw_images = msg.get("images")
        if isinstance(raw_images, list) and raw_images:
            b64_list = [
                str(img["data_b64"]) if isinstance(img, dict) and img.get("data_b64") else str(img)
                for img in raw_images
                if img
            ]
            if b64_list:
                entry["images"] = b64_list
        formatted.append(entry)
    return formatted


def _format_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bereitet Nachrichten inkl. optionaler Bilder (OpenAI Vision image_url) auf."""
    formatted: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        text = str(msg.get("content") or "")
        raw_images = msg.get("images")
        if isinstance(raw_images, list) and raw_images:
            parts: list[dict[str, Any]] = []
            if text:
                parts.append({"type": "text", "text": text})
            for img in raw_images:
                if isinstance(img, dict):
                    mime = str(img.get("mime_type") or "image/png")
                    b64 = str(img.get("data_b64") or "")
                else:
                    mime = "image/png"
                    b64 = str(img or "")
                if b64:
                    parts.append(
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
                    )
            if parts:
                formatted.append({"role": role, "content": parts})
                continue
        formatted.append({"role": role, "content": text})
    return formatted


class OllamaLLMProvider:
    """Provider für lokale Ollama-Instanzen und Ollama Cloud (native Ollama-API)."""

    def __init__(self, base_url: str, api_key: str | None = None) -> None:
        self._base = normalize_ollama_base_url(base_url)
        cleaned_key = api_key.strip() if api_key else None
        self._headers = {"Authorization": f"Bearer {cleaned_key}"} if cleaned_key else {}
        self._client = ollama.AsyncClient(
            host=self._base,
            headers=self._headers or None,
        )

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        stream = await self._client.chat(
            model=model,
            messages=_format_ollama_messages(messages),
            stream=True,
            options={"temperature": temperature},
        )
        async for part in stream:
            content = part.message.content
            if content:
                yield content

    async def complete(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.2,
    ) -> str:
        """Einmalige (nicht gestreamte) Antwort — z. B. für Profil-Generierung."""
        response = await self._client.chat(
            model=model,
            messages=_format_ollama_messages(messages),
            stream=False,
            options={"temperature": temperature},
        )
        return response.message.content or ""

    async def list_model_infos(self) -> list[LLMModelInfo]:
        """Ruft verfügbare Modelle über ``GET /api/tags`` ab (lokal und Ollama Cloud)."""
        headers = {"Accept": "application/json", **self._headers}
        client = get_http_client()
        response = await client.get(
            f"{self._base}/api/tags", headers=headers, timeout=_MODEL_LIST_TIMEOUT
        )
        response.raise_for_status()
        payload = response.json()

        raw_models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            raw_models = []

        seen: dict[str, LLMModelInfo] = {}
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("model") or item.get("name") or "").strip()
            if not model_id or model_id in seen:
                continue
            raw_details = item.get("details")
            details = raw_details if isinstance(raw_details, dict) else {}
            param_size = str(details.get("parameter_size") or "").strip() or None
            family = str(details.get("family") or "").strip() or None
            seen[model_id] = LLMModelInfo(
                id=model_id,
                owned_by=family,
                parameter_size=param_size,
            )
        return sorted(seen.values(), key=lambda m: m.id.lower())

    async def list_models(self) -> list[str]:
        return [m.id for m in await self.list_model_infos()]

    async def version(self) -> str:
        """Verbindungstest — ruft Modelle ab, wirft bei Nichterreichbarkeit."""
        await self.list_model_infos()
        return "ok"

    async def pull_stream(self, model: str) -> AsyncIterator[tuple[str, int, int]]:
        """Modell-Pull mit Fortschritt: liefert (status, completed, total)."""
        stream = await self._client.pull(model=model, stream=True)
        async for part in stream:
            yield (part.status or "", part.completed or 0, part.total or 0)


def _extract_model_items(payload: Any) -> list[dict[str, Any]]:
    """Extrahiert Modell-Einträge tolerant aus verschiedenen OpenAI-kompatiblen Antworten."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "models"):
            entries = payload.get(key)
            if isinstance(entries, list):
                return [item for item in entries if isinstance(item, dict)]
    return []


def _to_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


class OpenAICompatProvider:
    """Provider für OpenAI-kompatible Endpunkte (Mistral Cloud, Privatemode.ai,
    TrustedTokens, Melious AI, STACKIT, Hetzner, vLLM/Teuken, …).

    ``base_url`` sollte den API-Stamm inkl. Version enthalten,
    z. B. ``https://api.mistral.ai/v1`` oder ``https://inference.hetzner.com/v1``.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        *,
        filter_chat_models: bool = False,
    ) -> None:
        self._base = normalize_openai_base_url(base_url)
        cleaned_key = api_key.strip() if api_key else None
        self._headers = {"Authorization": f"Bearer {cleaned_key}"} if cleaned_key else {}
        self._timeout = timeout
        self._filter_chat_models = filter_chat_models

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        payload = {
            "model": model,
            "messages": _format_openai_messages(messages),
            "temperature": temperature,
            "stream": True,
        }
        client = get_http_client()
        async with client.stream(
            "POST",
            f"{self._base}/chat/completions",
            json=payload,
            headers=self._headers,
            timeout=self._timeout,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                choices = obj.get("choices") or []
                if choices:
                    content = (choices[0].get("delta") or {}).get("content")
                    if content:
                        yield content

    async def complete(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.2,
    ) -> str:
        payload = {
            "model": model,
            "messages": _format_openai_messages(messages),
            "temperature": temperature,
            "stream": False,
        }
        client = get_http_client()
        response = await client.post(
            f"{self._base}/chat/completions",
            json=payload,
            headers=self._headers,
            timeout=self._timeout,
        )
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices") or [{}]
        return (choices[0].get("message") or {}).get("content") or ""

    async def list_model_infos(self) -> list[LLMModelInfo]:
        """Ruft verfügbare Modelle über ``GET {base_url}/models`` ab."""
        headers = {"Accept": "application/json", **self._headers}
        client = get_http_client()
        response = await client.get(
            f"{self._base}/models", headers=headers, timeout=_MODEL_LIST_TIMEOUT
        )
        response.raise_for_status()
        payload = response.json()

        items = _extract_model_items(payload)
        all_models: dict[str, LLMModelInfo] = {}
        chat_models: dict[str, LLMModelInfo] = {}

        for item in items:
            model_id = str(item.get("id") or item.get("name") or "").strip()
            if not model_id or model_id in all_models:
                continue
            owned_by = str(item.get("owned_by") or "").strip() or None
            context_length = _to_int(item.get("max_context_length")) or _to_int(
                item.get("context_length")
            )
            info = LLMModelInfo(
                id=model_id,
                owned_by=owned_by,
                context_length=context_length,
            )
            all_models[model_id] = info

            if self._filter_chat_models:
                capabilities = item.get("capabilities")
                if isinstance(capabilities, dict) and capabilities.get("completion_chat") is False:
                    continue
            chat_models[model_id] = info

        selected = chat_models if (self._filter_chat_models and chat_models) else all_models
        return sorted(selected.values(), key=lambda m: m.id.lower())

    async def list_models(self) -> list[str]:
        return [m.id for m in await self.list_model_infos()]

    async def version(self) -> str:
        """Verbindungstest — listet Modelle, wirft bei Nichterreichbarkeit."""
        await self.list_model_infos()
        return "ok"


def build_llm_provider(
    provider_id: str,
    base_url: str,
    api_key: str | None = None,
) -> LLMProvider:
    """Instanziiert den passenden LLM-Provider für eine registrierte Schnittstelle."""
    spec = get_provider_spec(provider_id)
    effective_url = base_url.strip() or spec.default_base_url
    if spec.protocol == "ollama":
        return OllamaLLMProvider(effective_url, api_key)
    return OpenAICompatProvider(
        effective_url,
        api_key,
        filter_chat_models=spec.filter_chat_models,
    )


def _format_http_error(exc: httpx.HTTPStatusError) -> str:
    code = exc.response.status_code
    if code in {401, 403}:
        return f"Authentifizierung fehlgeschlagen (HTTP {code}) — bitte API-Schlüssel prüfen."
    if code == 404:
        return "Modell-Endpunkt nicht gefunden (HTTP 404) — bitte Endpunkt-URL prüfen."
    snippet = exc.response.text.strip().replace("\n", " ")[:140]
    return f"HTTP-Fehler {code}" + (f": {snippet}" if snippet else "")


async def retrieve_models(
    provider_id: str,
    base_url: str | None = None,
    api_key: str | None = None,
) -> ModelRetrievalResult:
    """Verbindungstest + Live-Modellabruf für jede registrierte LLM-Schnittstelle."""
    spec = get_provider_spec(provider_id)
    raw_url = (base_url or "").strip() or spec.default_base_url
    try:
        effective_url = validate_http_url(raw_url)
    except ValueError as exc:
        return ModelRetrievalResult(ok=False, models=[], detail=str(exc), error="invalid_url")

    cleaned_key = (api_key or "").strip() or None
    if spec.api_key_required and not cleaned_key and not is_local_url(effective_url):
        return ModelRetrievalResult(
            ok=False,
            models=[],
            detail=f"API-Schlüssel erforderlich ({spec.name}).",
            error="missing_api_key",
        )

    provider = build_llm_provider(spec.id, effective_url, cleaned_key)
    try:
        models = await provider.list_model_infos()
    except httpx.HTTPStatusError as exc:
        return ModelRetrievalResult(
            ok=False,
            models=[],
            detail=_format_http_error(exc),
            error=f"http_{exc.response.status_code}",
        )
    except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
        return ModelRetrievalResult(
            ok=False,
            models=[],
            detail=f"Endpunkt nicht erreichbar oder Zeitüberschreitung ({type(exc).__name__}).",
            error="network",
        )
    except Exception as exc:
        return ModelRetrievalResult(
            ok=False,
            models=[],
            detail=f"Modellabruf fehlgeschlagen: {str(exc)[:180]}",
            error="unexpected",
        )

    if not models:
        return ModelRetrievalResult(
            ok=True,
            models=[],
            detail=f"Verbunden ({spec.name}) — keine Modelle vom Endpunkt gemeldet.",
        )

    return ModelRetrievalResult(
        ok=True,
        models=models,
        detail=f"Verbunden ({spec.name}) — {len(models)} Modell(e) abgerufen.",
    )


def llm_provider_from_config(cfg: RuntimeConfig) -> LLMProvider:
    """Aktiver Chat-Provider gemäß Laufzeitkonfiguration."""
    active = cfg.active_llm_config()
    return build_llm_provider(active.provider_id, active.base_url, active.api_key)
