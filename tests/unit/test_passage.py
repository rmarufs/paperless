from uuid import uuid4

from app.schemas.search import SearchHit
from app.services.chat.passage import (
    extract_claim_around_marker,
    select_best_passage,
)
from app.services.chat.rendering import verify_and_clean_citations
from app.services.viewer.service import resolve_highlight_span


def test_select_best_passage_russian_multi_paragraph() -> None:
    md = (
        "## 1. Общие положения\n\n"
        "Настоящий договор поставки регулирует отношения между поставщиком и покупателем.\n\n"
        "## 2. Ответственность сторон\n\n"
        "При просрочке оплаты покупатель уплачивает пеню в размере 0,1% от суммы долга "
        "за каждый день просрочки.\n\n"
        "## 3. Контакты\n\n"
        "По вопросам поддержки обращайтесь на почту support@example.com."
    )
    span = select_best_passage(
        "Пеня при просрочке оплаты составляет 0,1% за каждый день.",
        md,
        0,
        len(md),
    )
    assert span is not None
    hl_start, hl_end = span
    selected = md[hl_start:hl_end]
    assert "0,1%" in selected
    assert "Общие положения" not in selected
    assert "support@example.com" not in selected
    assert (
        resolve_highlight_span(0, len(md), markdown_len=len(md), hl_start=hl_start, hl_end=hl_end)
        == span
    )


def test_select_best_passage_english_multi_paragraph() -> None:
    md = (
        "Overview of the company onboarding handbook for new engineers.\n\n"
        "Annual vacation allowance is 25 paid working days per calendar year, "
        "accrued monthly from the start date.\n\n"
        "Hardware requests are handled by the IT helpdesk within three business days."
    )
    span = select_best_passage(
        "Employees receive 25 paid working days of annual vacation.",
        md,
        0,
        len(md),
    )
    assert span is not None
    selected = md[span[0] : span[1]]
    assert "25 paid working days" in selected
    assert "IT helpdesk" not in selected


def test_select_best_passage_returns_none_when_no_match() -> None:
    md = (
        "Первый абзац про доставку товаров на склад в Москве.\n\n"
        "Второй абзац про упаковку и маркировку коробок."
    )
    span = select_best_passage(
        "Квантовая механика описывает поведение элементарных частиц.",
        md,
        0,
        len(md),
    )
    assert span is None


def test_select_best_passage_includes_similarly_relevant_adjacent_paragraphs() -> None:
    md = (
        "Введение к политике информационной безопасности компании.\n\n"
        "Доступ к корпоративной почте защищается сложным паролем и регулярным аудитом входа.\n\n"
        "Доступ к корпоративной почте требует двухфакторную проверку и резервные коды входа.\n\n"
        "Заявки на отпуск подаются через внутренний портал за две недели."
    )
    claim = (
        "Доступ к корпоративной почте защищается паролем, аудитом входа "
        "и требует двухфакторную проверку."
    )
    span = select_best_passage(claim, md, 0, len(md))
    assert span is not None
    selected = md[span[0] : span[1]]
    assert "сложным паролем" in selected
    assert "двухфакторную проверку" in selected
    assert "Заявки на отпуск" not in selected


def test_select_best_passage_preserves_absolute_offsets_for_nonzero_chunk_start() -> None:
    prefix = "<!-- page:1 -->\n\n" + ("Вводный текст первой страницы. " * 20) + "\n\n"
    chunk_body = (
        "<!-- page:2 -->\n\n"
        "Обычный абзац второй страницы про график совещаний.\n\n"
        "Гарантийный срок на оборудование составляет 36 месяцев с даты подписания акта.\n\n"
        "Заключительный абзац про архивирование документов."
    )
    md = prefix + chunk_body
    chunk_start = len(prefix)
    chunk_end = len(md)

    span = select_best_passage(
        "Гарантийный срок составляет 36 месяцев.",
        md,
        chunk_start,
        chunk_end,
    )
    assert span is not None
    hl_start, hl_end = span
    assert chunk_start <= hl_start < hl_end <= chunk_end
    assert md[hl_start:hl_end] == (
        "Гарантийный срок на оборудование составляет 36 месяцев с даты подписания акта."
    )
    assert (
        resolve_highlight_span(
            chunk_start,
            chunk_end,
            markdown_len=len(md),
            hl_start=hl_start,
            hl_end=hl_end,
        )
        == span
    )


def test_select_best_passage_splits_long_paragraph_without_blank_lines() -> None:
    filler_before = " ".join(
        f"Предложение номер {i} содержит общие сведения о порядке оформления стандартных бумаг."
        for i in range(1, 9)
    )
    target_sentence = (
        "Максимальный размер компенсации командировочных расходов составляет 45000 рублей в месяц."
    )
    filler_after = " ".join(
        f"Дополнительное пояснение номер {i} относится к хранению архивных копий в офисе."
        for i in range(1, 9)
    )
    md = f"{filler_before} {target_sentence} {filler_after}"
    assert "\n\n" not in md
    assert len(md) > 600

    span = select_best_passage(
        "Компенсация командировочных расходов ограничена 45000 рублей.",
        md,
        0,
        len(md),
    )
    assert span is not None
    selected = md[span[0] : span[1]]
    assert selected == target_sentence
    assert len(selected) < len(md) // 3


def test_verify_and_clean_citations_narrows_same_chunk_differently_per_claim() -> None:
    md = (
        "Срок оплаты по договору составляет 10 банковских дней.\n\n"
        "Неустойка за задержку поставки равна 0,5% в день.\n\n"
        "Гарантийный ремонт выполняется в течение 14 календарных дней."
    )
    chunk_id = uuid4()
    file_id = uuid4()
    hit = SearchHit(
        chunk_id=chunk_id,
        file_id=file_id,
        file_title="Договор.pdf",
        file_format="pdf",
        content=md,
        locator={"kind": "pdf", "page_from": 1, "page_to": 1, "char_start": 0, "char_end": len(md)},
        rank=1.0,
        label="Договор.pdf, стр. 1",
    )

    raw_answer = (
        "Оплата производится в течение 10 банковских дней [1]. "
        "Гарантийный ремонт занимает 14 календарных дней [1]."
    )
    clean, verified = verify_and_clean_citations(
        raw_answer,
        {1: hit},
        markdown_by_file={file_id: md},
    )
    assert clean == (
        "Оплата производится в течение 10 банковских дней [1]. "
        "Гарантийный ремонт занимает 14 календарных дней [2]."
    )
    assert len(verified) == 2
    assert verified[0].hl_start is not None and verified[0].hl_end is not None
    assert verified[1].hl_start is not None and verified[1].hl_end is not None
    assert "10 банковских дней" in md[verified[0].hl_start : verified[0].hl_end]
    assert "14 календарных дней" in md[verified[1].hl_start : verified[1].hl_end]
    assert verified[0].hl_start != verified[1].hl_start


def test_extract_claim_around_marker_isolates_sentence() -> None:
    text = "Первое утверждение [1]. Второе утверждение про гарантию [2]."
    idx2 = text.index("[2]")
    claim = extract_claim_around_marker(text, idx2, idx2 + 3)
    assert "гарантию" in claim
    assert "Первое" not in claim
    assert "[2]" not in claim
