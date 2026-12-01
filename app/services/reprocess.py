"""Reprocess already-uploaded files from stored Markdown without original binaries.

Usage:
    python -m app.services.reprocess [--dry-run] [--user-id UUID] [--file-id UUID]
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.text_norm import normalize_identifier
from app.db.models.file import Chunk
from app.db.session import create_engine, create_session_maker, set_rls_user
from app.repositories.chats import ChatRepository
from app.repositories.chunks import ChunkRepository
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository
from app.services.ingestion.chunker import make_chunks
from app.services.ingestion.parsers import extract_markdown_outline, render_normalized_tables
from app.services.ingestion.tables import (
    NormalizedTable,
    build_document_structure,
    normalize_table_grid,
    parse_markdown_tables,
)
from app.services.ingestion.types import MAX_MARKDOWN_CHARS, DocumentFormat, ParsedDocument

_PAGE_MARKER_RE = re.compile(r"<!-- page:(\d+) -->")
_RANGE_START_RE = re.compile(r"^([A-Z]+)(\d+):[A-Z]+(\d+)$", re.IGNORECASE)

_file_repo = FileRepository()
_content_repo = FileContentRepository()
_chunk_repo = ChunkRepository()
_chat_repo = ChatRepository()


@dataclass(frozen=True, slots=True)
class ReprocessFileReport:
    user_id: UUID
    file_id: UUID
    title: str
    fmt: str
    rechunked: bool
    old_chunks: int
    new_chunks: int
    citations_remapped: int
    dry_run: bool


@dataclass(frozen=True, slots=True)
class ReprocessSummary:
    processed: int
    rechunked_files: int
    structure_only_files: int
    citations_remapped: int
    dry_run: bool
    reports: tuple[ReprocessFileReport, ...]


def _letters_to_col_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(1, idx)


def _extract_locator_row_bounds(locator: dict[str, Any]) -> tuple[int | None, int | None]:
    r_from = locator.get("data_row_from", locator.get("row_from"))
    r_to = locator.get("data_row_to", locator.get("row_to"))
    if isinstance(r_from, int) and isinstance(r_to, int):
        return r_from, r_to
    raw_range = locator.get("range")
    if isinstance(raw_range, str):
        m = _RANGE_START_RE.match(raw_range.strip())
        if m:
            return int(m.group(2)), int(m.group(3))
    return None, None


def _build_chunk_remapping(
    old_chunks: Sequence[Chunk],
    new_chunks: Sequence[Chunk],
) -> dict[UUID, UUID]:
    """Map every old chunk UUID to the nearest matching new chunk by sheet, row range, or offset."""
    if not old_chunks or not new_chunks:
        return {}

    mapping: dict[UUID, UUID] = {}
    for old_ch in old_chunks:
        old_loc = old_ch.locator if isinstance(old_ch.locator, dict) else {}
        old_sheet = normalize_identifier(str(old_loc.get("sheet") or ""))
        old_r_from, old_r_to = _extract_locator_row_bounds(old_loc)
        old_char = old_loc.get("char_start")

        same_sheet = [
            nc
            for nc in new_chunks
            if old_sheet
            and isinstance(nc.locator, dict)
            and normalize_identifier(str(nc.locator.get("sheet") or "")) == old_sheet
        ]
        pool = same_sheet or list(new_chunks)

        best: Chunk | None = None
        best_score: tuple[int, int] | None = None

        for nc in pool:
            new_loc = nc.locator if isinstance(nc.locator, dict) else {}
            new_r_from, new_r_to = _extract_locator_row_bounds(new_loc)
            if (
                old_r_from is not None
                and old_r_to is not None
                and new_r_from is not None
                and new_r_to is not None
            ):
                overlap = min(old_r_to, new_r_to) - max(old_r_from, new_r_from)
                if overlap >= 0:
                    # Prefer larger overlap (negative so min() picks largest)
                    score = (0, -overlap)
                else:
                    gap = max(old_r_from - new_r_to, new_r_from - old_r_to)
                    score = (1, gap)
            elif isinstance(old_char, int) and isinstance(new_loc.get("char_start"), int):
                score = (2, abs(old_char - int(new_loc["char_start"])))
            else:
                score = (3, abs(old_ch.position - nc.position))

            if best_score is None or score < best_score:
                best_score = score
                best = nc

        if best is not None:
            mapping[old_ch.id] = best.id

    return mapping


def _recover_sheet_origins(old_chunks: Sequence[Chunk]) -> dict[str, tuple[int, int]]:
    """Recover (col_start, header_row_num) per sheet from existing chunk locators if available."""
    origins: dict[str, tuple[int, int]] = {}
    for ch in old_chunks:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        sheet_key = normalize_identifier(str(loc.get("sheet") or ""))
        if sheet_key in origins:
            continue
        raw_range = loc.get("range")
        if isinstance(raw_range, str):
            m = _RANGE_START_RE.match(raw_range.strip())
            if m:
                origins[sheet_key] = (_letters_to_col_index(m.group(1)), int(m.group(2)))
    return origins


class ReprocessService:
    async def reprocess_file(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        dry_run: bool = False,
    ) -> ReprocessFileReport | None:
        await set_rls_user(session, user_id)
        file_row = await _file_repo.get_by_id(session, user_id, file_id)
        if file_row is None or file_row.status != "ready":
            return None

        content = await _content_repo.get_by_file_id(session, user_id, file_id)
        if content is None:
            return None

        old_chunks = await _chunk_repo.list_by_file_id(session, user_id, file_id)
        fmt = cast(DocumentFormat, file_row.format)

        if fmt not in ("xlsx", "xls", "csv"):
            page_count = (
                max(1, len(_PAGE_MARKER_RE.findall(content.markdown))) if fmt == "pdf" else 1
            )
            outline_list = content.outline if isinstance(content.outline, list) else []
            structure = build_document_structure(
                fmt=fmt,
                markdown=content.markdown,
                outline=outline_list,
                page_count=page_count,
            )
            if not dry_run:
                await _content_repo.upsert(
                    session,
                    user_id,
                    file_id,
                    markdown=content.markdown,
                    outline=outline_list,
                    structure=structure,
                )
            return ReprocessFileReport(
                user_id=user_id,
                file_id=file_id,
                title=file_row.title,
                fmt=fmt,
                rechunked=False,
                old_chunks=len(old_chunks),
                new_chunks=len(old_chunks),
                citations_remapped=0,
                dry_run=dry_run,
            )

        # Tabular file (xlsx / xls / csv): rebuild normalized tables, structure, and row chunks.
        sheet_origins = _recover_sheet_origins(old_chunks)
        parsed_md_tables = parse_markdown_tables(content.markdown)

        norm_tables: list[NormalizedTable] = []
        tbl_kind: Literal["sheet", "csv"] = "sheet" if fmt in ("xlsx", "xls") else "csv"

        for mt in parsed_md_tables:
            sheet_name = mt.sheet_name if tbl_kind == "sheet" else None
            origin_col, origin_row = sheet_origins.get(
                normalize_identifier(sheet_name or ""),
                (1, 1),
            )
            pad = [""] * (origin_col - 1)
            indexed_rows: list[tuple[int, list[str]]] = [(origin_row, pad + list(mt.headers))]
            for offset_idx, (_, vals) in enumerate(mt.rows, start=1):
                indexed_rows.append((origin_row + offset_idx, pad + list(vals)))

            norm = normalize_table_grid(
                indexed_rows,
                kind=tbl_kind,
                sheet_name=sheet_name,
            )
            if norm is not None:
                norm_tables.append(norm)

        if not norm_tables:
            outline_list = content.outline if isinstance(content.outline, list) else []
            structure = build_document_structure(
                fmt=fmt,
                markdown=content.markdown,
                outline=outline_list,
                page_count=1,
            )
            if not dry_run:
                await _content_repo.upsert(
                    session,
                    user_id,
                    file_id,
                    markdown=content.markdown,
                    outline=outline_list,
                    structure=structure,
                )
            return ReprocessFileReport(
                user_id=user_id,
                file_id=file_id,
                title=file_row.title,
                fmt=fmt,
                rechunked=False,
                old_chunks=len(old_chunks),
                new_chunks=len(old_chunks),
                citations_remapped=0,
                dry_run=dry_run,
            )

        new_markdown, tables_meta, _ = render_normalized_tables(norm_tables)
        if len(new_markdown) > MAX_MARKDOWN_CHARS:
            new_markdown = content.markdown
            tables_meta = ()

        new_outline = extract_markdown_outline(new_markdown) if fmt in ("xlsx", "xls") else []
        new_outline_dicts = [dict(item) for item in new_outline]
        new_structure = build_document_structure(
            fmt=fmt,
            markdown=new_markdown,
            outline=new_outline_dicts,
            page_count=len(norm_tables),
            normalized_tables=norm_tables,
        )
        parsed_doc = ParsedDocument(
            markdown=new_markdown,
            outline=new_outline,
            format=fmt,
            page_count=len(norm_tables),
            tables=tables_meta,
            structure=new_structure,
        )
        new_drafts = make_chunks(parsed_doc)

        citations_remapped = 0
        if not dry_run:
            await _content_repo.upsert(
                session,
                user_id,
                file_id,
                markdown=new_markdown,
                outline=new_outline_dicts,
                structure=new_structure,
            )
            new_chunk_rows = await _chunk_repo.insert_for_file(
                session,
                user_id,
                file_id,
                new_drafts,
            )
            remap = _build_chunk_remapping(old_chunks, new_chunk_rows)
            citations_remapped = await _chat_repo.remap_citations_for_chunks(
                session,
                user_id,
                remap,
            )
            await _chunk_repo.delete_by_ids(
                session,
                user_id,
                [c.id for c in old_chunks],
            )

        return ReprocessFileReport(
            user_id=user_id,
            file_id=file_id,
            title=file_row.title,
            fmt=fmt,
            rechunked=True,
            old_chunks=len(old_chunks),
            new_chunks=len(new_drafts),
            citations_remapped=citations_remapped,
            dry_run=dry_run,
        )

    async def reprocess_many(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        user_id: UUID | None = None,
        file_id: UUID | None = None,
        dry_run: bool = False,
    ) -> ReprocessSummary:
        async with session_factory() as list_session:
            if user_id is not None:
                await set_rls_user(list_session, user_id)
            refs = await _file_repo.list_ready_file_refs(
                list_session,
                user_id=user_id,
                file_id=file_id,
            )

        reports: list[ReprocessFileReport] = []
        for uid, fid in refs:
            async with session_factory() as session, session.begin():
                report = await self.reprocess_file(session, uid, fid, dry_run=dry_run)
                if report is not None:
                    reports.append(report)

        return ReprocessSummary(
            processed=len(reports),
            rechunked_files=sum(1 for r in reports if r.rechunked),
            structure_only_files=sum(1 for r in reports if not r.rechunked),
            citations_remapped=sum(r.citations_remapped for r in reports),
            dry_run=dry_run,
            reports=tuple(reports),
        )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.reprocess",
        description=(
            "Reprocess existing Paperless files from stored Markdown: rebuild file structure "
            "and upgrade tabular chunks into self-contained row records while preserving chat "
            "citations."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect files and print planned changes without writing to the database.",
    )
    parser.add_argument(
        "--user-id",
        type=UUID,
        default=None,
        help="Reprocess only files owned by this user UUID.",
    )
    parser.add_argument(
        "--file-id",
        type=UUID,
        default=None,
        help="Reprocess only this file UUID.",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help=(
            "Optional database URL override. Defaults to MIGRATION_DATABASE_URL/DATABASE_URL "
            "(use --user-id with DATABASE_URL to run under paperless_app RLS)."
        ),
    )
    return parser.parse_args(argv)


async def _run_cli(args: argparse.Namespace) -> int:
    db_url = args.database_url
    if not db_url:
        db_url = (
            settings.active_database_url
            if args.user_id is not None
            else settings.effective_migration_database_url
        )

    engine = create_engine(db_url)
    session_factory = create_session_maker(engine)
    service = ReprocessService()
    try:
        summary = await service.reprocess_many(
            session_factory,
            user_id=args.user_id,
            file_id=args.file_id,
            dry_run=bool(args.dry_run),
        )
    finally:
        await engine.dispose()

    prefix = "[DRY-RUN] " if summary.dry_run else ""
    print(
        f"{prefix}Reprocessed {summary.processed} file(s): "
        f"{summary.rechunked_files} tabular re-chunked, "
        f"{summary.structure_only_files} structure-only, "
        f"{summary.citations_remapped} citation(s) remapped."
    )
    for rep in summary.reports:
        action = "rechunk" if rep.rechunked else "structure"
        print(
            f"  - {rep.file_id} ({rep.fmt}) {rep.title!r}: {action}, "
            f"chunks {rep.old_chunks}->{rep.new_chunks}, "
            f"citations_remapped={rep.citations_remapped}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    sys.exit(main())
