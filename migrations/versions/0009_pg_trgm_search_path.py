"""Ensure paperless_app can resolve pg_trgm in Supabase extensions schema.

Revision ID: 0009_pg_trgm_search_path
Revises: 0008_file_size_limit_9mb
Create Date: 2026-11-30 15:20:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009_pg_trgm_search_path"
down_revision: str | Sequence[str] | None = "0008_file_size_limit_9mb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            trgm_schema text;
            target_path text;
        BEGIN
            SELECT n.nspname
            INTO trgm_schema
            FROM pg_extension e
            JOIN pg_namespace n ON n.oid = e.extnamespace
            WHERE e.extname = 'pg_trgm';

            IF trgm_schema IS NOT NULL AND trgm_schema <> 'pg_catalog' THEN
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO paperless_app', trgm_schema);
            END IF;

            IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
                GRANT USAGE ON SCHEMA extensions TO paperless_app;
            END IF;

            IF trgm_schema IS NOT NULL
               AND trgm_schema NOT IN ('app', 'public', 'extensions') THEN
                target_path := format('app, public, extensions, %I', trgm_schema);
            ELSE
                target_path := 'app, public, extensions';
            END IF;

            EXECUTE format('ALTER ROLE paperless_app SET search_path = %s', target_path);
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("ALTER ROLE paperless_app RESET search_path")
