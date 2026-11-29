"""Increase files.size_bytes CHECK limit from 5 MB to 9 MB (9 437 184 bytes).

Revision ID: 0008_file_size_limit_9mb
Revises: 0007_llm_usage
Create Date: 2026-11-29 23:49:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_file_size_limit_9mb"
down_revision: str | Sequence[str] | None = "0007_llm_usage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_files_size_bytes", "files", schema="app", type_="check")
    op.create_check_constraint(
        "ck_files_size_bytes",
        "files",
        "size_bytes >= 1 AND size_bytes <= 9437184",
        schema="app",
    )


def downgrade() -> None:
    op.drop_constraint("ck_files_size_bytes", "files", schema="app", type_="check")
    op.create_check_constraint(
        "ck_files_size_bytes",
        "files",
        "size_bytes >= 1 AND size_bytes <= 5242880",
        schema="app",
    )
