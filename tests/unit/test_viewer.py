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
