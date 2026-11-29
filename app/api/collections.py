from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser, current_user
from app.db.session import get_db_session
from app.repositories.collections import CollectionWithCount
from app.schemas.collections import (
    CollectionCreateRequest,
    CollectionItemResponse,
    CollectionListResponse,
    CollectionUpdateRequest,
)
from app.services.collections import CollectionService

router = APIRouter(prefix="/api/collections", tags=["collections"])


def get_collection_service() -> CollectionService:
    return CollectionService()


def _to_item_response(row: CollectionWithCount) -> CollectionItemResponse:
    return CollectionItemResponse(
        id=row.collection.id,
        name=row.collection.name,
        is_default=row.collection.is_default,
        file_count=row.file_count,
        created_at=row.collection.created_at,
    )


@router.get("", response_model=CollectionListResponse)
async def list_collections(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
) -> CollectionListResponse:
    items, total, limit = await collection_service.list_collections(db_session, user.user_id)
    return CollectionListResponse(
        items=[_to_item_response(item) for item in items],
        total=total,
        limit=limit,
    )


@router.post("", response_model=CollectionItemResponse, status_code=status.HTTP_201_CREATED)
async def create_collection(
    payload: CollectionCreateRequest,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
) -> CollectionItemResponse:
    created = await collection_service.create_collection(
        db_session,
        user.user_id,
        name=payload.name,
    )
    return _to_item_response(created)


@router.patch("/{collection_id}", response_model=CollectionItemResponse)
async def rename_collection(
    collection_id: UUID,
    payload: CollectionUpdateRequest,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
) -> CollectionItemResponse:
    updated = await collection_service.rename_collection(
        db_session,
        user.user_id,
        collection_id,
        name=payload.name,
    )
    return _to_item_response(updated)


@router.delete("/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_collection(
    collection_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
) -> Response:
    await collection_service.delete_collection(db_session, user.user_id, collection_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
