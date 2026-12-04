"""Download layer used for attachments (and passed to the engine's own attachment step).

``DGFetcher`` extends the engine's ``Fetcher`` (cache by URL hash, retries, size cap,
http/https only) - the engine itself is not modified - and adds:

* per-host pacing: the engine's fetcher holds one global lock while it sleeps between
  requests, which serialises downloads from *different* hosts; here each host has its own
  lock, so parallel downloads from different portals no longer wait for each other;
* per-source egress proxies (``DG_SOURCE_PROXIES``): for portals that only answer from a given
  country, downloads go through the operator's own in-country proxy / VPN gateway;
* content sniffing: a "PDF" that turns out to be a CAPTCHA or block page is reported as
  blocked and removed from the cache, so a later retry downloads the real file.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict
from urllib.parse import urlsplit

import httpx

from .. import engine as _engine  # noqa: F401  (puts the engine's src on sys.path before it is imported)
from tender_extractor.attachments.downloader import USER_AGENT, Fetcher, FetchResult  # noqa: E402

from .blocking import BlockVerdict, classify


def source_proxies() -> dict[str, str]:
    """``DG_SOURCE_PROXIES`` = JSON object ``{"<host suffix>": "<proxy url>"}``, e.g.
    ``{"ireps.gov.in": "http://user:pass@in-proxy.example:3128"}``."""
    raw = os.environ.get("DG_SOURCE_PROXIES", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return {str(k).lower(): str(v) for k, v in data.items() if v} if isinstance(data, dict) else {}


def proxy_for(url: str, proxies: dict[str, str] | None = None) -> str | None:
    host = urlsplit(url or "").netloc.lower().split("@")[-1].split(":")[0]
    for suffix, proxy in (proxies if proxies is not None else source_proxies()).items():
        if host == suffix or host.endswith("." + suffix):
            return proxy
    return None


def sniff(path) -> str:
    """File type of a file on disk (see ``sniff_bytes``)."""
    try:
        with open(path, "rb") as fh:
            return sniff_bytes(fh.read(2048))
    except OSError:
        return "unknown"


def sniff_bytes(data: bytes) -> str:
    """File type from magic bytes: pdf | zip | ole | png | jpeg | tiff | gif | html | text | unknown."""
    head = data[:2048]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"                     # legacy .doc / .xls
    if head.startswith(b"\x89PNG"):
        return "png"
    if head.startswith(b"\xff\xd8"):
        return "jpeg"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    lowered = head.lstrip().lower()
    if lowered.startswith((b"<!doctype", b"<html", b"<?xml")) or b"<html" in lowered[:512]:
        return "html"
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "unknown"


class DGFetcher(Fetcher):
    def __init__(self, settings=None):
        super().__init__(settings)
        self._host_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._host_last: dict[str, float] = {}
        self._clients: dict[str, httpx.Client] = {}
        self._clients_lock = threading.Lock()
        self._local = threading.local()
        self.proxies = source_proxies()

    # engine hook: the HTTP client used by Fetcher.fetch (one per proxy)
    @property
    def client(self) -> httpx.Client:
        key = getattr(self._local, "proxy", None) or ""
        with self._clients_lock:
            if key not in self._clients:
                self._clients[key] = httpx.Client(
                    follow_redirects=True, timeout=self.settings.download_timeout,
                    headers={"User-Agent": USER_AGENT}, proxy=key or None)
            return self._clients[key]

    # engine hook: polite gap between requests to the same host - per host, not global
    def _pause(self, host: str) -> None:
        with self._host_locks[host]:
            wait = self.settings.request_pause - (time.monotonic() - self._host_last.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            self._host_last[host] = time.monotonic()

    def fetch(self, url: str) -> FetchResult:
        self._local.proxy = proxy_for(url, self.proxies)
        try:
            return super().fetch(url)
        finally:
            self._local.proxy = None

    def fetch_checked(self, url: str) -> tuple[FetchResult, BlockVerdict]:
        """Fetch and check that the body is a document, not a CAPTCHA / block page."""
        result = self.fetch(url)
        if result.ok:
            if sniff(result.path) == "html":
                body = result.path.read_bytes()[:65536]
                verdict = classify(200, body, "text/html")
                if verdict.blocked:
                    result.path.unlink(missing_ok=True)       # do not keep the block page in the cache
                    return FetchResult(url, None, "failed", verdict.detail), verdict
            return result, BlockVerdict("ok")
        detail = result.detail or ""
        if "(InvalidObjectState)" in detail:
            # S3 Glacier / Deep Archive: the file exists in the document store but must be restored first
            return result, BlockVerdict("archived", "file is in archive storage (S3 InvalidObjectState) - restore it first")
        if "empty response" in detail:
            # the engine treats an empty 2xx body as a failure; portals send that while a JS challenge runs
            return result, BlockVerdict("bot_challenge", "empty response (JavaScript/bot challenge)")
        status = None
        if detail.startswith("HTTP "):
            try:
                status = int(detail.split()[1])
            except (IndexError, ValueError):
                status = None
        return result, classify(status, b"", "")

    def close(self) -> None:
        with self._clients_lock:
            for client in self._clients.values():
                client.close()
            self._clients.clear()
        super().close()
