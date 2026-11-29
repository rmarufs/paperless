"""Add replace_status columns to files and startup recovery function.

Revision ID: 0005_file_replace_columns
Revises: 0004_composite_foreign_keys
Create Date: 2026-11-29 22:25:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_file_replace_columns"
down_revision: str | Sequence[str] | None = "0004_composite_foreign_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "files",
        sa.Column("replace_status", sa.Text(), nullable=True),
        schema="app",
    )
    op.add_column(
        "files",
        sa.Column("replace_error_message", sa.Text(), nullable=True),
        schema="app",
    )
    op.create_check_constraint(
        "ck_files_replace_status",
        "files",
        "replace_status IS NULL OR replace_status IN ('processing', 'error')",
        schema="app",
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION app.mark_interrupted_processing_files()
        RETURNS integer
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = app, pg_temp
        AS $$
        DECLARE
            affected_count integer;
        BEGIN
            UPDATE app.files
            SET
                status = CASE
                    WHEN status = 'processing' THEN 'error'
                    ELSE status
                END,
                error_message = CASE
                    WHEN status = 'processing' THEN 'processing_interrupted'
                    ELSE error_message
                END,
                replace_status = CASE
                    WHEN replace_status = 'processing' THEN 'error'
                    ELSE replace_status
                END,
                replace_error_message = CASE
                    WHEN replace_status = 'processing' THEN 'processing_interrupted'
                    ELSE replace_error_message
                END,
                updated_at = pg_catalog.now()
            WHERE status = 'processing' OR replace_status = 'processing';

            GET DIAGNOSTICS affected_count = ROW_COUNT;
            RETURN affected_count;
        END;
        $$;
        """
    )
    op.execute("REVOKE ALL ON FUNCTION app.mark_interrupted_processing_files() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION app.mark_interrupted_processing_files() TO paperless_app")


def downgrade() -> None:
    op.execute(
        "REVOKE EXECUTE ON FUNCTION app.mark_interrupted_processing_files() FROM paperless_app"
    )
    op.execute("DROP FUNCTION IF EXISTS app.mark_interrupted_processing_files()")
    op.drop_constraint("ck_files_replace_status", "files", schema="app", type_="check")
    op.drop_column("files", "replace_error_message", schema="app")
    op.drop_column("files", "replace_status", schema="app")
