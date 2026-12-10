# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Unit-Tests für LLM-Schnittstellen, Provider-Registry und Live-Modellabruf."""

import httpx
import pytest
import respx

from govdesk.core.app_settings import build_runtime_config
from govdesk.core.config import Settings
from govdesk.core.secrets import seal
from govdesk.rag.llm import (
    LLMModelInfo,
    ModelRetrievalResult,
    OllamaLLMProvider,
    OpenAICompatProvider,
    all_provider_specs,
    get_provider_spec,
    llm_provider_from_config,
    normalize_provider_id,
    retrieve_models,
)
from govdesk.rag.llm_providers import (
    normalize_ollama_base_url,
    normalize_openai_base_url,
    validate_http_url,
)
from govdesk.web.deps import templates

EXPECTED_PROVIDERS = {
    "ollama": ("ollama", "http://localhost:11434"),
    "ollama_cloud": ("ollama", "https://ollama.com"),
    "mistral": ("openai", "https://api.mistral.ai/v1"),
    "privatemode": ("openai", "https://proxyless-api.privatemode.ai/v1"),
    "trustedtokens": ("openai", "https://api.trustedtokens.eu/v1"),
    "melious": ("openai", "https://api.melious.ai/v1"),
    "stackit": ("openai", "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"),
    "hetzner": ("openai", "https://inference.hetzner.com/v1"),
    "openai": ("openai", ""),
}


def test_registry_enthaelt_alle_geforderten_schnittstellen():
    specs = {spec.id: spec for spec in all_provider_specs()}
    assert set(EXPECTED_PROVIDERS).issubset(specs)
    for pid, (protocol, default_url) in EXPECTED_PROVIDERS.items():
        spec = get_provider_spec(pid)
        assert spec.protocol == protocol
        assert spec.default_base_url == default_url
        assert spec.models_endpoint_hint

    assert normalize_provider_id("MISTRAL") == "mistral"
    assert normalize_provider_id("unbekannt") == "ollama"
    assert normalize_provider_id(None) == "ollama"


def test_url_normalisierung_und_validierung():
    assert normalize_ollama_base_url("https://ollama.com/") == "https://ollama.com"
    assert normalize_ollama_base_url("https://ollama.com/api") == "https://ollama.com"
    assert normalize_ollama_base_url("https://ollama.com/api/tags") == "https://ollama.com"
    assert normalize_ollama_base_url("http://localhost:11434/v1") == "http://localhost:11434"

    assert normalize_openai_base_url("https://api.mistral.ai/v1/") == "https://api.mistral.ai/v1"
    assert (
        normalize_openai_base_url("https://api.mistral.ai/v1/models") == "https://api.mistral.ai/v1"
    )
    assert (
        normalize_openai_base_url("https://inference.hetzner.com/v1/chat/completions")
        == "https://inference.hetzner.com/v1"
    )

    assert validate_http_url("https://api.melious.ai/v1") == "https://api.melious.ai/v1"
    with pytest.raises(ValueError):
        validate_http_url("")
    with pytest.raises(ValueError):
        validate_http_url("file:///etc/passwd")
    with pytest.raises(ValueError):
        validate_http_url("ftp://example.de/v1")


@respx.mock
async def test_retrieve_models_ollama_lokal_und_cloud():
    local_route = respx.get("http://192.168.1.10:11434/api/tags").mock(
        return_value=httpx.Response(
            200,
            json={
                "models": [
                    {
                        "model": "gemma3:12b",
                        "details": {"parameter_size": "12B", "family": "gemma3"},
                    },
                    {"name": "qwen3:8b"},
                ]
            },
        )
    )
    res_local = await retrieve_models("ollama", "http://192.168.1.10:11434/api")
    assert local_route.called
    assert res_local.ok is True
    assert res_local.model_ids == ["gemma3:12b", "qwen3:8b"]
    assert "12B" in res_local.models[0].display_label

    cloud_route = respx.get("https://ollama.com/api/tags").mock(
        return_value=httpx.Response(
            200,
            json={"models": [{"model": "gpt-oss:120b"}, {"model": "gemma4:31b"}]},
        )
    )
    res_cloud = await retrieve_models("ollama_cloud", "https://ollama.com/api", "ollama-secret")
    assert cloud_route.called
    assert cloud_route.calls[0].request.headers["Authorization"] == "Bearer ollama-secret"
    assert res_cloud.ok is True
    assert res_cloud.model_ids == ["gemma4:31b", "gpt-oss:120b"]


@respx.mock
async def test_retrieve_models_mistral_filtert_chat_modelle():
    route = respx.get("https://api.mistral.ai/v1/models").mock(
        return_value=httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "mistral-large-latest",
                        "owned_by": "mistral",
                        "max_context_length": 128000,
                        "capabilities": {"completion_chat": True},
                    },
                    {
                        "id": "mistral-embed",
                        "owned_by": "mistral",
                        "capabilities": {"completion_chat": False},
                    },
                    {
                        "id": "mistral-small-latest",
                        "owned_by": "mistral",
                        "capabilities": {"completion_chat": True},
                    },
                ],
            },
        )
    )
    result = await retrieve_models("mistral", api_key="msk-test")
    assert route.called
    assert route.calls[0].request.headers["Authorization"] == "Bearer msk-test"
    assert result.ok is True
    assert result.model_ids == ["mistral-large-latest", "mistral-small-latest"]
    assert "128k Kontext" in result.models[0].display_label


@respx.mock
@pytest.mark.parametrize(
    ("provider_id", "expected_url", "returned_models"),
    [
        (
            "privatemode",
            "https://proxyless-api.privatemode.ai/v1/models",
            ["gemma-3-27b", "qwen3-32b"],
        ),
        (
            "trustedtokens",
            "https://api.trustedtokens.eu/v1/models",
            ["tng/eu/llama-3.3-70b", "tng/eu/mistral-large"],
        ),
        (
            "melious",
            "https://api.melious.ai/v1/models",
            ["deepseek-r1", "qwen3-32b"],
        ),
        (
            "stackit",
            "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1/models",
            ["neuralmagic/Meta-Llama-3.1-70B-Instruct-FP8"],
        ),
        (
            "hetzner",
            "https://inference.hetzner.com/v1/models",
            ["zai-org/GLM-5.3-Flash", "Qwen/Qwen3-32B"],
        ),
    ],
)
async def test_retrieve_models_alle_europaeischen_cloud_provider(
    provider_id: str, expected_url: str, returned_models: list[str]
):
    route = respx.get(expected_url).mock(
        return_value=httpx.Response(
            200,
            json={"object": "list", "data": [{"id": mid} for mid in returned_models]},
        )
    )
    result = await retrieve_models(provider_id, api_key="secret-token")
    assert route.called
    assert route.calls[0].request.headers["Authorization"] == "Bearer secret-token"
    assert result.ok is True
    assert result.model_ids == sorted(returned_models, key=str.lower)


@respx.mock
async def test_privatemode_lokaler_proxy_ohne_api_key():
    route = respx.get("http://localhost:8080/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "gemma-3-27b"}]})
    )
    result = await retrieve_models("privatemode", base_url="http://localhost:8080/v1", api_key=None)
    assert route.called
    assert result.ok is True
    assert result.model_ids == ["gemma-3-27b"]


@respx.mock
async def test_retrieve_models_fehlerbehandlung():
    # Fehlender Pflicht-API-Key bei Remote-Provider
    missing_key = await retrieve_models("hetzner", api_key="")
    assert missing_key.ok is False
    assert missing_key.error == "missing_api_key"

    # Fehlende URL bei Custom OpenAI
    missing_url = await retrieve_models("openai", base_url="")
    assert missing_url.ok is False
    assert missing_url.error == "invalid_url"

    # HTTP 401
    respx.get("https://api.melious.ai/v1/models").mock(
        return_value=httpx.Response(401, text="Unauthorized")
    )
    auth_err = await retrieve_models("melious", api_key="falsch")
    assert auth_err.ok is False
    assert auth_err.error == "http_401"
    assert "401" in auth_err.detail

    # HTTP 404
    respx.get("https://api.trustedtokens.eu/v1/models").mock(
        return_value=httpx.Response(404, text="Not Found")
    )
    not_found = await retrieve_models("trustedtokens", api_key="key")
    assert not_found.ok is False
    assert not_found.error == "http_404"

    # Netzwerkfehler
    respx.get("https://inference.hetzner.com/v1/models").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    net_err = await retrieve_models("hetzner", api_key="key")
    assert net_err.ok is False
    assert net_err.error == "network"


@respx.mock
async def test_openai_compat_chat_complete_und_stream():
    respx.post("https://inference.hetzner.com/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Hallo aus der EU!"}}]},
            ),
            httpx.Response(
                200,
                content=(
                    b'data: {"choices":[{"delta":{"content":"Hallo "}}]}\n\n'
                    b'data: {"choices":[{"delta":{"content":"Welt"}}]}\n\n'
                    b"data: [DONE]\n\n"
                ),
            ),
        ]
    )
    provider = OpenAICompatProvider("https://inference.hetzner.com/v1", "hetzner-key")
    reply = await provider.complete(
        [{"role": "user", "content": "Hi"}], model="zai-org/GLM-5.3-Flash"
    )
    assert reply == "Hallo aus der EU!"

    chunks = [
        tok
        async for tok in provider.stream_chat(
            [{"role": "user", "content": "Hi"}], model="zai-org/GLM-5.3-Flash"
        )
    ]
    assert "".join(chunks) == "Hallo Welt"


def test_runtime_config_abwaertskompatibel_und_verschluesselt():
    env = Settings(
        ollama_base_url="http://ollama-env:11434",
        default_llm_model="gemma3:4b",
    )

    # 1. Legacy-Konfiguration (OpenAI-kompatibel mit Klartext-Schlüssel)
    legacy_cfg = build_runtime_config(
        {
            "llm_provider": "openai",
            "openai_base_url": "https://vllm.intern.de/v1",
            "openai_api_key": "legacy-plain-key",
            "openai_model": "teuken-7b",
        },
        env=env,
    )
    assert legacy_cfg.llm_provider == "openai"
    assert legacy_cfg.chat_model == "teuken-7b"
    assert legacy_cfg.active_llm_config().api_key == "legacy-plain-key"
    assert isinstance(llm_provider_from_config(legacy_cfg), OpenAICompatProvider)

    # 2. Mehrere Provider parallel mit verschlüsselten API-Keys
    multi_cfg = build_runtime_config(
        {
            "llm_provider": "stackit",
            "llm_providers": {
                "mistral": {
                    "base_url": "https://api.mistral.ai/v1",
                    "api_key": seal("mistral-geheim"),
                    "model": "mistral-large-latest",
                },
                "stackit": {
                    "base_url": "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1",
                    "api_key": seal("stackit-geheim"),
                    "model": "llama-3.3-70b",
                },
                "ollama_cloud": {
                    "base_url": "https://ollama.com",
                    "api_key": seal("ollama-cloud-geheim"),
                    "model": "gemma4:31b",
                },
            },
        },
        env=env,
    )
    assert multi_cfg.llm_provider == "stackit"
    assert multi_cfg.active_provider_spec.name == "STACKIT AI Model Serving"
    assert multi_cfg.chat_model == "llama-3.3-70b"
    assert multi_cfg.provider_config("stackit").api_key == "stackit-geheim"
    assert multi_cfg.provider_config("mistral").api_key == "mistral-geheim"
    assert multi_cfg.provider_config("ollama_cloud").api_key == "ollama-cloud-geheim"
    assert multi_cfg.ollama_base_url == "http://ollama-env:11434"
    assert isinstance(llm_provider_from_config(multi_cfg), OpenAICompatProvider)

    # Ollama Cloud nutzt nativen OllamaLLMProvider
    ollama_cloud_cfg = build_runtime_config(
        {
            "llm_provider": "ollama_cloud",
            "llm_providers": {
                "ollama_cloud": {
                    "base_url": "https://ollama.com",
                    "api_key": seal("ollama-cloud-geheim"),
                    "model": "gemma4:31b",
                }
            },
        },
        env=env,
    )
    assert isinstance(llm_provider_from_config(ollama_cloud_cfg), OllamaLLMProvider)
    assert ollama_cloud_cfg.chat_model == "gemma4:31b"


def test_ki_templates_rendern_und_leaken_keine_api_keys():
    secret = "super-geheimer-api-schluessel-12345"
    cfg = build_runtime_config(
        {
            "llm_provider": "melious",
            "ollama_api_key": seal("ollama-geheim-999"),
            "llm_providers": {
                "melious": {
                    "base_url": "https://api.melious.ai/v1",
                    "api_key": seal(secret),
                    "model": "qwen3-32b",
                }
            },
        },
        env=Settings(),
    )
    spec = get_provider_spec("melious")
    pcfg = cfg.provider_config("melious")
    models = [LLMModelInfo(id=f"model-{i}") for i in range(12)]
    retrieval = ModelRetrievalResult(
        ok=True,
        models=models,
        detail="Verbunden (Melious AI) — 12 Modell(e) abgerufen.",
    )

    panel_html = templates.env.get_template("admin/settings/_llm_provider_panel.html").render(
        spec=spec,
        pcfg=pcfg,
        retrieval=retrieval,
        models=models,
        selected_model="qwen3-32b",
    )
    assert "https://api.melious.ai/v1" in panel_html
    assert "Schlüssel gespeichert" in panel_html
    assert "data-gd-model-filter" in panel_html
    assert "model-0" in panel_html
    assert secret not in panel_html
