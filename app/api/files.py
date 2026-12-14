from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser, current_user, get_active_settings
from app.core.i18n import resolve_lang
from app.core.rate_limit import (
    InMemoryRateLimiter,
    get_rate_limiter,
    guest_upload_rate_limit_rules,
    upload_rate_limit_rules,
)
from app.db.session import get_db_session
from app.schemas.files import (
    FileAcceptedResponse,
    FileContentPartResponse,
    FileItemResponse,
    FileListResponse,
    FileUpdateRequest,
    RecentFileItemResponse,
    RecentFileListResponse,
)
from app.services.files import (
    MAX_FILES_PER_USER,
    FileErrorCode,
    FileProcessor,
    FileService,
    FileServiceError,
)
from app.services.ingestion import IngestionErrorCode
from app.services.viewer import ViewerNotFoundError, ViewerService

router = APIRouter(prefix="/api/files", tags=["files"])

_MAX_MULTIPART_OVERHEAD_BYTES = 64 * 1024  # 64 KiB for boundaries, headers, small form fields
_MAX_TEXT_FIELD_BYTES = 4096


def get_file_service() -> FileService:
    return FileService()


def get_viewer_service() -> ViewerService:
    return ViewerService()


def get_file_processor(request: Request) -> FileProcessor:
    processor: FileProcessor | None = getattr(request.app.state, "file_processor", None)
    if processor is None:
        msg = "FileProcessor is not configured on application state"
        raise RuntimeError(msg)
    return processor


def _decode_disposition_filename(params: dict[bytes, bytes]) -> str | None:
    raw_ext = params.get(b"filename*")
    if raw_ext:
        decoded_ext = raw_ext.decode("latin-1", errors="ignore")
        if "''" in decoded_ext:
            charset, _, encoded_name = decoded_ext.partition("''")
            try:
                return unquote(encoded_name, encoding=charset or "utf-8")
            except LookupError:
                return unquote(encoded_name, encoding="utf-8")
        return unquote(decoded_ext, encoding="utf-8")

    raw_plain = params.get(b"filename")
    if raw_plain is None:
        return None
    try:
        return raw_plain.decode("utf-8")
    except UnicodeDecodeError:
        return raw_plain.decode("latin-1", errors="replace")


class _PayloadTooLargeError(Exception):
    pass


async def _read_single_file_multipart(request: Request) -> tuple[bytes, str, UUID | None]:
    """Stream multipart/form-data in memory without touching disk and abort past size limit."""
    max_file_size_bytes = get_active_settings(request).MAX_FILE_SIZE_BYTES
    content_length_raw = request.headers.get("content-length")
    if content_length_raw is not None:
        try:
            content_length = int(content_length_raw)
        except ValueError as exc:
            raise FileServiceError(
                FileErrorCode.INVALID_MULTIPART,
                status.HTTP_400_BAD_REQUEST,
                "Invalid Content-Length header",
            ) from exc
        if content_length > max_file_size_bytes + _MAX_MULTIPART_OVERHEAD_BYTES:
            raise FileServiceError(
                IngestionErrorCode.FILE_TOO_LARGE,
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"Content-Length {content_length} exceeds upload limit",
            )

    content_type_header = request.headers.get("content-type", "")
    media_type, options = parse_options_header(content_type_header.encode("latin-1"))
    boundary = options.get(b"boundary")
    if media_type.lower() != b"multipart/form-data" or not boundary:
        raise FileServiceError(
            FileErrorCode.INVALID_MULTIPART,
            status.HTTP_400_BAD_REQUEST,
            "Expected multipart/form-data request with boundary",
        )

    file_bytes = bytearray()
    filename: str | None = None
    has_file = False
    fields: dict[str, bytearray] = {}

    cur_header_name = bytearray()
    cur_header_value = bytearray()
    cur_headers: dict[bytes, bytes] = {}
    cur_is_file = False
    cur_field_name: str | None = None

    def on_part_begin() -> None:
        nonlocal cur_headers, cur_is_file, cur_field_name
        cur_headers = {}
        cur_is_file = False
        cur_field_name = None

    def on_header_field(data: bytes, start: int, end: int) -> None:
        cur_header_name.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        cur_header_value.extend(data[start:end])

    def on_header_end() -> None:
        cur_headers[bytes(cur_header_name).lower()] = bytes(cur_header_value)
        cur_header_name.clear()
        cur_header_value.clear()

    def on_headers_finished() -> None:
        nonlocal cur_is_file, cur_field_name, filename, has_file
        disp_raw = cur_headers.get(b"content-disposition", b"")
        _, disp_params = parse_options_header(disp_raw)
        raw_name = disp_params.get(b"name", b"")
        field_name = raw_name.decode("utf-8", errors="replace")
        part_filename = _decode_disposition_filename(disp_params)
        if part_filename is not None and not has_file:
            cur_is_file = True
            has_file = True
            filename = part_filename
        elif part_filename is None and field_name:
            cur_field_name = field_name
            fields.setdefault(field_name, bytearray())

    def on_part_data(data: bytes, start: int, end: int) -> None:
        if cur_is_file:
            file_bytes.extend(data[start:end])
            if len(file_bytes) > max_file_size_bytes:
                raise _PayloadTooLargeError
        elif cur_field_name is not None:
            buf = fields[cur_field_name]
            buf.extend(data[start:end])
            if len(buf) > _MAX_TEXT_FIELD_BYTES:
                raise _PayloadTooLargeError

    parser = MultipartParser(
        boundary,
        callbacks={
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
        },
    )

    total_streamed = 0
    max_total_stream = max_file_size_bytes + _MAX_MULTIPART_OVERHEAD_BYTES
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            total_streamed += len(chunk)
            if total_streamed > max_total_stream:
                raise _PayloadTooLargeError
            parser.write(chunk)
        parser.finalize()
    except _PayloadTooLargeError as exc:
        raise FileServiceError(
            IngestionErrorCode.FILE_TOO_LARGE,
            status.HTTP_413_CONTENT_TOO_LARGE,
            "Uploaded file exceeds size limit",
        ) from exc
    except MultipartParseError as exc:
        raise FileServiceError(
            FileErrorCode.INVALID_MULTIPART,
            status.HTTP_400_BAD_REQUEST,
            f"Malformed multipart payload: {exc}",
        ) from exc

    if not has_file or filename is None:
        raise FileServiceError(
            FileErrorCode.FILE_MISSING,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "No file part found in multipart upload",
        )

    collection_id: UUID | None = None
    raw_collection = fields.get("collection_id")
    if raw_collection is not None:
        raw_str = raw_collection.decode("utf-8", errors="replace").strip()
        if raw_str:
            try:
                collection_id = UUID(raw_str)
            except ValueError as exc:
                raise FileServiceError(
                    FileErrorCode.INVALID_COLLECTION_ID,
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "Invalid collection_id UUID",
                ) from exc

    return bytes(file_bytes), filename, collection_id


@router.post("", response_model=FileAcceptedResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_file(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
    processor: Annotated[FileProcessor, Depends(get_file_processor)],
    rate_limiter: Annotated[InMemoryRateLimiter, Depends(get_rate_limiter)],
) -> FileAcceptedResponse:
    active_settings = get_active_settings(request)
    if user.is_guest:
        rate_limiter.enforce(
            guest_upload_rate_limit_rules(
                user.user_id,
                limit=active_settings.GUEST_UPLOAD_RATE_LIMIT,
                window_seconds=active_settings.GUEST_UPLOAD_RATE_WINDOW_SECONDS,
            ),
            i18n_key="files.error.rate_limit_exceeded",
        )
    else:
        rate_limiter.enforce(
            upload_rate_limit_rules(user.user_id),
            i18n_key="files.error.rate_limit_exceeded",
        )
    data, filename, collection_id = await _read_single_file_multipart(request)
    file_row = await file_service.upload_file(
        db_session,
        user.user_id,
        data=data,
        filename=filename,
        collection_id=collection_id,
        processor=processor,
        max_files=active_settings.GUEST_MAX_FILES if user.is_guest else MAX_FILES_PER_USER,
        max_file_size_bytes=(
            active_settings.GUEST_MAX_FILE_SIZE_BYTES
            if user.is_guest
            else active_settings.MAX_FILE_SIZE_BYTES
        ),
        is_guest=user.is_guest,
    )
    return FileAcceptedResponse.model_validate(file_row)


@router.get("", response_model=FileListResponse)
async def list_files(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
    collection_id: Annotated[UUID | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
) -> FileListResponse:
    active_settings = get_active_settings(request)
    items, used, limit = await file_service.list_files(
        db_session,
        user.user_id,
        collection_id=collection_id,
        query=q,
        max_files=active_settings.GUEST_MAX_FILES if user.is_guest else MAX_FILES_PER_USER,
    )
    return FileListResponse(
        items=[FileItemResponse.model_validate(item) for item in items],
        used=used,
        limit=limit,
    )


@router.get("/recent", response_model=RecentFileListResponse)
async def list_recent_files(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
    collection_id: Annotated[UUID | None, Query()] = None,
) -> RecentFileListResponse:
    rows = await file_service.list_recent_files(
        db_session,
        user.user_id,
        collection_id=collection_id,
        limit=2,
    )
    return RecentFileListResponse(
        items=[
            RecentFileItemResponse(
                id=row.file.id,
                title=row.file.title,
                format=row.file.format,
                size_bytes=row.file.size_bytes,
                status=row.file.status,
                replace_status=row.file.replace_status,
                collection_id=row.file.collection_id,
                collection_name=row.collection_name,
                collection_is_default=row.collection_is_default,
                created_at=row.file.created_at,
                last_opened_at=row.file.last_opened_at,
                last_opened_from=row.file.last_opened_from,
            )
            for row in rows
        ]
    )


@router.get("/{file_id}", response_model=FileItemResponse)
async def get_file(
    file_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
) -> FileItemResponse:
    file_row = await file_service.get_file(db_session, user.user_id, file_id)
    return FileItemResponse.model_validate(file_row)


@router.get("/{file_id}/content", response_model=FileContentPartResponse)
async def get_file_content_part(
    file_id: UUID,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    viewer_service: Annotated[ViewerService, Depends(get_viewer_service)],
    part: Annotated[int, Query(ge=0)] = 0,
    chunk: Annotated[list[str] | None, Query()] = None,
    msg: Annotated[str | None, Query()] = None,
    hl_start: Annotated[int | None, Query(ge=0)] = None,
    hl_end: Annotated[int | None, Query(ge=1)] = None,
) -> FileContentPartResponse:
    lang = resolve_lang(request.cookies.get("lang"))
    parsed_msg_id: UUID | None = None
    if msg:
        try:
            parsed_msg_id = UUID(msg)
        except ValueError:
            parsed_msg_id = None
    try:
        rendered = await viewer_service.get_content_part(
            db_session,
            user.user_id,
            file_id,
            part_index=part,
            raw_chunk_ids=chunk or (),
            message_id=parsed_msg_id,
            hl_start=hl_start,
            hl_end=hl_end,
            lang=lang,
        )
    except ViewerNotFoundError as exc:
        raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404) from exc

    return FileContentPartResponse(
        part=rendered.part,
        total_parts=rendered.total_parts,
        html=rendered.html,
        page_from=rendered.page_from,
        page_to=rendered.page_to,
    )


@router.patch("/{file_id}", response_model=FileItemResponse)
async def move_file(
    file_id: UUID,
    payload: FileUpdateRequest,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
) -> FileItemResponse:
    updated = await file_service.move_file(
        db_session,
        user.user_id,
        file_id,
        collection_id=payload.collection_id,
    )
    return FileItemResponse.model_validate(updated)


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    file_id: UUID,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
) -> Response:
    await file_service.delete_file(db_session, user.user_id, file_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{file_id}/replace",
    response_model=FileAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def replace_file(
    file_id: UUID,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(current_user)],
    db_session: Annotated[AsyncSession, Depends(get_db_session)],
    file_service: Annotated[FileService, Depends(get_file_service)],
    processor: Annotated[FileProcessor, Depends(get_file_processor)],
    rate_limiter: Annotated[InMemoryRateLimiter, Depends(get_rate_limiter)],
) -> FileAcceptedResponse:
    active_settings = get_active_settings(request)
    if user.is_guest:
        rate_limiter.enforce(
            guest_upload_rate_limit_rules(
                user.user_id,
                limit=active_settings.GUEST_UPLOAD_RATE_LIMIT,
                window_seconds=active_settings.GUEST_UPLOAD_RATE_WINDOW_SECONDS,
            ),
            i18n_key="files.error.rate_limit_exceeded",
        )
    else:
        rate_limiter.enforce(
            upload_rate_limit_rules(user.user_id),
            i18n_key="files.error.rate_limit_exceeded",
        )
    data, filename, _ = await _read_single_file_multipart(request)
    file_row = await file_service.replace_file(
        db_session,
        user.user_id,
        file_id,
        data=data,
        filename=filename,
        processor=processor,
        max_file_size_bytes=(
            active_settings.GUEST_MAX_FILE_SIZE_BYTES
            if user.is_guest
            else active_settings.MAX_FILE_SIZE_BYTES
        ),
        is_guest=user.is_guest,
    )
    return FileAcceptedResponse.model_validate(file_row)
