import contextlib
from enum import StrEnum
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import set_rls_user
from app.repositories.collections import CollectionRepository, CollectionWithCount
from app.repositories.files import FileRepository

MAX_COLLECTIONS_PER_USER = 20
MIN_COLLECTION_NAME_LENGTH = 1
MAX_COLLECTION_NAME_LENGTH = 40

_collection_repo = CollectionRepository()
_file_repo = FileRepository()


class CollectionErrorCode(StrEnum):
    COLLECTION_NOT_FOUND = "collection_not_found"
    COLLECTION_NAME_INVALID = "collection_name_invalid"
    COLLECTION_ALREADY_EXISTS = "collection_already_exists"
    COLLECTION_LIMIT_EXCEEDED = "collection_limit_exceeded"
    DEFAULT_COLLECTION_PROTECTED = "default_collection_protected"


class CollectionServiceError(Exception):
    def __init__(
        self,
        code: CollectionErrorCode,
        status_code: int,
        detail: str = "",
    ) -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.status_code = status_code
        self.detail = detail

    @property
    def i18n_key(self) -> str:
        return f"collections.error.{self.code.value}"


def _normalize_collection_name(raw_name: str) -> str:
    cleaned = " ".join(raw_name.split())
    if len(cleaned) < MIN_COLLECTION_NAME_LENGTH or len(cleaned) > MAX_COLLECTION_NAME_LENGTH:
        raise CollectionServiceError(
            CollectionErrorCode.COLLECTION_NAME_INVALID,
            422,
            f"Collection name length must be {MIN_COLLECTION_NAME_LENGTH}–"
            f"{MAX_COLLECTION_NAME_LENGTH}",
        )
    return cleaned


class CollectionService:
    async def list_collections(
        self,
        session: AsyncSession,
        user_id: UUID,
    ) -> tuple[list[CollectionWithCount], int, int]:
        await set_rls_user(session, user_id)
        items = await _collection_repo.list_with_file_counts(session, user_id)
        return items, len(items), MAX_COLLECTIONS_PER_USER

    async def create_collection(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        name: str,
    ) -> CollectionWithCount:
        cleaned = _normalize_collection_name(name)
        await set_rls_user(session, user_id)

        # Lock the user's default collection row to serialize concurrent creations per user.
        await _collection_repo.get_default_for_update(session, user_id)

        current_count = await _collection_repo.count_by_user(session, user_id)
        if current_count >= MAX_COLLECTIONS_PER_USER:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_LIMIT_EXCEEDED, 409)

        existing = await _collection_repo.get_by_name_ci(session, user_id, cleaned)
        if existing is not None:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_ALREADY_EXISTS, 409)

        try:
            created = await _collection_repo.create(session, user_id, name=cleaned)
            await session.commit()
        except IntegrityError as exc:
            with contextlib.suppress(Exception):
                await session.rollback()
            raise CollectionServiceError(
                CollectionErrorCode.COLLECTION_ALREADY_EXISTS,
                409,
            ) from exc

        return CollectionWithCount(collection=created, file_count=0)

    async def rename_collection(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
        *,
        name: str,
    ) -> CollectionWithCount:
        await set_rls_user(session, user_id)

        target = await _collection_repo.get_for_update(session, user_id, collection_id)
        if target is None:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_NOT_FOUND, 404)
        if target.is_default:
            raise CollectionServiceError(CollectionErrorCode.DEFAULT_COLLECTION_PROTECTED, 400)

        cleaned = _normalize_collection_name(name)

        existing = await _collection_repo.get_by_name_ci(
            session,
            user_id,
            cleaned,
            exclude_id=collection_id,
        )
        if existing is not None:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_ALREADY_EXISTS, 409)

        try:
            updated = await _collection_repo.rename(session, user_id, collection_id, name=cleaned)
            if updated is None:
                raise CollectionServiceError(CollectionErrorCode.COLLECTION_NOT_FOUND, 404)
            file_count = await _collection_repo.count_files(session, user_id, collection_id)
            await session.commit()
        except IntegrityError as exc:
            with contextlib.suppress(Exception):
                await session.rollback()
            raise CollectionServiceError(
                CollectionErrorCode.COLLECTION_ALREADY_EXISTS,
                409,
            ) from exc

        return CollectionWithCount(collection=updated, file_count=file_count)

    async def delete_collection(
        self,
        session: AsyncSession,
        user_id: UUID,
        collection_id: UUID,
    ) -> None:
        await set_rls_user(session, user_id)

        target = await _collection_repo.get_for_update(session, user_id, collection_id)
        if target is None:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_NOT_FOUND, 404)
        if target.is_default:
            raise CollectionServiceError(CollectionErrorCode.DEFAULT_COLLECTION_PROTECTED, 400)

        default_col = await _collection_repo.get_default_for_update(session, user_id)
        if default_col is None:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_NOT_FOUND, 404)

        await _file_repo.move_collection_files(
            session,
            user_id,
            from_collection_id=collection_id,
            to_collection_id=default_col.id,
        )
        deleted = await _collection_repo.delete_by_id(session, user_id, collection_id)
        if not deleted:
            raise CollectionServiceError(CollectionErrorCode.COLLECTION_NOT_FOUND, 404)
        await session.commit()
