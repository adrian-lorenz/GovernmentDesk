# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Unit-Tests für verschlüsselte DB-Konfiguration (app_settings) und Wizard-Templates."""

import pytest

from govdesk.auth.oidc import oidc_client
from govdesk.core.app_settings import build_runtime_config
from govdesk.core.config import Settings
from govdesk.core.secrets import is_sealed, seal, seal_value, unseal_value
from govdesk.documents.parsers.base import UnsupportedFormatError
from govdesk.documents.parsers.registry import parser_for
from govdesk.rag.llm import all_provider_specs, get_provider_spec
from govdesk.web.deps import templates


def test_seal_value_und_unseal_value_alle_datentypen():
    for sample in (
        "https://qdrant.intern:6333",
        True,
        False,
        1024,
        {"mistral": {"base_url": "https://api.mistral.ai/v1", "api_key": seal("geheim")}},
        ["a", "b"],
    ):
        sealed = seal_value(sample)
        assert is_sealed(sealed)
        assert sealed != sample
        assert unseal_value(sealed) == sample

    assert seal_value(None) is None
    assert unseal_value("klartext-altbestand") == "klartext-altbestand"
    assert unseal_value(42) == 42


def test_build_runtime_config_entschluesselt_alle_env_werte_aus_db():
    env = Settings(
        qdrant_url="http://env-qdrant:6333",
        reranker_url="http://env-reranker:8081",
        ollama_base_url="http://env-ollama:11434",
        embedding_model="bge-m3",
        embedding_dimensions=1024,
        cookie_secure=True,
        session_idle_hours=8,
        session_max_days=7,
        oidc_enabled=False,
        local_login_enabled=True,
        enable_doc_convert=False,
    )

    stored = {
        "qdrant_url": seal_value("http://db-qdrant:6333"),
        "reranker_url": seal_value("http://db-reranker:80"),
        "reranker_enabled": seal_value(False),
        "ollama_base_url": seal_value("http://db-ollama:11434"),
        "ollama_api_key": seal_value("ollama-token"),
        "embedding_model": seal_value("nomic-embed-text"),
        "embedding_dimensions": seal_value(768),
        "cookie_secure": seal_value(False),
        "session_idle_hours": seal_value(12),
        "session_max_days": seal_value(30),
        "oidc_enabled": seal_value(True),
        "oidc_issuer": seal_value("https://keycloak.behoerde.de/realms/govdesk"),
        "oidc_client_id": seal_value("govdesk-prod"),
        "oidc_client_secret": seal_value("oidc-geheim-999"),
        "local_login_enabled": seal_value(False),
        "enable_doc_convert": seal_value(True),
        "llm_provider": seal_value("hetzner"),
        "llm_providers": seal_value(
            {
                "hetzner": {
                    "base_url": "https://inference.hetzner.com/v1",
                    "api_key": seal("hetzner-geheim-123"),
                    "model": "zai-org/GLM-5.3-Flash",
                }
            }
        ),
    }

    cfg = build_runtime_config(stored, env=env)
    assert cfg.qdrant_url == "http://db-qdrant:6333"
    assert cfg.reranker_url == "http://db-reranker:80"
    assert cfg.reranker_enabled is False
    assert cfg.ollama_base_url == "http://db-ollama:11434"
    assert cfg.ollama_api_key == "ollama-token"
    assert cfg.embedding_model == "nomic-embed-text"
    assert cfg.embedding_dimensions == 768
    assert cfg.cookie_secure is False
    assert cfg.session_idle_hours == 12
    assert cfg.session_max_days == 30
    assert cfg.oidc_enabled is True
    assert cfg.oidc_issuer == "https://keycloak.behoerde.de/realms/govdesk"
    assert cfg.oidc_client_id == "govdesk-prod"
    assert cfg.oidc_client_secret == "oidc-geheim-999"
    assert cfg.has_oidc_client_secret is True
    assert cfg.local_login_enabled is False
    assert cfg.enable_doc_convert is True
    assert cfg.llm_provider == "hetzner"
    assert cfg.chat_model == "zai-org/GLM-5.3-Flash"
    assert cfg.active_llm_config().api_key == "hetzner-geheim-123"
    assert "qdrant_url" in cfg.encrypted_keys
    assert "oidc_client_secret" in cfg.encrypted_keys
    assert "llm_providers" in cfg.encrypted_keys


def test_oidc_client_reagiert_dynamisch_auf_runtime_config():
    cfg_off = build_runtime_config({"oidc_enabled": seal_value(False)}, env=Settings())
    assert oidc_client(cfg_off) is None

    cfg_on = build_runtime_config(
        {
            "oidc_enabled": seal_value(True),
            "oidc_issuer": seal_value("https://idp.example.de/realms/a"),
            "oidc_client_id": seal_value("client-a"),
            "oidc_client_secret": seal_value("secret-a"),
        },
        env=Settings(),
    )
    client_a = oidc_client(cfg_on)
    assert client_a is not None
    assert client_a.client_id == "client-a"

    cfg_updated = build_runtime_config(
        {
            "oidc_enabled": seal_value(True),
            "oidc_issuer": seal_value("https://idp.example.de/realms/b"),
            "oidc_client_id": seal_value("client-b"),
            "oidc_client_secret": seal_value("secret-b"),
        },
        env=Settings(),
    )
    client_b = oidc_client(cfg_updated)
    assert client_b is not None
    assert client_b.client_id == "client-b"


def test_doc_legacy_parser_respektiert_runtime_flag():
    parser = parser_for("alt.doc", enable_doc_convert=False)
    with pytest.raises(UnsupportedFormatError):
        parser.parse(b"dummy")


def test_procrastinate_migration_erkennt_wrapped_duplicate_object():
    from govdesk.db.migrate import _is_already_exists_error

    class DuplicateObject(Exception):
        pass

    wrapped = RuntimeError("Database error.")
    wrapped.__cause__ = DuplicateObject('type "procrastinate_job_status" already exists')
    assert _is_already_exists_error(wrapped) is True
    assert _is_already_exists_error(RuntimeError("permission denied")) is False


def test_undecryptable_keys_werden_erkannt():
    cfg = build_runtime_config(
        {
            "llm_provider": {"__enc__": "ungueltiger-fernet-token"},
            "qdrant_url": seal_value("http://qdrant:6333"),
        },
        env=Settings(),
    )
    assert cfg.undecryptable_keys == frozenset({"llm_provider"})
    assert cfg.qdrant_url == "http://qdrant:6333"


def test_wizard_und_admin_templates_rendern_ohne_secret_leak():
    oidc_secret = "super-geheimes-oidc-secret-777"
    llm_secret = "super-geheimer-llm-key-888"
    cfg = build_runtime_config(
        {
            "qdrant_url": seal_value("http://qdrant:6333"),
            "reranker_url": seal_value("http://reranker:80"),
            "oidc_enabled": seal_value(True),
            "oidc_issuer": seal_value("https://keycloak.example.de/realms/govdesk"),
            "oidc_client_id": seal_value("govdesk"),
            "oidc_client_secret": seal_value(oidc_secret),
            "llm_provider": seal_value("stackit"),
            "llm_providers": seal_value(
                {
                    "stackit": {
                        "base_url": "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1",
                        "api_key": seal(llm_secret),
                        "model": "llama-3.3-70b",
                    }
                }
            ),
        },
        env=Settings(),
    )
    base_ctx = {
        "platform_name": "GovDesk",
        "platform_logo_hash": None,
        "branding_primary_color": "#3154b8",
        "branding_primary_on_color": "#ffffff",
        "branding_accent_color": "#0f7b6c",
        "branding_ui_scale": 100,
        "theme": "light",
        "theme_policy": "both",
        "asset_v": "1",
        "csrf_token": "tok",
        "current_user": None,
        "url_for": lambda name, **kw: f"/static/{kw.get('path', '')}",
        "cfg": cfg,
    }

    from govdesk.rag.model_test import collect_format_and_size_capabilities

    html_s1 = templates.env.get_template("setup/schritt1.html").render(
        **base_ctx,
        schritt=1,
        checks=[{"key": "db", "name": "PostgreSQL", "ok": True, "detail": "Verbunden"}],
        qdrant_ok=True,
        providers=all_provider_specs(),
        spec=get_provider_spec("stackit"),
        pcfg=cfg.provider_config("stackit"),
        retrieval=None,
        models=[],
        selected_model="llama-3.3-70b",
        models_post_url="/setup/llm/models",
        ollama_ok=False,
        ollama_models=[],
        installed=set(),
        curated=[],
        embedding_installed=True,
    )
    assert 'name="qdrant_url"' in html_s1
    assert 'name="reranker_url"' in html_s1
    assert 'name="enable_doc_convert"' in html_s1
    assert "/setup/llm/provider-panel" in html_s1
    assert "/setup/llm/models" in html_s1
    assert llm_secret not in html_s1

    formats, limits = collect_format_and_size_capabilities(cfg)
    html_s2 = templates.env.get_template("setup/schritt2.html").render(
        **base_ctx,
        schritt=2,
        formats=formats,
        limits=limits,
    )
    assert "/setup/modell-test" in html_s2
    assert "Modell- &amp; System-Test starten" in html_s2

    html_s3 = templates.env.get_template("setup/schritt3.html").render(
        **base_ctx,
        schritt=3,
        redirect_uri="http://localhost:8000/auth/oidc/callback",
        default_cookie_secure=False,
        entered_username="",
        entered_email="",
    )
    assert 'name="cookie_secure"' in html_s3
    assert 'name="oidc_issuer"' in html_s3
    assert 'name="username"' in html_s3
    assert oidc_secret not in html_s3

    html_anmeldung = templates.env.get_template("admin/settings/anmeldung.html").render(
        **base_ctx,
        redirect_uri="http://localhost:8000/auth/oidc/callback",
    )
    assert 'action="/admin/settings/anmeldung"' in html_anmeldung
    assert oidc_secret not in html_anmeldung
