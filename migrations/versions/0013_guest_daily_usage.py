"""Add guest_daily_usage counter table for global daily guest question ceiling.

Revision ID: 0013_guest_daily_usage
Revises: 0012_guest_profiles
Create Date: 2026-12-14 22:35:00

``guest_daily_usage`` keeps one aggregate counter row per UTC date across all guests
so the application can enforce ``GUEST_DAILY_QUESTIONS_LIMIT`` atomically without
bypassing RLS on ``llm_usage`` or exposing other users' rows. It has no ``user_id``
and stores no user data, so RLS is intentionally not enabled on it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_guest_daily_usage"
down_revision: str | Sequence[str] | None = "0012_guest_profiles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guest_daily_usage",
        sa.Column("usage_date", sa.Date(), nullable=False),
        sa.Column(
            "questions_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "questions_count >= 0",
            name="ck_guest_daily_usage_questions_count",
        ),
        sa.PrimaryKeyConstraint("usage_date", name="pk_guest_daily_usage"),
        schema="app",
    )

    op.execute("REVOKE ALL PRIVILEGES ON app.guest_daily_usage FROM paperless_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.guest_daily_usage TO paperless_app")


def downgrade() -> None:
    op.execute("REVOKE ALL PRIVILEGES ON app.guest_daily_usage FROM paperless_app")
    op.drop_table("guest_daily_usage", schema="app")
