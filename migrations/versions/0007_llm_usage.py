"""Create llm_usage table with RLS, permissions, index, and message owner trigger.

Revision ID: 0007_llm_usage
Revises: 0006_file_last_opened_from
Create Date: 2026-11-29 23:34:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_llm_usage"
down_revision: str | Sequence[str] | None = "0006_file_last_opened_from"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_usage",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column(
            "prompt_tokens",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "completion_tokens",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "calls",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("prompt_tokens >= 0", name="ck_llm_usage_prompt_tokens"),
        sa.CheckConstraint("completion_tokens >= 0", name="ck_llm_usage_completion_tokens"),
        sa.CheckConstraint("calls >= 1", name="ck_llm_usage_calls"),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["app.messages.id"],
            name="fk_llm_usage_message_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_llm_usage"),
        schema="app",
    )
    op.create_index(
        "ix_llm_usage_user_id_created_at",
        "llm_usage",
        ["user_id", "created_at"],
        unique=False,
        schema="app",
    )

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.llm_usage TO paperless_app")
    op.execute("ALTER TABLE app.llm_usage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE app.llm_usage FORCE ROW LEVEL SECURITY")

    cond = "user_id = app.current_user_id()"
    op.execute(f"CREATE POLICY llm_usage_select_policy ON app.llm_usage FOR SELECT USING ({cond})")
    op.execute(
        f"CREATE POLICY llm_usage_insert_policy ON app.llm_usage FOR INSERT WITH CHECK ({cond})"
    )
    op.execute(
        f"CREATE POLICY llm_usage_update_policy ON app.llm_usage "
        f"FOR UPDATE USING ({cond}) WITH CHECK ({cond})"
    )
    op.execute(f"CREATE POLICY llm_usage_delete_policy ON app.llm_usage FOR DELETE USING ({cond})")

    op.execute(
        """
        CREATE OR REPLACE FUNCTION app.enforce_llm_usage_message_owner()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.message_id IS NOT NULL THEN
                IF NOT EXISTS (
                    SELECT 1
                    FROM app.messages
                    WHERE id = NEW.message_id
                      AND user_id = NEW.user_id
                ) THEN
                    RAISE EXCEPTION 'Usage message_id must belong to the same user_id.'
                        USING ERRCODE = 'foreign_key_violation';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_llm_usage_message_owner
        BEFORE INSERT OR UPDATE ON app.llm_usage
        FOR EACH ROW
        EXECUTE FUNCTION app.enforce_llm_usage_message_owner();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_llm_usage_message_owner ON app.llm_usage")
    op.execute("DROP FUNCTION IF EXISTS app.enforce_llm_usage_message_owner()")

    for action in ("select", "insert", "update", "delete"):
        op.execute(f"DROP POLICY IF EXISTS llm_usage_{action}_policy ON app.llm_usage")
    op.execute("ALTER TABLE app.llm_usage NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE app.llm_usage DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL PRIVILEGES ON app.llm_usage FROM paperless_app")

    op.drop_index("ix_llm_usage_user_id_created_at", table_name="llm_usage", schema="app")
    op.drop_table("llm_usage", schema="app")
