"""Enforce same-user references via composite foreign keys and citation chunk trigger.

Revision ID: 0004_composite_foreign_keys
Revises: 0003_limit_triggers
Create Date: 2026-11-29 19:04:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004_composite_foreign_keys"
down_revision: str | Sequence[str] | None = "0003_limit_triggers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_collections_id_user_id",
        "collections",
        ["id", "user_id"],
        schema="app",
    )
    op.create_unique_constraint(
        "uq_files_id_user_id",
        "files",
        ["id", "user_id"],
        schema="app",
    )
    op.create_unique_constraint(
        "uq_chats_id_user_id",
        "chats",
        ["id", "user_id"],
        schema="app",
    )
    op.create_unique_constraint(
        "uq_messages_id_user_id",
        "messages",
        ["id", "user_id"],
        schema="app",
    )

    op.drop_constraint("fk_files_collection_id", "files", schema="app", type_="foreignkey")
    op.create_foreign_key(
        "fk_files_collection_id_user_id",
        "files",
        "collections",
        ["collection_id", "user_id"],
        ["id", "user_id"],
        source_schema="app",
        referent_schema="app",
        ondelete="RESTRICT",
    )

    op.drop_constraint(
        "fk_file_contents_file_id",
        "file_contents",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_file_contents_file_id_user_id",
        "file_contents",
        "files",
        ["file_id", "user_id"],
        ["id", "user_id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint("fk_chunks_file_id", "chunks", schema="app", type_="foreignkey")
    op.create_foreign_key(
        "fk_chunks_file_id_user_id",
        "chunks",
        "files",
        ["file_id", "user_id"],
        ["id", "user_id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint("fk_messages_chat_id", "messages", schema="app", type_="foreignkey")
    op.create_foreign_key(
        "fk_messages_chat_id_user_id",
        "messages",
        "chats",
        ["chat_id", "user_id"],
        ["id", "user_id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_message_citations_message_id",
        "message_citations",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_message_citations_message_id_user_id",
        "message_citations",
        "messages",
        ["message_id", "user_id"],
        ["id", "user_id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION app.enforce_message_citation_chunk_owner()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.chunk_id IS NOT NULL THEN
                IF NOT EXISTS (
                    SELECT 1
                    FROM app.chunks
                    WHERE id = NEW.chunk_id
                      AND user_id = NEW.user_id
                ) THEN
                    RAISE EXCEPTION 'Citation chunk_id must belong to the same user_id.'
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
        CREATE TRIGGER trg_message_citations_chunk_owner
        BEFORE INSERT OR UPDATE ON app.message_citations
        FOR EACH ROW
        EXECUTE FUNCTION app.enforce_message_citation_chunk_owner();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_message_citations_chunk_owner ON app.message_citations")
    op.execute("DROP FUNCTION IF EXISTS app.enforce_message_citation_chunk_owner()")

    op.drop_constraint(
        "fk_message_citations_message_id_user_id",
        "message_citations",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_message_citations_message_id",
        "message_citations",
        "messages",
        ["message_id"],
        ["id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_messages_chat_id_user_id",
        "messages",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_messages_chat_id",
        "messages",
        "chats",
        ["chat_id"],
        ["id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_chunks_file_id_user_id",
        "chunks",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_chunks_file_id",
        "chunks",
        "files",
        ["file_id"],
        ["id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_file_contents_file_id_user_id",
        "file_contents",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_file_contents_file_id",
        "file_contents",
        "files",
        ["file_id"],
        ["id"],
        source_schema="app",
        referent_schema="app",
        ondelete="CASCADE",
    )

    op.drop_constraint(
        "fk_files_collection_id_user_id",
        "files",
        schema="app",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_files_collection_id",
        "files",
        "collections",
        ["collection_id"],
        ["id"],
        source_schema="app",
        referent_schema="app",
        ondelete="RESTRICT",
    )

    op.drop_constraint("uq_messages_id_user_id", "messages", schema="app", type_="unique")
    op.drop_constraint("uq_chats_id_user_id", "chats", schema="app", type_="unique")
    op.drop_constraint("uq_files_id_user_id", "files", schema="app", type_="unique")
    op.drop_constraint("uq_collections_id_user_id", "collections", schema="app", type_="unique")
