"""Compare what the scraper captured with what the official feed says was published."""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from datetime import date

from .official import FEEDS, OfficialNotice

ID_FROM_URL = {
    "eu_tedeuropa": re.compile(r"/(?:detail/|notice/)0*(\d+-\d{4})", re.I),
    "gb_findtenserv": re.compile(r"/Notice/(\d{6}-\d{4})", re.I),
}
SCRAPED_KINDS = {"spn", "ca", "amd"}


def notice_id(family: str, url: str) -> str | None:
    pattern = ID_FROM_URL.get(family)
    match = pattern.search(url or "") if pattern else None
    if not match:
        return None
    value = match.group(1)
    if family == "eu_tedeuropa":                       # TED ids are compared without leading zeros
        number, year = value.split("-")
        value = f"{int(number)}-{year}"
    return value


def scraped_index(family: str, records: list[dict]) -> tuple[dict[str, dict], list[str]]:
    """``{notice id: record}`` for records of this family, plus URLs whose id could not be read."""
    index, unparsed = {}, []
    for record in records:
        script = record.get("script_name") or ""
        if script and not script.startswith(family):
            continue
        url = record.get("notice_url") or ""
        nid = notice_id(family, url)
        if nid:
            index.setdefault(nid, record)
        elif url:
            unparsed.append(url)
    return index, unparsed


def reconcile(family: str, day_from: date, day_to: date, records: list[dict] | None,
              kinds: set[str] | None = None, official: list[OfficialNotice] | None = None) -> dict:
    if family not in FEEDS:
        raise ValueError(f"no official feed for {family}; supported: {', '.join(FEEDS)}")
    kinds = kinds or SCRAPED_KINDS
    official = official if official is not None else FEEDS[family](day_from, day_to)
    in_scope = [n for n in official if n.kind in kinds]
    by_id = {n.id: n for n in in_scope}
    scraped, unparsed = scraped_index(family, records or [])
    matched = sorted(set(by_id) & set(scraped))
    missing = sorted((by_id[i] for i in set(by_id) - set(scraped)), key=lambda n: (n.published, n.id))
    extra = sorted(set(scraped) - set(by_id))
    return {
        "family": family,
        "date_from": day_from.isoformat(),
        "date_to": day_to.isoformat(),
        "kinds": sorted(kinds),
        "official_total": len(official),
        "official_in_scope": len(in_scope),
        "official_by_kind": dict(Counter(n.kind for n in official)),
        "scraped": len(scraped) if records is not None else None,
        "matched": len(matched),
        "missing_count": len(missing),
        "coverage": round(len(matched) / len(in_scope), 4) if in_scope and records is not None else None,
        "missing_by_kind": dict(Counter(n.kind for n in missing)),
        "missing": [n.as_dict() for n in missing],
        "extra_not_in_feed": extra[:500],          # scraped ids outside the window/kinds or unknown to the feed
        "unparsed_urls": unparsed[:100],
    }


def missing_csv(report: dict) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["source", "notice_id", "kind", "notice_type", "published", "url", "title", "buyer", "country"])
    for n in report.get("missing", []):
        writer.writerow([n["source"], n["id"], n["kind"], n["notice_type"], n["published"], n["url"], n["title"],
                         n["buyer"], n["country"]])
    return out.getvalue()
