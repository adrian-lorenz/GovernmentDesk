# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Migrationen anwenden: Alembic + procrastinate-Schema (idempotent)."""

import asyncio
from pathlib import Path

from alembic.config import Config

from alembic import command

REPO_ROOT = Path(__file__).resolve().parents[3]


def run_migrations() -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    command.upgrade(cfg, "head")
    asyncio.run(_apply_procrastinate_schema())
    print("Migrationen angewendet.")


def _is_already_exists_error(exc: BaseException) -> bool:
    """Prüft die gesamte Exception-Kette (inkl. procrastinate ConnectorException.__cause__)."""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if type(current).__name__ in {"DuplicateObject", "DuplicateTable"}:
            return True
        if "already exists" in str(current).lower():
            return True
        current = current.__cause__ or current.__context__
    return False


async def _apply_procrastinate_schema() -> None:
    from procrastinate.exceptions import AlreadyEnqueued  # noqa: F401 — sanity import

    from govdesk.workers.app import queue

    async with queue.open_async():
        try:
            await queue.schema_manager.apply_schema_async()
        except Exception as exc:  # Schema existiert bereits
            if not _is_already_exists_error(exc):
                raise
