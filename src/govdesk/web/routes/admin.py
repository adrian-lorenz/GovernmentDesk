# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Admin-Bereich: Nutzerverwaltung und Plattform-Einstellungen."""

import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select, text

from govdesk.auth.deps import Db, PlatformAdmin
from govdesk.connectors.registry import all_connectors
from govdesk.connectors.service import ENABLED_SETTING_KEY, enabled_type_ids
from govdesk.core.app_settings import (
    RuntimeConfig,
    get_runtime_config,
    get_setting,
    save_llm_provider_config,
    save_oidc_settings,
    save_system_env_settings,
    set_encrypted_setting,
    set_setting,
)
from govdesk.core.audit import audit
from govdesk.core.branding import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_PRIMARY_COLOR,
    DEFAULT_UI_SCALE,
    MAX_LOGO_BYTES,
    normalize_color,
    normalize_theme_policy,
    normalize_ui_scale,
    process_logo,
)
from govdesk.core.config import get_settings
from govdesk.core.guardrails import TOPIC_RULES, load_guardrails
from govdesk.core.password_policy import load_policy
from govdesk.core.password_policy import validate as validate_password
from govdesk.core.secrets import seal
from govdesk.db.models import AuditLog, Project, User
from govdesk.rag.llm import (
    ModelRetrievalResult,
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
from govdesk.web.project_layout import (
    MEMBER_SECTIONS,
    VISIBILITY_SETTING_KEY,
    visible_member_sections,
)

router = APIRouter(prefix="/admin")


async def _service_status(db: Db, cfg: RuntimeConfig) -> list[dict]:
    """Health-Übersicht der abhängigen Dienste für die Admin-Ansicht."""
    status: list[dict] = []

    try:
        await db.execute(text("SELECT 1"))
        status.append({"name": "PostgreSQL", "ok": True, "detail": "verbunden"})
    except Exception as exc:
        status.append({"name": "PostgreSQL", "ok": False, "detail": str(exc)[:120]})

    store = VectorStore(cfg.qdrant_url)
    try:
        qdrant_ok = await store.is_available()
    finally:
        await store.close()
    status.append(
        {
            "name": "Qdrant (Vektor-DB)",
            "ok": qdrant_ok,
            "detail": "erreichbar" if qdrant_ok else "nicht erreichbar",
        }
    )

    active_cfg = cfg.active_llm_config()
    active_spec = cfg.active_provider_spec
    same_local_ollama = cfg.llm_provider == "ollama" and normalize_ollama_base_url(
        active_cfg.base_url
    ) == normalize_ollama_base_url(cfg.ollama_base_url)

    ollama_res = await retrieve_models("ollama", cfg.ollama_base_url, cfg.ollama_api_key)
    status.append(
        {
            "name": "Ollama (Chat, Embeddings & OCR)"
            if same_local_ollama
            else "Ollama (Embeddings & OCR)",
            "ok": ollama_res.ok,
            "detail": (
                f"{len(ollama_res.models)} Modell(e)" if ollama_res.ok else ollama_res.detail[:120]
            ),
        }
    )

    rr_ok = await RerankerClient(cfg.reranker_url).is_available()
    status.append(
        {
            "name": "Reranker",
            "ok": rr_ok,
            "detail": ("erreichbar" if rr_ok else "nicht erreichbar")
            + ("" if cfg.reranker_enabled else " (deaktiviert)"),
        }
    )

    if not same_local_ollama:
        llm_res = await retrieve_models(cfg.llm_provider, active_cfg.base_url, active_cfg.api_key)
        status.append(
            {
                "name": f"LLM: {active_spec.name}",
                "ok": llm_res.ok,
                "detail": (
                    f"{len(llm_res.models)} Modell(e)" if llm_res.ok else llm_res.detail[:120]
                ),
            }
        )

    return status


@router.get("/users", response_class=HTMLResponse)
async def user_list(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    result = await db.execute(select(User).order_by(User.username))
    return render(request, "admin/users.html", {"users": list(result.scalars())})


@router.post("/users")
async def user_create(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    email: Annotated[str, Form()] = "",
    display_name: Annotated[str, Form()] = "",
    is_platform_admin: Annotated[bool, Form()] = False,
):
    verstoesse = validate_password(password, await load_policy(db))
    if verstoesse:
        result = await db.execute(select(User).order_by(User.username))
        return render(
            request,
            "admin/users.html",
            {
                "users": list(result.scalars()),
                "error": "Passwort-Richtlinie nicht erfüllt: " + ", ".join(verstoesse),
            },
            status_code=400,
        )
    existing = await db.execute(select(User.id).where(User.username == username.strip()))
    if existing.scalar_one_or_none() is not None:
        result = await db.execute(select(User).order_by(User.username))
        return render(
            request,
            "admin/users.html",
            {
                "users": list(result.scalars()),
                "error": f"Benutzername „{username}“ ist bereits vergeben.",
            },
            status_code=400,
        )
    user = await create_user(
        db,
        username,
        password,
        email.strip() or None,
        display_name.strip() or None,
        is_platform_admin=is_platform_admin,
    )
    await audit(
        db,
        "user.create",
        actor_user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        meta={"username": user.username, "is_platform_admin": is_platform_admin},
    )
    await db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/aktiv")
async def user_toggle_active(admin: PlatformAdmin, db: Db, user_id: uuid.UUID) -> RedirectResponse:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Eigenes Konto kann nicht deaktiviert werden")
    user.is_active = not user.is_active
    await audit(
        db,
        "user.activate" if user.is_active else "user.deactivate",
        actor_user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
    )
    await db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/adminrolle")
async def user_toggle_admin(admin: PlatformAdmin, db: Db, user_id: uuid.UUID) -> RedirectResponse:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Eigene Admin-Rolle kann nicht entzogen werden")
    user.is_platform_admin = not user.is_platform_admin
    await audit(
        db,
        "user.grant_admin" if user.is_platform_admin else "user.revoke_admin",
        actor_user_id=admin.id,
        target_type="user",
        target_id=str(user.id),
    )
    await db.commit()
    return RedirectResponse("/admin/users", status_code=303)


_AUDIT_PAGE_SIZE = 50


@router.get("/audit", response_class=HTMLResponse)
async def audit_log(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    action: str = "",
    page: int = 1,
) -> HTMLResponse:
    page = max(1, page)
    where = []
    if action.strip():
        where.append(AuditLog.action.ilike(f"%{action.strip()}%"))

    total = (
        await db.execute(select(func.count()).select_from(AuditLog).where(*where))
    ).scalar_one()
    rows = list(
        (
            await db.execute(
                select(AuditLog)
                .where(*where)
                .order_by(AuditLog.created_at.desc())
                .limit(_AUDIT_PAGE_SIZE)
                .offset((page - 1) * _AUDIT_PAGE_SIZE)
            )
        ).scalars()
    )
    # Anzeigenamen auflösen
    user_ids = {r.actor_user_id for r in rows if r.actor_user_id}
    project_ids = {r.project_id for r in rows if r.project_id}
    users: dict[uuid.UUID, str] = {}
    if user_ids:
        users = {
            uid: name
            for uid, name in (
                await db.execute(select(User.id, User.username).where(User.id.in_(user_ids)))
            ).all()
        }
    projects: dict[uuid.UUID, str] = {}
    if project_ids:
        proj_stmt = select(Project.id, Project.name).where(Project.id.in_(project_ids))
        projects = {pid: name for pid, name in (await db.execute(proj_stmt)).all()}
    actions = list(
        (await db.execute(select(AuditLog.action).distinct().order_by(AuditLog.action))).scalars()
    )
    return render(
        request,
        "admin/audit.html",
        {
            "rows": rows,
            "users": users,
            "projects": projects,
            "actions": actions,
            "filter_action": action,
            "page": page,
            "total": total,
            "page_size": _AUDIT_PAGE_SIZE,
            "has_next": page * _AUDIT_PAGE_SIZE < total,
        },
    )


@router.get("/settings")
async def settings_index(admin: PlatformAdmin) -> RedirectResponse:
    return RedirectResponse("/admin/settings/branding", status_code=307)


@router.get("/settings/branding", response_class=HTMLResponse)
async def settings_branding(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    # Der restliche Branding-Kontext kommt global aus request.state.
    logo_size = await get_setting(db, "branding_logo_size")
    return render(
        request,
        "admin/settings/branding.html",
        {"branding_logo_size": logo_size if isinstance(logo_size, dict) else None},
    )


async def _provider_panel_context(
    cfg: RuntimeConfig,
    provider_id: str,
    *,
    auto_retrieve: bool = True,
) -> dict:
    """Kontext für das Konfigurations-Panel einer LLM-Schnittstelle inkl. Live-Modellabruf."""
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
    }


@router.get("/settings/ki", response_class=HTMLResponse)
async def settings_ki(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    panel = await _provider_panel_context(cfg, cfg.llm_provider, auto_retrieve=True)

    same_local_ollama = cfg.llm_provider == "ollama" and normalize_ollama_base_url(
        panel["pcfg"].base_url
    ) == normalize_ollama_base_url(cfg.ollama_base_url)
    if same_local_ollama and panel["retrieval"] is not None:
        ollama_models = panel["retrieval"].model_ids
    else:
        ollama_res = await retrieve_models("ollama", cfg.ollama_base_url, cfg.ollama_api_key)
        ollama_models = ollama_res.model_ids

    formats, limits = collect_format_and_size_capabilities(cfg)
    return render(
        request,
        "admin/settings/ki.html",
        {
            "cfg": cfg,
            "providers": all_provider_specs(),
            "ollama_models": ollama_models,
            "formats": formats,
            "limits": limits,
            **panel,
        },
    )


@router.get("/settings/ki/provider-panel", response_class=HTMLResponse)
async def settings_ki_provider_panel(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    llm_provider: str = "ollama",
) -> HTMLResponse:
    """HTMX-Partial: Konfigurationsfelder + Live-Modellabruf beim Wechsel der Schnittstelle."""
    cfg = await get_runtime_config(db)
    panel = await _provider_panel_context(cfg, llm_provider, auto_retrieve=True)
    return render(request, "admin/settings/_llm_provider_panel.html", panel)


@router.post("/settings/ki/models", response_class=HTMLResponse)
async def settings_ki_models(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    llm_provider: Annotated[str, Form()] = "ollama",
    llm_base_url: Annotated[str, Form()] = "",
    llm_api_key: Annotated[str, Form()] = "",
    llm_api_key_clear: Annotated[bool, Form()] = False,
    llm_model: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """HTMX-Partial: Verbindung testen & verfügbare Modelle live vom Provider abrufen."""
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


@router.post("/settings/ki/modell-test", response_class=HTMLResponse)
async def settings_ki_model_test(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    llm_provider: Annotated[str, Form()] = "ollama",
    llm_base_url: Annotated[str, Form()] = "",
    llm_api_key: Annotated[str, Form()] = "",
    llm_api_key_clear: Annotated[bool, Form()] = False,
    llm_model: Annotated[str, Form()] = "",
    ollama_base_url: Annotated[str, Form()] = "",
    ollama_api_key: Annotated[str, Form()] = "",
    ollama_api_key_clear: Annotated[bool, Form()] = False,
    ocr_enabled: Annotated[bool, Form()] = False,
    ocr_model: Annotated[str, Form()] = "",
    chat_attachments_enabled: Annotated[bool, Form()] = False,
    test_vision: Annotated[bool, Form()] = False,
    test_documents: Annotated[bool, Form()] = False,
    test_ocr: Annotated[bool, Form()] = False,
    test_rag: Annotated[bool, Form()] = False,
) -> HTMLResponse:
    """HTMX-Partial: Live-Fähigkeitstest für das aktuell im Formular gewählte Modell."""
    cfg = await get_runtime_config(db)
    pid = normalize_provider_id(llm_provider)
    spec = get_provider_spec(pid)
    pcfg = cfg.provider_config(pid)

    effective_llm_key: str | None
    if llm_api_key_clear:
        effective_llm_key = None
    elif llm_api_key.strip():
        effective_llm_key = llm_api_key.strip()
    else:
        effective_llm_key = pcfg.api_key

    effective_ollama_key: str | None
    if ollama_api_key_clear:
        effective_ollama_key = None
    elif ollama_api_key.strip():
        effective_ollama_key = ollama_api_key.strip()
    else:
        effective_ollama_key = cfg.ollama_api_key

    effective_llm_url = llm_base_url.strip() or pcfg.base_url or spec.default_base_url
    effective_ollama_url = ollama_base_url.strip() or cfg.ollama_base_url
    effective_model = (
        llm_model.strip() or pcfg.model or (cfg.default_llm_model if pid == "ollama" else "")
    )

    test_cfg = replace(
        cfg,
        ollama_base_url=effective_ollama_url,
        ollama_api_key=effective_ollama_key,
        ocr_enabled=ocr_enabled,
        ocr_model=ocr_model.strip() or cfg.ocr_model,
        chat_attachments_enabled=chat_attachments_enabled,
    )
    report = await run_model_capability_test(
        test_cfg,
        provider_id=pid,
        base_url=effective_llm_url,
        api_key=effective_llm_key,
        model_id=effective_model,
        run_vision=test_vision,
        run_documents=test_documents,
        run_ocr=test_ocr,
        run_rag=test_rag,
    )
    return render(request, "partials/_modell_test_ergebnis.html", {"report": report})


@router.get("/settings/reranking", response_class=HTMLResponse)
async def settings_reranking(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    reranker_ok = await RerankerClient(cfg.reranker_url).is_available()
    return render(
        request, "admin/settings/reranking.html", {"cfg": cfg, "reranker_ok": reranker_ok}
    )


@router.get("/settings/connectoren", response_class=HTMLResponse)
async def settings_connectoren(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    return render(
        request,
        "admin/settings/connectoren.html",
        {"connectors": all_connectors(), "enabled": set(await enabled_type_ids(db))},
    )


@router.get("/settings/sichtbarkeit", response_class=HTMLResponse)
async def settings_sichtbarkeit(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    return render(
        request,
        "admin/settings/sichtbarkeit.html",
        {"sections": MEMBER_SECTIONS, "visible": await visible_member_sections(db)},
    )


@router.post("/settings/sichtbarkeit")
async def settings_sichtbarkeit_save(
    request: Request, admin: PlatformAdmin, db: Db
) -> RedirectResponse:
    form = await request.form()
    selected = [s for s in form.getlist("sections") if s in MEMBER_SECTIONS]
    await set_setting(db, VISIBILITY_SETTING_KEY, selected)
    await audit(db, "settings.update", actor_user_id=admin.id, meta={"section": "sichtbarkeit"})
    await db.commit()
    return RedirectResponse("/admin/settings/sichtbarkeit", status_code=303)


@router.get("/settings/passwort", response_class=HTMLResponse)
async def settings_passwort(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    return render(request, "admin/settings/passwort.html", {"policy": await load_policy(db)})


@router.post("/settings/passwort")
async def settings_passwort_save(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    pw_min_length: Annotated[int, Form()] = 12,
    pw_require_upper: Annotated[bool, Form()] = False,
    pw_require_lower: Annotated[bool, Form()] = False,
    pw_require_digit: Annotated[bool, Form()] = False,
    pw_require_special: Annotated[bool, Form()] = False,
    pw_block_common: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    await set_setting(db, "pw_min_length", max(8, min(pw_min_length, 128)))
    await set_setting(db, "pw_require_upper", pw_require_upper)
    await set_setting(db, "pw_require_lower", pw_require_lower)
    await set_setting(db, "pw_require_digit", pw_require_digit)
    await set_setting(db, "pw_require_special", pw_require_special)
    await set_setting(db, "pw_block_common", pw_block_common)
    await audit(db, "settings.update", actor_user_id=admin.id, meta={"section": "passwort"})
    await db.commit()
    return RedirectResponse("/admin/settings/passwort", status_code=303)


@router.get("/settings/guardrails", response_class=HTMLResponse)
async def settings_guardrails(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    return render(
        request,
        "admin/settings/guardrails.html",
        {"g": await load_guardrails(db), "topics": TOPIC_RULES},
    )


@router.post("/settings/guardrails")
async def settings_guardrails_save(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    guardrails_enabled: Annotated[bool, Form()] = False,
    guardrail_detect_injection: Annotated[bool, Form()] = False,
    guardrail_max_input_chars: Annotated[int, Form()] = 4000,
    guardrail_blocklist: Annotated[str, Form()] = "",
    guardrail_scope_instructions: Annotated[str, Form()] = "",
) -> RedirectResponse:
    form = await request.form()
    topics = [t for t in form.getlist("guardrail_refusal_topics") if t in TOPIC_RULES]
    blocklist = [line.strip() for line in guardrail_blocklist.splitlines() if line.strip()]
    max_chars = max(0, min(guardrail_max_input_chars, 20000))
    await set_setting(db, "guardrails_enabled", guardrails_enabled)
    await set_setting(db, "guardrail_detect_injection", guardrail_detect_injection)
    await set_setting(db, "guardrail_max_input_chars", max_chars)
    await set_setting(db, "guardrail_blocklist", blocklist)
    await set_setting(db, "guardrail_refusal_topics", topics)
    await set_setting(db, "guardrail_scope_instructions", guardrail_scope_instructions.strip())
    await audit(db, "settings.update", actor_user_id=admin.id, meta={"section": "guardrails"})
    await db.commit()
    return RedirectResponse("/admin/settings/guardrails", status_code=303)


@router.get("/settings/anmeldung", response_class=HTMLResponse)
async def settings_anmeldung(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    try:
        redirect_uri = str(request.url_for("oidc_callback"))
    except Exception:
        redirect_uri = "—"
    return render(
        request,
        "admin/settings/anmeldung.html",
        {"cfg": cfg, "redirect_uri": redirect_uri},
    )


@router.post("/settings/anmeldung")
async def settings_anmeldung_save(
    admin: PlatformAdmin,
    db: Db,
    oidc_enabled: Annotated[bool, Form()] = False,
    oidc_issuer: Annotated[str, Form()] = "",
    oidc_client_id: Annotated[str, Form()] = "",
    oidc_client_secret: Annotated[str, Form()] = "",
    oidc_client_secret_clear: Annotated[bool, Form()] = False,
    local_login_enabled: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    if oidc_issuer.strip():
        try:
            validate_http_url(oidc_issuer)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    await save_oidc_settings(
        db,
        oidc_enabled=oidc_enabled,
        oidc_issuer=oidc_issuer,
        oidc_client_id=oidc_client_id,
        oidc_client_secret=oidc_client_secret,
        clear_oidc_secret=oidc_client_secret_clear,
        local_login_enabled=local_login_enabled,
    )
    await audit(
        db,
        "settings.update",
        actor_user_id=admin.id,
        meta={
            "section": "anmeldung",
            "oidc_enabled": oidc_enabled,
            "local_login_enabled": True if not oidc_enabled else local_login_enabled,
        },
    )
    await db.commit()
    return RedirectResponse("/admin/settings/anmeldung", status_code=303)


@router.get("/settings/qdrant", response_class=HTMLResponse)
async def settings_qdrant(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    """Qdrant-Verwaltung: Collections, Statistik und verwaiste Bestände."""
    cfg = await get_runtime_config(db)
    projects = list((await db.execute(select(Project))).scalars())
    by_collection = {p.qdrant_collection: p for p in projects}

    store = VectorStore(cfg.qdrant_url)
    available = await store.is_available()
    collections: list[dict] = []
    total_points = 0
    try:
        if available:
            for name in await store.list_collections():
                info = await store.collection_info(name)
                project = by_collection.get(name)
                total_points += info["points"]
                collections.append(
                    {
                        "name": name,
                        "project": project,
                        "orphan": project is None,
                        **info,
                    }
                )
    finally:
        await store.close()

    orphans = sum(1 for c in collections if c["orphan"])
    return render(
        request,
        "admin/settings/qdrant.html",
        {
            "available": available,
            "collections": collections,
            "total_points": total_points,
            "orphan_count": orphans,
            "project_count": len(projects),
        },
    )


@router.post("/settings/qdrant/{name}/loeschen")
async def settings_qdrant_delete(
    request: Request, admin: PlatformAdmin, db: Db, name: str
) -> RedirectResponse:
    """Löscht eine Collection — nur zulässig, wenn sie zu keinem Projekt gehört."""
    belongs = (
        await db.execute(select(Project.id).where(Project.qdrant_collection == name))
    ).scalar_one_or_none()
    if belongs is not None:
        raise HTTPException(
            status_code=409,
            detail="Diese Collection gehört zu einem Projekt. Löschen Sie das Projekt selbst.",
        )
    cfg = await get_runtime_config(db)
    store = VectorStore(cfg.qdrant_url)
    try:
        await store.drop_collection(name)
    finally:
        await store.close()
    await audit(db, "qdrant.collection.delete", actor_user_id=admin.id, meta={"collection": name})
    await db.commit()
    return RedirectResponse("/admin/settings/qdrant", status_code=303)


@router.get("/settings/system", response_class=HTMLResponse)
async def settings_system(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    services = await _service_status(db, cfg)
    env = get_settings()
    bootstrap_info = [
        {"label": "Datenverzeichnis (GOVDESK_DATA_DIR)", "value": str(env.data_dir)},
        {
            "label": "Master-Schlüssel (GOVDESK_SECRET_KEY)",
            "value": (
                "Dev-Schlüssel — für Produktion ändern!"
                if env.secret_key.startswith("dev-")
                else "gesetzt (Fernet-Verschlüsselung aktiv)"
            ),
        },
        {
            "label": "Verschlüsselte DB-Einstellungen",
            "value": f"{len(cfg.encrypted_keys)} Schlüssel",
        },
    ]
    return render(
        request,
        "admin/settings/system.html",
        {"cfg": cfg, "services": services, "bootstrap_info": bootstrap_info},
    )


@router.post("/settings/system")
async def settings_system_save(
    admin: PlatformAdmin,
    db: Db,
    qdrant_url: Annotated[str, Form()],
    embedding_dimensions: Annotated[int, Form()] = 1024,
    cookie_secure: Annotated[bool, Form()] = False,
    session_idle_hours: Annotated[int, Form()] = 8,
    session_max_days: Annotated[int, Form()] = 7,
    enable_doc_convert: Annotated[bool, Form()] = False,
    crawler_allow_private_urls: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    try:
        cleaned_qdrant = validate_http_url(qdrant_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await save_system_env_settings(
        db,
        qdrant_url=cleaned_qdrant,
        embedding_dimensions=embedding_dimensions,
        cookie_secure=cookie_secure,
        session_idle_hours=session_idle_hours,
        session_max_days=session_max_days,
        enable_doc_convert=enable_doc_convert,
        crawler_allow_private_urls=crawler_allow_private_urls,
    )
    await audit(db, "settings.update", actor_user_id=admin.id, meta={"section": "system"})
    await db.commit()
    return RedirectResponse("/admin/settings/system", status_code=303)


@router.post("/settings/ollama-test", response_class=HTMLResponse)
async def settings_ollama_test(
    request: Request,
    admin: PlatformAdmin,
    db: Db,
    ollama_base_url: Annotated[str, Form()],
    ollama_api_key: Annotated[str, Form()] = "",
    ollama_api_key_clear: Annotated[bool, Form()] = False,
) -> HTMLResponse:
    cfg = await get_runtime_config(db)
    effective_key: str | None
    if ollama_api_key_clear:
        effective_key = None
    elif ollama_api_key.strip():
        effective_key = ollama_api_key.strip()
    else:
        effective_key = cfg.ollama_api_key
    result = await retrieve_models("ollama", ollama_base_url, effective_key)
    return render(
        request,
        "setup/_testergebnis.html",
        {"ok": result.ok, "detail": result.detail, "ocr_models": result.model_ids},
    )


@router.post("/settings/openai-test", response_class=HTMLResponse)
async def settings_openai_test(
    request: Request,
    admin: PlatformAdmin,
    openai_base_url: Annotated[str, Form()],
    openai_api_key: Annotated[str, Form()] = "",
) -> HTMLResponse:
    result = await retrieve_models("openai", openai_base_url, openai_api_key)
    return render(request, "setup/_testergebnis.html", {"ok": result.ok, "detail": result.detail})


@router.post("/settings/branding")
async def settings_branding_save(
    admin: PlatformAdmin,
    db: Db,
    platform_name: Annotated[str, Form()] = "",
    platform_subtitle: Annotated[str, Form()] = "",
    primary_color: Annotated[str, Form()] = DEFAULT_PRIMARY_COLOR,
    accent_color: Annotated[str, Form()] = DEFAULT_ACCENT_COLOR,
    theme_policy: Annotated[str, Form()] = "both",
    ui_scale: Annotated[int, Form()] = DEFAULT_UI_SCALE,
    logo_remove: Annotated[bool, Form()] = False,
    logo: UploadFile | None = None,
) -> RedirectResponse:
    processed_logo = None
    if logo is not None and logo.filename:
        try:
            processed_logo = process_logo(await logo.read(MAX_LOGO_BYTES + 1))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    await set_setting(db, "platform_name", platform_name.strip() or None)
    await set_setting(db, "platform_subtitle", platform_subtitle.strip() or None)
    await set_setting(
        db, "branding_primary_color", normalize_color(primary_color, DEFAULT_PRIMARY_COLOR)
    )
    await set_setting(
        db, "branding_accent_color", normalize_color(accent_color, DEFAULT_ACCENT_COLOR)
    )
    await set_setting(db, "branding_theme_policy", normalize_theme_policy(theme_policy))
    await set_setting(db, "branding_ui_scale", normalize_ui_scale(ui_scale))
    if processed_logo is not None:
        await set_setting(db, "branding_logo_data", processed_logo.data_base64)
        await set_setting(db, "branding_logo_hash", processed_logo.content_hash)
        await set_setting(
            db,
            "branding_logo_size",
            {"width": processed_logo.width, "height": processed_logo.height},
        )
    elif logo_remove:
        await set_setting(db, "branding_logo_data", None)
        await set_setting(db, "branding_logo_hash", None)
        await set_setting(db, "branding_logo_size", None)
    await audit(
        db,
        "settings.update",
        actor_user_id=admin.id,
        meta={
            "section": "branding",
            "theme_policy": normalize_theme_policy(theme_policy),
            "ui_scale": normalize_ui_scale(ui_scale),
            "logo_updated": processed_logo is not None,
            "logo_removed": bool(logo_remove and processed_logo is None),
        },
    )
    await db.commit()
    return RedirectResponse("/admin/settings/branding", status_code=303)


@router.post("/settings/ki")
async def settings_ki_save(
    admin: PlatformAdmin,
    db: Db,
    llm_provider: Annotated[str, Form()] = "ollama",
    llm_base_url: Annotated[str, Form()] = "",
    llm_api_key: Annotated[str, Form()] = "",
    llm_api_key_clear: Annotated[bool, Form()] = False,
    llm_model: Annotated[str, Form()] = "",
    ollama_base_url: Annotated[str, Form()] = "",
    ollama_api_key: Annotated[str, Form()] = "",
    ollama_api_key_clear: Annotated[bool, Form()] = False,
    ocr_enabled: Annotated[bool, Form()] = False,
    ocr_model: Annotated[str, Form()] = "",
    model_chat_enabled: Annotated[bool, Form()] = False,
    chat_attachments_enabled: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    cfg = await get_runtime_config(db)
    pid = normalize_provider_id(llm_provider)
    spec = get_provider_spec(pid)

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

    saved_llm = await save_llm_provider_config(
        db,
        pid,
        base_url=effective_llm_url,
        api_key=llm_api_key,
        clear_api_key=llm_api_key_clear,
        model=llm_model,
    )

    await set_encrypted_setting(db, "ocr_enabled", ocr_enabled)
    await set_encrypted_setting(db, "ocr_model", ocr_model.strip() or "glm-ocr:latest")
    await set_encrypted_setting(db, "model_chat_enabled", model_chat_enabled)
    await set_encrypted_setting(db, "chat_attachments_enabled", chat_attachments_enabled)
    await set_encrypted_setting(db, "ollama_base_url", effective_ollama_url)

    if ollama_api_key_clear:
        await set_setting(db, "ollama_api_key", None)
    elif ollama_api_key.strip():
        await set_setting(db, "ollama_api_key", seal(ollama_api_key.strip()))
    elif pid == "ollama" and llm_api_key_clear:
        await set_setting(db, "ollama_api_key", None)
    elif pid == "ollama" and llm_api_key.strip():
        await set_setting(db, "ollama_api_key", seal(llm_api_key.strip()))

    await audit(
        db,
        "settings.update",
        actor_user_id=admin.id,
        meta={
            "section": "ki",
            "llm_provider": pid,
            "llm_model": saved_llm.model,
            "model_chat_enabled": model_chat_enabled,
            "chat_attachments_enabled": chat_attachments_enabled,
        },
    )
    await db.commit()
    return RedirectResponse("/admin/settings/ki", status_code=303)


@router.post("/settings/reranking")
async def settings_reranking_save(
    admin: PlatformAdmin,
    db: Db,
    reranker_url: Annotated[str, Form()],
    reranker_enabled: Annotated[bool, Form()] = False,
) -> RedirectResponse:
    try:
        cleaned_url = validate_http_url(reranker_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await set_encrypted_setting(db, "reranker_url", cleaned_url)
    await set_encrypted_setting(db, "reranker_enabled", reranker_enabled)
    await audit(db, "settings.update", actor_user_id=admin.id, meta={"section": "reranking"})
    await db.commit()
    return RedirectResponse("/admin/settings/reranking", status_code=303)


@router.post("/settings/connectoren")
async def settings_connectoren_save(
    request: Request, admin: PlatformAdmin, db: Db
) -> RedirectResponse:
    form = await request.form()
    enabled = [
        c.type_id
        for c in all_connectors()
        if form.get(f"connector_enabled_{c.type_id}") is not None
    ]
    await set_setting(db, ENABLED_SETTING_KEY, enabled)
    await audit(db, "settings.update", actor_user_id=admin.id, meta={"section": "connectoren"})
    await db.commit()
    return RedirectResponse("/admin/settings/connectoren", status_code=303)


# ---------------------------------------------------------------------------
# Warteschlange: Auslastung + globaler Job-Verlauf (procrastinate)
# ---------------------------------------------------------------------------

# Sprechende Namen für die Task-Anzeige (Fallback: technischer Name).
_TASK_LABELS = {
    "govdesk.ingest_document": "Dokument einbetten",
    "govdesk.crawl_source": "Webseite crawlen",
    "govdesk.run_connector_job": "Connector-Sync",
    "govdesk.schedule_connector_syncs": "Connector-Zeitplan",
    "govdesk.schedule_recrawls": "Re-Crawl-Zeitplan",
    "govdesk.summarize_chat": "Chat-Zusammenfassung",
    "govdesk.ping": "Selbsttest",
}

_STATUS_LABELS = {
    "todo": ("wartend", "info"),
    "doing": ("läuft", "warning"),
    "succeeded": ("erledigt", "success"),
    "failed": ("fehlgeschlagen", "danger"),
    "cancelled": ("abgebrochen", "danger"),
    "aborting": ("wird abgebrochen", "warning"),
    "aborted": ("abgebrochen", "danger"),
}


async def _queue_context(db) -> dict:
    """Kennzahlen + Verlauf aus den procrastinate-Tabellen (gleiche Datenbank)."""
    zaehler = {
        status: n
        for status, n in (
            await db.execute(
                text("SELECT status::text, count(*) FROM procrastinate_jobs GROUP BY status")
            )
        ).all()
    }
    je_queue = (
        await db.execute(
            text(
                "SELECT queue_name, task_name, status::text, count(*) "
                "FROM procrastinate_jobs GROUP BY 1, 2, 3 ORDER BY 1, 2"
            )
        )
    ).all()
    # Aufschlüsselung je Task: {task: {status: n}}
    tasks: dict[str, dict[str, int]] = {}
    for _queue_name, task_name, status, n in je_queue:
        tasks.setdefault(task_name, {})[status] = tasks.setdefault(task_name, {}).get(status, 0) + n

    verlauf = (
        await db.execute(
            text(
                """
                SELECT j.id, j.queue_name, j.task_name, j.status::text, j.attempts,
                       j.args::text,
                       (SELECT min(at) FROM procrastinate_events e
                         WHERE e.job_id = j.id) AS eingereiht,
                       (SELECT max(at) FROM procrastinate_events e
                         WHERE e.job_id = j.id AND e.type = 'started') AS gestartet,
                       (SELECT max(at) FROM procrastinate_events e
                         WHERE e.job_id = j.id
                           AND e.type::text IN ('succeeded','failed','cancelled','aborted')
                       ) AS beendet
                FROM procrastinate_jobs j
                ORDER BY j.id DESC
                LIMIT 100
                """
            )
        )
    ).all()
    eintraege = []
    for row in verlauf:
        dauer = None
        if row.gestartet and row.beendet:
            dauer = (row.beendet - row.gestartet).total_seconds()
        label, ton = _STATUS_LABELS.get(row.status, (row.status, "info"))
        # Einbettungs-Jobs verweisen auf ihr Dokument → Chunking-Vorschau.
        doc_id = None
        if row.task_name == "govdesk.ingest_document":
            import json

            try:
                doc_id = json.loads(row.args).get("document_id")
            except ValueError, AttributeError:
                doc_id = None
        eintraege.append(
            {
                "id": row.id,
                "queue": row.queue_name,
                "task": _TASK_LABELS.get(row.task_name, row.task_name),
                "status": row.status,
                "status_label": label,
                "status_ton": ton,
                "attempts": row.attempts,
                "args": row.args,
                "eingereiht": row.eingereiht,
                "gestartet": row.gestartet,
                "dauer": dauer,
                "doc_id": doc_id,
            }
        )
    return {
        "wartend": zaehler.get("todo", 0),
        "laufend": zaehler.get("doing", 0),
        "erledigt": zaehler.get("succeeded", 0),
        "fehlgeschlagen": zaehler.get("failed", 0)
        + zaehler.get("cancelled", 0)
        + zaehler.get("aborted", 0),
        "tasks": [
            {
                "name": _TASK_LABELS.get(task, task),
                "wartend": st.get("todo", 0),
                "laufend": st.get("doing", 0),
                "erledigt": st.get("succeeded", 0),
                "fehlgeschlagen": st.get("failed", 0),
            }
            for task, st in sorted(tasks.items())
        ],
        "verlauf": eintraege,
    }


@router.get("/settings/queue", response_class=HTMLResponse)
async def settings_queue(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    ctx = await _queue_context(db)
    return render(request, "admin/settings/queue.html", ctx)


@router.get("/settings/queue/inhalt", response_class=HTMLResponse)
async def settings_queue_partial(request: Request, admin: PlatformAdmin, db: Db) -> HTMLResponse:
    """HTMX-Partial für die automatische Aktualisierung alle 5 s."""
    ctx = await _queue_context(db)
    return render(request, "admin/settings/_queue_inhalt.html", ctx)


@router.get("/settings/queue/chunks/{document_id}", response_class=HTMLResponse)
async def settings_queue_chunks(
    request: Request, admin: PlatformAdmin, db: Db, document_id: uuid.UUID
) -> HTMLResponse:
    """Chunking-Vorschau zu einem Einbettungs-Job: alle erzeugten Chunks."""
    from govdesk.db.models import Document, DocumentChunk

    document = await db.get(Document, document_id)
    chunks: list[DocumentChunk] = []
    projekt = None
    if document is not None:
        projekt = await db.get(Project, document.project_id)
        chunks = list(
            (
                await db.execute(
                    select(DocumentChunk)
                    .where(DocumentChunk.document_id == document_id)
                    .order_by(DocumentChunk.chunk_index)
                    .limit(200)
                )
            ).scalars()
        )
    return render(
        request,
        "admin/settings/_queue_chunks.html",
        {"document": document, "chunks": chunks, "projekt": projekt},
    )
