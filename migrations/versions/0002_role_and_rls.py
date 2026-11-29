"""Create paperless_app role, permissions, current_user_id(), and RLS policies.

Revision ID: 0002_role_and_rls
Revises: 0001_schema_and_tables
Create Date: 2026-11-29 18:52:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_role_and_rls"
down_revision: str | Sequence[str] | None = "0001_schema_and_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES_WITH_USER_ID: tuple[str, ...] = (
    "collections",
    "files",
    "file_contents",
    "chunks",
    "chats",
    "messages",
    "message_citations",
)


def _enable_rls_for_table(table: str, user_col: str) -> None:
    op.execute(f"ALTER TABLE app.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE app.{table} FORCE ROW LEVEL SECURITY")

    cond = f"{user_col} = app.current_user_id()"
    op.execute(f"CREATE POLICY {table}_select_policy ON app.{table} FOR SELECT USING ({cond})")
    op.execute(f"CREATE POLICY {table}_insert_policy ON app.{table} FOR INSERT WITH CHECK ({cond})")
    op.execute(
        f"CREATE POLICY {table}_update_policy ON app.{table} "
        f"FOR UPDATE USING ({cond}) WITH CHECK ({cond})"
    )
    op.execute(f"CREATE POLICY {table}_delete_policy ON app.{table} FOR DELETE USING ({cond})")


def _disable_rls_for_table(table: str) -> None:
    for action in ("select", "insert", "update", "delete"):
        op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON app.{table}")
    op.execute(f"ALTER TABLE app.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE app.{table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'paperless_app') THEN
                CREATE ROLE paperless_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            ELSE
                ALTER ROLE paperless_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            END IF;
        END
        $$;
        """
    )

    op.execute("REVOKE CREATE ON SCHEMA public FROM paperless_app")
    op.execute("REVOKE ALL ON SCHEMA app FROM paperless_app")
    op.execute("GRANT USAGE ON SCHEMA app TO paperless_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO paperless_app")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA app "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO paperless_app"
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION app.current_user_id()
        RETURNS uuid
        LANGUAGE sql
        STABLE
        AS $$
            SELECT NULLIF(current_setting('app.user_id', true), '')::uuid;
        $$;
        """
    )
    op.execute("GRANT EXECUTE ON FUNCTION app.current_user_id() TO paperless_app")

    _enable_rls_for_table("profiles", "id")
    for table in _TABLES_WITH_USER_ID:
        _enable_rls_for_table(table, "user_id")


def downgrade() -> None:
    for table in reversed(_TABLES_WITH_USER_ID):
        _disable_rls_for_table(table)
    _disable_rls_for_table("profiles")

    op.execute("REVOKE EXECUTE ON FUNCTION app.current_user_id() FROM paperless_app")
    op.execute("DROP FUNCTION IF EXISTS app.current_user_id()")

    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA app "
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM paperless_app"
    )
    op.execute("REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM paperless_app")
    op.execute("REVOKE USAGE ON SCHEMA app FROM paperless_app")
