"""Add last_opened_from column to files.

Revision ID: 0006_file_last_opened_from
Revises: 0005_file_replace_columns
Create Date: 2026-11-29 23:10:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_file_last_opened_from"
down_revision: str | Sequence[str] | None = "0005_file_replace_columns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "files",
        sa.Column("last_opened_from", sa.Text(), nullable=True),
        schema="app",
    )
    op.create_check_constraint(
        "ck_files_last_opened_from",
        "files",
        "last_opened_from IS NULL OR last_opened_from IN ('files', 'chat')",
        schema="app",
    )


def downgrade() -> None:
    op.drop_constraint("ck_files_last_opened_from", "files", schema="app", type_="check")
    op.drop_column("files", "last_opened_from", schema="app")
