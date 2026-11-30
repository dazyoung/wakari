"""Attachments: keeping a copy, and getting text out of them.

Originals are never modified. Each attachment is copied into a content-addressed store under
WAKARI_BLOB_DIR (`sha256/ab/<sha256>`), so the knowledge base keeps its own copy even if the inbox
is cleaned out. Postgres keeps the metadata and the extracted text, not the bytes.

Text extraction is local: PDFs with pypdf, Word documents with python-docx, plain text as is, and
images with Tesseract OCR when the `tesseract` command is installed.
"""

from __future__ import annotations

import hashlib
import io
import logging
import mimetypes
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 200_000
MAX_BYTES = 200 * 1024 * 1024
TEXT_TYPES = {".txt", ".md", ".markdown", ".csv", ".json", ".log", ".yaml", ".yml", ".html", ".htm", ".xml", ".tsv"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp", ".webp"}

mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("image/webp", ".webp")


@dataclass
class AttachmentData:
    name: str
    source_path: str | None
    sha256: str | None = None
    bytes: int | None = None
    mediatype: str | None = None
    blob_path: str | None = None
    text: str = ""
    method: str = "none"
    error: str | None = None

    @property
    def is_image(self) -> bool:
        return (self.mediatype or "").startswith("image/")


def store_blob(data: bytes, digest: str, blob_dir: Path) -> str:
    rel = f"sha256/{digest[:2]}/{digest}"
    target = blob_dir / rel
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    return rel


def extract_text(name: str, data: bytes) -> tuple[str, str]:
    """Returns (text, method). Never raises for unsupported types."""
    ext = Path(name).suffix.lower()
    if ext in TEXT_TYPES:
        return data.decode("utf-8", errors="replace"), "text"
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        pages = []
        for i, page in enumerate(reader.pages):
            t = (page.extract_text() or "").strip()
            if t:
                pages.append(f"[page {i + 1}]\n{t}")
        return "\n\n".join(pages), "pdf"
    if ext == ".docx":
        import docx

        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n\n".join(parts), "docx"
    if ext in IMAGE_TYPES:
        return ocr(data), "ocr"
    return "", "none"


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr(data: bytes) -> str:
    if not ocr_available():
        raise RuntimeError("OCR unavailable: install tesseract")
    # Tesseract reads the image from stdin and writes text to stdout; nothing touches disk.
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "3"],
        input=data, capture_output=True, timeout=120, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip()[:300] or "tesseract failed")
    return proc.stdout.decode("utf-8", errors="replace")


def load(path: Path, source_path: str | None, blob_dir: Path | None) -> AttachmentData:
    """Read one attachment from disk, copy it into the blob store and extract its text."""
    a = AttachmentData(name=path.name, source_path=source_path)
    a.mediatype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    try:
        size = path.stat().st_size
        if size > MAX_BYTES:
            a.bytes = size
            a.error = f"larger than {MAX_BYTES // (1024 * 1024)} MB; not copied"
            return a
        data = path.read_bytes()
    except OSError as e:
        a.error = f"not readable: {e.strerror or e}"
        return a
    a.bytes = len(data)
    a.sha256 = hashlib.sha256(data).hexdigest()
    if blob_dir is not None:
        try:
            a.blob_path = store_blob(data, a.sha256, blob_dir)
        except OSError as e:
            a.error = f"could not copy into the blob store: {e}"
    try:
        text, a.method = extract_text(path.name, data)
        a.text = " ".join(text.split(" ")).strip()[:MAX_TEXT_CHARS]
    except Exception as e:  # a broken PDF shouldn't stop the note being indexed
        a.method = "none"
        a.error = (a.error + "; " if a.error else "") + f"text extraction failed: {e}"[:300]
    return a
