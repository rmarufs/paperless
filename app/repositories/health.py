from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class DbRolePrivileges:
    role_name: str
    is_superuser: bool
    bypass_rls: bool


class HealthRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ping(self) -> bool:
        await self._session.execute(text("SELECT 1"))
        return True

    async def get_current_role_privileges(self) -> DbRolePrivileges:
        result = await self._session.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
        )
        row = result.first()
        if row is None:
            msg = "Could not inspect current database role in pg_roles."
            raise RuntimeError(msg)
        return DbRolePrivileges(
            role_name=str(row[0]),
            is_superuser=bool(row[1]),
            bypass_rls=bool(row[2]),
        )
