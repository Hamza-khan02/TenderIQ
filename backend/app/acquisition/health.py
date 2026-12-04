"""Source health: can each portal (and its official data feed) be reached from this machine,
directly or through the configured in-country proxy, and is it blocking automated access?

Diagnosis only - it reports CAPTCHA, bot challenges, firewalls and geo-blocks so the team can
choose the right channel (official feed, in-country proxy, or manual collection).
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

import httpx
from tender_extractor.attachments.downloader import USER_AGENT

from .blocking import classify
from .fetcher import proxy_for, source_proxies

# client source sheets (data/gold/.../documentation): CAPTCHA Yes for Marchés Online and Mahatenders
SOURCES = [
    {"family": "eu_tedeuropa", "name": "TED portal", "url": "https://ted.europa.eu/en/", "method": "GET",
     "captcha_per_client_sheet": None},
    {"family": "eu_tedeuropa", "name": "TED Search API (official feed)", "url": "https://api.ted.europa.eu/v3/notices/search",
     "method": "POST", "json": {"query": "publication-date=20260127", "fields": ["publication-number"], "limit": 1}},
    {"family": "gb_findtenserv", "name": "Find a Tender portal", "url": "https://www.find-tender.service.gov.uk/Search/Results",
     "method": "GET", "captcha_per_client_sheet": None},
    {"family": "gb_findtenserv", "name": "Find a Tender OCDS API (official feed)",
     "url": "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages?limit=1", "method": "GET"},
    {"family": "fr_marcheson", "name": "Marchés Online", "url": "https://www.marchesonline.com/appels-offres", "method": "GET",
     "captcha_per_client_sheet": True},
    {"family": "in_ireps", "name": "IREPS", "url": "https://ireps.gov.in/", "method": "GET", "captcha_per_client_sheet": False},
    {"family": "in_mahatenders", "name": "Mahatenders", "url": "https://mahatenders.gov.in/nicgep/app", "method": "GET",
     "captcha_per_client_sheet": True},
]


@dataclass
class HealthResult:
    family: str
    name: str
    url: str
    via_proxy: bool
    status_code: int | None
    verdict: str
    detail: str
    latency_ms: int | None
    captcha_per_client_sheet: bool | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def check_source(source: dict, timeout: float = 20.0) -> HealthResult:
    proxy = proxy_for(source["url"], source_proxies())
    started = time.monotonic()
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, proxy=proxy,
                          headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json"}) as client:
            if source.get("method") == "POST":
                response = client.post(source["url"], json=source.get("json") or {})
            else:
                response = client.get(source["url"])
        body = response.content[:65536]
        verdict = classify(response.status_code, body, response.headers.get("content-type", ""), dict(response.headers))
        latency = int((time.monotonic() - started) * 1000)
        return HealthResult(source["family"], source["name"], source["url"], bool(proxy), response.status_code,
                            verdict.kind, verdict.detail or f"HTTP {response.status_code}", latency,
                            source.get("captcha_per_client_sheet"))
    except httpx.TimeoutException:
        kind, detail = "timeout", f"no answer within {timeout:.0f}s (slow portal, or blocked for this location)"
    except httpx.HTTPError as exc:
        kind, detail = "unreachable", f"{type(exc).__name__}: {str(exc)[:120]}"
    return HealthResult(source["family"], source["name"], source["url"], bool(proxy), None, kind, detail, None,
                        source.get("captcha_per_client_sheet"))


def check_all(timeout: float = 20.0) -> list[dict]:
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        return [r.as_dict() for r in pool.map(lambda s: check_source(s, timeout), SOURCES)]
