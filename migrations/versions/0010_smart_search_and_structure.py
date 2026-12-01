"""Add unaccent multilingual normalization, chunk trigram index, and file structure column.

Revision ID: 0010_smart_search_and_structure
Revises: 0009_pg_trgm_search_path
Create Date: 2026-12-01 18:20:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_smart_search_and_structure"
down_revision: str | Sequence[str] | None = "0009_pg_trgm_search_path"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            unaccent_schema text;
            trgm_schema text;
            path_parts text[] := ARRAY['app', 'public', 'extensions'];
            dict_ref text;
            fn_sql text;
        BEGIN
            SELECT n.nspname
            INTO unaccent_schema
            FROM pg_extension e
            JOIN pg_namespace n ON n.oid = e.extnamespace
            WHERE e.extname = 'unaccent';

            IF unaccent_schema IS NULL THEN
                IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN
                    EXECUTE 'CREATE EXTENSION IF NOT EXISTS unaccent SCHEMA extensions';
                ELSE
                    EXECUTE 'CREATE EXTENSION IF NOT EXISTS unaccent';
                END IF;

                SELECT n.nspname
                INTO unaccent_schema
                FROM pg_extension e
                JOIN pg_namespace n ON n.oid = e.extnamespace
                WHERE e.extname = 'unaccent';
            END IF;

            IF unaccent_schema IS NOT NULL AND unaccent_schema <> 'pg_catalog' THEN
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO paperless_app', unaccent_schema);
                IF NOT (unaccent_schema = ANY(path_parts)) THEN
                    path_parts := array_append(path_parts, unaccent_schema);
                END IF;
            END IF;

            SELECT n.nspname
            INTO trgm_schema
            FROM pg_extension e
            JOIN pg_namespace n ON n.oid = e.extnamespace
            WHERE e.extname = 'pg_trgm';

            IF trgm_schema IS NOT NULL
               AND trgm_schema <> 'pg_catalog'
               AND NOT (trgm_schema = ANY(path_parts)) THEN
                path_parts := array_append(path_parts, trgm_schema);
            END IF;

            EXECUTE format(
                'ALTER ROLE paperless_app SET search_path = %s',
                array_to_string(path_parts, ', ')
            );

            dict_ref := format('%I.unaccent', unaccent_schema);
            fn_sql := format(
                $body$
                CREATE OR REPLACE FUNCTION app.normalize_search_text(input text)
                RETURNS text
                LANGUAGE sql
                IMMUTABLE
                PARALLEL SAFE
                AS $fn$
                    SELECT translate(
                        replace(
                            %1$I.unaccent(
                                %2$L::regdictionary,
                                replace(
                                    replace(
                                        lower(normalize(coalesce(input, ''), NFC)),
                                        chr(1),
                                        ' '
                                    ),
                                    'й',
                                    chr(1)
                                )
                            ),
                            chr(1),
                            'й'
                        ),
                        'ёӣӯҳҷқғ',
                        'еиухчкг'
                    );
                $fn$;
                $body$,
                unaccent_schema,
                dict_ref
            );
            EXECUTE fn_sql;
        END
        $$;
        """
    )
    op.execute("GRANT EXECUTE ON FUNCTION app.normalize_search_text(text) TO paperless_app")

    op.add_column(
        "file_contents",
        sa.Column(
            "structure",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        schema="app",
    )

    op.add_column(
        "chunks",
        sa.Column(
            "normalized_content",
            sa.Text(),
            sa.Computed(
                "app.normalize_search_text(coalesce(content, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        schema="app",
    )
    op.create_index(
        "ix_chunks_normalized_content_trgm",
        "chunks",
        ["normalized_content"],
        unique=False,
        schema="app",
        postgresql_using="gin",
        postgresql_ops={"normalized_content": "gin_trgm_ops"},
    )

    op.drop_index("ix_chunks_tsv", table_name="chunks", schema="app")
    op.drop_column("chunks", "tsv", schema="app")
    op.add_column(
        "chunks",
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('russian', coalesce(content, '')) || "
                "to_tsvector('english', coalesce(content, '')) || "
                "to_tsvector('simple', app.normalize_search_text(coalesce(content, '')))",
                persisted=True,
            ),
            nullable=False,
        ),
        schema="app",
    )
    op.create_index(
        "ix_chunks_tsv",
        "chunks",
        ["tsv"],
        unique=False,
        schema="app",
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index("ix_chunks_tsv", table_name="chunks", schema="app")
    op.drop_column("chunks", "tsv", schema="app")
    op.add_column(
        "chunks",
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('russian', coalesce(content, '')) || "
                "to_tsvector('english', coalesce(content, '')) || "
                "to_tsvector('simple', coalesce(content, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        schema="app",
    )
    op.create_index(
        "ix_chunks_tsv",
        "chunks",
        ["tsv"],
        unique=False,
        schema="app",
        postgresql_using="gin",
    )

    op.drop_index("ix_chunks_normalized_content_trgm", table_name="chunks", schema="app")
    op.drop_column("chunks", "normalized_content", schema="app")
    op.drop_column("file_contents", "structure", schema="app")

    op.execute("REVOKE EXECUTE ON FUNCTION app.normalize_search_text(text) FROM paperless_app")
    op.execute("DROP FUNCTION IF EXISTS app.normalize_search_text(text)")
    op.execute("DROP EXTENSION IF EXISTS unaccent")
