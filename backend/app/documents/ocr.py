"""Local OCR for scanned PDFs and image attachments (RapidOCR, PP-OCRv5 models, ONNX runtime).

Runs fully offline after the first use (models are downloaded once, ~10-20 MB per script).
The recognition model is chosen by script: ``latin`` covers French, German, Spanish, Polish,
Czech, Croatian, Romanian, Portuguese...; ``cyrillic`` Bulgarian; ``el`` Greek; ``devanagari``
Hindi/Marathi; ``en`` English.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass

log = logging.getLogger(__name__)

LATIN = {"FR", "DE", "ES", "IT", "PT", "PL", "CS", "SK", "SL", "HR", "RO", "HU", "NL", "ET", "LV", "LT", "FI",
         "SV", "DA", "MT", "GA", "LB", "IS", "NO", "TR"}
CYRILLIC = {"BG", "RU", "UK", "MK", "SR", "BE"}


def script_for_language(lang: str | None) -> str:
    lang = (lang or "EN").upper()[:2]
    if lang in LATIN:
        return "latin"
    if lang in CYRILLIC:
        return "cyrillic"
    if lang == "EL":
        return "el"
    if lang in ("HI", "MR", "NE"):
        return "devanagari"
    return "en"


@dataclass
class OCRResult:
    text: str
    confidence: float          # mean recognition score 0..1 (0 when nothing was read)
    lines: int


class OCRUnavailable(RuntimeError):
    pass


_engines: dict[str, object] = {}
_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("DG_OCR", "1").strip().lower() not in ("0", "false", "off", "no")


def _engine(script: str):
    if script not in _engines:
        try:
            from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        except ImportError as exc:  # pragma: no cover - dependency missing
            raise OCRUnavailable("rapidocr is not installed (pip install rapidocr onnxruntime)") from exc
        _engines[script] = RapidOCR(params={
            "Global.log_level": "error",
            "Det.ocr_version": OCRVersion.PPOCRV5, "Det.model_type": ModelType.MOBILE,
            "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE,
            "Rec.lang_type": LangRec(script),
        })
    return _engines[script]


def ocr_image(image, script: str = "en") -> OCRResult:
    """OCR one PIL image. Calls are serialised (the ONNX session is shared and CPU-bound)."""
    if not enabled():
        raise OCRUnavailable("OCR is switched off (DG_OCR=0)")
    with _lock:
        engine = _engine(script)
        output = engine(image.convert("RGB"))
    texts = list(getattr(output, "txts", None) or [])
    scores = [float(s) for s in (getattr(output, "scores", None) or [])]
    boxes = getattr(output, "boxes", None)
    if boxes is not None and len(texts) == len(boxes):
        # reading order: top-to-bottom, then left-to-right, joining fragments on the same line
        items = sorted(zip(texts, [b[0][1] for b in boxes], [b[0][0] for b in boxes]),
                       key=lambda t: (round(t[1] / 12), t[2]))
        lines, current, last_row = [], [], None
        for text, y, _x in items:
            row = round(y / 12)
            if last_row is not None and row != last_row:
                lines.append(" ".join(current))
                current = []
            current.append(text)
            last_row = row
        if current:
            lines.append(" ".join(current))
        texts = lines
    confidence = sum(scores) / len(scores) if scores else 0.0
    return OCRResult("\n".join(texts), round(confidence, 3), len(texts))
