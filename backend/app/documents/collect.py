"""Which documents belong to a notice: scraper attachments plus document links found in the page."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

DOC_LINK = re.compile(r"\.(pdf|docx?|xlsx?|zip|odt|ods|rtf|jpe?g|png|tiff?|txt|csv)(?:[?#]|$)", re.I)
ANCHOR = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
TAG = re.compile(r"<[^>]+>")

# (kind, pattern over "url + name + description"); first match wins
KIND_RULES = [
    ("notice_copy", re.compile(r"find-tender\.service\.gov\.uk/Notice/[^/]+/PDF|ted\.europa\.eu/\w+/notice/[^/]+/pdf", re.I)),
    ("corrigendum", re.compile(r"corrigend|addend|amendment|errat|rectificati|avis modificatif|änderung|modificaci", re.I)),
    ("nit", re.compile(r"viewNitPdf|\bNIT\b|notice inviting|tender notice", re.I)),
    ("boq", re.compile(r"\bboq\b|bill of quantit|price schedule|bordereau|\bDPGF\b|\bBPU\b|\.zip\b|leistungsverzeichnis", re.I)),
    ("specification", re.compile(r"specification|technical|scope of work|cahier|\bCCTP\b|\bCCAP\b|r[eè]glement de (la )?consultation|"
                                 r"terms of reference|\bToR\b|pliego|tender document|bid document|dce\b", re.I)),
    ("conditions", re.compile(r"condition|\bIRS\b|general terms|\bGCC\b|\bSCC\b|make in india|annexure", re.I)),
    ("financial", re.compile(r"financial|price bid|commercial bid", re.I)),
]
CRITICAL_KINDS = {"nit", "boq", "corrigendum", "specification"}
# documents each source is expected to provide (missing ones are reported for follow-up)
EXPECTED = {
    ("in_ireps", "spn"): ["nit"],
    ("in_ireps", "amd"): ["nit"],
    ("in_mahatenders", "spn"): ["boq"],
}


@dataclass
class DocRef:
    url: str
    name: str
    description: str
    file_type: str
    origin: str               # scraper | page_link | upload
    kind: str = "other"
    local_path: str | None = None      # documents that came with the upload (no download needed)
    primary: bool = False              # the uploaded notice document itself (its text is already notice_text)

    @property
    def critical(self) -> bool:
        return self.kind in CRITICAL_KINDS


def classify(url: str, name: str, description: str) -> str:
    text = " ".join([url or "", name or "", description or ""])
    for kind, pattern in KIND_RULES:
        if pattern.search(text):
            return kind
    return "other"


GENERIC_CONTENT = re.compile(
    r"general (?:tender |contract )?conditions|conditions of contract|correction sli[pd] (?:no\.?\s*\d+\s*)?to|"
    r"standard bidding document|\bGFR\b|general financial rules|cahier des clauses administratives générales|\bCCAG\b|"
    r"allgemeine (?:vertrags|geschäfts)bedingungen", re.I)


def refine_kind(kind: str, text: str) -> str:
    """Reclassify by content: a document whose opening says it is a general rulebook (or an
    amendment to one) is generic conditions, whatever its file name."""
    if kind in ("other", "specification", "nit") and GENERIC_CONTENT.search((text or "")[:3000]):
        return "conditions"
    return kind


def _name_from_url(url: str) -> str:
    path = urlsplit(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] or url


def collect(raw) -> list[DocRef]:
    refs: dict[str, DocRef] = {}
    for attachment in raw.attachments or []:
        url = (attachment.get("external_url") or "").strip()
        if not url or urlsplit(url).scheme not in ("http", "https"):
            continue
        name = attachment.get("file_name") or _name_from_url(url)
        description = attachment.get("file_description") or ""
        refs.setdefault(url, DocRef(url, str(name), str(description), str(attachment.get("file_type") or ""),
                                    "scraper", classify(url, str(name), str(description))))
    for href, label in ANCHOR.findall(raw.notice_text or "")[:500]:
        if not DOC_LINK.search(href):
            continue
        url = urljoin(raw.notice_url or "", href.strip())
        if urlsplit(url).scheme not in ("http", "https") or url in refs:
            continue
        description = " ".join(TAG.sub(" ", label).split())[:200]
        name = _name_from_url(url)
        refs[url] = DocRef(url, name, description, name.rsplit(".", 1)[-1].lower() if "." in name else "",
                           "page_link", classify(url, name, description))
    return list(refs.values())


def priority(ref: DocRef) -> int:
    order = ["nit", "corrigendum", "specification", "boq", "conditions", "financial", "other", "notice_copy"]
    return order.index(ref.kind) if ref.kind in order else len(order)
