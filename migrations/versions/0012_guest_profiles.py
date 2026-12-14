"""Add guest columns to profiles and guest_signups table for guest mode.

Revision ID: 0012_guest_profiles
Revises: 0011_citation_highlight_span
Create Date: 2026-12-14 19:30:00

Guest lifetime is computed as ``last_seen_at + GUEST_TTL_DAYS`` (no stored expiry column).
``guest_signups`` keeps only a salted IP hash and a timestamp for per-IP guest creation
limits. It has no ``user_id`` and rows are written before any user exists, so RLS is
intentionally not enabled on it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_guest_profiles"
down_revision: str | Sequence[str] | None = "0011_citation_highlight_span"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column(
            "is_guest",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        schema="app",
    )
    op.add_column(
        "profiles",
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        schema="app",
    )
    op.create_index(
        "ix_profiles_guest_last_seen",
        "profiles",
        ["last_seen_at"],
        unique=False,
        schema="app",
        postgresql_where=sa.text("is_guest"),
    )

    op.create_table(
        "guest_signups",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("ip_hash", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("length(ip_hash) > 0", name="ck_guest_signups_ip_hash"),
        sa.PrimaryKeyConstraint("id", name="pk_guest_signups"),
        schema="app",
    )
    op.create_index(
        "ix_guest_signups_ip_hash_created_at",
        "guest_signups",
        ["ip_hash", "created_at"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "ix_guest_signups_created_at",
        "guest_signups",
        ["created_at"],
        unique=False,
        schema="app",
    )

    # Default privileges from 0002 grant UPDATE as well; signups are append-only.
    op.execute("REVOKE ALL PRIVILEGES ON app.guest_signups FROM paperless_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON app.guest_signups TO paperless_app")


def downgrade() -> None:
    op.execute("REVOKE ALL PRIVILEGES ON app.guest_signups FROM paperless_app")
    op.drop_index("ix_guest_signups_created_at", table_name="guest_signups", schema="app")
    op.drop_index(
        "ix_guest_signups_ip_hash_created_at",
        table_name="guest_signups",
        schema="app",
    )
    op.drop_table("guest_signups", schema="app")

    op.drop_index("ix_profiles_guest_last_seen", table_name="profiles", schema="app")
    op.drop_column("profiles", "last_seen_at", schema="app")
    op.drop_column("profiles", "is_guest", schema="app")
