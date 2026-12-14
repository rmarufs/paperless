"""Add optional hl_start and hl_end highlight span columns to message_citations.

Revision ID: 0011_citation_highlight_span
Revises: 0010_smart_search_and_structure
Create Date: 2026-12-14 17:15:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_citation_highlight_span"
down_revision: str | Sequence[str] | None = "0010_smart_search_and_structure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "message_citations",
        sa.Column("hl_start", sa.Integer(), nullable=True),
        schema="app",
    )
    op.add_column(
        "message_citations",
        sa.Column("hl_end", sa.Integer(), nullable=True),
        schema="app",
    )
    op.create_check_constraint(
        "ck_message_citations_hl_span",
        "message_citations",
        "(hl_start IS NULL AND hl_end IS NULL) OR "
        "(hl_start IS NOT NULL AND hl_end IS NOT NULL AND hl_start >= 0 AND hl_end > hl_start)",
        schema="app",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_message_citations_hl_span",
        "message_citations",
        schema="app",
        type_="check",
    )
    op.drop_column("message_citations", "hl_end", schema="app")
    op.drop_column("message_citations", "hl_start", schema="app")
