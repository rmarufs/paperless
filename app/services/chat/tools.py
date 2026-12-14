import json
from collections.abc import Sequence
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.i18n import resolve_lang, t
from app.core.text_norm import normalize_identifier
from app.db.session import set_rls_user
from app.integrations.llm import LLMToolCall
from app.repositories.files import FileRepository, RecentFileRow
from app.schemas.search import (
    FileStructureResponse,
    SearchHit,
    SearchResult,
    TableFilter,
    TableFilterOp,
    TableMatchedSpan,
    TableQueryResult,
)
from app.services.chat.types import (
    MAX_EXCERPT_CHARS_IN_TOOL,
    MAX_SEARCH_RESULTS_PER_CALL,
    SEARCH_RESULTS_PER_CALL,
)
from app.services.search import (
    DEFAULT_TABLE_QUERY_LIMIT,
    MAX_TABLE_QUERY_LIMIT,
    SearchService,
    filter_relevant_hits,
    get_file_structure,
    query_table,
    search_chunks_detailed,
)
from app.services.viewer.types import MAX_HIGHLIGHT_FRAGMENTS

CitationKey = tuple[UUID, int | None, int | None]
_file_repo = FileRepository()


def _register_citation_hit(
    hit: SearchHit,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[CitationKey, int],
) -> int:
    key: CitationKey = (hit.chunk_id, hit.hl_start, hit.hl_end)
    num = chunk_to_number.get(key)
    if num is None:
        num = len(found_by_number) + 1
        found_by_number[num] = hit
        chunk_to_number[key] = num
    elif hit.sibling_spans and not found_by_number[num].sibling_spans:
        found_by_number[num] = hit
    return num


def _truncate_excerpt(content: str, max_chars: int = MAX_EXCERPT_CHARS_IN_TOOL) -> str:
    if len(content) <= max_chars:
        return content
    return content[: max_chars - 1].rstrip() + "…"


def _format_list_files_result(
    rows: Sequence[RecentFileRow],
    *,
    lang: str,
) -> str:
    is_en = resolve_lang(lang) == "en"
    if not rows:
        return "No ready files uploaded." if is_en else "У пользователя пока нет готовых файлов."

    default_col_name = t("collection.default", lang)
    lines: list[str] = [
        f"Total ready files: {len(rows)}." if is_en else f"Всего готовых файлов: {len(rows)}."
    ]
    for idx, row in enumerate(rows, start=1):
        uploaded_date = row.file.created_at.strftime("%Y-%m-%d")
        col_label = default_col_name if row.collection_is_default else row.collection_name
        fmt_upper = row.file.format.upper()
        if is_en:
            lines.append(
                f"{idx}. {row.file.title} | type: {fmt_upper} "
                f"| uploaded: {uploaded_date} | collection: {col_label}"
            )
        else:
            lines.append(
                f"{idx}. {row.file.title} | тип: {fmt_upper} "
                f"| загружен: {uploaded_date} | коллекция: {col_label}"
            )
    return "\n".join(lines)


def _format_search_result(
    result: SearchResult,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[CitationKey, int],
    *,
    lang: str,
) -> str:
    is_en = resolve_lang(lang) == "en"
    relevant_hits = filter_relevant_hits(result.hits)
    if not relevant_hits:
        if is_en:
            return (
                "[NO RELEVANT EXCERPTS FOUND] No relevant excerpts found in the user's files "
                "(found: 0, shown: 0). Try synonyms, shorter keywords, translations (RU/TJ/EN), "
                "get_file_structure, or query_table. If checks are exhausted, reply in one "
                "sentence: 'This is not in your files.' Never answer from general knowledge."
            )
        return (
            "[РЕЛЕВАНТНЫХ ФРАГМЕНТОВ НЕ НАЙДЕНО] По запросу релевантных фрагментов в файлах "
            "пользователя не найдено (найдено: 0, показано: 0). Попробуйте синонимы, короткие "
            "ключевые слова, переводы (RU/TJ/EN), get_file_structure или query_table. Если "
            "проверки исчерпаны — ответьте одной фразой: «В ваших файлах этого нет.» "
            "Запрещено отвечать из общих знаний."
        )

    mode_labels_ru = {
        "hybrid": "гибридный поиск",
        "relaxed_or": "ослабленный поиск (OR)",
        "relaxed_fuzzy": "нечёткий поиск по сходству",
        "none": "поиск",
    }
    mode_labels_en = {
        "hybrid": "hybrid search",
        "relaxed_or": "relaxed OR search",
        "relaxed_fuzzy": "fuzzy similarity search",
        "none": "search",
    }
    shown_count = len(relevant_hits)
    total_count = max(shown_count, result.total_found - (len(result.hits) - shown_count))
    if is_en:
        header = (
            f"Found: {total_count}, shown: {shown_count} "
            f"({mode_labels_en.get(result.mode, 'search')})."
        )
        if total_count > shown_count:
            header += " Refine your query or use query_table for full tabular lists."
    else:
        header = (
            f"Найдено: {total_count}, показано: {shown_count} "
            f"({mode_labels_ru.get(result.mode, 'поиск')})."
        )
        if total_count > shown_count:
            header += " Уточните запрос или используйте query_table для полного списка."

    blocks: list[str] = [header]
    for hit in relevant_hits:
        num = _register_citation_hit(hit, found_by_number, chunk_to_number)
        blocks.append(f"[{num}] {hit.label}\n{_truncate_excerpt(hit.content)}")
    return "\n\n".join(blocks)


def _format_structure_result(
    resp: FileStructureResponse,
    *,
    lang: str,
    detailed: bool,
) -> str:
    is_en = resolve_lang(lang) == "en"
    if not resp.files:
        return "No ready files uploaded." if is_en else "У пользователя пока нет готовых файлов."

    lines: list[str] = []
    if is_en:
        lines.append(f"Files found: {resp.total_files}, shown: {resp.shown_files}.")
    else:
        lines.append(f"Файлов найдено: {resp.total_files}, показано: {resp.shown_files}.")
    if resp.note:
        lines.append(resp.note)

    show_samples = detailed or len(resp.files) <= 4
    for item in resp.files:
        lines.append("")
        lines.append(f"Файл: {item.title} ({item.format.upper()}, тип: {item.kind})")
        if item.tables:
            for tbl in item.tables:
                sheet_lbl = f"Лист «{tbl.sheet}»" if tbl.sheet else "Таблица"
                extra_flags: list[str] = []
                if tbl.transposed:
                    extra_flags.append("транспонирована → строки")
                if tbl.header_rows > 1:
                    extra_flags.append(f"шапка {tbl.header_rows} стр.")
                flags_str = f" ({', '.join(extra_flags)})" if extra_flags else ""
                lines.append(f"  - {sheet_lbl}: строк={tbl.row_count}{flags_str}")
                if tbl.caption:
                    lines.append(f"    Заголовок таблицы: {tbl.caption}")
                lines.append(f"    Столбцы ({len(tbl.columns)}): {', '.join(tbl.columns)}")
                if show_samples and tbl.column_hints:
                    hint_parts: list[str] = []
                    for col_name, hints in list(tbl.column_hints.items())[:8]:
                        vals_str = ", ".join(
                            f"«{h.value or '(пусто)'}» ({h.count})" for h in hints[:6]
                        )
                        hint_parts.append(f"{col_name}: {vals_str}")
                    if hint_parts:
                        lines.append("    Частые значения:")
                        for hp in hint_parts:
                            lines.append(f"      · {hp}")
                if show_samples and tbl.sample_rows:
                    lines.append("    Примеры строк:")
                    for sr in tbl.sample_rows[:3]:
                        row_n = sr.get("_row", "?")
                        fields = "; ".join(f"{k}: {v or '—'}" for k, v in sr.items() if k != "_row")
                        lines.append(f"      · Строка {row_n}: {fields}")
        else:
            if item.format == "pdf":
                lines.append(f"  - Страниц: {item.page_count}")
            if item.headings:
                lines.append(f"  - Разделы: {', '.join(item.headings[:15])}")

    return "\n".join(lines)


def _format_table_query_result(
    res: TableQueryResult,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[CitationKey, int],
    *,
    lang: str,
) -> str:
    if res.error:
        parts = [f"Ошибка: {res.error}"]
        parts.extend(res.hints)
        return "\n".join(parts)

    sheet_part = f" | Лист: {res.sheet}" if res.sheet else ""
    header_lines: list[str] = [
        f"Файл: {res.file_title}{sheet_part}",
        (
            f"Всего строк в таблице: {res.total_rows_in_table} | "
            f"Найдено: {res.total_matched}, показано: {res.shown}"
        ),
    ]
    if res.matched_filters:
        header_lines.append("Фильтры: " + "; ".join(res.matched_filters))
    if res.total_matched > res.offset + res.shown:
        next_offset = res.offset + res.shown
        header_lines.append(
            f"Показаны строки {res.offset + 1}–{next_offset} из {res.total_matched} "
            f"(для следующих передайте offset={next_offset})."
        )
    if len(res.available_sheets) > 1:
        header_lines.append("Все листы файла: " + ", ".join(res.available_sheets))

    if not res.rows:
        header_lines.append("Совпадающих строк не найдено.")
        header_lines.extend(res.hints)
        return "\n".join(header_lines)

    batch_spans: list[TableMatchedSpan] = list(res.all_matched_spans[:MAX_HIGHLIGHT_FRAGMENTS])
    if not batch_spans:
        for r_item in res.rows[:MAX_HIGHLIGHT_FRAGMENTS]:
            if (
                r_item.chunk_id is not None
                and r_item.char_start is not None
                and r_item.char_end is not None
                and 0 <= r_item.char_start < r_item.char_end
            ):
                batch_spans.append(
                    TableMatchedSpan(
                        chunk_id=r_item.chunk_id,
                        hl_start=r_item.char_start,
                        hl_end=r_item.char_end,
                    )
                )

    row_lines: list[str] = []
    for row in res.rows:
        citation_prefix = ""
        if row.chunk_id is not None:
            has_valid_span = (
                row.char_start is not None
                and row.char_end is not None
                and 0 <= row.char_start < row.char_end
            )
            hit = SearchHit(
                chunk_id=row.chunk_id,
                file_id=row.file_id,
                file_title=row.file_title,
                file_format=row.file_format,
                content="",
                locator=row.locator,
                rank=1.0,
                label=row.label,
                hl_start=row.char_start if has_valid_span else None,
                hl_end=row.char_end if has_valid_span else None,
                sibling_spans=batch_spans if len(batch_spans) > 1 else [],
            )
            num = _register_citation_hit(hit, found_by_number, chunk_to_number)
            citation_prefix = f"[{num}] "
        fields = "; ".join(f"{k}: {v or '—'}" for k, v in row.values.items())
        row_lines.append(f"{citation_prefix}Строка {row.row_num} | {fields}")

    return "\n".join(header_lines) + "\n\n" + "\n".join(row_lines)


def _extract_str_arg(tool_call: LLMToolCall, key: str) -> str:
    raw = tool_call.arguments.get(key)
    return raw.strip() if isinstance(raw, str) else ""


def _extract_int_arg(tool_call: LLMToolCall, key: str, default: int, *, lo: int, hi: int) -> int:
    raw = tool_call.arguments.get(key)
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return max(lo, min(hi, raw))
    if isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        return max(lo, min(hi, int(raw.strip())))
    return default


def _extract_search_query(tool_call: LLMToolCall) -> str:
    return _extract_str_arg(tool_call, "query")


def _parse_table_filters(raw_filters: Any) -> list[TableFilter]:
    if not isinstance(raw_filters, list):
        return []
    parsed: list[TableFilter] = []
    for item in raw_filters:
        if not isinstance(item, dict):
            continue
        col = item.get("column")
        if not isinstance(col, str) or not col.strip():
            continue
        raw_op = item.get("op", "contains")
        valid_ops: frozenset[str] = frozenset(
            {
                "eq",
                "neq",
                "contains",
                "not_contains",
                "is_empty",
                "not_empty",
                "in",
                "gt",
                "gte",
                "lt",
                "lte",
            }
        )
        op: TableFilterOp = (
            cast(TableFilterOp, raw_op)
            if isinstance(raw_op, str) and raw_op in valid_ops
            else "contains"
        )
        val = item.get("value")
        if not isinstance(val, (str, int, float)) or isinstance(val, bool):
            val = None
        raw_vals = item.get("values")
        vals: list[str | int | float] | None = None
        if isinstance(raw_vals, list):
            vals = [
                v for v in raw_vals if isinstance(v, (str, int, float)) and not isinstance(v, bool)
            ]
        parsed.append(TableFilter(column=col.strip(), op=op, value=val, values=vals))
    return parsed


def _tool_signature(tc: LLMToolCall) -> tuple[str, str]:
    name = tc.name
    if name == "list_files":
        return (name, "")
    if name == "search_documents":
        q = normalize_identifier(_extract_str_arg(tc, "query"))
        f = normalize_identifier(_extract_str_arg(tc, "file"))
        return (name, f"{q}|{f}")
    if name == "get_file_structure":
        return (name, normalize_identifier(_extract_str_arg(tc, "file")))
    if name == "query_table":
        f = normalize_identifier(_extract_str_arg(tc, "file"))
        s = normalize_identifier(_extract_str_arg(tc, "sheet"))
        flts = json.dumps(tc.arguments.get("filters", []), ensure_ascii=False, sort_keys=True)
        return (name, f"{f}|{s}|{flts}")
    return (name, tc.raw_arguments or json.dumps(tc.arguments, ensure_ascii=False, sort_keys=True))


def build_tool_status_event(tc: LLMToolCall, *, lang: str) -> dict[str, Any] | None:
    """Return SSE 'status' payload to emit before running a tool call, or None."""
    if tc.name == "list_files":
        return {
            "status": "searching",
            "query": "files",
            "text": t("chat.status.listing_files", lang),
        }

    if tc.name == "search_documents":
        query = _extract_search_query(tc)
        if not query:
            return None
        return {
            "status": "searching",
            "query": query,
            "text": t("chat.status.searching", lang).format(query=query),
        }

    if tc.name == "get_file_structure":
        file_target = _extract_str_arg(tc, "file")
        status_text = (
            t("chat.status.inspecting_file", lang).format(file=file_target)
            if file_target
            else t("chat.status.inspecting_structure", lang)
        )
        return {
            "status": "searching",
            "query": file_target or "structure",
            "text": status_text,
        }

    if tc.name == "query_table":
        file_target = _extract_str_arg(tc, "file")
        return {
            "status": "searching",
            "query": file_target or "table",
            "text": t("chat.status.filtering_table", lang).format(file=file_target or "…"),
        }

    return None


async def execute_tool_call(
    tc: LLMToolCall,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    search_service: SearchService,
    user_id: UUID,
    lang: str,
    found_by_number: dict[int, SearchHit],
    chunk_to_number: dict[CitationKey, int],
) -> str:
    """Execute one LLM tool call and format its result for the conversation."""
    if tc.name == "list_files":
        async with session_factory() as files_session:
            await set_rls_user(files_session, user_id)
            file_rows = await _file_repo.list_ready_with_collections(files_session, user_id)
        return _format_list_files_result(file_rows, lang=lang)

    if tc.name == "search_documents":
        query = _extract_search_query(tc)
        file_filter = _extract_str_arg(tc, "file")
        req_limit = _extract_int_arg(
            tc,
            "limit",
            SEARCH_RESULTS_PER_CALL,
            lo=1,
            hi=MAX_SEARCH_RESULTS_PER_CALL,
        )
        if query:
            async with session_factory() as search_session:
                target_file_ids: list[UUID] | None = None
                if file_filter:
                    resolved_files = await search_service.resolve_file_ids(
                        search_session,
                        user_id,
                        file_filter,
                    )
                    if resolved_files:
                        target_file_ids = [f.id for f in resolved_files]
                search_res = await search_chunks_detailed(
                    search_session,
                    user_id,
                    query,
                    limit=req_limit,
                    file_ids=target_file_ids,
                    lang=lang,
                )
            return _format_search_result(
                search_res,
                found_by_number,
                chunk_to_number,
                lang=lang,
            )
        return _format_search_result(
            SearchResult(),
            found_by_number,
            chunk_to_number,
            lang=lang,
        )

    if tc.name == "get_file_structure":
        file_target = _extract_str_arg(tc, "file")
        async with session_factory() as struct_session:
            struct_resp = await get_file_structure(
                struct_session,
                user_id,
                file_query=file_target or None,
            )
        return _format_structure_result(
            struct_resp,
            lang=lang,
            detailed=bool(file_target),
        )

    if tc.name == "query_table":
        file_target = _extract_str_arg(tc, "file")
        sheet_target = _extract_str_arg(tc, "sheet") or None
        filters = _parse_table_filters(tc.arguments.get("filters"))
        raw_match = _extract_str_arg(tc, "match").lower()
        match_mode: Literal["all", "any"] = "any" if raw_match == "any" else "all"
        req_limit = _extract_int_arg(
            tc,
            "limit",
            DEFAULT_TABLE_QUERY_LIMIT,
            lo=1,
            hi=MAX_TABLE_QUERY_LIMIT,
        )
        req_offset = _extract_int_arg(tc, "offset", 0, lo=0, hi=100_000)

        if not file_target:
            return (
                "Ошибка: укажите параметр file (название файла). "
                "Сначала вызовите get_file_structure, чтобы увидеть список файлов."
            )
        async with session_factory() as tbl_session:
            tbl_res = await query_table(
                tbl_session,
                user_id,
                file_query=file_target,
                sheet=sheet_target,
                filters=filters,
                match=match_mode,
                limit=req_limit,
                offset=req_offset,
                lang=lang,
            )
        return _format_table_query_result(
            tbl_res,
            found_by_number,
            chunk_to_number,
            lang=lang,
        )

    return "Unsupported tool. Use list_files, search_documents, get_file_structure, or query_table."
