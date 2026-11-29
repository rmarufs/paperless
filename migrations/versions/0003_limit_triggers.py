"""Add triggers enforcing 100 files limit and 14 chats rotation per user.

Revision ID: 0003_limit_triggers
Revises: 0002_role_and_rls
Create Date: 2026-11-29 18:54:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003_limit_triggers"
down_revision: str | Sequence[str] | None = "0002_role_and_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION app.enforce_files_limit()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            files_count integer;
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext('app.files'), hashtext(NEW.user_id::text));

            SELECT count(*)
            INTO files_count
            FROM app.files
            WHERE user_id = NEW.user_id;

            IF files_count >= 100 THEN
                RAISE EXCEPTION 'File limit exceeded: maximum 100 files per user allowed.'
                    USING ERRCODE = 'check_violation';
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_files_enforce_limit
        BEFORE INSERT ON app.files
        FOR EACH ROW
        EXECUTE FUNCTION app.enforce_files_limit();
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION app.enforce_chats_limit()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            chats_count integer;
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext('app.chats'), hashtext(NEW.user_id::text));

            SELECT count(*)
            INTO chats_count
            FROM app.chats
            WHERE user_id = NEW.user_id;

            IF chats_count >= 14 THEN
                DELETE FROM app.chats
                WHERE id IN (
                    SELECT id
                    FROM app.chats
                    WHERE user_id = NEW.user_id
                    ORDER BY created_at ASC, id ASC
                    LIMIT (chats_count - 13)
                );
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_chats_enforce_limit
        BEFORE INSERT ON app.chats
        FOR EACH ROW
        EXECUTE FUNCTION app.enforce_chats_limit();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_chats_enforce_limit ON app.chats")
    op.execute("DROP FUNCTION IF EXISTS app.enforce_chats_limit()")

    op.execute("DROP TRIGGER IF EXISTS trg_files_enforce_limit ON app.files")
    op.execute("DROP FUNCTION IF EXISTS app.enforce_files_limit()")
