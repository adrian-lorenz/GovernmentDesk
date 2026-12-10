# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""performance indexes

Revision ID: a3b4c5d6e7f8
Revises: f2a3b4c5d6e7
Create Date: 2026-12-10 21:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a3b4c5d6e7f8"
down_revision: str | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_audit_log_created_at_desc",
        "audit_log",
        [sa.text("created_at DESC")],
        if_not_exists=True,
    )
    op.create_index(
        "ix_chat_sessions_project_user_updated",
        "chat_sessions",
        ["project_id", "user_id", sa.text("updated_at DESC")],
        if_not_exists=True,
    )
    op.create_index(
        "ix_documents_project_status",
        "documents",
        ["project_id", "status"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_sessions_expires_at",
        "sessions",
        ["expires_at"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ix_sessions_expires_at", table_name="sessions", if_exists=True)
    op.drop_index("ix_documents_project_status", table_name="documents", if_exists=True)
    op.drop_index(
        "ix_chat_sessions_project_user_updated", table_name="chat_sessions", if_exists=True
    )
    op.drop_index("ix_audit_log_created_at_desc", table_name="audit_log", if_exists=True)
