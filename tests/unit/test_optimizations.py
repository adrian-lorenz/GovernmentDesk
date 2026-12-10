# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Tests für Sicherheits-, Performance- und UX-Optimierungen."""

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx
from starlette.datastructures import UploadFile

from govdesk.agents.crawler.fetch import fetch_page, new_client
from govdesk.core.app_settings import get_all_settings, invalidate_settings_cache, set_setting
from govdesk.core.net import UnsafeURLError, assert_safe_url, validate_url_sync
from govdesk.core.ratelimit import client_ip
from govdesk.core.uploads import UploadTooLargeError, read_upload_limited
from govdesk.porting import _safe_zip_read, _validate_archive_safety


class TestSSRFProtection:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/admin",
            "http://localhost:8000/secret",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "http://192.168.1.5/",
            "http://[::1]/",
            "http://postgres.internal:5432/",
            "http://printer.local/",
            "ftp://example.com/file.txt",
            "file:///etc/passwd",
        ],
    )
    def test_blocks_private_and_non_http_urls(self, url: str):
        with pytest.raises(UnsafeURLError):
            validate_url_sync(url, allow_private=False)

    def test_allows_private_when_explicitly_enabled(self):
        assert (
            validate_url_sync("http://10.10.0.5/intranet", allow_private=True)
            == "http://10.10.0.5/intranet"
        )

    def test_public_ip_allowed(self):
        assert validate_url_sync("https://93.184.216.34/page") == "https://93.184.216.34/page"

    async def test_async_blocks_metadata_service(self):
        with pytest.raises(UnsafeURLError):
            await assert_safe_url("http://169.254.169.254/latest/meta-data/")

    async def test_crawler_blocks_ssrf_redirect_hop(self, monkeypatch: pytest.MonkeyPatch):
        async def _fake_assert_safe(url: str, *, allow_private: bool = False) -> str:
            if "169.254.169.254" in url or "127.0.0.1" in url:
                raise UnsafeURLError("Ziel-IP blockiert")
            return url

        monkeypatch.setattr("govdesk.agents.crawler.fetch.assert_safe_url", _fake_assert_safe)

        with respx.mock(assert_all_called=False) as router:
            router.get("https://public.example.org/start").mock(
                return_value=httpx.Response(
                    302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
                )
            )
            async with new_client() as client:
                with pytest.raises(UnsafeURLError):
                    await fetch_page(
                        client, "https://public.example.org/start", allow_private=False
                    )


class TestBoundedUploads:
    async def test_read_upload_within_limit(self):
        upload = UploadFile(file=io.BytesIO(b"hello world"), filename="note.txt")
        data = await read_upload_limited(upload, 1024)
        assert data == b"hello world"

    async def test_read_upload_exceeds_limit_raises(self):
        upload = UploadFile(file=io.BytesIO(b"x" * 2048), filename="big.bin")
        with pytest.raises(UploadTooLargeError):
            await read_upload_limited(upload, 1024)


class TestZipArchiveSafety:
    def _make_zip(self, entries: list[tuple[str, bytes]]) -> zipfile.ZipFile:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in entries:
                zf.writestr(name, content)
        buf.seek(0)
        return zipfile.ZipFile(buf, "r")

    def test_rejects_path_traversal(self):
        with self._make_zip([("../evil.txt", b"boom")]) as zf:
            with pytest.raises(ValueError, match="Unzulässiger Pfad"):
                _validate_archive_safety(zf)

    def test_rejects_absolute_path(self):
        with self._make_zip([("/etc/passwd", b"root")]) as zf:
            with pytest.raises(ValueError, match="Unzulässiger Pfad"):
                _validate_archive_safety(zf)

    def test_rejects_too_many_entries(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("govdesk.porting.MAX_ARCHIVE_FILES", 3)
        with self._make_zip([(f"f{i}.txt", b"ok") for i in range(4)]) as zf:
            with pytest.raises(ValueError, match="zu viele Einträge"):
                _validate_archive_safety(zf)

    def test_safe_zip_read_enforces_limit(self):
        with self._make_zip([("doc.txt", b"a" * 500)]) as zf:
            assert _safe_zip_read(zf, "doc.txt", max_bytes=500) == b"a" * 500
            with pytest.raises(ValueError, match="Größenlimit"):
                _safe_zip_read(zf, "doc.txt", max_bytes=100)


class TestSettingsCache:
    async def test_cache_hits_and_invalidates_on_write(self):
        invalidate_settings_cache()
        calls = 0

        class _FakeResult:
            def __init__(self, rows):
                self._rows = rows

            def all(self):
                return self._rows

        class _FakeDB:
            def __init__(self):
                self.rows = [("platform_name", "Behörde A")]

            async def execute(self, _stmt):
                nonlocal calls
                calls += 1
                return _FakeResult(self.rows)

        db = _FakeDB()
        first = await get_all_settings(db)  # type: ignore[arg-type]
        second = await get_all_settings(db)  # type: ignore[arg-type]
        assert first == {"platform_name": "Behörde A"}
        assert second == {"platform_name": "Behörde A"}
        assert calls == 1

        db.rows = [("platform_name", "Behörde B")]
        await set_setting(db, "platform_name", "Behörde B")  # type: ignore[arg-type]
        third = await get_all_settings(db)  # type: ignore[arg-type]
        assert third == {"platform_name": "Behörde B"}
        assert calls == 3  # 1 initial read + 1 upsert + 1 refreshed read
        invalidate_settings_cache()


class TestTrustedProxyRateLimit:
    def _req(self, host: str, xff: str | None = None):
        headers = {"x-forwarded-for": xff} if xff else {}
        return SimpleNamespace(client=SimpleNamespace(host=host), headers=headers)

    def test_ignores_xff_when_not_trusted(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            "govdesk.core.ratelimit.get_settings",
            lambda: SimpleNamespace(trusted_proxy=False),
        )
        req = self._req("172.18.0.5", "203.0.113.42, 10.0.0.1")
        assert client_ip(req) == "172.18.0.5"  # type: ignore[arg-type]

    def test_uses_xff_when_trusted(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            "govdesk.core.ratelimit.get_settings",
            lambda: SimpleNamespace(trusted_proxy=True),
        )
        req = self._req("172.18.0.5", "203.0.113.42, 10.0.0.1")
        assert client_ip(req) == "203.0.113.42"  # type: ignore[arg-type]


def test_chat_template_has_stop_search_and_rename_controls():
    tpl = Path("src/govdesk/web/templates/chats/chat.html").read_text(encoding="utf-8")
    assert 'id="gd-chat-stop-btn"' in tpl
    assert 'data-gd-chat-filter="#gd-chat-liste"' in tpl
    assert 'id="gd-chat-rename-dialog"' in tpl
    assert "/rename" in tpl
    assert "onkeydown=" not in tpl
