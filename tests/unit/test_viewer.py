from html.parser import HTMLParser

from app.services.viewer import (
    HighlightSpan,
    render_document_html,
    sanitize_html,
    split_document_into_parts,
)


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.stack: list[str] = []
        self.unbalanced: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        if tag not in {"br", "hr"}:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"br", "hr"}:
            return
        if not self.stack or self.stack[-1] != tag:
            self.unbalanced.append(f"unexpected </{tag}> with stack {self.stack}")
        else:
            self.stack.pop()


def _parse_tags(rendered_html: str) -> _TagCollector:
    collector = _TagCollector()
    collector.feed(rendered_html)
    collector.close()
    return collector


def test_markdown_rendering_blocks_xss_tags_attributes_and_unsafe_links() -> None:
    malicious_md = "\n\n".join(
        [
            "<script>alert('xss')</script>",
            '<img src="x" onerror="alert(1)">',
            '<svg onload="alert(2)"></svg>',
            '<iframe src="https://evil.example"></iframe>',
            "[bad js](javascript:alert(1))",
            "[bad data](data:text/html,<script>alert(1)</script>)",
            "[safe https](https://example.com/doc)",
            "[safe http](http://example.org/path)",
        ]
    )

    rendered = render_document_html(malicious_md, lang="ru")
    parsed = _parse_tags(rendered)
    assert parsed.unbalanced == []
    assert parsed.stack == []

    tag_names = {tag for tag, _ in parsed.tags}
    assert tag_names.isdisjoint({"script", "img", "svg", "iframe", "style", "object"})

    for tag, attrs in parsed.tags:
        for attr_name in attrs:
            assert not attr_name.lower().startswith("on")
        if tag == "a":
            href = attrs.get("href") or ""
            assert href.startswith(("http://", "https://"))
            assert attrs.get("target") == "_blank"
            rel = set((attrs.get("rel") or "").split())
            assert {"noopener", "noreferrer", "nofollow"}.issubset(rel)

    # Direct sanitizer defense-in-depth check on raw malicious HTML
    direct = sanitize_html(
        "<script>alert(1)</script><img src=x onerror=alert(1)>"
        '<a href="javascript:alert(1)">js</a>'
        '<a href="data:text/html,hi">data</a>'
        '<a href="https://safe.example">ok</a>'
    )
    assert "<script" not in direct.lower()
    assert "onerror" not in direct.lower()
    assert "javascript:" not in direct.lower()
    assert "data:" not in direct.lower()
    assert 'href="https://safe.example"' in direct
    assert 'target="_blank"' in direct
    assert "noopener" in direct and "noreferrer" in direct and "nofollow" in direct


def test_page_markers_become_page_sections_and_image_placeholder_renders_pill() -> None:
    md = (
        "<!-- page:1 -->\n\n"
        "Текст первой страницы.\n\n"
        "*Изображение*\n\n"
        "<!-- page:2 -->\n\n"
        "Текст второй страницы."
    )

    rendered_ru = render_document_html(md, lang="ru")
    assert "<!-- page:" not in rendered_ru
    assert 'data-page="1"' in rendered_ru
    assert 'data-page="2"' in rendered_ru
    assert '<div class="pg">СТР. 1</div>' in rendered_ru
    assert '<div class="pg">СТР. 2</div>' in rendered_ru
    assert '<div class="doc-img">Изображение</div>' in rendered_ru

    rendered_en = render_document_html(md, lang="en")
    assert '<div class="pg">PAGE 1</div>' in rendered_en
    assert '<div class="doc-img">Image</div>' in rendered_en


def test_highlight_across_two_paragraphs_produces_valid_html_without_markers() -> None:
    md = (
        "5.1. Первый обычный абзац.\n\n"
        "5.2. Ответственным назначается Иванов С. П.\n\n"
        "5.3. Оплата в течение 10 банковских дней.\n\n"
        "5.4. Последний обычный абзац."
    )
    start = md.index("5.2.")
    end = md.index("банковских дней.") + len("банковских дней.")

    rendered = render_document_html(
        md,
        highlights=[HighlightSpan(index=0, char_start=start, char_end=end)],
        lang="ru",
    )
    parsed = _parse_tags(rendered)
    assert parsed.unbalanced == []
    assert parsed.stack == []

    marks = [attrs for tag, attrs in parsed.tags if tag == "mark"]
    assert len(marks) == 2
    assert all(m.get("class") == "hl" and m.get("data-hl-idx") == "0" for m in marks)
    assert "5.1. Первый обычный абзац.</p>" in rendered
    assert "5.4. Последний обычный абзац.</p>" in rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in rendered)


def test_highlight_across_markdown_table_rows_keeps_table_valid_and_marks_cells() -> None:
    md = (
        "## Лист: Сотрудники\n\n"
        "| ФИО | Должность | Табельный |\n"
        "| --- | --- | --- |\n"
        "| Иванов С. П. | Менеджер | 0147 |\n"
        "| Петрова А. В. | Юрист | 0148 |\n"
        "| Сидоров К. Н. | Бухгалтер | 0149 |"
    )
    row1_start = md.index("| Иванов")
    row2_end = md.index("0148 |") + len("0148 |")

    rendered = render_document_html(
        md,
        outline=[{"level": 2, "title": "Лист: Сотрудники", "char_start": 0}],
        highlights=[HighlightSpan(index=0, char_start=row1_start, char_end=row2_end)],
        lang="ru",
    )
    parsed = _parse_tags(rendered)
    assert parsed.unbalanced == []
    assert parsed.stack == []

    assert '<div class="doc-table-wrap"' in rendered
    assert 'data-sheet="Сотрудники"' in rendered
    assert '<mark class="hl" data-hl-idx="0" data-hl-indices="0">Иванов С. П.</mark>' in rendered
    assert '<mark class="hl" data-hl-idx="0" data-hl-indices="0">0148</mark>' in rendered
    assert "<td>Сидоров К. Н.</td>" in rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in rendered)


def test_multiple_highlights_are_indexed_separately_and_overlapping_is_valid() -> None:
    md = (
        "Первый абзац с важными данными о сроках.\n\n"
        "Второй абзац со средней частью текста.\n\n"
        "Третий абзац с суммой договора и реквизитами."
    )
    s0 = md.index("Первый")
    e0 = md.index("сроках.") + len("сроках.")
    s1 = md.index("Третий")
    e1 = md.index("реквизитами.") + len("реквизитами.")

    rendered = render_document_html(
        md,
        highlights=[
            HighlightSpan(index=0, char_start=s0, char_end=e0),
            HighlightSpan(index=1, char_start=s1, char_end=e1),
        ],
        lang="ru",
    )
    parsed = _parse_tags(rendered)
    assert parsed.unbalanced == []
    assert 'data-hl-idx="0"' in rendered
    assert 'data-hl-idx="1"' in rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in rendered)

    # Overlapping fragments keep valid HTML and expose both indices
    ov_rendered = render_document_html(
        md,
        highlights=[
            HighlightSpan(index=0, char_start=s0, char_end=md.index("текста.") + len("текста.")),
            HighlightSpan(index=1, char_start=md.index("Второй"), char_end=e1),
        ],
        lang="ru",
    )
    ov_parsed = _parse_tags(ov_rendered)
    assert ov_parsed.unbalanced == []
    assert 'data-hl-indices="0 1"' in ov_rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in ov_rendered)


def test_long_document_splits_by_pages_and_sections_and_preserves_table_headers() -> None:
    # 1. PDF split by pages
    pages = [f"<!-- page:{i} -->\n\n" + ("Слово " * 1500) for i in range(1, 35)]
    long_pdf_md = "\n\n".join(pages)
    assert len(long_pdf_md) > 200_000

    pdf_parts = split_document_into_parts(long_pdf_md, [])
    assert len(pdf_parts) >= 2
    assert pdf_parts[0].page_from == 1
    assert pdf_parts[-1].page_to == 34
    for part in pdf_parts:
        html_part = render_document_html(long_pdf_md, part=part, lang="ru")
        assert f'data-page="{part.page_from}"' in html_part
        assert "<!-- page:" not in html_part

    # 2. Large Markdown table continuation carries header + separator
    header = "| Код | Описание | Сумма |\n| --- | --- | --- |"
    rows = [
        f"| {i:04d} | Подробное описание строки номер {i} для проверки | {i * 10} |"
        for i in range(4500)
    ]
    long_csv_md = header + "\n" + "\n".join(rows)
    assert len(long_csv_md) > 200_000

    csv_parts = split_document_into_parts(long_csv_md, [])
    assert len(csv_parts) >= 2
    assert csv_parts[1].table_header_prefix is not None
    part1_html = render_document_html(long_csv_md, part=csv_parts[1], lang="ru")
    assert "<table>" in part1_html
    assert "<th>Код</th>" in part1_html


def test_highlight_ending_inside_markdown_url_does_not_leak_to_rest_of_document() -> None:
    md = (
        "Вводный абзац.\n\n"
        "Подробности см. на [сайте компании](https://example.com/report/2026).\n\n"
        "Следующий абзац не должен подсвечиваться."
    )
    end_inside_url = md.index("example.com") + len("example")
    rendered = render_document_html(
        md,
        highlights=[HighlightSpan(index=0, char_start=0, char_end=end_inside_url)],
        lang="ru",
    )
    parsed = _parse_tags(rendered)
    assert parsed.unbalanced == []
    assert parsed.stack == []
    assert 'href="https://example.com/report/2026"' in rendered
    assert '<mark class="hl" data-hl-idx="0" data-hl-indices="0">сайте компании</mark>' in rendered
    assert "<p>Следующий абзац не должен подсвечиваться.</p>" in rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in rendered)


def test_unclosed_highlight_marker_closes_at_block_boundary() -> None:
    from app.services.viewer.highlights import _HL_START_BASE
    from app.services.viewer.rendering import _find_text_end_markers, _ViewerHTMLProcessor

    raw_html = (
        f"<p>{chr(_HL_START_BASE)}Первый абзац с потерянным закрытием.</p><p>Второй абзац.</p>"
    )
    processor = _ViewerHTMLProcessor(
        table_aria_label="Таблица",
        present_end_indices=_find_text_end_markers(raw_html),
    )
    processor.feed(raw_html)
    processor.close()
    result = processor.get_html()

    expected = (
        '<mark class="hl" data-hl-idx="0" data-hl-indices="0">'
        "Первый абзац с потерянным закрытием.</mark>"
    )
    assert expected in result
    assert "<p>Второй абзац.</p>" in result
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in result)


def test_resolve_highlight_span_narrows_valid_subrange_and_falls_back() -> None:
    from app.services.viewer.service import resolve_highlight_span

    # Valid sub-span inside chunk narrows highlight
    assert resolve_highlight_span(10, 500, markdown_len=1000, hl_start=120, hl_end=180) == (
        120,
        180,
    )
    # Exact boundary match inside chunk
    assert resolve_highlight_span(10, 500, markdown_len=1000, hl_start=10, hl_end=500) == (10, 500)
    # Backward compatibility: NULL span falls back to chunk bounds
    assert resolve_highlight_span(10, 500, markdown_len=1000, hl_start=None, hl_end=None) == (
        10,
        500,
    )
    # Out of chunk bounds -> fallback to chunk bounds
    assert resolve_highlight_span(100, 500, markdown_len=1000, hl_start=50, hl_end=150) == (
        100,
        500,
    )
    assert resolve_highlight_span(100, 500, markdown_len=1000, hl_start=450, hl_end=550) == (
        100,
        500,
    )
    # Invalid ordering or negative / out-of-markdown -> fallback to chunk bounds
    assert resolve_highlight_span(10, 500, markdown_len=1000, hl_start=200, hl_end=200) == (10, 500)
    assert resolve_highlight_span(10, 500, markdown_len=1000, hl_start=250, hl_end=200) == (10, 500)
    assert resolve_highlight_span(10, 500, markdown_len=1000, hl_start=-1, hl_end=50) == (10, 500)
    assert resolve_highlight_span(10, 500, markdown_len=400, hl_start=350, hl_end=450) == (10, 400)
    # Invalid chunk bounds -> None
    assert resolve_highlight_span(500, 500, markdown_len=1000, hl_start=10, hl_end=20) is None
    assert resolve_highlight_span(1000, 1200, markdown_len=1000, hl_start=10, hl_end=20) is None


def test_narrowed_table_row_highlight_marks_only_target_row() -> None:
    from app.services.viewer.service import resolve_highlight_span

    md = (
        "## Лист: Сотрудники\n\n"
        "| ФИО | Должность | Табельный |\n"
        "| --- | --- | --- |\n"
        "| Иванов С. П. | Менеджер | 0147 |\n"
        "| Петрова А. В. | Юрист | 0148 |\n"
        "| Сидоров К. Н. | Бухгалтер | 0149 |"
    )
    row2_start = md.index("| Петрова")
    row2_end = md.index("0148 |") + len("0148 |")

    span = resolve_highlight_span(
        0,
        len(md),
        markdown_len=len(md),
        hl_start=row2_start,
        hl_end=row2_end,
    )
    assert span == (row2_start, row2_end)

    rendered = render_document_html(
        md,
        highlights=[HighlightSpan(index=0, char_start=span[0], char_end=span[1])],
        lang="ru",
    )
    assert "<td>Иванов С. П.</td>" in rendered
    assert '<mark class="hl" data-hl-idx="0" data-hl-indices="0">Петрова А. В.</mark>' in rendered
    assert '<mark class="hl" data-hl-idx="0" data-hl-indices="0">0148</mark>' in rendered
    assert "<td>Сидоров К. Н.</td>" in rendered


def test_verify_and_clean_citations_preserves_distinct_row_spans_in_same_chunk() -> None:
    from uuid import uuid4

    from app.schemas.search import SearchHit
    from app.services.chat.rendering import verify_and_clean_citations

    chunk_id = uuid4()
    file_id = uuid4()
    hit_row1 = SearchHit(
        chunk_id=chunk_id,
        file_id=file_id,
        file_title="Ведомость.xlsx",
        file_format="xlsx",
        content="",
        locator={"kind": "sheet", "sheet": "Лист1"},
        rank=1.0,
        label="Ведомость.xlsx, лист «Лист1»",
        hl_start=100,
        hl_end=150,
    )
    hit_row2 = hit_row1.model_copy(update={"hl_start": 200, "hl_end": 260})

    clean, verified = verify_and_clean_citations(
        "Первая запись [1] и вторая запись [2].",
        {1: hit_row1, 2: hit_row2},
    )
    assert clean == "Первая запись [1] и вторая запись [2]."
    assert len(verified) == 2
    assert (verified[0].hl_start, verified[0].hl_end) == (100, 150)
    assert (verified[1].hl_start, verified[1].hl_end) == (200, 260)


def test_merge_highlight_spans_merges_overlapping_and_adjacent() -> None:
    from app.services.viewer.highlights import merge_highlight_spans
    from app.services.viewer.service import _merge_resolved_spans, _ResolvedSpanEntry

    assert merge_highlight_spans([(50, 80), (10, 25), (20, 35), (35, 45), (100, 120)]) == [
        (10, 45),
        (50, 80),
        (100, 120),
    ]

    entries = [
        _ResolvedSpanEntry(100, 150, "c2", 2, 2, "Лист1"),
        _ResolvedSpanEntry(10, 40, "c1", 1, 1, "Лист1"),
        _ResolvedSpanEntry(35, 60, "c1", 1, 2, "Лист1"),
        _ResolvedSpanEntry(60, 75, "c1", 2, 2, "Лист1"),
    ]
    merged = _merge_resolved_spans(entries)
    assert [(e.char_start, e.char_end) for e in merged] == [(10, 75), (100, 150)]
    assert merged[0].page_from == 1
    assert merged[0].page_to == 2


def test_multiple_table_rows_highlighted_and_over_64_spans_supported() -> None:
    header = "## Лист: Студенты\n\n| Студент | Курс |\n| --- | --- |\n"
    rows = [f"| Студент {i} | {(i % 4) + 1} |" for i in range(1, 81)]
    md = header + "\n".join(rows)

    # Highlight 5 specific students
    target_indices = [3, 12, 27, 45, 70]
    spans: list[HighlightSpan] = []
    for hl_idx, student_num in enumerate(target_indices):
        marker = f"| Студент {student_num} |"
        s = md.index(marker)
        e = md.index("\n", s) if "\n" in md[s:] else len(md)
        spans.append(HighlightSpan(index=hl_idx, char_start=s, char_end=e))

    rendered = render_document_html(md, highlights=spans, lang="ru")
    parsed = _parse_tags(rendered)
    assert parsed.unbalanced == []
    assert parsed.stack == []
    for hl_idx, student_num in enumerate(target_indices):
        assert (
            f'<mark class="hl" data-hl-idx="{hl_idx}" data-hl-indices="{hl_idx}">'
            f"Студент {student_num}</mark>"
        ) in rendered
    assert "<td>Студент 1</td>" in rendered
    assert "<td>Студент 4</td>" in rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in rendered)

    # Verify > 64 non-overlapping highlights (e.g. 70) all render without PUA leakage
    many_spans: list[HighlightSpan] = []
    for hl_idx, student_num in enumerate(range(1, 71)):
        marker = f"| Студент {student_num} |"
        s = md.index(marker)
        e = md.index("\n", s) if "\n" in md[s:] else len(md)
        many_spans.append(HighlightSpan(index=hl_idx, char_start=s, char_end=e))

    many_rendered = render_document_html(md, highlights=many_spans, lang="ru")
    assert 'data-hl-idx="69"' in many_rendered
    assert "<td>Студент 71</td>" in many_rendered
    assert not any(0xE000 <= ord(ch) <= 0xE1FF for ch in many_rendered)


def test_single_marker_on_5_row_query_table_expands_all_5_rows_without_bridging_gaps() -> None:
    from uuid import uuid4

    from app.schemas.search import SearchHit, TableQueryResult, TableQueryRow
    from app.services.chat.rendering import render_chat_answer_html, verify_and_clean_citations
    from app.services.chat.tools import CitationKey, _format_table_query_result
    from app.services.ingestion.tables import parse_markdown_tables
    from app.services.viewer.service import (
        _merge_resolved_spans,
        _ResolvedSpanEntry,
        resolve_highlight_span,
    )

    matched_rows_nums = {13, 14, 15, 16, 20}
    header = "## Лист: Студенты\n\n| ФИО | Курс |\n| --- | --- |\n"
    row_lines = []
    for excel_row in range(2, 24):
        name = "Бобоев Сомон" if excel_row == 13 else f"Студент {excel_row}"
        course = 4 if excel_row in matched_rows_nums else 2
        row_lines.append(f"| {name} | {course} |")
    md = header + "\n".join(row_lines)

    parsed_tbl = parse_markdown_tables(md)[0]
    file_id = uuid4()
    chunk_id = uuid4()
    chunk_loc = {
        "kind": "sheet",
        "sheet": "Студенты",
        "range": "A1:B23",
        "row_from": 1,
        "row_to": 22,
        "char_start": 0,
        "char_end": len(md),
    }

    query_rows: list[TableQueryRow] = []
    for idx, (row_num, vals) in enumerate(parsed_tbl.rows):
        if row_num in matched_rows_nums:
            c_start, c_end = parsed_tbl.row_char_spans[idx]
            query_rows.append(
                TableQueryRow(
                    row_num=row_num,
                    sheet="Студенты",
                    values={"ФИО": vals[0], "Курс": vals[1]},
                    chunk_id=chunk_id,
                    file_id=file_id,
                    file_title="Студенты.xlsx",
                    file_format="xlsx",
                    locator=chunk_loc,
                    label="Студенты.xlsx, лист Студенты, A1:B23",
                    char_start=c_start,
                    char_end=c_end,
                )
            )

    assert len(query_rows) == 5
    tbl_res = TableQueryResult(
        file_id=file_id,
        file_title="Студенты.xlsx",
        sheet="Студенты",
        columns=["ФИО", "Курс"],
        total_rows_in_table=22,
        total_matched=5,
        shown=5,
        rows=query_rows,
        matched_filters=["Курс eq '4'"],
    )

    found_by_num: dict[int, SearchHit] = {}
    chunk_to_num: CitationKey | dict[CitationKey, int] = {}
    _format_table_query_result(tbl_res, found_by_num, chunk_to_num, lang="ru")
    assert len(found_by_num) == 5

    # Model cites ONLY [1] in its answer for all 5 matched students
    clean_text, verified = verify_and_clean_citations(
        "На 4 курсе учатся 5 студентов [1].",
        found_by_num,
    )
    assert clean_text == "На 4 курсе учатся 5 студентов [1]."
    assert len(verified) == 5
    assert all(v.position == 1 for v in verified)

    chat_html = render_chat_answer_html(clean_text, verified, lang="ru")
    assert chat_html.count('data-citation-pos="1"') == 1

    # Simulate ViewerService resolving all saved citations for ?msg={message_id}
    entries: list[_ResolvedSpanEntry] = []
    for cit in verified:
        resolved = resolve_highlight_span(
            0,
            len(md),
            markdown_len=len(md),
            hl_start=cit.hl_start,
            hl_end=cit.hl_end,
        )
        assert resolved is not None
        entries.append(
            _ResolvedSpanEntry(
                char_start=resolved[0],
                char_end=resolved[1],
                chunk_id=str(cit.chunk_id),
                page_from=None,
                page_to=None,
                sheet="Студенты",
            )
        )

    merged = _merge_resolved_spans(entries)
    assert len(merged) == 5
    hl_spans = [
        HighlightSpan(index=idx, char_start=e.char_start, char_end=e.char_end)
        for idx, e in enumerate(merged)
    ]
    viewer_html = render_document_html(md, highlights=hl_spans, lang="ru")

    # All 5 matched rows (13, 14, 15, 16, 20) are highlighted
    assert '<mark class="hl" data-hl-idx="0" data-hl-indices="0">Бобоев Сомон</mark>' in viewer_html
    for idx, r_num in enumerate((14, 15, 16, 20), start=1):
        assert (
            f'<mark class="hl" data-hl-idx="{idx}" data-hl-indices="{idx}">Студент {r_num}</mark>'
            in viewer_html
        )

    # Intermediate rows 17, 18, 19 between 16 and 20 are NOT highlighted
    for gap_row in (12, 17, 18, 19, 21):
        assert f"<td>Студент {gap_row}</td>" in viewer_html
