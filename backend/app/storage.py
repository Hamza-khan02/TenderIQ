"""Files on disk: uploads (notices, scraper JSON, PDFs, ZIP archives) and extraction results."""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from .acquisition.fetcher import sniff_bytes
from .chat.input_parser import Detection, detect, field_file, field_value, parse_json_records
from .config import get_config
from .db import ExtractionRecord, Upload, dumps, new_id, session

TEXT_SUFFIXES = {".html", ".htm", ".xhtml", ".shtml", ".php", ".asp", ".aspx", ".jsp", ".json", ".jsonl", ".txt",
                 ".xml", ".csv", ".md", ""}
DOCUMENT_KINDS = {"pdf", "png", "jpeg", "tiff", "gif", "ole"}          # read as text (OCR when scanned)
OFFICE_SUFFIXES = {".docx", ".xlsx"}
ZIP_MAX_MEMBERS = 200
ZIP_MAX_TOTAL = 200 * 1024 * 1024
FIELD_FILE_MAX = 256 * 1024             # a script_name / crawled_at / notice_url / attachments file is small
NOTICE_NAME = re.compile(r"nit|notice|avis|tender|bekanntmachung|anuncio|ogłoszenie", re.I)


class UploadError(ValueError):
    pass


def safe_name(filename: str) -> str:
    name = Path(str(filename or "upload").replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120]
    return name or "upload"


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _document_text(data: bytes, name: str) -> tuple[str, str]:
    """Text of a PDF / Office / image file (OCR for scanned pages) and a short note on how it was read."""
    from .documents.text import UnsupportedDocument, extract_bytes
    try:
        doc = extract_bytes(data, name, "latin")       # the latin OCR model also reads English
    except UnsupportedDocument as exc:
        raise UploadError(f"{name}: {exc}") from exc
    except Exception as exc:  # corrupt / encrypted file
        raise UploadError(f"{name} could not be read ({type(exc).__name__})") from exc
    if not doc.text.strip():
        raise UploadError(f"no text could be read from {name}")
    how = f"{doc.pages} page(s)" if doc.pages else "read"
    if doc.ocr_pages:
        how += f", {doc.ocr_pages} with OCR (confidence {doc.ocr_confidence})"
    return doc.text, how


WHITESPACE = {chr(9), chr(10), chr(13)}      # tab, newline, carriage return


def _looks_textual(data: bytes) -> bool:
    """Mostly printable characters (control bytes decode as UTF-8 too, so decoding alone proves nothing)."""
    sample = decode(data[:8192])
    if not sample:
        return False
    printable = sum(ch.isprintable() or ch in WHITESPACE for ch in sample)
    return printable / len(sample) >= 0.95


def _is_office(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile:
        return False
    return "word/document.xml" in names or "xl/workbook.xml" in names


def _unpack_zip(data: bytes, name: str) -> tuple[str, list[tuple[str, bytes, bool]], list[str]]:
    """Main text (scraper JSON or notice text), documents [(name, bytes, primary)] and notes."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UploadError(f"{name} is not a valid ZIP archive") from exc
    with archive:
        members = [m for m in archive.infolist() if not m.is_dir() and not m.filename.startswith("__MACOSX")]
        if len(members) > ZIP_MAX_MEMBERS:
            raise UploadError(f"{name} contains more than {ZIP_MAX_MEMBERS} files")
        if sum(m.file_size for m in members) > ZIP_MAX_TOTAL:
            raise UploadError(f"{name} expands to more than 200 MB")
        records, notices, documents = [], [], []
        fields: dict = {}                        # notice_url / script_name / crawled_at / attachments files
        notes: list[str] = []
        for member in members:
            member_name = safe_name(member.filename)
            body = archive.read(member)
            kind, suffix = sniff_bytes(body), Path(member_name).suffix.lower()
            if (kind == "html" or (kind == "text" and suffix in TEXT_SUFFIXES)) and _looks_textual(body):
                text = decode(body)
                field_name = field_file(member_name, text) if len(body) <= FIELD_FILE_MAX else None
                found = None if field_name else parse_json_records(text)
                if field_name:
                    value, problem = field_value(field_name, text)
                    if value is not None:
                        fields[field_name] = value
                    else:
                        notes.append(f"{member_name}: {problem}")
                elif found:
                    records.extend(found)
                elif text.strip():
                    notices.append((member_name, text))
            elif kind in DOCUMENT_KINDS or kind == "zip":
                documents.append((member_name, body))
    if fields:
        notes.append("from the archive: " + ", ".join(f"{k} = {_short(v)}" for k, v in fields.items()))
    if records:
        for record in records:               # field files fill what the records lack
            for key, value in fields.items():
                if not record.get(key) and (len(records) == 1 or key in ("script_name", "crawled_at")):
                    record[key] = value
        if documents or notices:
            notes.append(f"{len(documents) + len(notices)} other file(s) in the archive were not linked to the records")
        return json.dumps(records, ensure_ascii=False), [], notes
    main_text, docs, more = _zip_notice(name, notices, documents)
    notes += more
    if fields:                                # notice + its field files = one complete scraper record
        main_text = json.dumps({"notice_text": main_text, **fields}, ensure_ascii=False)
    return main_text, docs, notes


def _short(value) -> str:
    if isinstance(value, list):
        return f"{len(value)} item(s)"
    text = str(value)
    return text if len(text) <= 60 else text[:57] + "…"


def _zip_notice(name: str, notices: list, documents: list) -> tuple[str, list[tuple[str, bytes, bool]], list[str]]:
    """The notice of an archive without scraper JSON: an HTML/TXT page, else the notice document."""
    notes: list[str] = []
    if notices:
        # a file called notice_text / notice.html first, then the largest page
        notices.sort(key=lambda item: (not re.match(r"notice[_-]?(text|html)?(\.|$)", item[0], re.I), -len(item[1])))
        main_name, main_text = notices[0]
        notes.append(f"notice text taken from {main_name} in the archive")
        docs = [(n, b, False) for n, b in documents] + [(n, t.encode("utf-8"), False) for n, t in notices[1:]]
        if docs:
            notes.append(f"{len(docs)} other file(s) in the archive are processed as the notice's attachments")
        return main_text, docs, notes
    if documents:
        # the notice itself first: names like NIT / notice / avis / tender, then PDFs, then the largest file
        documents.sort(key=lambda item: (not NOTICE_NAME.search(item[0]), not item[0].lower().endswith(".pdf"),
                                         -len(item[1])))
        main_name, main_bytes = documents[0]
        text, how = _document_text(main_bytes, main_name)
        notes.append(f"notice text read from {main_name} ({how})")
        if len(documents) > 1:
            notes.append(f"{len(documents) - 1} other file(s) in the archive are processed as the notice's attachments")
        return text, [(main_name, main_bytes, True)] + [(n, b, False) for n, b in documents[1:]], notes
    raise UploadError(f"{name} contains no notice page, scraper JSON or document")


def save_upload(data: bytes, filename: str, chat_id: str | None = None, message: str = "",
                pasted: bool = False) -> tuple[Upload, Detection]:
    """Store an upload.

    * HTML, plain text (any extension or none) and scraper JSON / JSON Lines: kept as they are;
    * PDF, DOCX, XLSX, images: read (OCR when scanned); the text becomes ``notice_text`` and the file
      itself is kept as the notice's own document (so the key-field rules can read it);
    * ZIP: unpacked - scraper JSON inside, else an HTML/TXT notice, else the largest document; the
      other files become the notice's attachments.
    The main text is always stored as the upload's file, so every caller can read it as text.
    """
    cfg = get_config()
    if len(data) > cfg.max_upload_mb * 1024 * 1024:
        raise UploadError(f"file is larger than {cfg.max_upload_mb:g} MB")
    name = safe_name(filename)
    suffix = Path(name).suffix.lower()
    kind = sniff_bytes(data)
    notes: list[str] = []
    documents: list[tuple[str, bytes, bool]] = []
    if pasted or (kind in ("text", "html", "unknown") and suffix in TEXT_SUFFIXES and _looks_textual(data)):
        text = decode(data)
        field_name = None if pasted or len(data) > FIELD_FILE_MAX else field_file(name, text)
        if field_name:
            return _save_field_upload(text, name, field_name, len(data), chat_id)
    elif kind in DOCUMENT_KINDS or (kind == "zip" and (suffix in OFFICE_SUFFIXES or _is_office(data))):
        text, how = _document_text(data, name)
        notes.append(f"notice text read from {name} ({how})")
        documents.append((name, data, True))
    elif kind == "zip":
        text, documents, notes = _unpack_zip(data, name)
    else:
        raise UploadError(f"unsupported file type ({suffix or kind}); upload HTML, text, JSON, PDF, DOCX, XLSX, "
                          "an image or a ZIP archive")
    detection = detect(text, message=message, filename=name, explicit=True)
    detection.assumptions = notes + detection.assumptions
    upload_id = new_id()
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    main_suffix = ".json" if parse_json_records(text) is not None else ".txt"
    path = cfg.uploads_dir / f"{upload_id}{main_suffix}"
    path.write_text(text, encoding="utf-8")
    if documents:
        folder = cfg.uploads_dir / f"{upload_id}_docs"
        folder.mkdir(parents=True, exist_ok=True)
        manifest = []
        for index, (doc_name, body, primary) in enumerate(documents):
            target = folder / f"{index:02d}_{doc_name}"
            target.write_bytes(body)
            manifest.append({"name": doc_name, "path": str(target), "primary": primary})
        (cfg.uploads_dir / f"{upload_id}.docs.json").write_text(json.dumps(manifest), encoding="utf-8")
    summary = detection.summary() | {"documents": [d[0] for d in documents]}
    upload = Upload(id=upload_id, chat_id=chat_id, filename=name, size=len(data), kind=detection.kind,
                    path=str(path), summary_json=dumps(summary))
    with session() as db:
        db.add(upload)
        db.commit()
    return upload, detection


def _save_field_upload(text: str, name: str, field_name: str, size: int, chat_id: str | None) -> tuple[Upload, Detection]:
    """A file holding one input (``script_name``, ``crawled_at.txt``...): applied to the notice sent with it."""
    value, problem = field_value(field_name, text)
    if value is None:
        raise UploadError(f"{name}: {problem}")
    detection = Detection("field", given={field_name: value})
    cfg = get_config()
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    upload_id = new_id()
    path = cfg.uploads_dir / f"{upload_id}.txt"
    path.write_text(text, encoding="utf-8")
    summary = detection.summary() | {"field": field_name, "value": value}
    upload = Upload(id=upload_id, chat_id=chat_id, filename=name, size=size, kind="field", path=str(path),
                    summary_json=dumps(summary))
    with session() as db:
        db.add(upload)
        db.commit()
    return upload, detection


def field_upload_values(uploads: list[Upload]) -> dict:
    """``{field: value}`` from the field files among ``uploads``."""
    values = {}
    for upload in uploads:
        if upload.kind == "field":
            summary = upload.summary
            if summary.get("field") and summary.get("value") not in (None, ""):
                values[summary["field"]] = summary["value"]
    return values


def local_documents(upload_id: str | None) -> list[dict]:
    """Documents that came with an upload (a PDF notice itself, or the files of a ZIP archive)."""
    if not upload_id or not upload_id.isalnum():
        return []
    manifest = get_config().uploads_dir / f"{upload_id}.docs.json"
    if not manifest.is_file():
        return []
    return [d for d in json.loads(manifest.read_text(encoding="utf-8")) if Path(d["path"]).is_file()]


def load_upload_text(upload: Upload) -> str:
    return Path(upload.path).read_text(encoding="utf-8")


def get_upload(upload_id: str) -> Upload | None:
    with session() as db:
        return db.get(Upload, upload_id)


def redetect(upload: Upload, message: str = "") -> Detection:
    return detect(load_upload_text(upload), message=message, filename=upload.filename)


def save_result(payload: dict, engine_output: dict, *, chat_id: str | None, upload_id: str | None,
                record_index: int = 0, batch_id: str | None = None) -> ExtractionRecord:
    cfg = get_config()
    result_id = new_id()
    folder = cfg.results_dir / (batch_id or "single")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{result_id}.json"
    path.write_text(json.dumps({"payload": payload, "output": engine_output}, ensure_ascii=False), encoding="utf-8")
    usage = payload.get("usage") or {}
    row = ExtractionRecord(
        id=result_id, chat_id=chat_id, upload_id=upload_id, batch_id=batch_id, record_index=record_index,
        script_name=payload.get("script_name", ""), status=payload.get("status", ""),
        field_count=payload.get("field_count", 0), mode=payload.get("mode", ""),
        cost_usd=float(usage.get("cost_usd") or 0), input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0), path=str(path))
    with session() as db:
        db.add(row)
        db.commit()
    return row


def load_result(result_id: str) -> tuple[ExtractionRecord, dict, dict] | None:
    with session() as db:
        row = db.get(ExtractionRecord, result_id)
    if row is None or not Path(row.path).is_file():
        return None
    data = json.loads(Path(row.path).read_text(encoding="utf-8"))
    return row, data["payload"], data["output"]
