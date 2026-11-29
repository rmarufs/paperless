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
    maybe_convert_legacy_office(FIXTURES_DIR, docx_path, xlsx_path)
    print(f"Generated fixture files in {FIXTURES_DIR}")


if __name__ == "__main__":
    main()
