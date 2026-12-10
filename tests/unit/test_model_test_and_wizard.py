# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Tests für den Modell- & Funktions-Test, den 3-Schritte-Wizard und den Login-Screen."""

import io
from types import SimpleNamespace

import pytest
from PIL import Image

from govdesk.core.app_settings import build_runtime_config
from govdesk.core.config import Settings
from govdesk.rag.llm import LLMModelInfo, ModelRetrievalResult
from govdesk.rag.model_test import (
    collect_format_and_size_capabilities,
    generate_test_image,
    run_model_capability_test,
)
from govdesk.web.deps import templates


def _env() -> Settings:
    return Settings(
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        secret_key="test-key-modell-test",
    )


def _base_tpl_ctx() -> dict:
    return {
        "request": SimpleNamespace(
            state=SimpleNamespace(
                user=None,
                csrf_token="",
                platform_name="GovDesk",
                platform_subtitle="Souveräne KI",
                platform_logo_hash=None,
                branding_primary_color="#3154b8",
                branding_primary_on_color="#ffffff",
                branding_accent_color="#0f7b6c",
                branding_theme_policy="both",
                branding_ui_scale=100,
            ),
            url=SimpleNamespace(path="/login"),
            cookies={},
        ),
        "user": None,
        "csrf_token": "",
        "platform_name": "GovDesk",
        "platform_subtitle": "Souveräne KI",
        "platform_logo_hash": None,
        "branding_primary_color": "#3154b8",
        "branding_primary_on_color": "#ffffff",
        "branding_accent_color": "#0f7b6c",
        "branding_theme_policy": "both",
        "branding_ui_scale": 100,
        "theme": "light",
        "asset_version": "1",
        "url_for": lambda name, **kw: f"/static/{kw.get('path', '')}",
    }


def test_generate_test_image_produces_valid_png():
    raw = generate_test_image("GOVDESK 42")
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(raw)) as img:
        assert img.size == (380, 140)
        assert img.format == "PNG"


def test_collect_format_and_size_capabilities_reflects_flags():
    cfg_on = build_runtime_config(
        {"chat_attachments_enabled": True, "ocr_enabled": True, "enable_doc_convert": False},
        env=_env(),
    )
    formats, limits = collect_format_and_size_capabilities(cfg_on)
    by_ext = {f.extension: f for f in formats}
    assert ".pdf" in by_ext and by_ext[".pdf"].chat_supported and by_ext[".pdf"].kb_supported
    assert ".docx" in by_ext and by_ext[".docx"].status == "ok"
    assert ".doc" in by_ext and by_ext[".doc"].status == "skipped"
    assert any("20" in lim.max_file_size and "MB" in lim.max_file_size for lim in limits)
    assert any("100" in lim.max_file_size and "MB" in lim.max_file_size for lim in limits)

    cfg_off = build_runtime_config(
        {"chat_attachments_enabled": False, "ocr_enabled": False},
        env=_env(),
    )
    formats_off, _ = collect_format_and_size_capabilities(cfg_off)
    assert all(not f.chat_supported for f in formats_off)


class _MockLLM:
    def __init__(self, *, vision_fails: bool = False):
        self.vision_fails = vision_fails

    async def complete(self, messages, model: str, temperature: float = 0.2) -> str:
        last = messages[-1]
        is_vision = "images" in last or isinstance(last.get("content"), list)
        if is_vision:
            if self.vision_fails:
                raise RuntimeError("400 Bad Request: model does not support image input")
            return "Auf dem Bild steht die Zahl 42."
        text = str(last.get("content", ""))
        if "BEREIT" in text:
            return "BEREIT"
        if "Fördersumme" in text:
            return "Die genehmigte Fördersumme beträgt 12.500 EUR."
        return "OK"


async def test_run_model_capability_test_all_green(monkeypatch: pytest.MonkeyPatch):
    cfg = build_runtime_config(
        {
            "llm_provider": "ollama",
            "default_llm_model": "gemma3:12b",
            "ocr_enabled": True,
            "ocr_model": "glm-ocr:latest",
            "embedding_model": "bge-m3",
            "embedding_dimensions": 1024,
        },
        env=_env(),
    )

    monkeypatch.setattr("govdesk.rag.model_test.build_llm_provider", lambda *_a, **_k: _MockLLM())

    async def _fake_retrieve(*_a, **_k):
        return ModelRetrievalResult(
            ok=True,
            models=[LLMModelInfo(id="gemma3:12b"), LLMModelInfo(id="glm-ocr:latest")],
            detail="OK",
        )

    async def _fake_ocr(_cfg, _img):
        return "GOVDESK 42"

    class _FakeVS:
        def __init__(self, _url):
            pass

        async def is_available(self):
            return True

        async def close(self):
            return None

    class _FakeEmb:
        async def embed(self, _texts, _model):
            return [[0.1] * 1024]

    class _FakeRR:
        def __init__(self, _url):
            pass

        async def is_available(self):
            return True

    monkeypatch.setattr("govdesk.rag.model_test.retrieve_models", _fake_retrieve)
    monkeypatch.setattr("govdesk.rag.model_test.ocr_image", _fake_ocr)
    monkeypatch.setattr("govdesk.rag.model_test.VectorStore", _FakeVS)
    monkeypatch.setattr(
        "govdesk.rag.model_test.embedding_provider_from_config", lambda _c: _FakeEmb()
    )
    monkeypatch.setattr("govdesk.rag.model_test.RerankerClient", _FakeRR)

    report = await run_model_capability_test(cfg)
    assert report.overall_status == "ok"
    assert report.ok_count == 5
    assert report.fail_count == 0

    rendered = templates.env.get_template("partials/_modell_test_ergebnis.html").render(
        report=report
    )
    assert "Voll einsatzbereit" in rendered
    assert "Upload- &amp; Größenlimits" in rendered
    assert ".pdf" in rendered


async def test_run_model_capability_test_vision_unsupported_and_dim_mismatch(
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = build_runtime_config(
        {
            "llm_provider": "mistral",
            "ocr_enabled": False,
            "embedding_dimensions": 1024,
        },
        env=_env(),
    )
    monkeypatch.setattr(
        "govdesk.rag.model_test.build_llm_provider",
        lambda *_a, **_k: _MockLLM(vision_fails=True),
    )

    class _FakeVS:
        def __init__(self, _url):
            pass

        async def is_available(self):
            return True

        async def close(self):
            return None

    class _FakeEmb:
        async def embed(self, _texts, _model):
            return [[0.1] * 768]  # absichtlicher Mismatch

    class _FakeRR:
        def __init__(self, _url):
            pass

        async def is_available(self):
            return False

    monkeypatch.setattr("govdesk.rag.model_test.VectorStore", _FakeVS)
    monkeypatch.setattr(
        "govdesk.rag.model_test.embedding_provider_from_config", lambda _c: _FakeEmb()
    )
    monkeypatch.setattr("govdesk.rag.model_test.RerankerClient", _FakeRR)

    report = await run_model_capability_test(cfg, model_id="mistral-large-latest")
    by_key = {c.key: c for c in report.checks}
    assert by_key["chat"].status == "ok"
    assert by_key["vision"].status == "fail"
    assert by_key["vision"].recommendation is not None
    assert by_key["documents"].status == "ok"
    assert by_key["ocr"].status == "skipped"
    assert by_key["rag"].status == "warn"
    assert "768" in by_key["rag"].summary


def test_login_template_renders_toggle_sso_and_logout_banner():
    tpl = templates.env.get_template("auth/login.html")
    html = tpl.render(
        **_base_tpl_ctx(),
        oidc_enabled=True,
        local_login_enabled=True,
        logged_out=True,
        entered_username="admin",
    )
    assert 'data-gd-password-toggle="login-password"' in html
    assert "Mit Behörden-Konto anmelden (SSO)" in html
    assert "Sie wurden erfolgreich abgemeldet." in html
    assert 'value="admin"' in html

    html_none = tpl.render(
        **_base_tpl_ctx(),
        oidc_enabled=False,
        local_login_enabled=False,
        logged_out=False,
        entered_username="",
    )
    assert "Kein Anmeldeverfahren aktiviert" in html_none
