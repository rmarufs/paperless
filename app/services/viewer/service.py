from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.i18n import DEFAULT_LANG
from app.core.text_norm import normalize_identifier
from app.db.models.file import Chunk
from app.db.session import set_rls_user
from app.repositories.chats import ChatRepository
from app.repositories.chunks import ChunkRepository
from app.repositories.file_contents import FileContentRepository
from app.repositories.files import FileRepository
from app.services.viewer.parts import (
    _extract_page_segments,
    _part_index_for_offset,
    split_document_into_parts,
)
from app.services.viewer.rendering import render_document_html
from app.services.viewer.types import (
    _SHEET_HEADING_PREFIX,
    LONG_DOCUMENT_THRESHOLD,
    MAX_HIGHLIGHT_FRAGMENTS,
    TARGET_PART_CHARS,
    DocumentPart,
    HighlightSpan,
    RenderedPart,
    ViewerDocument,
    ViewerFileNotReadyError,
    ViewerFragment,
    ViewerNotFoundError,
    ViewerOutlineItem,
)

_chat_repo = ChatRepository()
_file_repo = FileRepository()
_content_repo = FileContentRepository()
_chunk_repo = ChunkRepository()


def _parse_chunk_uuids(raw_chunk_ids: Sequence[str]) -> list[UUID]:
    seen: set[UUID] = set()
    parsed: list[UUID] = []
    for raw in raw_chunk_ids:
        try:
            cid = UUID(raw)
        except ValueError:
            continue
        if cid in seen:
            continue
        seen.add(cid)
        parsed.append(cid)
        if len(parsed) >= MAX_HIGHLIGHT_FRAGMENTS:
            break
    return parsed


def _build_outline_items(
    markdown: str,
    outline: Sequence[dict[str, Any]],
    parts: Sequence[DocumentPart],
) -> list[ViewerOutlineItem]:
    pages_by_marker = {seg.marker_start: seg.page_num for seg in _extract_page_segments(markdown)}
    items: list[ViewerOutlineItem] = []

    for idx, raw in enumerate(outline):
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        level = int(raw.get("level") or 1)
        char_start = int(raw.get("char_start") or 0)
        part_idx = _part_index_for_offset(parts, char_start)

        page_num = pages_by_marker.get(char_start)
        sheet_name: str | None = None
        display_title = title
        if page_num is not None:
            anchor_id = f"page-{page_num}"
        else:
            anchor_id = f"outline-{idx}"
            if title.startswith(_SHEET_HEADING_PREFIX):
                extracted = title[len(_SHEET_HEADING_PREFIX) :].strip()
                if extracted:
                    sheet_name = extracted
                    display_title = extracted

        items.append(
            ViewerOutlineItem(
                index=idx,
                level=level,
                title=display_title,
                anchor_id=anchor_id,
                part=part_idx,
                page_num=page_num,
                sheet_name=sheet_name,
            )
        )
    return items


def _find_fallback_chunk_by_location(
    all_chunks: Sequence[Chunk],
    *,
    sheet: str | None = None,
    row: int | None = None,
) -> Chunk | None:
    if not all_chunks or (not sheet and row is None):
        return None
    norm_sheet = normalize_identifier(sheet) if sheet else None
    candidates: list[Chunk] = []
    for ch in all_chunks:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        loc_sheet = str(loc.get("sheet") or "").strip()
        if norm_sheet is not None:
            if loc_sheet and normalize_identifier(loc_sheet) == norm_sheet:
                candidates.append(ch)
        else:
            candidates.append(ch)
    pool = candidates or (list(all_chunks) if row is not None else [])
    if not pool:
        return None
    if row is None:
        return pool[0]

    best: Chunk | None = None
    best_dist: int | None = None
    for ch in pool:
        loc = ch.locator if isinstance(ch.locator, dict) else {}
        r_from = loc.get("data_row_from", loc.get("row_from"))
        r_to = loc.get("data_row_to", loc.get("row_to"))
        if isinstance(r_from, int) and isinstance(r_to, int):
            if r_from <= row <= r_to:
                return ch
            dist = min(abs(row - r_from), abs(row - r_to))
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best = ch
    return best or pool[0]


def resolve_highlight_span(
    chunk_start: int,
    chunk_end: int,
    *,
    markdown_len: int,
    hl_start: int | None = None,
    hl_end: int | None = None,
) -> tuple[int, int] | None:
    """Resolve highlight bounds, narrowing to (hl_start, hl_end) when valid inside chunk."""
    if markdown_len <= 0 or chunk_start < 0 or chunk_start >= markdown_len:
        return None
    clamped_end = min(chunk_end, markdown_len)
    if chunk_start >= clamped_end:
        return None

    if (
        hl_start is not None
        and hl_end is not None
        and 0 <= hl_start < hl_end <= markdown_len
        and chunk_start <= hl_start
        and hl_end <= clamped_end
    ):
        return hl_start, hl_end

    return chunk_start, clamped_end


@dataclass(frozen=True, slots=True)
class _ResolvedSpanEntry:
    char_start: int
    char_end: int
    chunk_id: str
    page_from: int | None
    page_to: int | None
    sheet: str | None


def _merge_resolved_spans(entries: Sequence[_ResolvedSpanEntry]) -> list[_ResolvedSpanEntry]:
    """Sort and merge overlapping or adjacent (touching) highlight spans."""
    valid = sorted(
        (e for e in entries if e.char_start < e.char_end),
        key=lambda e: (e.char_start, e.char_end),
    )
    if not valid:
        return []
    merged: list[_ResolvedSpanEntry] = [valid[0]]
    for entry in valid[1:]:
        prev = merged[-1]
        if entry.char_start <= prev.char_end:
            p_from = (
                min(prev.page_from, entry.page_from)
                if prev.page_from is not None and entry.page_from is not None
                else prev.page_from or entry.page_from
            )
            p_to = (
                max(prev.page_to, entry.page_to)
                if prev.page_to is not None and entry.page_to is not None
                else prev.page_to or entry.page_to
            )
            merged[-1] = _ResolvedSpanEntry(
                char_start=prev.char_start,
                char_end=max(prev.char_end, entry.char_end),
                chunk_id=prev.chunk_id,
                page_from=p_from,
                page_to=p_to,
                sheet=prev.sheet or entry.sheet,
            )
        else:
            merged.append(entry)
    return merged[:MAX_HIGHLIGHT_FRAGMENTS]


class ViewerService:
    async def open_document(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        raw_chunk_ids: Sequence[str] = (),
        message_id: UUID | None = None,
        hl_start: int | None = None,
        hl_end: int | None = None,
        fallback_sheet: str | None = None,
        fallback_row: int | None = None,
        opened_from: Literal["files", "chat"] = "files",
        lang: str = DEFAULT_LANG,
        part_threshold: int = LONG_DOCUMENT_THRESHOLD,
        target_part_chars: int = TARGET_PART_CHARS,
    ) -> ViewerDocument:
        await set_rls_user(session, user_id)
        file_row = await _file_repo.get_by_id(session, user_id, file_id)
        if file_row is None:
            raise ViewerNotFoundError

        if file_row.status != "ready":
            raise ViewerFileNotReadyError

        content = await _content_repo.get_by_file_id(session, user_id, file_id)
        if content is None:
            raise ViewerFileNotReadyError

        msg_citations = (
            await _chat_repo.list_citations_for_message_and_file(
                session,
                user_id,
                message_id,
                file_id,
            )
            if message_id is not None
            else []
        )

        requested_uuids = _parse_chunk_uuids(raw_chunk_ids) if not msg_citations else []
        db_chunks = await _chunk_repo.list_by_ids_for_file(
            session,
            user_id,
            file_id,
            requested_uuids,
        )

        # If a requested chunk UUID no longer exists (e.g. after table reprocessing),
        # fall back gracefully to the nearest sheet/row location or open the file cleanly.
        fallback_chunk: Chunk | None = None
        if not msg_citations and not db_chunks and (fallback_sheet or fallback_row is not None):
            all_file_chunks = await _chunk_repo.list_by_file_id(session, user_id, file_id)
            fallback_chunk = _find_fallback_chunk_by_location(
                all_file_chunks,
                sheet=fallback_sheet,
                row=fallback_row,
            )

        updated_file = await _file_repo.mark_opened(
            session,
            user_id,
            file_id,
            opened_from=opened_from,
        )
        await session.commit()
        active_file = updated_file or file_row

        markdown = content.markdown
        outline_raw = content.outline if isinstance(content.outline, list) else []
        parts = split_document_into_parts(
            markdown,
            outline_raw,
            threshold=part_threshold,
            target_chars=target_part_chars,
        )

        chunks_by_id = {c.id: c for c in db_chunks}
        ordered_chunks = [chunks_by_id[cid] for cid in requested_uuids if cid in chunks_by_id]
        if not ordered_chunks and fallback_chunk is not None:
            ordered_chunks = [fallback_chunk]

        highlights: list[HighlightSpan] = []
        fragments: list[ViewerFragment] = []
        md_len = len(markdown)
        applied_hl_start: int | None = None
        applied_hl_end: int | None = None
        applied_message_id: str | None = str(message_id) if msg_citations else None

        if msg_citations:
            raw_entries: list[_ResolvedSpanEntry] = []
            for mcit in msg_citations:
                loc = mcit.chunk_locator
                c_start = loc.get("char_start")
                c_end = loc.get("char_end")
                if not isinstance(c_start, int) or not isinstance(c_end, int):
                    continue
                resolved = resolve_highlight_span(
                    c_start,
                    c_end,
                    markdown_len=md_len,
                    hl_start=mcit.hl_start,
                    hl_end=mcit.hl_end,
                )
                if resolved is None:
                    continue
                p_from = loc.get("page_from") if isinstance(loc.get("page_from"), int) else None
                p_to = loc.get("page_to") if isinstance(loc.get("page_to"), int) else p_from
                sheet = str(loc["sheet"]).strip() if loc.get("sheet") else None
                raw_entries.append(
                    _ResolvedSpanEntry(
                        char_start=resolved[0],
                        char_end=resolved[1],
                        chunk_id=str(mcit.chunk_id),
                        page_from=p_from,
                        page_to=p_to,
                        sheet=sheet,
                    )
                )
            for entry in _merge_resolved_spans(raw_entries):
                hl_idx = len(highlights)
                highlights.append(
                    HighlightSpan(
                        index=hl_idx,
                        char_start=entry.char_start,
                        char_end=entry.char_end,
                    )
                )
                part_idx = _part_index_for_offset(parts, entry.char_start)
                fragments.append(
                    ViewerFragment(
                        index=hl_idx,
                        chunk_id=entry.chunk_id,
                        part=part_idx,
                        page_from=entry.page_from,
                        page_to=entry.page_to,
                        sheet=entry.sheet,
                    )
                )
        else:
            for chunk in ordered_chunks:
                loc = chunk.locator if isinstance(chunk.locator, dict) else {}
                c_start = loc.get("char_start")
                c_end = loc.get("char_end")
                if not isinstance(c_start, int) or not isinstance(c_end, int):
                    continue
                resolved = resolve_highlight_span(
                    c_start,
                    c_end,
                    markdown_len=md_len,
                    hl_start=hl_start,
                    hl_end=hl_end,
                )
                if resolved is None:
                    continue
                span_start, span_end = resolved
                if (
                    hl_start is not None
                    and hl_end is not None
                    and span_start == hl_start
                    and span_end == hl_end
                ):
                    applied_hl_start = hl_start
                    applied_hl_end = hl_end
                hl_idx = len(highlights)
                highlights.append(
                    HighlightSpan(index=hl_idx, char_start=span_start, char_end=span_end)
                )
                part_idx = _part_index_for_offset(parts, span_start)
                p_from = loc.get("page_from") if isinstance(loc.get("page_from"), int) else None
                p_to = loc.get("page_to") if isinstance(loc.get("page_to"), int) else p_from
                sheet = str(loc["sheet"]).strip() if loc.get("sheet") else None
                fragments.append(
                    ViewerFragment(
                        index=hl_idx,
                        chunk_id=str(chunk.id),
                        part=part_idx,
                        page_from=p_from,
                        page_to=p_to,
                        sheet=sheet,
                    )
                )

        initial_part = fragments[0].part if fragments else 0
        initial_html = render_document_html(
            markdown,
            outline=outline_raw,
            highlights=highlights,
            lang=lang,
            part=parts[initial_part],
        )

        all_pages = _extract_page_segments(markdown)
        total_pages = len(all_pages) if all_pages else None
        initial_page: int | None = None
        if total_pages is not None:
            if fragments and fragments[0].page_from is not None:
                initial_page = fragments[0].page_from
            else:
                initial_page = parts[initial_part].page_from or all_pages[0].page_num

        outline_items = _build_outline_items(markdown, outline_raw, parts)
        initial_sheet: str | None = None
        if fragments and fragments[0].sheet:
            initial_sheet = fragments[0].sheet
        else:
            for item in outline_items:
                if item.sheet_name:
                    initial_sheet = item.sheet_name
                    break

        return ViewerDocument(
            file=active_file,
            total_pages=total_pages,
            initial_page=initial_page,
            initial_sheet=initial_sheet,
            total_parts=len(parts),
            initial_part=initial_part,
            initial_html=initial_html,
            outline=outline_items,
            fragments=fragments,
            chunk_ids=[f.chunk_id for f in fragments],
            is_updating=active_file.replace_status == "processing",
            hl_start=applied_hl_start,
            hl_end=applied_hl_end,
            message_id=applied_message_id,
        )

    async def get_content_part(
        self,
        session: AsyncSession,
        user_id: UUID,
        file_id: UUID,
        *,
        part_index: int,
        raw_chunk_ids: Sequence[str] = (),
        message_id: UUID | None = None,
        hl_start: int | None = None,
        hl_end: int | None = None,
        lang: str = DEFAULT_LANG,
        part_threshold: int = LONG_DOCUMENT_THRESHOLD,
        target_part_chars: int = TARGET_PART_CHARS,
    ) -> RenderedPart:
        await set_rls_user(session, user_id)
        file_row = await _file_repo.get_by_id(session, user_id, file_id)
        if file_row is None or file_row.status != "ready":
            raise ViewerNotFoundError

        content = await _content_repo.get_by_file_id(session, user_id, file_id)
        if content is None:
            raise ViewerNotFoundError

        markdown = content.markdown
        outline_raw = content.outline if isinstance(content.outline, list) else []
        parts = split_document_into_parts(
            markdown,
            outline_raw,
            threshold=part_threshold,
            target_chars=target_part_chars,
        )
        if part_index < 0 or part_index >= len(parts):
            raise ViewerNotFoundError

        msg_citations = (
            await _chat_repo.list_citations_for_message_and_file(
                session,
                user_id,
                message_id,
                file_id,
            )
            if message_id is not None
            else []
        )

        highlights: list[HighlightSpan] = []
        md_len = len(markdown)
        if msg_citations:
            raw_entries: list[_ResolvedSpanEntry] = []
            for mcit in msg_citations:
                loc = mcit.chunk_locator
                c_start = loc.get("char_start")
                c_end = loc.get("char_end")
                if not isinstance(c_start, int) or not isinstance(c_end, int):
                    continue
                resolved = resolve_highlight_span(
                    c_start,
                    c_end,
                    markdown_len=md_len,
                    hl_start=mcit.hl_start,
                    hl_end=mcit.hl_end,
                )
                if resolved is not None:
                    raw_entries.append(
                        _ResolvedSpanEntry(
                            char_start=resolved[0],
                            char_end=resolved[1],
                            chunk_id=str(mcit.chunk_id),
                            page_from=None,
                            page_to=None,
                            sheet=None,
                        )
                    )
            for entry in _merge_resolved_spans(raw_entries):
                highlights.append(
                    HighlightSpan(
                        index=len(highlights),
                        char_start=entry.char_start,
                        char_end=entry.char_end,
                    )
                )
        else:
            requested_uuids = _parse_chunk_uuids(raw_chunk_ids)
            db_chunks = await _chunk_repo.list_by_ids_for_file(
                session,
                user_id,
                file_id,
                requested_uuids,
            )
            chunks_by_id = {c.id: c for c in db_chunks}
            ordered_chunks = [chunks_by_id[cid] for cid in requested_uuids if cid in chunks_by_id]

            for chunk in ordered_chunks:
                loc = chunk.locator if isinstance(chunk.locator, dict) else {}
                c_start = loc.get("char_start")
                c_end = loc.get("char_end")
                if not isinstance(c_start, int) or not isinstance(c_end, int):
                    continue
                resolved = resolve_highlight_span(
                    c_start,
                    c_end,
                    markdown_len=md_len,
                    hl_start=hl_start,
                    hl_end=hl_end,
                )
                if resolved is not None:
                    highlights.append(
                        HighlightSpan(
                            index=len(highlights), char_start=resolved[0], char_end=resolved[1]
                        )
                    )

        target_part = parts[part_index]
        rendered = render_document_html(
            markdown,
            outline=outline_raw,
            highlights=highlights,
            lang=lang,
            part=target_part,
        )
        return RenderedPart(
            part=part_index,
            total_parts=len(parts),
            html=rendered,
            page_from=target_part.page_from,
            page_to=target_part.page_to,
        )
