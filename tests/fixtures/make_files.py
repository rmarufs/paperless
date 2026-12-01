"""Generate sample fixture files in tests/fixtures/files/ using installed libraries."""

from __future__ import annotations

import csv
import io
import shutil
import subprocess
from datetime import date, datetime
from pathlib import Path

import docx
import openpyxl
from docx.shared import Inches
from PIL import Image

FIXTURES_DIR = Path(__file__).resolve().parent / "files"


def build_minimal_pdf(pages: list[tuple[list[str], bool]]) -> bytes:
    """Build a valid multi-page PDF with Unicode (RU/EN) text and optional RGB image XObject."""
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    # Reserve object 1 (Catalog) and object 2 (Pages)
    add_obj(b"")
    add_obj(b"")

    cmap = (
        b"/CIDInit /ProcSet findresource begin\n"
        b"12 dict begin\n"
        b"begincmap\n"
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        b"/CMapName /Adobe-Identity-UCS def\n"
        b"/CMapType 2 def\n"
        b"1 begincodespacerange\n"
        b"<0000> <FFFF>\n"
        b"endcodespacerange\n"
        b"1 beginbfrange\n"
        b"<0000> <FFFF> <0000>\n"
        b"endbfrange\n"
        b"endcmap\n"
        b"CMapName currentdict /CMap defineresource pop\n"
        b"end\n"
        b"end\n"
    )
    cmap_id = add_obj(
        f"<< /Length {len(cmap)} >>\nstream\n".encode("ascii") + cmap + b"\nendstream"
    )
    descriptor_id = add_obj(
        b"<< /Type /FontDescriptor /FontName /PaperlessUnicode /Flags 4 "
        b"/FontBBox [0 -200 1000 900] /Ascent 800 /Descent -200 "
        b"/CapHeight 700 /ItalicAngle 0 /StemV 80 >>"
    )
    cid_font_id = add_obj(
        f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /PaperlessUnicode "
        f"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
        f"/FontDescriptor {descriptor_id} 0 R /DW 500 >>".encode("ascii")
    )
    font_id = add_obj(
        f"<< /Type /Font /Subtype /Type0 /BaseFont /PaperlessUnicode /Encoding /Identity-H "
        f"/DescendantFonts [{cid_font_id} 0 R] /ToUnicode {cmap_id} 0 R >>".encode("ascii")
    )

    img_data = bytes([200, 60, 40, 60, 140, 80, 40, 80, 200, 240, 220, 180])
    img_id = add_obj(
        f"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB "
        f"/BitsPerComponent 8 /Length {len(img_data)} >>\nstream\n".encode("ascii")
        + img_data
        + b"\nendstream"
    )

    page_ids: list[int] = []
    for lines, include_image in pages:
        cmds: list[str] = []
        if lines:
            cmds.append("BT /F1 11 Tf 48 770 Td 16 TL")
            for idx, line in enumerate(lines):
                hex_text = "".join(f"{ord(ch):04X}" for ch in line)
                if idx == 0:
                    cmds.append(f"<{hex_text}> Tj")
                else:
                    cmds.append(f"T* <{hex_text}> Tj")
            cmds.append("ET")
        if include_image:
            cmds.append("q 120 0 0 80 48 520 cm /Im1 Do Q")

        stream_bytes = "\n".join(cmds).encode("ascii")
        content_id = add_obj(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        xobj_entry = f" /XObject << /Im1 {img_id} 0 R >>" if include_image else ""
        page_id = add_obj(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_id} 0 R >>{xobj_entry} >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_num, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def _make_tiny_png_bytes() -> bytes:
    img = Image.new("RGB", (16, 16), color=(107, 122, 68))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def create_pdfs(out_dir: Path) -> bytes:
    sample_pdf = build_minimal_pdf(
        [
            (
                [
                    "Договор поставки №45 от 10.03.2026",
                    "Стороны согласовали условия поставки оборудования в Москву.",
                    "Supply Agreement No. 45 defines delivery and payment terms.",
                ],
                False,
            ),
            (
                [
                    "Раздел 2. Сроки и график отгрузки.",
                    "Поставщик обязуется доставить партию в течение десяти рабочих дней.",
                    "Below is the logistics diagram attached to page two.",
                ],
                True,
            ),
            (
                [
                    "Раздел 3. Ответственность сторон и реквизиты.",
                    "При просрочке начисляется пеня в размере 0.1 процента за день.",
                    "All disputes are resolved under applicable commercial law.",
                ],
                False,
            ),
        ]
    )
    (out_dir / "sample_3pages_with_image.pdf").write_bytes(sample_pdf)

    scan_pdf = build_minimal_pdf([([], True), ([], True)])
    (out_dir / "sample_scan.pdf").write_bytes(scan_pdf)
    return sample_pdf


def create_docx(out_dir: Path) -> Path:
    document = docx.Document()
    document.add_heading("Регламент работы с документами", level=1)
    document.add_paragraph(
        "Настоящий регламент описывает порядок хранения и проверки файлов. "
        "This policy covers document intake and verification."
    )

    document.add_heading("Требования к загрузке", level=2)
    document.add_paragraph("Максимальный размер файла — 5 МБ.", style="List Bullet")
    document.add_paragraph("Поддерживаются форматы PDF, DOCX и XLSX.", style="List Bullet")
    document.add_paragraph("Первый шаг проверки — сигнатура.", style="List Number")
    document.add_paragraph("Второй шаг проверки — объём текста.", style="List Number")

    document.add_heading("Сводная таблица лимитов", level=3)
    table = document.add_table(rows=3, cols=3)
    headers = ["Параметр", "Значение", "Примечание"]
    for idx, text in enumerate(headers):
        table.rows[0].cells[idx].text = text
    table.rows[1].cells[0].text = "Файлы"
    table.rows[1].cells[1].text = "100"
    table.rows[1].cells[2].text = "Лимит | на аккаунт"
    table.rows[2].cells[0].text = "Текст"
    table.rows[2].cells[1].text = "2000000"
    table.rows[2].cells[2].text = "Первая строка\nВторая строка"

    document.add_paragraph("Ниже приведена схема обработки документа:")
    png_stream = io.BytesIO(_make_tiny_png_bytes())
    document.add_picture(png_stream, width=Inches(0.5))

    docx_path = out_dir / "sample_doc.docx"
    document.save(str(docx_path))
    return docx_path


def create_xlsx(out_dir: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Продажи"

    ws.append(["Дата", "Товар", "Регион", "Сумма", "Комментарий"])
    regions = ["Москва", "Санкт-Петербург", "Казань", "London", "Berlin"]
    for idx in range(1, 61):
        row_date: date | datetime = (
            datetime(2026, 1 + (idx % 12), 1 + (idx % 25), 14, 30)
            if idx == 1
            else date(2026, 1 + (idx % 12), 1 + (idx % 25))
        )
        amount = float(idx * 100) if idx % 2 == 0 else round(idx * 123.45, 2)
        note = "Оплата | срочно\nпроверить" if idx == 1 else f"Заказ №{idx} / Order #{idx}"
        ws.append([row_date, f"Позиция {idx}", regions[idx % len(regions)], amount, note])

    # Trailing empty row to verify edge-trimming
    ws.append([None, None, None, None, None])

    # Second sheet intentionally empty
    wb.create_sheet(title="Пустой")

    xlsx_path = out_dir / "sample_workbook.xlsx"
    wb.save(str(xlsx_path))
    return xlsx_path


def create_csv_cp1251(out_dir: Path) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow(["Код", "Наименование", "Отдел", "Заметка"])
    for idx in range(1, 56):
        note = "Важно | проверить\nстроку" if idx == 1 else f"Поставка оборудования №{idx}"
        writer.writerow([f"ID-{idx:03d}", f"Документ {idx} (Report {idx})", "Бухгалтерия", note])

    (out_dir / "sample_cp1251.csv").write_bytes(buf.getvalue().encode("cp1251"))


def create_txts(out_dir: Path) -> None:
    utf8_text = (
        "# Внутренняя памятка\n\n"
        "Этот текстовый документ сохранён в кодировке UTF-8 для проверки разбора.\n"
        "It also includes English sentences so bilingual search can be tested.\n\n"
        "## Контакты поддержки\n\n"
        "При возникновении вопросов обратитесь к администратору рабочего пространства.\n"
    )
    (out_dir / "sample_utf8.txt").write_bytes(utf8_text.encode("utf-8"))

    cp1251_text = (
        "Архивная записка в кодировке Windows-1251.\n\n"
        "В этом файле содержится несколько абзацев на русском языке, чтобы "
        "автоматическое определение кодировки уверенно распознало cp1251 и "
        "сохранило корректный текст без искажения букв.\n\n"
        "Повторная проверка показывает, что абзацы разделяются пустой строкой "
        "и корректно преобразуются в формат Markdown.\n"
    )
    (out_dir / "sample_cp1251.txt").write_bytes(cp1251_text.encode("cp1251"))


def create_invalid_samples(out_dir: Path, valid_pdf_bytes: bytes) -> None:
    (out_dir / "sample_corrupted.pdf").write_bytes(
        b"%PDF-1.4\nthis is truncated and broken binary content \x00\xff\xfe"
    )
    (out_dir / "sample_wrong_ext.docx").write_bytes(valid_pdf_bytes)


def create_smart_search_fixtures(out_dir: Path) -> None:
    """Create fixtures for multi-level headers, transposed, 2000 students, Tajik, and RU/EN."""
    # 1. XLSX with banner + 3-row merged header + vertical data merges
    wb_merged = openpyxl.Workbook()
    ws_m = wb_merged.active
    assert ws_m is not None
    ws_m.title = "Ведомость"
    ws_m.merge_cells("A1:G1")
    ws_m["A1"] = "Ведомость оплаты студентов за 2025/2026 учебный год"
    ws_m.merge_cells("A2:A4")
    ws_m["A2"] = "Группа"
    ws_m.merge_cells("B2:B4")
    ws_m["B2"] = "ФИО"
    ws_m.merge_cells("C2:C4")
    ws_m["C2"] = "Договор №"
    ws_m.merge_cells("D2:G2")
    ws_m["D2"] = "Оплата"
    ws_m.merge_cells("D3:E3")
    ws_m["D3"] = "1 семестр"
    ws_m.merge_cells("F3:G3")
    ws_m["F3"] = "2 семестр"
    ws_m["D4"] = "Сумма"
    ws_m["E4"] = "Статус"
    ws_m["F4"] = "Сумма"
    ws_m["G4"] = "Статус"

    ws_m.append(["ИС-21", "Алиев Фарход", "Д-2026-01", 5000, "Оплачено", 5000, "Оплачено"])
    ws_m.append([None, "Каримова Нигора", "Д-2026-02", 5000, "Оплачено", 0, "Не оплачено"])
    ws_m.append([None, "Рахимов Далер", "Д-2026-03", 5000, "Оплачено", 5000, "Оплачено"])
    ws_m.merge_cells("A5:A7")
    ws_m.append(["ЭК-102", "Собирова Мадина", "Д-2026-04", 0, "Не оплачено", None, None])
    wb_merged.save(str(out_dir / "sample_merged_headers.xlsx"))

    # 2. Transposed XLSX (attribute names in column A, records in columns B..E)
    wb_tr = openpyxl.Workbook()
    ws_t = wb_tr.active
    assert ws_t is not None
    ws_t.title = "Карточки"
    transposed_rows = [
        ["ФИО", "Назаров Бахром", "Юсупова Зарина", "Мирзоев Шариф", "Холова Гулчехра"],
        ["Группа", "ПИ-31", "ПИ-31", "ПИ-32", "ПИ-32"],
        ["Договор №", "ТР-101", "ТР-102", "ТР-103", "ТР-104"],
        ["Дата", date(2026, 2, 10), date(2026, 2, 11), date(2026, 2, 12), date(2026, 2, 13)],
        ["Сумма", 6500, 0, 6500, 6500],
        ["Оплата", "Оплачено", "Не оплачено", "Оплачено", "Оплачено"],
    ]
    for row in transposed_rows:
        ws_t.append(row)
    wb_tr.save(str(out_dir / "sample_transposed.xlsx"))

    # 3. ~2000 rows of students with payment statuses (5 specific unpaid cases hidden deep)
    wb_big = openpyxl.Workbook()
    ws_b = wb_big.active
    assert ws_b is not None
    ws_b.title = "Студенты"
    ws_b.append(["№", "ФИО", "Группа", "Договор №", "Сумма", "Статус оплаты", "Дата оплаты"])

    special_unpaid: dict[int, tuple[str, str, str, int | None, str | None, date | None]] = {
        412: ("Шарипов Рустам Каримович", "ИС-24", "ДОГ-2026-0412", 0, "Не оплачено", None),
        987: ("Гулова Тахмина Саидовна", "ЭК-19", "ДОГ-2026-0987", None, None, None),
        1423: ("Одинаев Фирдавс Бобоевич", "ПИ-11", "ДОГ-2026-1423", 0, "нет", None),
        1750: ("Сафарова Манижа Азизовна", "ЮР-08", "ДОГ-2026-1750", 0, "Қарздор", None),
        1991: ("Бобоев Джамшед Носирович", "ФК-03", "ДОГ-2026-1991", 0, "Не оплачен", None),
    }
    groups = ["ИС-21", "ИС-22", "ЭК-18", "ПИ-10", "ЮР-07", "ФК-02"]
    for idx in range(1, 2001):
        if idx in special_unpaid:
            fio, grp, contract, amount, pay_status, pay_date = special_unpaid[idx]
            ws_b.append([idx, fio, grp, contract, amount, pay_status, pay_date])
        else:
            ws_b.append(
                [
                    idx,
                    f"Студент_{idx:04d} Тестовый",
                    groups[idx % len(groups)],
                    f"ДОГ-2026-{idx:04d}",
                    5500,
                    "Оплачено",
                    date(2026, 1 + (idx % 9), 1 + (idx % 25)),
                ]
            )
    wb_big.save(str(out_dir / "sample_students_2000.xlsx"))

    # 4. Document in Tajik using ӣ ӯ ҳ ҷ қ ғ
    tajik_text = (
        "# Низомномаи пардохти таҳсил\n\n"
        "Ҳар як донишҷӯ бояд маблағи шартномаи таҳсилро то санаи 15.09.2026 пурра пардохт намояд.\n"
        "Донишҷӯёне, ки дар муҳлати муқарраршуда пардохт накардаанд, ҳамчун қарздор ба қайд "
        "гирифта мешаванд.\n\n"
        "## Ҳуҷҷатҳои зарурӣ ва маълумоти иловагӣ\n\n"
        "Барои барасмиятдарории шартномаи №77/ТҶ нусхаи шиноснома, ҷадвали дарсӣ ва расиди "
        "бонкӣ талаб карда мешавад. Пардохтҳои ғайринақдӣ тавассути суратҳисоби донишгоҳ қабул "
        "мегарданд.\n"
    )
    (out_dir / "sample_tajik.txt").write_bytes(tajik_text.encode("utf-8"))

    # 5. Mixed Russian / English DOCX with contract codes, dates, and embedded table
    mixed_doc = docx.Document()
    mixed_doc.add_heading("Соглашение о сервисном обслуживании / Service Agreement", level=1)
    mixed_doc.add_paragraph(
        "Договор №45/2026 от 15.04.2026 заключён между сторонами по счёту INV-9021. "
        "Payment deadline is 14 business days after invoice date; late fee is 0.2% per day."
    )
    mixed_doc.add_heading("Условия оплаты / Payment Terms", level=2)
    mixed_doc.add_paragraph(
        "Заказчик перечисляет предоплату 30% в сомони или долларах США. "
        "All overdue invoices with status Unpaid are escalated to Finance Department."
    )
    tbl = mixed_doc.add_table(rows=3, cols=4)
    for c_idx, h in enumerate(["Invoice", "Клиент", "Дата", "Status"]):
        tbl.rows[0].cells[c_idx].text = h
    tbl.rows[1].cells[0].text = "INV-9021"
    tbl.rows[1].cells[1].text = "ООО «Восток»"
    tbl.rows[1].cells[2].text = "15.04.2026"
    tbl.rows[1].cells[3].text = "Paid"
    tbl.rows[2].cells[0].text = "INV-9022"
    tbl.rows[2].cells[1].text = "ООО «Памир»"
    tbl.rows[2].cells[2].text = "20.04.2026"
    tbl.rows[2].cells[3].text = "Unpaid"
    mixed_doc.save(str(out_dir / "sample_mixed_ru_en.docx"))


def maybe_convert_legacy_office(out_dir: Path, docx_path: Path, xlsx_path: Path) -> None:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        print("LibreOffice (soffice) not found; skipping sample_doc.doc and sample_workbook.xls")
        return

    for src, target_ext in ((docx_path, "doc"), (xlsx_path, "xls")):
        subprocess.run(
            [soffice, "--headless", "--convert-to", target_ext, "--outdir", str(out_dir), str(src)],
            check=True,
            capture_output=True,
        )


def main() -> None:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    valid_pdf_bytes = create_pdfs(FIXTURES_DIR)
    docx_path = create_docx(FIXTURES_DIR)
    xlsx_path = create_xlsx(FIXTURES_DIR)
    create_csv_cp1251(FIXTURES_DIR)
    create_txts(FIXTURES_DIR)
    create_invalid_samples(FIXTURES_DIR, valid_pdf_bytes)
    create_smart_search_fixtures(FIXTURES_DIR)
    maybe_convert_legacy_office(FIXTURES_DIR, docx_path, xlsx_path)
    print(f"Generated fixture files in {FIXTURES_DIR}")


if __name__ == "__main__":
    main()
