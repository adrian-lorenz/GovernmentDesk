# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from sqlalchemy import select

from govdesk.auth.deps import CurrentUser, Db, ProjectViewer, has_min_role
from govdesk.chat.attachments import (
    ACCEPT_ATTRIBUTE,
    MAX_ATTACHMENT_BYTES,
    embed_attachment_from_message,
    enqueue_embedded_documents,
    enqueue_single_document,
    save_uploaded_attachments,
)
from govdesk.chat.service import (
    add_message,
    chat_sessions_for_project,
    create_chat_session,
    delete_chat_session,
    delete_empty_chat_sessions,
    get_chat_session,
    last_message,
)
from govdesk.chat.streaming import render_markdown, stream_answer
from govdesk.chat.zusammenfassung import PLATZHALTER_HTML, transcript_for
from govdesk.core.app_settings import get_runtime_config
from govdesk.core.audit import audit
from govdesk.core.ratelimit import limiter
from govdesk.core.uploads import UploadTooLargeError, read_upload_limited
from govdesk.db.models import ChatConfig, ChatMessage, MessageRole, ProjectRole
from govdesk.documents import storage
from govdesk.editor.service import create_document as create_editor_document
from govdesk.editor.service import save_document as save_editor_document
from govdesk.web.deps import render
from govdesk.web.project_layout import is_section_visible

router = APIRouter()


async def _own_session(db: Db, session_id: uuid.UUID, project, user):
    session = await get_chat_session(db, session_id, with_messages=True)
    if session is None or session.project_id != project.id or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="Chat nicht gefunden")
    return session


async def _resolve_chat_config(
    db: Db, project, chat_config_id: str, *, model_chat_enabled: bool
) -> ChatConfig | None:
    cleaned = chat_config_id.strip()
    if not cleaned:
        return None
    try:
        requested_config_id = uuid.UUID(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Ungültiges Chat-Profil") from exc
    config = await db.get(ChatConfig, requested_config_id)
    if config is None or config.project_id != project.id:
        raise HTTPException(status_code=404, detail="Chat-Profil nicht gefunden")
    if not config.retrieval_enabled and not model_chat_enabled:
        raise HTTPException(
            status_code=403,
            detail="Modellchat ohne RAG ist plattformweit deaktiviert.",
        )
    return config


@router.post("/projects/{project_id}/chats")
async def chat_create(
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_config_id: Annotated[str, Form()] = "",
) -> RedirectResponse:
    cfg = await get_runtime_config(db)
    config_id = None
    if chat_config_id.strip():
        config = await _resolve_chat_config(
            db, project, chat_config_id, model_chat_enabled=cfg.model_chat_enabled
        )
        config_id = config.id if config else None
    else:
        default = (
            await db.execute(
                select(ChatConfig).where(ChatConfig.project_id == project.id, ChatConfig.is_default)
            )
        ).scalar_one_or_none()
        config_id = (
            default.id
            if default and (default.retrieval_enabled or cfg.model_chat_enabled)
            else None
        )
    # Vorher ungenutzte leere Chats entfernen, damit sie sich nicht anhäufen.
    await delete_empty_chat_sessions(db, project, user)
    session = await create_chat_session(db, project, user, chat_config_id=config_id)
    await db.commit()
    return RedirectResponse(f"/projects/{project.id}/chats/{session.id}", status_code=303)


@router.post("/projects/{project_id}/chats/{chat_id}/rename")
async def chat_rename(
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
    title: Annotated[str, Form()],
) -> RedirectResponse:
    """Benennt einen eigenen Chat um."""
    session = await _own_session(db, chat_id, project, user)
    cleaned = title.strip()[:300]
    if not cleaned:
        raise HTTPException(status_code=422, detail="Titel darf nicht leer sein.")
    session.title = cleaned
    await db.commit()
    return RedirectResponse(f"/projects/{project.id}/chats/{session.id}", status_code=303)


@router.post("/projects/{project_id}/chats/{chat_id}/delete")
async def chat_delete(
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
) -> RedirectResponse:
    session = await _own_session(db, chat_id, project, user)
    await delete_chat_session(db, session)
    # Nach dem Löschen direkt einen neuen Chat starten (nicht zurück zum Projekt).
    await delete_empty_chat_sessions(db, project, user)
    neu = await create_chat_session(db, project, user)
    await db.commit()
    return RedirectResponse(f"/projects/{project.id}/chats/{neu.id}", status_code=303)


@router.get("/projects/{project_id}/chats/{chat_id}", response_class=HTMLResponse)
async def chat_page(
    request: Request,
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
) -> HTMLResponse:
    session = await _own_session(db, chat_id, project, user)
    messages = [
        {
            "id": m.id,
            "role": m.role.value,
            "content": m.content,
            "html": render_markdown(m.content) if m.role == MessageRole.ASSISTANT else None,
            "citations": m.citations or [],
            "attachments": m.attachments or [],
            "model_knowledge_used": m.model_knowledge_used,
            "model_chat_used": m.model_chat_used,
        }
        for m in session.messages
    ]
    chats = await chat_sessions_for_project(db, project, user)
    cfg = await get_runtime_config(db)
    chat_configs = list(
        (
            await db.execute(
                select(ChatConfig)
                .where(
                    ChatConfig.project_id == project.id,
                    ChatConfig.retrieval_enabled | cfg.model_chat_enabled,
                )
                .order_by(ChatConfig.is_default.desc(), ChatConfig.name)
            )
        ).scalars()
    )
    current_config = (
        await db.get(ChatConfig, session.chat_config_id) if session.chat_config_id else None
    )
    can_edit = await has_min_role(db, project, user, ProjectRole.EDITOR)
    can_manage = await has_min_role(db, project, user, ProjectRole.ADMIN)
    editor_visible = await is_section_visible(db, project, user, "editor")
    return render(
        request,
        "chats/chat.html",
        {
            "project": project,
            "chat": session,
            "messages": messages,
            "chats": chats,
            "chat_configs": chat_configs,
            "current_config": current_config,
            "model_chat_enabled": cfg.model_chat_enabled,
            "chat_attachments_enabled": cfg.chat_attachments_enabled,
            "accept_attachments": ACCEPT_ATTRIBUTE,
            "can_edit": can_edit,
            "can_manage": can_manage,
            "editor_visible": editor_visible,
        },
    )


@router.post("/projects/{project_id}/chats/{chat_id}/profil", response_class=HTMLResponse)
async def chat_switch_profile(
    request: Request,
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
    chat_config_id: Annotated[str, Form()] = "",
) -> HTMLResponse:
    """Wechselt das Chat-Profil direkt aus der Eingabebox heraus."""
    session = await _own_session(db, chat_id, project, user)
    cfg = await get_runtime_config(db)
    config = await _resolve_chat_config(
        db, project, chat_config_id, model_chat_enabled=cfg.model_chat_enabled
    )
    session.chat_config_id = config.id if config else None
    await db.commit()

    answers = [m for m in session.messages if m.role == MessageRole.ASSISTANT]
    last_answer = answers[-1] if answers else None
    return render(
        request,
        "partials/_quellen_sidebar.html",
        {
            "project": project,
            "citations": (last_answer.citations or []) if last_answer else [],
            "model_knowledge_used": last_answer.model_knowledge_used if last_answer else False,
            "model_chat_used": last_answer.model_chat_used if last_answer else False,
            "model_chat_active": bool(config and not config.retrieval_enabled),
        },
    )


@router.post("/projects/{project_id}/chats/{chat_id}/messages", response_class=HTMLResponse)
@limiter.limit("30/minute")
async def chat_message(
    request: Request,
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
    frage: Annotated[str, Form()] = "",
    chat_config_id: Annotated[str | None, Form()] = None,
    in_wissensbasis: Annotated[bool, Form()] = False,
    dateien: Annotated[list[UploadFile] | None, File()] = None,
) -> HTMLResponse:
    session = await _own_session(db, chat_id, project, user)
    cfg = await get_runtime_config(db)
    if chat_config_id is not None:
        config = await _resolve_chat_config(
            db, project, chat_config_id, model_chat_enabled=cfg.model_chat_enabled
        )
        session.chat_config_id = config.id if config else None

    uploaded_payloads: list[tuple[str, str | None, bytes]] = []
    for upload in dateien or []:
        if not upload.filename:
            continue
        try:
            raw = await read_upload_limited(upload, MAX_ATTACHMENT_BYTES)
        except UploadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        if raw:
            uploaded_payloads.append((upload.filename, upload.content_type, raw))

    if uploaded_payloads and not cfg.chat_attachments_enabled:
        raise HTTPException(
            status_code=403,
            detail="Chat-Anhänge sind durch die Plattform-Administration deaktiviert.",
        )

    frage = frage.strip()
    if not frage and not uploaded_payloads:
        raise HTTPException(status_code=422, detail="Leere Nachricht")

    can_edit = await has_min_role(db, project, user, ProjectRole.EDITOR)
    attachments: list[dict] = []
    docs_to_enqueue: list[uuid.UUID] = []
    if uploaded_payloads:
        try:
            attachments, docs_to_enqueue = await save_uploaded_attachments(
                db,
                project,
                user,
                cfg,
                uploaded_payloads,
                embed_into_project=in_wissensbasis,
                can_edit=can_edit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not frage and attachments:
        frage = (
            "Bitte analysiere den Anhang."
            if len(attachments) == 1
            else "Bitte analysiere die Anhänge."
        )

    msg = await add_message(db, session, MessageRole.USER, frage, attachments=attachments)
    await db.commit()
    if docs_to_enqueue:
        await enqueue_embedded_documents(docs_to_enqueue)

    return render(
        request,
        "partials/_chat_austausch.html",
        {
            "project": project,
            "chat": session,
            "message_id": msg.id,
            "frage": frage,
            "attachments": attachments,
            "can_edit": can_edit,
        },
    )


@router.get("/projects/{project_id}/chats/{chat_id}/attachments/{attachment_id}")
async def chat_attachment_download(
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
    attachment_id: str,
) -> Response:
    """Liefert einen Chat-Anhang (Bildvorschau oder Dokument-Download) aus."""
    session = await _own_session(db, chat_id, project, user)
    target: dict | None = None
    for msg in session.messages:
        for att in msg.attachments or []:
            if att.get("id") == attachment_id:
                target = att
                break
        if target is not None:
            break
    if target is None or not target.get("file_path"):
        raise HTTPException(status_code=404, detail="Anhang nicht gefunden")
    try:
        data = storage.read_file(str(target["file_path"]))
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Anhangsdatei nicht gefunden") from exc

    is_image = target.get("kind") == "image"
    mime = str(target.get("content_type") or "application/octet-stream")
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"}
    if not is_image:
        safe_name = str(target.get("filename") or "anhang").replace('"', "_")
        headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    return Response(content=data, media_type=mime, headers=headers)


@router.post(
    "/projects/{project_id}/chats/{chat_id}/messages/{message_id}/attachments/{attachment_id}/embed",
    response_class=HTMLResponse,
)
async def chat_attachment_embed(
    request: Request,
    project: ProjectViewer,
    user: CurrentUser,
    db: Db,
    chat_id: uuid.UUID,
    message_id: uuid.UUID,
    attachment_id: str,
) -> HTMLResponse:
    """Bettet einen Chat-Anhang nachträglich in die Projekt-Wissensbasis (Vektor-DB) ein."""
    if not await has_min_role(db, project, user, ProjectRole.EDITOR):
        raise HTTPException(status_code=403, detail="Bearbeiter-Rolle erforderlich")
    session = await _own_session(db, chat_id, project, user)
    msg = await db.get(ChatMessage, message_id)
    if msg is None or msg.session_id != session.id:
        raise HTTPException(status_code=404, detail="Nachricht nicht gefunden")

    cfg = await get_runtime_config(db)
    try:
        att, doc = await embed_attachment_from_message(db, project, user, cfg, msg, attachment_id)
        await db.commit()
        await enqueue_single_document(doc)
        return render(
            request,
            "partials/_chat_attachment_embed_status.html",
            {"project": project, "att": att, "ok": True, "error": None},
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        return render(
            request,
            "partials/_chat_attachment_embed_status.html",
            {"project": project, "att": None, "ok": False, "error": str(exc)},
            status_code=200,
        )


@router.post("/projects/{project_id}/chats/{chat_id}/als-dokument")
async def chat_to_document(
    project: ProjectViewer, user: CurrentUser, db: Db, chat_id: uuid.UUID
) -> RedirectResponse:
    """Fasst den Chat per KI zusammen und legt ein bearbeitbares Editor-Dokument an."""
    if not await has_min_role(db, project, user, ProjectRole.EDITOR):
        raise HTTPException(status_code=403, detail="Bearbeiter-Rolle erforderlich")
    session = await _own_session(db, chat_id, project, user)
    if not transcript_for(session).strip():
        raise HTTPException(status_code=422, detail="Der Chat enthält noch keine Nachrichten.")

    # Die eigentliche Zusammenfassung läuft im Worker (Queue) — der Klick legt
    # nur das Platzhalter-Dokument an und blockiert die Oberfläche nicht. Der
    # Editor-Long-Poll ersetzt den Platzhalter, sobald der Job fertig ist.
    title = f"Zusammenfassung: {session.title or 'Chat'}"[:300]
    doc = await create_editor_document(db, project.id, user, title, is_private=False)
    doc = await save_editor_document(db, doc, user, PLATZHALTER_HTML, doc.version)
    await audit(
        db,
        "editor_document.from_chat",
        actor_user_id=user.id,
        project_id=project.id,
        target_type="editor_document",
        target_id=str(doc.id),
        meta={"chat_id": str(chat_id)},
    )
    await db.commit()
    # Erst nach dem Commit einreihen — der Worker muss die Zeilen sehen.
    from govdesk.workers.tasks import summarize_chat

    await summarize_chat.defer_async(
        chat_id=str(chat_id), document_id=str(doc.id), user_id=str(user.id)
    )
    return RedirectResponse(f"/projects/{project.id}/editor/{doc.id}", status_code=303)


@router.get("/projects/{project_id}/chats/{chat_id}/stream")
async def chat_stream(
    project: ProjectViewer, user: CurrentUser, db: Db, chat_id: uuid.UUID
) -> StreamingResponse:
    session = await _own_session(db, chat_id, project, user)
    last = await last_message(db, session.id)
    if last is None or last.role != MessageRole.USER:
        # Nichts zu beantworten (z. B. Reload) — sofort abschließen
        async def empty():
            yield "event: done\ndata: \n\n"

        return StreamingResponse(empty(), media_type="text/event-stream")

    can_manage = await has_min_role(db, project, user, ProjectRole.ADMIN)
    return StreamingResponse(
        stream_answer(
            project,
            session.id,
            last.content,
            show_retrieval_details=can_manage,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
