"""Official, keyless open-data feeds that list every published notice.

* TED Search API v3  - POST https://api.ted.europa.eu/v3/notices/search (EU, all member states)
* Find a Tender OCDS - GET https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages (UK)

Both were verified with real calls (Nov 2026). They are the authoritative list of what was
published, so they answer "which tenders did the scraper miss?" exactly - without scraping
pages, CAPTCHAs or bot checks.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

import httpx

USER_AGENT = "dgmarket-ai-coverage/0.1"
TED_SEARCH = "https://api.ted.europa.eu/v3/notices/search"
FTS_RELEASES = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"

# eForms notice types -> the scraper kinds (spn tender notice, ca award, amd amendment)
TED_KIND = {
    "cn-standard": "spn", "cn-social": "spn", "cn-desg": "spn", "pin-cfc-standard": "spn", "pin-cfc-social": "spn",
    "qu-sy": "spn", "subco": "spn",
    "can-standard": "ca", "can-social": "ca", "can-desg": "ca", "can-tran": "ca", "veat": "ca",
    "can-modif": "amd", "corr": "amd",
}
FTS_KIND = [("tenderAmendment", "amd"), ("tenderUpdate", "amd"), ("tender", "spn"), ("award", "ca"),
            ("contract", "ca"), ("awardUpdate", "ca"), ("contractUpdate", "ca")]


class FeedError(RuntimeError):
    pass


@dataclass
class OfficialNotice:
    source: str
    id: str
    url: str
    kind: str              # spn | ca | amd | planning | other
    notice_type: str
    published: str
    title: str = ""
    buyer: str = ""
    country: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _client() -> httpx.Client:
    return httpx.Client(timeout=60, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                        follow_redirects=True)


def _pick(value, preferred=("eng", "ENG", "en")) -> str:
    """TED multilingual fields are {lang: text|[text]}; prefer English, else the first language."""
    if isinstance(value, dict):
        for key in preferred:
            if key in value:
                value = value[key]
                break
        else:
            value = next(iter(value.values()), "")
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "")


def ted_url(publication_number: str) -> str:
    number, year = publication_number.split("-")
    return f"https://ted.europa.eu/en/notice/-/detail/{int(number):08d}-{year}"


def ted_notices(day_from: date, day_to: date, max_notices: int = 30000, pause: float = 0.3) -> list[OfficialNotice]:
    notices: list[OfficialNotice] = []
    fields = ["publication-number", "notice-type", "publication-date", "buyer-country", "notice-title", "buyer-name"]
    with _client() as client:
        day = day_from
        while day <= day_to:
            body = {"query": f"publication-date={day:%Y%m%d}", "fields": fields, "limit": 250,
                    "paginationMode": "ITERATION"}
            while True:
                response = client.post(TED_SEARCH, json=body)
                if response.status_code != 200:
                    raise FeedError(f"TED API HTTP {response.status_code}: {response.text[:200]}")
                data = response.json()
                for item in data.get("notices") or []:
                    number = item.get("publication-number") or ""
                    if not number:
                        continue
                    notice_type = item.get("notice-type") or ""
                    notices.append(OfficialNotice(
                        "eu_tedeuropa", number, ted_url(number),
                        TED_KIND.get(notice_type, "planning" if notice_type.startswith(("pin", "pmc")) else "other"),
                        notice_type, str(item.get("publication-date") or "")[:10],
                        _pick(item.get("notice-title"))[:300], _pick(item.get("buyer-name"))[:200],
                        ",".join(item.get("buyer-country") or [])))
                token = data.get("iterationNextToken")
                if not token or not data.get("notices") or len(notices) >= max_notices:
                    break
                body = {**body, "iterationNextToken": token}
                time.sleep(pause)
            day += timedelta(days=1)
    return notices


def _fts_kind(tags: list[str]) -> str:
    for tag, kind in FTS_KIND:
        if tag in tags:
            return kind
    return "planning" if any(t.startswith("planning") for t in tags) else "other"


def fts_notices(day_from: date, day_to: date, max_notices: int = 30000, pause: float = 0.3) -> list[OfficialNotice]:
    start = datetime(day_from.year, day_from.month, day_from.day, tzinfo=timezone.utc)
    end = datetime(day_to.year, day_to.month, day_to.day, 23, 59, 59, tzinfo=timezone.utc)
    params = {"updatedFrom": start.strftime("%Y-%m-%dT%H:%M:%S"), "updatedTo": end.strftime("%Y-%m-%dT%H:%M:%S"),
              "limit": 100}
    seen: dict[str, OfficialNotice] = {}
    url, query = FTS_RELEASES, params
    with _client() as client:
        while url and len(seen) < max_notices:
            response = client.get(url, params=query)
            if response.status_code != 200:
                raise FeedError(f"Find a Tender API HTTP {response.status_code}: {response.text[:200]}")
            data = response.json()
            for release in data.get("releases") or []:
                notice_id = release.get("id") or ""
                published = str(release.get("date") or "")[:10]
                if not notice_id or not (day_from.isoformat() <= published <= day_to.isoformat()):
                    continue
                tender = release.get("tender") or {}
                seen.setdefault(notice_id, OfficialNotice(
                    "gb_findtenserv", notice_id, f"https://www.find-tender.service.gov.uk/Notice/{notice_id}",
                    _fts_kind(release.get("tag") or []), ",".join(release.get("tag") or []), published,
                    str(tender.get("title") or "")[:300], str((release.get("buyer") or {}).get("name") or "")[:200], "GB"))
            next_url = (data.get("links") or {}).get("next")
            url, query = (next_url, None) if next_url and next_url != url else (None, None)
            time.sleep(pause)
    return list(seen.values())


FEEDS = {"eu_tedeuropa": ted_notices, "gb_findtenserv": fts_notices}
