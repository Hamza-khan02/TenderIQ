"""Real test documents (rendered images, PDFs, DOCX, XLSX, ZIP) and a local HTTP server.

Nothing here fakes OCR or HTTP: the PDFs are real image-only (scanned-style) PDFs read by the
real OCR engine, and downloads go over real HTTP to a server running on 127.0.0.1.
"""
from __future__ import annotations

import io
import threading
import zipfile
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FRENCH_LINES = [
    "AVIS D'APPEL PUBLIC A LA CONCURRENCE",
    "Objet : Travaux de réhabilitation de l'école maternelle",
    "Montant estimé : 1 250 000,00 EUR HT",
    "Garantie de soumission : 25 000 EUR",
    "Date limite de réception des offres : 19/02/2026 à 12h00",
    "Conditions de participation",
    "Chiffre d'affaires annuel minimum de 2 000 000 EUR sur les trois derniers exercices et références similaires.",
]
ENGLISH_NIT_LINES = [
    "NOTICE INVITING TENDER",
    "Name of Work: Construction of approach road, 4.2 km",
    "Estimated Cost: Rs 1,25,00,000",
    "Earnest Money Deposit (EMD): Rs. 2.5 Lakhs",
    "Bid Submission End Date: 05-Feb-2026 06:00 PM",
    "Pre-Bid Meeting Date: 28-Jan-2026 11:00 AM",
]


def scanned_page(lines: list[str], width: int = 1700) -> Image.Image:
    font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 30)
    image = Image.new("RGB", (width, 80 + 52 * len(lines)), "white")
    draw = ImageDraw.Draw(image)
    for i, text in enumerate(lines):
        draw.text((40, 40 + 52 * i), text, fill="black", font=font)
    return image.rotate(0.6, expand=True, fillcolor="white").filter(ImageFilter.GaussianBlur(0.5))


def scanned_pdf(lines: list[str]) -> bytes:
    """An image-only PDF (no text layer), like a scanned document."""
    buffer = io.BytesIO()
    scanned_page(lines).save(buffer, "PDF", resolution=150)
    return buffer.getvalue()


def docx_bytes(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{body}</w:body></w:document>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def xlsx_bytes(rows: list[list]) -> bytes:
    import openpyxl
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "BOQ"
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


CAPTCHA_PAGE = (b"<!doctype html><html><head><title>Security check</title></head><body>"
                b"<div class='g-recaptcha' data-sitekey='x'></div><p>Please verify you are human.</p></body></html>")


class _Handler(BaseHTTPRequestHandler):
    def __init__(self, routes, *args, **kwargs):
        self.routes = routes
        super().__init__(*args, **kwargs)

    def do_GET(self):  # noqa: N802
        status, content_type, body, headers = self.routes.get(self.path, (404, "text/plain", b"not found", {}))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class LocalServer:
    """``routes``: path -> (status, content type, body, extra headers)."""

    def __init__(self, routes: dict):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, routes))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.server.server_port}{path}"
