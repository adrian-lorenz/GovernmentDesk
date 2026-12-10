# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Schlanker 3-Schritte-Einrichtungs-Wizard (First-Run) mit Modell-Test & Auto-Login.

1. KI & System verbinden (Infrastruktur-Status + Chat-LLM + optionale Embeddings/OCR)
2. Modell- & Funktions-Test (Chat, Vision/Bilder, Dokumenttypen & Größenlimits, OCR, RAG)
3. Administrator & Anmeldung (Admin-Konto + optionales OIDC/SSO → direkter Auto-Login)

Alle Laufzeit-Einstellungen werden Fernet-verschlüsselt in der Datenbank gespeichert.
Nur erreichbar, solange noch kein Administrator existiert.
"""

import html
import json
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from sqlalchemy import text as sql_text

from govdesk.auth.deps import Db
from govdesk.auth.service import SESSION_COOKIE, create_session
from govdesk.core.app_settings import (
    RuntimeConfig,
    get_runtime_config,
    save_llm_provider_config,
    save_oidc_settings,
    save_system_env_settings,
    set_encrypted_setting,
    set_setting,
)
from govdesk.core.audit import audit
from govdesk.core.password_policy import load_policy
from govdesk.core.password_policy import validate as validate_password
from govdesk.core.ratelimit import limiter
from govdesk.core.secrets import seal
from govdesk.rag.llm import (
    ModelRetrievalResult,
    OllamaLLMProvider,
    all_provider_specs,
    get_provider_spec,
    normalize_provider_id,
    retrieve_models,
)
from govdesk.rag.llm_providers import is_local_url, normalize_ollama_base_url, validate_http_url
from govdesk.rag.model_test import (
    collect_format_and_size_capabilities,
    run_model_capability_test,
)
from govdesk.rag.reranker import RerankerClient
from govdesk.rag.vectorstore import VectorStore
from govdesk.users.service import create_user
from govdesk.web.deps import render

router = APIRouter(prefix="/setup")

# Kuratierte Modell-Empfehlungen für lokales Ollama (Behörden-Hardware)
CURATED_MODELS = [
    ("gemma3:4b", "Google Gemma 3 (4B) — schnell, gutes Deutsch + Bilder (Vision)"),
    ("gemma3:12b", "Google Gemma 3 (12B) — starke Antworten + Vision (~8 GB VRAM)"),
    ("gemma3:27b", "Google Gemma 3 (27B) — höchste Qualität + Vision (~20 GB VRAM)"),
    ("mistral:7b", "Mistral 7B — bewährter Text-Allrounder mit solidem Deutsch"),
    ("qwen3:8b", "Qwen 3 (8B) — sehr gutes Deutsch und starkes Reasoning"),
    ("llama3.2:3b", "Meta Llama 3.2 (3B) — sehr leichtgewichtig für schwache Hardware"),
]


async def _setup_provider_panel_context(
    cfg: RuntimeConfig,
    provider_id: str,
    *,
    auto_retrieve: bool = True,
) -> dict:
    pid = normalize_provider_id(provider_id)
    spec = get_provider_spec(pid)
    pcfg = cfg.provider_config(pid)

    retrieval: ModelRetrievalResult | None = None
    if auto_retrieve and pcfg.base_url:
        can_query = not spec.api_key_required or pcfg.has_api_key or is_local_url(pcfg.base_url)
        if can_query:
            retrieval = await retrieve_models(pid, pcfg.base_url, pcfg.api_key)

    models = retrieval.models if (retrieval and retrieval.ok) else []
    selected_model = pcfg.model or (cfg.default_llm_model if pid == "ollama" else "")
    return {
        "spec": spec,
        "pcfg": pcfg,
        "retrieval": retrieval,
        "models": models,
        "selected_model": selected_model,
        "models_post_url": "/setup/llm/models",
    }


async def _system_checks(db, qdrant_url: str, reranker_url: str) -> list[dict]:
    checks = []
    try:
        await db.execute(sql_text("SELECT 1"))
        checks.append({"key": "db", "name": "PostgreSQL", "ok": True, "detail": "Verbunden"})
    except Exception as exc:
        checks.append({"key": "db", "name": "PostgreSQL", "ok": False, "detail": str(exc)[:140]})

    store = VectorStore(qdrant_url)
    try:
        qdrant_ok = await store.is_available()
    finally:
        await store.close()
    checks.append(
        {
            "key": "qdrant",
            "name": "Qdrant",
            "ok": qdrant_ok,
            "detail": "Verbunden" if qdrant_ok else f"Nicht erreichbar ({qdrant_url})",
        }
    )

    reranker_ok = await RerankerClient(reranker_url).is_available() if reranker_url else False
    checks.append(
        {
            "key": "reranker",
            "name": "Reranker",
            "ok": reranker_ok,
            "optional": True,
            "detail": "Bereit" if reranker_ok else "Optional / lädt",
        }
    )
    return checks


def _oidc_redirect_uri(request: Request) -> str:
    try:
        return str(request.url_for("oidc_callback"))
    except Exception:
        return "—"


@router.get("", response_class=HTMLResponse)
async def wizard(request: Request, db: Db, schritt: int = 1) -> HTMLResponse:
    schritt = max(1, min(schritt, 3))
    cfg = await get_runtime_config(db)
    context: dict = {"schritt": schritt, "cfg": cfg}

    if schritt == 1:
        checks = await _system_checks(db, cfg.qdrant_url, cfg.reranker_url)
        context["checks"] = checks
        context["qdrant_ok"] = any(c["key"] == "qdrant" and c["ok"] for c in checks)

        panel = await _setup_provider_panel_context(cfg, cfg.llm_provider, auto_retrieve=True)
        context["providers"] = all_provider_specs()
        context.update(panel)

        same_local_ollama = cfg.llm_provider == "ollama" and normalize_ollama_base_url(
            panel["pcfg"].base_url
        ) == normalize_ollama_base_url(cfg.ollama_base_url)
        if same_local_ollama and panel["retrieval"] is not None:
            ollama_ok = panel["retrieval"].ok
            ollama_models = panel["retrieval"].model_ids
        else:
            ollama_res = await retrieve_models("ollama", cfg.ollama_base_url, cfg.ollama_api_key)
            ollama_ok = ollama_res.ok
            ollama_models = ollama_res.model_ids

        context["ollama_ok"] = ollama_ok
        context["ollama_models"] = ollama_models
        context["installed"] = set(ollama_models)
        context["curated"] = CURATED_MODELS
        context["embedding_installed"] = any(
            m.startswith(cfg.embedding_model) for m in ollama_models
        )
    elif schritt == 2:
        formats, limits = collect_format_and_size_capabilities(cfg)
        context["formats"] = formats
        context["limits"] = limits
    elif schritt == 3:
        policy = await load_policy(db)
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        context["redirect_uri"] = _oidc_redirect_uri(request)
        context["policy"] = policy
        context["default_cookie_secure"] = cfg.cookie_secure or is_https
        context["entered_username"] = ""
        context["entered_email"] = ""

    return render(request, f"setup/schritt{schritt}.html", context)


@router.post("/dienste/test", response_class=HTMLResponse)
async def dienste_test(
    request: Request,
    db: Db,
    qdrant_url: Annotated[str, Form()],
    reranker_url: Annotated[str, Form()] = "",
) -> HTMLResponse:
    try:
        cleaned_qdrant = validate_http_url(qdrant_url)
        cleaned_reranker = validate_http_url(reranker_url) if reranker_url.strip() else ""
    except ValueError as exc:
        return render(request, "setup/_testergebnis.html", {"ok": False, "detail": str(exc)})

    store = VectorStore(cleaned_qdrant)
    try:
        qdrant_ok = await store.is_available()
    finally:
        await store.close()
    rr_ok = await RerankerClient(cleaned_reranker).is_available() if cleaned_reranker else False

    if qdrant_ok:
        rr_text = "Reranker erreichbar" if rr_ok else "Reranker nicht erreichbar (optional)"
        return render(
            request,
            "setup/_testergebnis.html",
            {"ok": True, "detail": f"Qdrant verbunden · {rr_text}"},
        )
    return render(
        request,
        "setup/_testergebnis.html",
        {"ok": False, "detail": f"Qdrant nicht erreichbar unter {cleaned_qdrant}"},
    )


@router.get("/llm/provider-panel", response_class=HTMLResponse)
async def setup_llm_provider_panel(
    request: Request,
    db: Db,
    llm_provider: str = "ollama",
) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    panel = await _setup_provider_panel_context(cfg, llm_provider, auto_retrieve=True)
    return render(request, "admin/settings/_llm_provider_panel.html", panel)


@router.post("/llm/models", response_class=HTMLResponse)
async def setup_llm_models(
    request: Request,
    db: Db,
    llm_provider: Annotated[str, Form()] = "ollama",
    llm_base_url: Annotated[str, Form()] = "",
    llm_api_key: Annotated[str, Form()] = "",
    llm_api_key_clear: Annotated[bool, Form()] = False,
    llm_model: Annotated[str, Form()] = "",
) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    pid = normalize_provider_id(llm_provider)
    spec = get_provider_spec(pid)
    pcfg = cfg.provider_config(pid)

    effective_key: str | None
    if llm_api_key_clear:
        effective_key = None
    elif llm_api_key.strip():
        effective_key = llm_api_key.strip()
    else:
        effective_key = pcfg.api_key

    effective_url = llm_base_url.strip() or pcfg.base_url or spec.default_base_url
    retrieval = await retrieve_models(pid, effective_url, effective_key)
    models = retrieval.models if retrieval.ok else []
    selected_model = llm_model.strip() or pcfg.model or ""
    if not selected_model and models:
        selected_model = models[0].id

    return render(
        request,
        "admin/settings/_llm_model_select.html",
        {
            "spec": spec,
            "pcfg": pcfg,
            "retrieval": retrieval,
            "models": models,
            "selected_model": selected_model,
        },
    )


@router.post("/ollama/test", response_class=HTMLResponse)
async def ollama_test(
    request: Request,
    db: Db,
    ollama_base_url: Annotated[str, Form()] = "",
    ollama_api_key: Annotated[str, Form()] = "",
    base_url: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    target_url = ollama_base_url.strip() or base_url.strip()
    target_key = ollama_api_key.strip() or api_key.strip() or cfg.ollama_api_key
    result = await retrieve_models("ollama", target_url, target_key)
    return render(
        request,
        "setup/_testergebnis.html",
        {"ok": result.ok, "detail": result.detail, "ocr_models": result.model_ids},
    )


@router.post("/schritt1")
@router.post("/ki")
async def save_step1(
    db: Db,
    qdrant_url: Annotated[str, Form()] = "",
    reranker_url: Annotated[str, Form()] = "",
    reranker_enabled: Annotated[bool, Form()] = False,
    llm_provider: Annotated[str, Form()] = "ollama",
    llm_base_url: Annotated[str, Form()] = "",
    llm_api_key: Annotated[str, Form()] = "",
    llm_api_key_clear: Annotated[bool, Form()] = False,
    llm_model: Annotated[str, Form()] = "",
    ollama_base_url: Annotated[str, Form()] = "",
    ollama_api_key: Annotated[str, Form()] = "",
    ollama_api_key_clear: Annotated[bool, Form()] = False,
    embedding_model: Annotated[str, Form()] = "bge-m3",
    embedding_dimensions: Annotated[int, Form()] = 1024,
    ocr_enabled: Annotated[bool, Form()] = False,
    ocr_model: Annotated[str, Form()] = "",
    model_chat_enabled: Annotated[bool, Form()] = False,
    chat_attachments_enabled: Annotated[bool, Form()] = False,
    enable_doc_convert: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    """Speichert Dienste, KI-Anbieter, Embeddings, OCR & Funktionen in einem Schritt."""
    cfg = await get_runtime_config(db)
    pid = normalize_provider_id(llm_provider)
    spec = get_provider_spec(pid)

    effective_qdrant = qdrant_url.strip() or cfg.qdrant_url
    effective_reranker = reranker_url.strip() or cfg.reranker_url
    try:
        cleaned_qdrant = validate_http_url(effective_qdrant)
        cleaned_reranker = validate_http_url(effective_reranker) if effective_reranker else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    effective_llm_url = llm_base_url.strip() or spec.default_base_url
    if effective_llm_url:
        try:
            effective_llm_url = validate_http_url(effective_llm_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    effective_ollama_url = ollama_base_url.strip() or cfg.ollama_base_url
    if pid == "ollama" and effective_llm_url and effective_ollama_url == cfg.ollama_base_url:
        effective_ollama_url = effective_llm_url
    try:
        effective_ollama_url = validate_http_url(effective_ollama_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await save_llm_provider_config(
        db,
        pid,
        base_url=effective_llm_url,
        api_key=llm_api_key,
        clear_api_key=llm_api_key_clear,
        model=llm_model,
    )
    await set_encrypted_setting(db, "ollama_base_url", effective_ollama_url)
    if ollama_api_key_clear:
        await set_setting(db, "ollama_api_key", None)
    elif ollama_api_key.strip():
        await set_setting(db, "ollama_api_key", seal(ollama_api_key.strip()))
    elif pid == "ollama" and llm_api_key_clear:
        await set_setting(db, "ollama_api_key", None)
    elif pid == "ollama" and llm_api_key.strip():
        await set_setting(db, "ollama_api_key", seal(llm_api_key.strip()))

    await save_system_env_settings(
        db,
        qdrant_url=cleaned_qdrant,
        reranker_url=cleaned_reranker,
        reranker_enabled=reranker_enabled,
        embedding_model=embedding_model.strip() or "bge-m3",
        embedding_dimensions=embedding_dimensions,
        enable_doc_convert=enable_doc_convert,
    )
    await set_encrypted_setting(db, "ocr_enabled", ocr_enabled)
    await set_encrypted_setting(db, "ocr_model", ocr_model.strip() or "glm-ocr:latest")
    await set_encrypted_setting(db, "model_chat_enabled", model_chat_enabled)
    await set_encrypted_setting(db, "chat_attachments_enabled", chat_attachments_enabled)
    await db.commit()
    return RedirectResponse("/setup?schritt=2", status_code=303)


@router.post("/modell-test", response_class=HTMLResponse)
async def setup_model_test(
    request: Request,
    db: Db,
    test_vision: Annotated[bool, Form()] = False,
    test_documents: Annotated[bool, Form()] = False,
    test_ocr: Annotated[bool, Form()] = False,
    test_rag: Annotated[bool, Form()] = False,
) -> HTMLResponse:
    """Führt den Live-Modell- & Funktions-Test im Einrichtungs-Wizard aus."""
    cfg = await get_runtime_config(db)
    report = await run_model_capability_test(
        cfg,
        run_vision=test_vision,
        run_documents=test_documents,
        run_ocr=test_ocr,
        run_rag=test_rag,
    )
    return render(
        request,
        "partials/_modell_test_ergebnis.html",
        {"report": report},
    )


def _format_bytes(size: int) -> str:
    if size >= 1_000_000_000:
        return f"{size / 1_000_000_000:.2f} GB"
    if size >= 1_000_000:
        return f"{size / 1_000_000:.0f} MB"
    if size >= 1_000:
        return f"{size / 1_000:.0f} KB"
    return f"{size} B"


def _format_pull_status(status: str) -> str:
    lower = status.strip().lower()
    if lower == "pulling manifest":
        return "Manifest wird abgerufen …"
    if lower.startswith("pulling "):
        return "Modellschicht wird heruntergeladen …"
    if lower.startswith("verifying "):
        return "Prüfsumme wird überprüft …"
    if lower == "writing manifest":
        return "Manifest wird geschrieben …"
    if lower == "success":
        return "Download abgeschlossen"
    return status or "Wird vorbereitet …"


@router.get("/modelle/pull")
async def pull_model(db: Db, model: str) -> StreamingResponse:
    """SSE-Stream: Modell-Download auf der lokalen Ollama-Instanz mit Fortschritt."""
    cfg = await get_runtime_config(db)
    provider = OllamaLLMProvider(cfg.ollama_base_url, cfg.ollama_api_key)

    async def event_stream():
        try:
            async for status, completed, total in provider.pull_stream(model):
                label = html.escape(_format_pull_status(status))
                if total > 0:
                    percent = max(0, min(100, int(completed * 100 / total)))
                    sizes = f"{_format_bytes(completed)} / {_format_bytes(total)}"
                    bar = (
                        '<div class="gd-pull-progress">'
                        '<div class="gd-pull-track">'
                        f'<div class="gd-pull-fill" style="width: {percent}%"></div>'
                        "</div>"
                        '<div class="gd-pull-meta">'
                        f"<span>{label} ({sizes})</span>"
                        f'<span class="gd-pull-pct">{percent}&nbsp;%</span>'
                        "</div></div>"
                    )
                else:
                    bar = (
                        '<div class="gd-pull-progress">'
                        '<div class="gd-pull-track">'
                        '<div class="gd-pull-fill gd-pull-fill--indeterminate"></div>'
                        "</div>"
                        f'<div class="gd-pull-meta"><span>{label}</span></div>'
                        "</div>"
                    )
                yield f"event: progress\ndata: {bar}\n\n"
            yield (
                "event: done\ndata: "
                '<span class="kern-body--small gd-success-text">'
                '<i aria-hidden="true">check_circle</i> Modell erfolgreich installiert'
                "</span>\n\n"
            )
        except Exception as exc:
            detail = html.escape(str(exc)[:200])
            yield (
                "event: done\ndata: "
                '<span class="kern-body--small gd-error-text">'
                '<i aria-hidden="true">error</i> Download fehlgeschlagen: '
                f"{detail}</span>\n\n"
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/admin")
@limiter.limit("10/minute")
async def create_admin(
    request: Request,
    db: Db,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    password2: Annotated[str, Form()],
    email: Annotated[str, Form()] = "",
    cookie_secure: Annotated[bool, Form()] = False,
    session_idle_hours: Annotated[int, Form()] = 8,
    session_max_days: Annotated[int, Form()] = 7,
    local_login_enabled: Annotated[bool, Form()] = True,
    oidc_enabled: Annotated[bool, Form()] = False,
    oidc_issuer: Annotated[str, Form()] = "",
    oidc_client_id: Annotated[str, Form()] = "",
    oidc_client_secret: Annotated[str, Form()] = "",
):
    cfg = await get_runtime_config(db)
    policy = await load_policy(db)
    cleaned_user = username.strip()
    cleaned_email = email.strip()

    def _error_response(message: str) -> HTMLResponse:
        return render(
            request,
            "setup/schritt3.html",
            {
                "schritt": 3,
                "cfg": cfg,
                "policy": policy,
                "redirect_uri": _oidc_redirect_uri(request),
                "default_cookie_secure": cookie_secure,
                "entered_username": cleaned_user,
                "entered_email": cleaned_email,
                "error": message,
            },
            status_code=400,
        )

    if len(cleaned_user) < 3:
        return _error_response("Der Benutzername muss mindestens 3 Zeichen lang sein.")
    if password != password2:
        return _error_response("Die Passwörter stimmen nicht überein.")
    verstoesse = validate_password(password, policy)
    if verstoesse:
        return _error_response("Passwort-Richtlinie nicht erfüllt: " + ", ".join(verstoesse))

    if oidc_issuer.strip():
        try:
            validate_http_url(oidc_issuer)
        except ValueError as exc:
            return _error_response(f"Ungültige OIDC-Issuer-URL: {exc}")

    # Aussperrschutz: ohne OIDC bleibt lokales Login zwingend aktiv.
    effective_local_login = local_login_enabled or not oidc_enabled

    await save_system_env_settings(
        db,
        cookie_secure=cookie_secure,
        session_idle_hours=session_idle_hours,
        session_max_days=session_max_days,
    )
    await save_oidc_settings(
        db,
        oidc_enabled=oidc_enabled,
        oidc_issuer=oidc_issuer,
        oidc_client_id=oidc_client_id,
        oidc_client_secret=oidc_client_secret,
        clear_oidc_secret=False,
        local_login_enabled=effective_local_login,
    )

    user = await create_user(
        db, cleaned_user, password, cleaned_email or None, is_platform_admin=True
    )
    await set_setting(db, "setup_completed", True)
    ip = request.client.host if request.client else None
    await audit(db, "user.setup_admin", actor_user_id=user.id, ip=ip)
    _, cookie_value = await create_session(
        db, user, ip=ip, user_agent=request.headers.get("user-agent")
    )
    await db.commit()

    # Direkt eingeloggt zu den Projekten — kein zweites Eintippen auf /login nötig!
    response = RedirectResponse("/projects", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        cookie_value,
        httponly=True,
        samesite="lax",
        secure=cookie_secure,
        max_age=session_max_days * 24 * 3600,
    )
    return response


@router.get("/modelle/status", response_class=HTMLResponse)
async def models_status(request: Request, db: Db) -> HTMLResponse:
    """HTMX-Partial: installierte Modelle neu prüfen (nach einem Pull)."""
    cfg = await get_runtime_config(db)
    result = await retrieve_models("ollama", cfg.ollama_base_url, cfg.ollama_api_key)
    return HTMLResponse(json.dumps(result.model_ids))
