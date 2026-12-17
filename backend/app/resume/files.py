"""Resume file validation and text extraction.

Files are handled entirely in memory and never written to disk, so there is nothing to clean up
afterwards. Only the extracted text is kept. Validation checks the extension, the declared MIME
type and the file's magic bytes, and all three must agree. PDF page count, DOCX archive size and
extracted text length are capped, so a malicious file cannot exhaust memory on a 512 MB host.
"""

from __future__ import annotations

import hashlib
import io
import logging
import zipfile
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

PDF = "pdf"
DOCX = "docx"
TXT = "txt"

_EXTENSIONS = {".pdf": PDF, ".docx": DOCX, ".txt": TXT}
_MIME_TYPES = {
    PDF: {"application/pdf", "application/x-pdf"},
    DOCX: {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        # Some browsers send a generic type for .docx; magic bytes still decide.
        "application/zip",
        "application/octet-stream",
    },
    TXT: {"text/plain", "application/octet-stream"},
}
DOCX_MAX_UNCOMPRESSED_BYTES = 25 * 1024 * 1024
DOCX_MAX_ENTRIES = 500


class ResumeFileError(Exception):
    """The upload was rejected. ``code`` is stable and safe to show to the user."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class ExtractedResume:
    file_type: str
    sha256: str
    size_bytes: int
    text: str
    page_count: int | None = None
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def detect_type(filename: str, content_type: str | None, data: bytes) -> str:
    """Return the file type when extension, MIME type and magic bytes agree, else raise."""
    name = (filename or "").lower().strip()
    ext = next((e for e in _EXTENSIONS if name.endswith(e)), None)
    if ext is None:
        raise ResumeFileError(
            "unsupported_file_type", "Upload a PDF, DOCX or TXT resume.", status_code=415
        )
    file_type = _EXTENSIONS[ext]
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime and mime not in _MIME_TYPES[file_type]:
        raise ResumeFileError(
            "mime_mismatch",
            f"The file's declared type ({mime}) does not match its .{file_type} extension.",
            status_code=415,
        )
    if file_type == PDF and not data.startswith(b"%PDF-"):
        raise ResumeFileError("content_mismatch", "The file is not a valid PDF.", 415)
    if file_type == DOCX and not data.startswith(b"PK\x03\x04"):
        raise ResumeFileError("content_mismatch", "The file is not a valid DOCX document.", 415)
    if file_type == TXT and (b"\x00" in data[:8192] or data.startswith((b"%PDF-", b"PK\x03\x04"))):
        raise ResumeFileError("content_mismatch", "The file is not a plain-text document.", 415)
    return file_type


def _cap(text: str, max_chars: int, result: ExtractedResume) -> str:
    text = text.replace("\x00", "").strip()
    if len(text) > max_chars:
        result.truncated = True
        result.warnings.append("text_truncated")
        return text[:max_chars]
    return text


def _extract_pdf(data: bytes, max_pages: int) -> tuple[str, int, list[str]]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    warnings: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ResumeFileError(
                "encrypted_pdf", "This PDF is password-protected. Upload an unlocked copy."
            )
        page_count = len(reader.pages)
        pages = reader.pages[:max_pages]
        if page_count > max_pages:
            warnings.append("pages_truncated")
        parts = [(page.extract_text() or "") for page in pages]
    except ResumeFileError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise ResumeFileError("corrupted_file", "The PDF could not be read.") from exc
    except Exception as exc:  # pypdf raises a wide range of errors on hostile input
        logger.info("PDF extraction failed (%s)", type(exc).__name__)
        raise ResumeFileError("corrupted_file", "The PDF could not be read.") from exc
    return "\n".join(parts), page_count, warnings


def _extract_docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > DOCX_MAX_ENTRIES or (
                sum(i.file_size for i in infos) > DOCX_MAX_UNCOMPRESSED_BYTES
            ):
                raise ResumeFileError("file_too_complex", "The DOCX file is too large to process.")
            if "word/document.xml" not in {i.filename for i in infos}:
                raise ResumeFileError(
                    "content_mismatch", "The file is not a valid DOCX document.", 415
                )
    except zipfile.BadZipFile as exc:
        raise ResumeFileError("corrupted_file", "The DOCX file could not be read.") from exc

    try:
        import docx

        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        logger.info("DOCX extraction failed (%s)", type(exc).__name__)
        raise ResumeFileError("corrupted_file", "The DOCX file could not be read.") from exc

    lines = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(dict.fromkeys(cells)))
    return "\n".join(lines)


def _extract_txt(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def extract_resume(
    filename: str,
    content_type: str | None,
    data: bytes,
    *,
    max_bytes: int,
    max_pages: int,
    max_chars: int,
) -> ExtractedResume:
    """Validate and extract text. Raises ``ResumeFileError`` with a stable code on rejection."""
    if not data:
        raise ResumeFileError("empty_file", "The uploaded file is empty.")
    if len(data) > max_bytes:
        raise ResumeFileError(
            "file_too_large",
            f"Resume files are limited to {max_bytes // (1024 * 1024)} MB.",
            status_code=413,
        )
    file_type = detect_type(filename, content_type, data)
    result = ExtractedResume(
        file_type=file_type,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        text="",
    )
    if file_type == PDF:
        text, result.page_count, warnings = _extract_pdf(data, max_pages)
        result.warnings.extend(warnings)
    elif file_type == DOCX:
        text = _extract_docx(data)
    else:
        text = _extract_txt(data)
    result.text = _cap(text, max_chars, result)
    return result
