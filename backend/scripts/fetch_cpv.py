"""Build ``backend/data/cpv_codes.csv`` (code, check digit, English title).

Source: the University of Southampton web archive of the EU CPV 2008 linked data
(https://web-archive.southampton.ac.uk/cpv.data.ac.uk/scheme-CPV2008.html), which is
derived from the official SIMAP XML files (Commission Regulation (EC) No 213/2008).
The official SIMAP/TED download URLs answer automated clients with an empty 202 page,
so they are not used.

Fallback (``--from-gold`` or when the download fails): the distinct CPV codes that
appear in the client's 630 gold records, with titles where the gold has them. That list
is much smaller and the script says so.

Usage:  python scripts/fetch_cpv.py [--from-gold]
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

SOURCE_URL = "https://web-archive.southampton.ac.uk/cpv.data.ac.uk/scheme-CPV2008.html"
OUT = BACKEND / "data" / "cpv_codes.csv"
ROW = re.compile(r"code-(\d{8})\.html'>\d{8}-(\d)</a></td><td>([^<]*)</td>")


def from_archive() -> list[tuple[str, str, str]]:
    response = httpx.get(SOURCE_URL, timeout=90, follow_redirects=True,
                         headers={"User-Agent": "dgmarket-ai-setup/0.1"})
    response.raise_for_status()
    rows = [(code, check, html.unescape(title).strip()) for code, check, title in ROW.findall(response.text)]
    unique = {code: (code, check, title) for code, check, title in rows}
    return sorted(unique.values())


def from_gold() -> list[tuple[str, str, str]]:
    from app.engine import gold_dir
    titles: dict[str, str] = {}
    for path in sorted(gold_dir().glob("*.json")):
        if path.name == "schema.json":
            continue
        for record in json.loads(path.read_text(encoding="utf-8")):
            codes = [c.get("cpv_code") for c in record.get("cpvs") or []]
            names = [t.strip() for t in (record.get("class_title_at_source") or "").split(",")]
            source_codes = (record.get("class_codes_at_source") or "").split(",")
            by_code = dict(zip(source_codes, names)) if len(source_codes) == len(names) else {}
            for code in codes:
                if code and len(code) == 8 and code.isdigit():
                    titles.setdefault(code, by_code.get(code, ""))
    return sorted((code, "", title) for code, title in titles.items())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--from-gold", action="store_true", help="skip the download, use gold codes only")
    args = parser.parse_args()
    rows: list[tuple[str, str, str]] = []
    source = "gold"
    if not args.from_gold:
        try:
            rows = from_archive()
            source = SOURCE_URL
        except Exception as exc:  # network / format problem -> fallback
            print(f"download failed ({type(exc).__name__}: {exc}); falling back to gold codes", file=sys.stderr)
    if len(rows) < 9000:
        if rows:
            print(f"only {len(rows)} codes parsed from the archive; falling back to gold codes", file=sys.stderr)
        rows = from_gold()
        source = "gold"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["code", "check_digit", "title"])
        writer.writerows(rows)
    print(f"wrote {len(rows)} CPV codes to {OUT} (source: {source})")
    if source == "gold":
        print("WARNING: this is the reduced gold-derived list, not the full CPV 2008 vocabulary.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
