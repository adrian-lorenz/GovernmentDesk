# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from selectolax.lexbor import LexborHTMLParser

from govdesk.auth.deps import get_db
from govdesk.main import create_app


class _FakeResult:
    def all(self):
        return []

    def scalar_one_or_none(self):
        return None


class _FakeAsyncSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, *_args, **_kwargs):
        return _FakeResult()

    async def commit(self):
        return None


@pytest.fixture()
def offline_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Startet die FastAPI-App ohne laufende PostgreSQL-Instanz."""
    import govdesk.core.app_settings as app_settings_mod
    import govdesk.main as main_mod
    import govdesk.web.middleware as mw_mod
    import govdesk.workers.app as worker_app_mod

    @asynccontextmanager
    async def _noop_open_async() -> AsyncIterator[None]:
        yield

    def _fake_factory():
        return _FakeAsyncSession()

    async def _fake_admin_exists(_db) -> bool:
        return True

    async def _fake_get_all_settings(_db, **_kwargs) -> dict:
        return {}

    monkeypatch.setattr(worker_app_mod.queue, "open_async", _noop_open_async)
    monkeypatch.setattr(main_mod, "get_session_factory", lambda: _fake_factory)
    monkeypatch.setattr(mw_mod, "get_session_factory", lambda: _fake_factory)
    monkeypatch.setattr(mw_mod, "admin_exists", _fake_admin_exists)
    monkeypatch.setattr(mw_mod, "get_all_settings", _fake_get_all_settings)
    app_settings_mod.invalidate_settings_cache()

    app = create_app()

    async def _override_get_db():
        yield _FakeAsyncSession()

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as client:
        yield client


def test_healthz_antwortet(offline_client: TestClient):
    response = offline_client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_startseite_rendert_deutsch(offline_client: TestClient):
    response = offline_client.get("/")
    assert response.status_code == 200
    assert "GovDesk" in response.text
    assert 'lang="de"' in response.text


@pytest.mark.parametrize("path", ["/", "/login"])
def test_sprunglink_verweist_auf_fokussierbaren_hauptinhalt(offline_client: TestClient, path: str):
    response = offline_client.get(path)
    assert response.status_code == 200
    html = LexborHTMLParser(response.text)
    (main,) = html.css("main")
    assert main.attributes["tabindex"] == "-1"
    skip = html.css_first(f'a[href="#{main.attributes["id"]}"]')
    assert skip is not None
    assert skip.text(strip=True)
    assert len(main.css("h1")) == 1


def test_statische_assets_vorhanden(offline_client: TestClient):
    for pfad in (
        "/static/js/htmx.min.js",
        "/static/css/kern.min.css",
        "/static/fonts/material-symbols-outlined.woff2",
        "/static/fonts/fira-sans/FiraSans-Regular.woff2",
    ):
        assert offline_client.get(pfad).status_code == 200, pfad
