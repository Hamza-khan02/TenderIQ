"""Attachment reading with the real OCR engine and real files (no fakes)."""
import pytest

from app.documents.collect import classify, collect, refine_kind
from app.documents.fields import rule_fields
from app.documents.text import UnsupportedDocument, extract_bytes
from app.engine import RawRecord
from tests.docfixtures import (ENGLISH_NIT_LINES, FRENCH_LINES, docx_bytes, scanned_page, scanned_pdf, xlsx_bytes,
                               zip_bytes)


@pytest.fixture(scope="module")
def french_scan():
    return extract_bytes(scanned_pdf(FRENCH_LINES), "avis.pdf", "latin")


def test_scanned_pdf_is_read_with_ocr(french_scan):
    assert french_scan.method == "ocr" and french_scan.ocr_pages == 1
    assert french_scan.ocr_confidence and french_scan.ocr_confidence > 0.8
    text = french_scan.text
    assert "réhabilitation" in text and "1 250 000,00" in text and "19/02/2026" in text


def test_critical_fields_from_french_scan(french_scan):
    found = rule_fields([("avis.pdf", "specification", french_scan.text)], decimal_comma=True)
    assert found["est_amount"].value == 1250000.0
    assert found["earnest_money_deposit"].value == "25000"
    assert found["notice_deadline"].value == "2026/02/19 12:00:00"
    assert "Chiffre d'affaires" in found["eligibility"].value
    assert "Montant estimé" in found["est_amount"].evidence              # evidence snippet kept


def test_indian_nit_amounts_and_dates():
    doc = extract_bytes(scanned_pdf(ENGLISH_NIT_LINES), "nit.pdf", "en")
    found = rule_fields([("nit.pdf", "nit", doc.text)], decimal_comma=False)
    assert found["est_amount"].value == 12500000.0                       # Indian grouping 1,25,00,000
    assert found["earnest_money_deposit"].value == "250000"              # 2.5 lakhs
    assert found["notice_deadline"].value == "2026/02/05 18:00:00"       # 06:00 PM
    assert found["pre_bid_meeting_date"].value == "2026-01-28"


def test_rule_tables_and_generic_rulebooks_are_not_tender_facts():
    table = "Estimated value of EMD (rounded off) Above Rs. 5 lakh: 2% of the value. Upto Rs 50 lakh: exempted."
    assert "est_amount" not in rule_fields([("gtc.pdf", "nit", table)], decimal_comma=False)
    ocr_typo = "with estimated value of purchases ress than Rs. 200 crore, global tender enquiry shall not be issued"
    assert "est_amount" not in rule_fields([("slip.pdf", "nit", ocr_typo)], decimal_comma=False)
    assert refine_kind("other", "Correction slip no.002 to the SECR General tender condition -2019") == "conditions"


def test_image_docx_xlsx_zip():
    import io
    buffer = io.BytesIO()
    scanned_page(["Bid security: EUR 12 000"]).save(buffer, "PNG")
    assert "12 000" in extract_bytes(buffer.getvalue(), "scan.png", "latin").text
    docx = extract_bytes(docx_bytes(["Eligibility criteria", "Minimum turnover INR 50 lakh"]), "rfp.docx")
    assert docx.method == "docx" and "Minimum turnover" in docx.text
    sheet = extract_bytes(xlsx_bytes([["Item", "Qty", "Rate"], ["Cement", 100, 450.5]]), "boq.xlsx")
    assert sheet.method == "sheet" and "Cement | 100 | 450.5" in sheet.text
    archive = extract_bytes(zip_bytes({"boq.xlsx": xlsx_bytes([["Steel", 5]]), "notes.txt": b"Tender fee Rs 590"}),
                            "tender.zip")
    assert archive.method == "archive" and set(archive.members) == {"boq.xlsx", "notes.txt"}
    assert "Steel | 5" in archive.text and "Tender fee" in archive.text
    with pytest.raises(UnsupportedDocument):
        extract_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 600, "old.doc")


def test_collect_links_and_classify():
    html = ('<div><a href="/docs/RC_2026.pdf">Règlement de la consultation</a>'
            '<a href="corrigendum-1.pdf">Corrigendum 1</a><a href="/page.html">x</a></div>')
    raw = RawRecord(notice_text=html, notice_url="https://portal.example.org/tender/42", script_name="fr_marcheson_spn",
                    crawled_at="2026-01-01T00:00:00Z",
                    attachments=[{"external_url": "https://www.find-tender.service.gov.uk/Notice/006864-2026/PDF",
                                  "file_name": "Download"}])
    refs = {r.url: r for r in collect(raw)}
    assert refs["https://portal.example.org/docs/RC_2026.pdf"].kind == "specification"
    assert refs["https://portal.example.org/tender/corrigendum-1.pdf"].kind == "corrigendum"
    assert refs["https://www.find-tender.service.gov.uk/Notice/006864-2026/PDF"].kind == "notice_copy"
    assert "https://portal.example.org/page.html" not in refs
    assert classify("https://ireps.gov.in/x/viewNitPdf_1.pdf", "Tender Documents", "") == "nit"
