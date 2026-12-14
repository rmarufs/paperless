import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models.file import File
from app.db.session import set_rls_user
from app.repositories.chats import ChatRepository
from app.repositories.chunks import ChunkRepository
from app.repositories.collections import CollectionRepository
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository, RecentFileRow
from app.services.ingestion import (
    ChunkDraft,
    DocumentFormat,
    IngestionError,
    IngestionErrorCode,
    ParsedDocument,
    make_chunks,
    parse,
    validate_file_before_parse,
)
from app.services.reprocess import _build_chunk_remapping
from app.services.search import search_files_by_title

logger = logging.getLogger(__name__)

MAX_FILES_PER_USER = 100
MAX_TITLE_LENGTH = 255
MAX_CONCURRENT_PARSES = 2
FILE_PROCESSING_TIMEOUT_SECONDS = 60.0
PROCESSING_INTERRUPTED_CODE = "processing_interrupted"

_chat_repo = ChatRepository()
_collection_repo = CollectionRepository()
_file_repo = FileRepository()
_content_repo = FileContentRepository()
_chunk_repo = ChunkRepository()


class FileErrorCode(StrEnum):
    FILE_NOT_FOUND = "file_not_found"
    COLLECTION_NOT_FOUND = "collection_not_found"
    FILE_LIMIT_EXCEEDED = "file_limit_exceeded"
    GUEST_FILE_LIMIT_EXCEEDED = "guest_file_limit_exceeded"
    GUEST_FILE_TOO_LARGE = "guest_file_too_large"
    REPLACE_IN_PROGRESS = "replace_in_progress"
    FILE_MISSING = "file_missing"
    INVALID_MULTIPART = "invalid_multipart"
    INVALID_COLLECTION_ID = "invalid_collection_id"


class FileServiceError(Exception):
    def __init__(
        self,
        code: FileErrorCode | IngestionErrorCode,
        status_code: int,
        detail: str = "",
        *,
        i18n_params: dict[str, int | str] | None = None,
    ) -> None:
        super().__init__(detail or str(code))
        self.code = code
        self.status_code = status_code
        self.detail = detail
        self.i18n_params: dict[str, int | str] = dict(i18n_params) if i18n_params else {}

    @property
    def i18n_key(self) -> str:
        if isinstance(self.code, IngestionErrorCode):
            return f"ingestion.error.{self.code.value}"
        return f"files.error.{self.code.value}"


@dataclass(slots=True)
class FileProcessingJob:
    mode: Literal["upload", "replace"]
    user_id: UUID
    file_id: UUID
    filename: str
    title: str
    fmt: DocumentFormat
    size_bytes: int
    data: bytes


class FileProcessor(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def recover_interrupted_files(self) -> int: ...

    def enqueue(self, job: FileProcessingJob) -> None: ...

    async def wait_idle(self) -> None: ...


def sanitize_title(filename: str, fmt: str) -> str:
    """Extract clean filename without path segments and clamp to 255 characters."""
    normalized = filename.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in normalized if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not cleaned:
        cleaned = f"document.{fmt}"
    if len(cleaned) <= MAX_TITLE_LENGTH:
        return cleaned

    suffix = f".{fmt}"
    if cleaned.lower().endswith(suffix) and len(suffix) < MAX_TITLE_LENGTH:
        stem_max = MAX_TITLE_LENGTH - len(suffix)
        return f"{cleaned[:stem_max]}{suffix}"
    return cleaned[:MAX_TITLE_LENGTH]


def _parse_and_chunk(data: bytes, filename: str) -> tuple[ParsedDocument, list[ChunkDraft]]:
    parsed = parse(data, filename)
    chunks = make_chunks(parsed)
    return parsed, chunks


def _is_file_limit_integrity_error(exc: IntegrityError) -> bool:
    return "File limit exceeded" in str(exc)


class AsyncFileProcessor:
    """In-process asyncio queue processor with bounded concurrency and per-file timeout."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        max_concurrency: int = MAX_CONCURRENT_PARSES,
        timeout_seconds: float = FILE_PROCESSING_TIMEOUT_SECONDS,
        parse_and_chunk_fn: Callable[
            [bytes, str], tuple[ParsedDocument, list[ChunkDraft]]
        ] = _parse_and_chunk,
        before_parse_hook: Callable[[FileProcessingJob], Awaitable[None]] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._max_concurrency = max(1, max_concurrency)
        self._timeout_seconds = timeout_seconds
        self._parse_and_chunk_fn = parse_and_chunk_fn
        self._before_parse_hook = before_parse_hook

        self._queue: asyncio.Queue[FileProcessingJob] = asyncio.Queue()
        self._semaphore = asyncio.Semaphore(self._max_concurrency)
        self._workers: list[asyncio.Task[None]] = []
        self._running = False

    async def recover_interrupted_files(self) -> int:
        async with self._session_factory() as session, session.begin():
            recovered = await _file_repo.mark_interrupted_on_startup(session)
        if recovered > 0:
            logger.info("Marked %d interrupted processing file(s) as error on startup", recovered)
        return recovered

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._workers = [
            asyncio.create_task(self._worker_loop(idx), name=f"file-processor-{idx}")
            for idx in range(self._max_concurrency)
        ]

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        for task in self._workers:
            task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []

    def enqueue(self, job: FileProcessingJob) -> None:
        self._queue.put_nowait(job)

    async def wait_idle(self) -> None:
        await self._queue.join()

    async def _worker_loop(self, worker_id: int) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self.process_job(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Unexpected worker-%d error while processing file %s",
                    worker_id,
                    job.file_id,
                )
            finally:
                # Release reference to raw file bytes immediately after processing.
                job.data = b""
                self._queue.task_done()

    async def process_job(self, job: FileProcessingJob) -> None:
        async with self._semaphore:
            if self._before_parse_hook is not None:
                await self._before_parse_hook(job)

            parsed_doc: ParsedDocument | None = None
            chunks: list[ChunkDraft] = []
            error_code: str | None = None

            try:
                parsed_doc, chunks = await asyncio.wait_for(
                    asyncio.to_thread(self._parse_and_chunk_fn, job.data, job.filename),
                    timeout=self._timeout_seconds,
                )
            except TimeoutError:
                error_code = IngestionErrorCode.PARSE_TIMEOUT.value
                logger.warning(
                    "File %s (%s) timed out after %.1fs",
                    job.file_id,
                    job.filename,
                    self._timeout_seconds,
                )
            except IngestionError as exc:
                error_code = exc.code.value
                logger.info(
                    "File %s (%s) failed ingestion with code '%s': %s",
                    job.file_id,
                    job.filename,
                    error_code,
                    exc.detail,
                )
            except Exception:
                error_code = IngestionErrorCode.CORRUPTED.value
                logger.warning(
                    "Unexpected ingestion failure for file %s (%s)",
                    job.file_id,
                    job.filename,
                    exc_info=True,
                )

            if error_code is not None:
                await self._persist_error(job, error_code)
            elif parsed_doc is not None:
                await self._persist_success(job, parsed_doc, chunks)

    async def _persist_success(
        self,
        job: FileProcessingJob,
        parsed_doc: ParsedDocument,
        chunks: list[ChunkDraft],
    ) -> None:
        async with self._session_factory() as session, session.begin():
            await set_rls_user(session, job.user_id)
            file_row = await _file_repo.get_for_update(session, job.user_id, job.file_id)
            if file_row is None:
                logger.info(
                    "File %s was deleted while processing; discarding parsed result",
                    job.file_id,
                )
                return

            outline_dicts = [dict(item) for item in parsed_doc.outline]
            await _content_repo.upsert(
                session,
                job.user_id,
                job.file_id,
                markdown=parsed_doc.markdown,
                outline=outline_dicts,
                structure=parsed_doc.structure,
            )
            if job.mode == "replace":
                old_chunks = await _chunk_repo.list_by_file_id(session, job.user_id, job.file_id)
                new_chunks = await _chunk_repo.insert_for_file(
                    session, job.user_id, job.file_id, chunks
                )
                if old_chunks:
                    remap = _build_chunk_remapping(old_chunks, new_chunks)
                    await _chat_repo.remap_citations_for_chunks(session, job.user_id, remap)
                    await _chunk_repo.delete_by_ids(
                        session, job.user_id, [c.id for c in old_chunks]
                    )
                await _file_repo.mark_replace_ready(
                    session,
                    job.user_id,
                    job.file_id,
                    title=job.title,
                    fmt=job.fmt,
                    size_bytes=job.size_bytes,
                )
            else:
                await _chunk_repo.replace_for_file(session, job.user_id, job.file_id, chunks)
                await _file_repo.mark_ready(session, job.user_id, job.file_id)

    async def _persist_error(self, job: FileProcessingJob, error_code: str) -> None:
        async with self._session_factory() as session, session.begin():
            await set_rls_user(session, job.user_id)
            file_row = await _file_repo.get_for_update(session, job.user_id, job.file_id)
            if file_row is None:
                logger.info(
                    "File %s was deleted while processing; discarding error '%s'",
                    job.file_id,
                    error_code,
                )
                return

            if job.mode == "replace":
                await _file_repo.mark_replace_error(session, job.user_id, job.file_id, error_code)
            else:
                await _file_repo.mark_error(session, job.user_id, job.file_id, error_code)


class FileService:
    async def upload_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        data: bytes,
        filename: str,
        collection_id: UUID | None,
        processor: FileProcessor,
        max_files: int = MAX_FILES_PER_USER,
        max_file_size_bytes: int | None = None,
        is_guest: bool = False,
    ) -> File:
        if is_guest and max_file_size_bytes is not None and len(data) > max_file_size_bytes:
            max_mb = max(1, round(max_file_size_bytes / (1024 * 1024)))
            raise FileServiceError(
                FileErrorCode.GUEST_FILE_TOO_LARGE,
                413,
                f"Guest file size {len(data)} exceeds limit {max_file_size_bytes}",
                i18n_params={"max_mb": max_mb},
            )

        fmt = validate_file_before_parse(data, filename)
        size_bytes = len(data)
        if size_bytes < 1:
            raise IngestionError(IngestionErrorCode.NO_TEXT, "Uploaded file is empty")

        title = sanitize_title(filename, fmt)

        await set_rls_user(session, user_id)
        if is_guest:
            await _file_repo.lock_user_files(session, user_id)

        if collection_id is not None:
            collection = await _collection_repo.get_by_id(session, user_id, collection_id)
        else:
            collection = await _collection_repo.get_default(session, user_id)

        if collection is None:
            raise FileServiceError(FileErrorCode.COLLECTION_NOT_FOUND, 404)

        current_count = await _file_repo.count_by_user(session, user_id)
        if current_count >= max_files:
            if is_guest:
                raise FileServiceError(
                    FileErrorCode.GUEST_FILE_LIMIT_EXCEEDED,
                    409,
                    i18n_params={"limit": max_files},
                )
            raise FileServiceError(FileErrorCode.FILE_LIMIT_EXCEEDED, 409)

        try:
            file_row = await _file_repo.create(
                session,
                user_id,
                collection_id=collection.id,
                title=title,
                fmt=fmt,
                size_bytes=size_bytes,
                status="processing",
            )
            await session.commit()
        except IntegrityError as exc:
            with contextlib.suppress(Exception):
                await session.rollback()
            if _is_file_limit_integrity_error(exc):
                raise FileServiceError(FileErrorCode.FILE_LIMIT_EXCEEDED, 409) from exc
            raise

        processor.enqueue(
            FileProcessingJob(
                mode="upload",
                user_id=user_id,
                file_id=file_row.id,
                filename=filename,
                title=title,
                fmt=fmt,
                size_bytes=size_bytes,
                data=data,
            )
        )
        return file_row

    async def list_files(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
        query: str | None = None,
        max_files: int = MAX_FILES_PER_USER,
    ) -> tuple[list[File], int, int]:
        await set_rls_user(session, user_id)
        if query is not None and query.strip():
            items = await search_files_by_title(
                session,
                user_id,
                query,
                collection_id=collection_id,
            )
        else:
            items = await _file_repo.list_by_user(session, user_id, collection_id=collection_id)
        used = await _file_repo.count_by_user(session, user_id)
        return items, used, max_files

    async def list_recent_files(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        collection_id: UUID | None = None,
        limit: int = 2,
    ) -> list[RecentFileRow]:
        await set_rls_user(session, user_id)
        return await _file_repo.list_recent(
            session,
            user_id,
            collection_id=collection_id,
            limit=limit,
        )

    async def get_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> File:
        await set_rls_user(session, user_id)
        file_row = await _file_repo.get_by_id(session, user_id, file_id)
        if file_row is None:
            raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404)
        return file_row

    async def move_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        collection_id: UUID,
    ) -> File:
        await set_rls_user(session, user_id)
        existing = await _file_repo.get_for_update(session, user_id, file_id)
        if existing is None:
            raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404)

        target_collection = await _collection_repo.get_by_id(session, user_id, collection_id)
        if target_collection is None:
            raise FileServiceError(FileErrorCode.COLLECTION_NOT_FOUND, 404)

        updated = await _file_repo.update_collection(
            session,
            user_id,
            file_id,
            collection_id=target_collection.id,
        )
        if updated is None:
            raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404)
        await session.commit()
        return updated

    async def delete_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
    ) -> None:
        await set_rls_user(session, user_id)
        deleted = await _file_repo.delete_by_id(session, user_id, file_id)
        if not deleted:
            raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404)
        await session.commit()

    async def replace_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        data: bytes,
        filename: str,
        processor: FileProcessor,
        max_file_size_bytes: int | None = None,
        is_guest: bool = False,
    ) -> File:
        await set_rls_user(session, user_id)
        existing = await _file_repo.get_for_update(session, user_id, file_id)
        if existing is None:
            raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404)

        if existing.status == "processing" or existing.replace_status == "processing":
            raise FileServiceError(FileErrorCode.REPLACE_IN_PROGRESS, 409)

        if is_guest and max_file_size_bytes is not None and len(data) > max_file_size_bytes:
            max_mb = max(1, round(max_file_size_bytes / (1024 * 1024)))
            raise FileServiceError(
                FileErrorCode.GUEST_FILE_TOO_LARGE,
                413,
                f"Guest file size {len(data)} exceeds limit {max_file_size_bytes}",
                i18n_params={"max_mb": max_mb},
            )

        fmt = validate_file_before_parse(data, filename)
        size_bytes = len(data)
        if size_bytes < 1:
            raise IngestionError(IngestionErrorCode.NO_TEXT, "Uploaded file is empty")

        title = sanitize_title(filename, fmt)

        updated = await _file_repo.mark_replace_processing(session, user_id, file_id)
        if updated is None:
            raise FileServiceError(FileErrorCode.FILE_NOT_FOUND, 404)
        await session.commit()

        processor.enqueue(
            FileProcessingJob(
                mode="replace",
                user_id=user_id,
                file_id=updated.id,
                filename=filename,
                title=title,
                fmt=fmt,
                size_bytes=size_bytes,
                data=data,
            )
        )
        return updated
