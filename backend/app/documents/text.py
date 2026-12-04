"""Text from attachment files: PDF (text layer, OCR for pages without one), images (OCR),
DOCX, XLSX/XLS, ZIP archives (recursively, with safety limits), HTML and plain text."""
from __future__ import annotations

import io
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from ..acquisition.fetcher import sniff_bytes
from . import ocr

MAX_PAGES = int(os.environ.get("DG_DOC_MAX_PAGES", "40"))
MAX_OCR_PAGES = int(os.environ.get("DG_OCR_MAX_PAGES", "15"))
MIN_PAGE_CHARS = 40                  # a page with less text than this is treated as scanned
ZIP_MAX_MEMBERS = 40
ZIP_MAX_TOTAL = 150 * 1024 * 1024
ZIP_MAX_DEPTH = 2
LOW_CONFIDENCE = 0.75


@dataclass
class DocText:
    text: str = ""
    pages: int = 0
    ocr_pages: int = 0
    method: str = ""                 # text | ocr | mixed | sheet | docx | html | text_file | archive
    ocr_confidence: float | None = None
    warnings: list[str] = field(default_factory=list)
    members: list[str] = field(default_factory=list)      # files read inside an archive

    def merge(self, other: "DocText", label: str) -> None:
        if other.text.strip():
            self.text += f"\n--- {label} ---\n{other.text}"
        self.pages += other.pages
        self.ocr_pages += other.ocr_pages
        self.warnings += [f"{label}: {w}" for w in other.warnings]
        if other.ocr_confidence is not None:
            self.ocr_confidence = min(self.ocr_confidence or 1.0, other.ocr_confidence)


class UnsupportedDocument(ValueError):
    pass


def _ocr_pil(image, script: str) -> tuple[str, float]:
    result = ocr.ocr_image(image, script)
    return result.text, result.confidence


def pdf_text(data: bytes, script: str, max_pages: int = MAX_PAGES, max_ocr_pages: int | None = None) -> DocText:
    """Text layer via PDFium (fast); pages without a text layer are rendered and OCR'd."""
    import pypdfium2 as pdfium
    ocr_budget = MAX_OCR_PAGES if max_ocr_pages is None else max_ocr_pages
    out = DocText(method="text")
    confidences: list[float] = []
    doc = pdfium.PdfDocument(data)
    try:
        total = len(doc)
        out.pages = min(total, max_pages)
        if total > max_pages:
            out.warnings.append(f"only the first {max_pages} of {total} pages were read")
        scanned_pages, parts = [], []
        for index in range(out.pages):
            page = doc[index]
            textpage = page.get_textpage()
            text = textpage.get_text_range() or ""
            textpage.close()
            if len(text.strip()) < MIN_PAGE_CHARS:
                scanned_pages.append(index)
                parts.append(None)
            else:
                parts.append(text)
        if scanned_pages:
            if not ocr.enabled():
                out.warnings.append(f"{len(scanned_pages)} page(s) have no text layer and OCR is off")
            else:
                for index in scanned_pages[:ocr_budget]:
                    image = doc[index].render(scale=2.5).to_pil()     # ~180 dpi
                    text, confidence = _ocr_pil(image, script)
                    parts[index] = text
                    confidences.append(confidence)
                    out.ocr_pages += 1
                if len(scanned_pages) > ocr_budget:
                    out.warnings.append(f"OCR limited to {ocr_budget} of {len(scanned_pages)} scanned pages")
    finally:
        doc.close()
    out.text = "\n".join(f"[page {i + 1}]\n{p}" for i, p in enumerate(parts) if p)
    if out.ocr_pages:
        out.method = "ocr" if out.ocr_pages == out.pages else "mixed"
        out.ocr_confidence = round(min(confidences), 3) if confidences else 0.0
    return out


def image_text(data: bytes, script: str) -> DocText:
    from PIL import Image, ImageSequence
    out = DocText(method="ocr")
    image = Image.open(io.BytesIO(data))
    confidences, parts = [], []
    for index, frame in enumerate(ImageSequence.Iterator(image)):
        if index >= MAX_OCR_PAGES:
            out.warnings.append(f"OCR limited to {MAX_OCR_PAGES} frames")
            break
        text, confidence = _ocr_pil(frame.copy(), script)
        parts.append(text)
        confidences.append(confidence)
    out.pages = out.ocr_pages = len(parts)
    out.text = "\n".join(parts)
    out.ocr_confidence = round(min(confidences), 3) if confidences else 0.0
    return out


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(data: bytes) -> DocText:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read("word/document.xml")
    root = etree.fromstring(xml)
    paragraphs = []
    for para in root.iter(f"{_W}p"):
        text = "".join(node.text or "" for node in para.iter(f"{_W}t"))
        if text.strip():
            paragraphs.append(text)
    return DocText(text="\n".join(paragraphs), pages=1, method="docx")


def xlsx_text(data: bytes, max_rows: int = 2000) -> DocText:
    import openpyxl
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    for sheet in workbook.worksheets:
        lines.append(f"[sheet {sheet.title}]")
        for row_index, row in enumerate(sheet.iter_rows(values_only=True)):
            if row_index >= max_rows:
                lines.append("[...]")
                break
            cells = [str(c).strip() for c in row if c not in (None, "")]
            if cells:
                lines.append(" | ".join(cells))
    workbook.close()
    return DocText(text="\n".join(lines), pages=len(workbook.worksheets), method="sheet")


def xls_text(data: bytes, max_rows: int = 2000) -> DocText:
    import xlrd
    book = xlrd.open_workbook(file_contents=data)
    lines = []
    for sheet in book.sheets():
        lines.append(f"[sheet {sheet.name}]")
        for row_index in range(min(sheet.nrows, max_rows)):
            cells = [str(c).strip() for c in sheet.row_values(row_index) if str(c).strip()]
            if cells:
                lines.append(" | ".join(cells))
    return DocText(text="\n".join(lines), pages=book.nsheets, method="sheet")


def html_text(data: bytes) -> DocText:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(data, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n"))
    return DocText(text=text.strip(), pages=1, method="html")


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def zip_text(data: bytes, script: str, depth: int = 0) -> DocText:
    out = DocText(method="archive")
    if depth > ZIP_MAX_DEPTH:
        out.warnings.append("nested archive too deep")
        return out
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        if sum(m.file_size for m in members) > ZIP_MAX_TOTAL:
            raise UnsupportedDocument("archive expands to more than 150 MB")
        names = {m.filename for m in archive.infolist()}
        if "word/document.xml" in names:
            return docx_text(data)
        if "xl/workbook.xml" in names:
            return xlsx_text(data)
        if len(members) > ZIP_MAX_MEMBERS:
            out.warnings.append(f"only the first {ZIP_MAX_MEMBERS} of {len(members)} files were read")
        for member in members[:ZIP_MAX_MEMBERS]:
            name = member.filename
            try:
                inner = extract_bytes(archive.read(member), name, script, depth + 1)
            except UnsupportedDocument as exc:
                out.warnings.append(f"{name}: {exc}")
                continue
            except Exception as exc:  # one bad member must not lose the others
                out.warnings.append(f"{name}: unreadable ({type(exc).__name__})")
                continue
            out.members.append(name)
            out.merge(inner, name)
    return out


def extract_bytes(data: bytes, name: str, script: str = "en", depth: int = 0,
                  max_pages: int = MAX_PAGES, max_ocr_pages: int | None = None) -> DocText:
    """Text from one file's bytes; the type comes from the content (magic bytes), then the extension."""
    suffix = Path(name).suffix.lower()
    kind = sniff_bytes(data)
    if kind == "pdf":
        return pdf_text(data, script, max_pages, max_ocr_pages)
    if kind in ("png", "jpeg", "tiff", "gif"):
        return image_text(data, script)
    if kind == "zip":
        return zip_text(data, script, depth)
    if kind == "ole":
        if suffix == ".xls":
            return xls_text(data)
        raise UnsupportedDocument("legacy .doc format is not supported (save as .docx or PDF)")
    if kind == "html":
        return html_text(data)
    if kind == "text" or suffix in (".txt", ".csv"):
        return DocText(text=_decode(data), pages=1, method="text_file")
    raise UnsupportedDocument(f"unsupported file type ({suffix or kind})")


def _cache_dir() -> Path:
    from ..config import get_config
    return get_config().var_dir / "doc_text"


def extract_file(path: Path, name: str, script: str = "en", max_pages: int = MAX_PAGES,
                 max_ocr_pages: int | None = None) -> DocText:
    """Text of a downloaded file, cached by content hash: portals reuse the same standard
    documents (e.g. IREPS general conditions) across thousands of notices."""
    import hashlib
    import json
    data = Path(path).read_bytes()
    key = hashlib.sha1(data).hexdigest() + f"-{script}-{max_pages}-{max_ocr_pages}-{int(ocr.enabled())}"
    cache = _cache_dir() / f"{key}.json"
    if cache.is_file():
        try:
            return DocText(**json.loads(cache.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass
    doc = extract_bytes(data, name or Path(path).name, script, max_pages=max_pages, max_ocr_pages=max_ocr_pages)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc.__dict__, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache)
    except OSError:
        pass
    return doc
