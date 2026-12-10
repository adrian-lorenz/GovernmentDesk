# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Rendert die produktiven Templates mit Beispieldaten ohne externe Dienste."""

from asyncio import sleep
from datetime import datetime
from socket import create_server
from types import SimpleNamespace

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from govdesk.web.deps import STATIC_DIR, render
from govdesk.web.security_headers import SecurityHeadersMiddleware

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SecurityHeadersMiddleware)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

TIMESTAMP = datetime(2026, 12, 10, 9)
PROJECT = SimpleNamespace(
    id="demo",
    name="Digitale Verwaltung",
    description="Leitfäden zur Verwaltungsdigitalisierung.",
)
CHAT = SimpleNamespace(id="akten", title="Digitale Aktenführung", updated_at=TIMESTAMP)
CITATION = {
    "document_id": "leitfaden",
    "chunk_index": 0,
    "filename": "Leitfaden.pdf",
    "number": 1,
    "page_no": 5,
    "snippet": "Ein digitaler Vorgang ist nachvollziehbar zu dokumentieren.",
}
ANSWER = SimpleNamespace(
    role="assistant",
    citations=[CITATION],
    model_knowledge_used=False,
    model_chat_used=False,
    html="<p>Die Vorgänge werden digital dokumentiert.</p>",
)
EDITOR_DOC = SimpleNamespace(
    id="leitfaden",
    title="Leitfaden zur Aktenführung",
    content="<h1>Digitale Aktenführung</h1><p>Eingehende Schreiben dokumentieren.</p>",
    version=1,
    is_private=False,
    folder_id=None,
    updated_at=TIMESTAMP,
    updated_by=None,
)


def render_demo(request: Request, template: str, **context: object) -> HTMLResponse:
    request.state.user = SimpleNamespace(username="Demo", is_platform_admin=True)
    return render(request, template, context)


@app.get("/")
async def home(request: Request) -> HTMLResponse:
    return render_demo(request, "home.html")


@app.get("/login")
async def login(request: Request) -> HTMLResponse:
    return render(request, "auth/login.html")


@app.get("/projects")
async def projects(request: Request) -> HTMLResponse:
    project = SimpleNamespace(project=PROJECT, documents=7, members=2, last_used=TIMESTAMP)
    return render_demo(request, "projects/liste.html", projects=[project])


@app.get("/projects/demo")
@app.get("/projects/demo/chats/akten")
async def chat(request: Request) -> HTMLResponse:
    return render_demo(
        request,
        "chats/chat.html",
        project=PROJECT,
        chat=CHAT,
        messages=[ANSWER],
        chats=[CHAT],
        chat_configs=[],
        current_config=None,
        can_edit=True,
        can_manage=True,
        editor_visible=True,
    )


@app.get("/projects/demo/documents/leitfaden/passage")
async def passage(request: Request) -> HTMLResponse:
    return render_demo(
        request,
        "partials/_quelle_modal.html",
        project=PROJECT,
        document=SimpleNamespace(filename=CITATION["filename"], source_url=None),
        target=SimpleNamespace(page_no=5, text=CITATION["snippet"], heading_path=None),
        page_highlight=None,
    )


@app.post("/projects/demo/chats/akten/delete")
async def delete_chat() -> Response:
    return Response(status_code=204)


@app.get("/projects/demo/editor")
async def document_library(request: Request) -> HTMLResponse:
    return render_demo(
        request,
        "projects/editor_liste.html",
        project=PROJECT,
        can_edit=True,
        sichtbar={"editor"},
        folder=None,
        crumbs=[],
        folders=[SimpleNamespace(id="archiv", name="Archiv")],
        docs=[EDITOR_DOC],
        names={},
    )


@app.get("/projects/demo/editor/leitfaden")
async def document_editor(request: Request, read_only: bool = False) -> HTMLResponse:
    return render_demo(
        request,
        "projects/editor.html",
        project=PROJECT,
        doc=EDITOR_DOC,
        can_edit=not read_only,
        sichtbar={"editor"},
    )


@app.get("/projects/demo/editor/leitfaden/poll")
async def poll_document() -> Response:
    await sleep(1)
    return Response(status_code=204)


if __name__ == "__main__":
    with create_server(("127.0.0.1", 0)) as socket:
        print(f"http://127.0.0.1:{socket.getsockname()[1]}", flush=True)
        uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[socket])
