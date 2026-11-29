import io
import zipfile
from pathlib import Path
from typing import cast

from app.services.ingestion.types import (
    MAX_FILE_SIZE_BYTES,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    SUPPORTED_FORMATS,
    DocumentFormat,
    IngestionError,
    IngestionErrorCode,
)

PDF_SIGNATURE = b"%PDF"
OLE_SIGNATURE = b"\xd0\xcf\x11\xe0"
ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

# Signatures of non-text binary files used to catch mismatched extensions.
_OTHER_BINARY_SIGNATURES = (
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"\xff\xd8\xff",  # JPEG
    b"GIF87a",  # GIF
    b"GIF89a",  # GIF
    b"RIFF",  # WEBP/WAV/AVI
    b"\x7fELF",  # ELF
    b"MZ",  # PE/EXE
    b"\xca\xfe\xba\xbe",  # Mach-O universal
    b"\xcf\xfa\xed\xfe",  # Mach-O 64-bit
    b"\x1f\x8b\x08",  # GZIP
    b"Rar!\x1a\x07",  # RAR
    b"7z\xbc\xaf\x27\x1c",  # 7z
)

_UTF16_OR_32_BOMS = (
    b"\xff\xfe\x00\x00",
    b"\x00\x00\xfe\xff",
    b"\xff\xfe",
    b"\xfe\xff",
)

_MAX_ZIP_ENTRIES = 10_000


def _looks_like_different_binary(data: bytes, expected: DocumentFormat) -> bool:
    if expected != "pdf" and data.startswith(PDF_SIGNATURE):
        return True
    if expected not in ("docx", "xlsx") and data.startswith(ZIP_SIGNATURES):
        return True
    if expected not in ("doc", "xls") and data.startswith(OLE_SIGNATURE):
        return True
    return any(data.startswith(sig) for sig in _OTHER_BINARY_SIGNATURES)


def _validate_ooxml_zip(data: bytes, expected: DocumentFormat) -> None:
    if not data.startswith(ZIP_SIGNATURES):
        if _looks_like_different_binary(data, expected):
            raise IngestionError(
                IngestionErrorCode.UNSUPPORTED_FORMAT,
                f"File signature does not match '.{expected}' extension",
            )
        raise IngestionError(
            IngestionErrorCode.CORRUPTED,
            f"Expected ZIP signature for '.{expected}' file",
        )

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise IngestionError(
                    IngestionErrorCode.CORRUPTED,
                    "Archive contains too many entries",
                )

            total_uncompressed = 0
            for info in infos:
                if info.file_size < 0:
                    raise IngestionError(
                        IngestionErrorCode.CORRUPTED,
                        "Archive entry has invalid uncompressed size",
                    )
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise IngestionError(
                        IngestionErrorCode.CORRUPTED,
                        "Uncompressed archive size exceeds 100 MB limit",
                    )

            names = {info.filename for info in infos}
    except zipfile.BadZipFile as exc:
        raise IngestionError(
            IngestionErrorCode.CORRUPTED,
            f"Invalid ZIP archive for '.{expected}'",
        ) from exc
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(
            IngestionErrorCode.CORRUPTED,
            f"Failed to inspect ZIP archive for '.{expected}'",
        ) from exc

    has_docx_parts = "word/document.xml" in names
    has_xlsx_parts = "xl/workbook.xml" in names

    if expected == "docx":
        if has_docx_parts:
            return
        if has_xlsx_parts:
            raise IngestionError(
                IngestionErrorCode.UNSUPPORTED_FORMAT,
                "XLSX archive provided with '.docx' extension",
            )
        raise IngestionError(
            IngestionErrorCode.CORRUPTED,
            "ZIP archive is missing 'word/document.xml'",
        )

    if expected == "xlsx":
        if has_xlsx_parts:
            return
        if has_docx_parts:
            raise IngestionError(
                IngestionErrorCode.UNSUPPORTED_FORMAT,
                "DOCX archive provided with '.xlsx' extension",
            )
        raise IngestionError(
            IngestionErrorCode.CORRUPTED,
            "ZIP archive is missing 'xl/workbook.xml'",
        )


def _validate_text_binary_guard(data: bytes, expected: DocumentFormat) -> None:
    if _looks_like_different_binary(data, expected):
        raise IngestionError(
            IngestionErrorCode.UNSUPPORTED_FORMAT,
            f"Binary file provided with '.{expected}' extension",
        )
    if not data.startswith(_UTF16_OR_32_BOMS) and b"\x00" in data[:8192]:
        raise IngestionError(
            IngestionErrorCode.UNSUPPORTED_FORMAT,
            f"Null bytes detected in '.{expected}' file",
        )


def validate_file_before_parse(data: bytes, filename: str) -> DocumentFormat:
    """Validate file size, extension, magic bytes, and ZIP-bomb constraints."""
    if len(data) > MAX_FILE_SIZE_BYTES:
        raise IngestionError(
            IngestionErrorCode.FILE_TOO_LARGE,
            f"File size {len(data)} exceeds limit {MAX_FILE_SIZE_BYTES}",
        )

    ext = Path(filename).suffix.lower().lstrip(".")
    if not ext or ext not in SUPPORTED_FORMATS:
        raise IngestionError(
            IngestionErrorCode.UNSUPPORTED_FORMAT,
            f"Unsupported extension '.{ext}'",
        )

    fmt = cast(DocumentFormat, ext)

    if fmt == "pdf":
        if not data.startswith(PDF_SIGNATURE):
            if _looks_like_different_binary(data, fmt):
                raise IngestionError(
                    IngestionErrorCode.UNSUPPORTED_FORMAT,
                    "File signature does not match '.pdf' extension",
                )
            raise IngestionError(
                IngestionErrorCode.CORRUPTED,
                "PDF file does not start with %PDF signature",
            )
        return fmt

    if fmt in ("docx", "xlsx"):
        _validate_ooxml_zip(data, fmt)
        return fmt

    if fmt in ("doc", "xls"):
        if not data.startswith(OLE_SIGNATURE):
            if _looks_like_different_binary(data, fmt):
                raise IngestionError(
                    IngestionErrorCode.UNSUPPORTED_FORMAT,
                    f"File signature does not match '.{fmt}' extension",
                )
            raise IngestionError(
                IngestionErrorCode.CORRUPTED,
                f"Expected OLE signature (D0 CF 11 E0) for '.{fmt}' file",
            )
        return fmt

    # txt / csv
    _validate_text_binary_guard(data, fmt)
    return fmt
