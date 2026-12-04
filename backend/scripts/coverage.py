"""Which tenders did the scraper miss? Compare a scraper JSON file with the official feed.

    python scripts/coverage.py --family gb_findtenserv --from 2026-01-26 --to 2026-01-26 \
        --scraped path/to/gb_findtenserv_ca_2026-01-27.json --kinds ca --csv missing.csv

Families with an official feed: eu_tedeuropa (TED API), gb_findtenserv (Find a Tender OCDS).
Without --scraped it prints how many notices the feed lists (the expected daily volume).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--family", required=True, choices=["eu_tedeuropa", "gb_findtenserv"])
    parser.add_argument("--from", dest="day_from", required=True, type=date.fromisoformat)
    parser.add_argument("--to", dest="day_to", required=True, type=date.fromisoformat)
    parser.add_argument("--scraped", type=Path, nargs="*", help="scraper JSON file(s)")
    parser.add_argument("--kinds", default="spn,ca,amd", help="comma list of spn, ca, amd (default all three)")
    parser.add_argument("--csv", type=Path, help="write the missing notices to this CSV file")
    args = parser.parse_args()

    from app.coverage.reconcile import missing_csv, reconcile
    records = None
    if args.scraped:
        records = []
        for path in args.scraped:
            data = json.loads(path.read_text(encoding="utf-8"))
            records.extend(data if isinstance(data, list) else data.get("records", [data]))
    report = reconcile(args.family, args.day_from, args.day_to, records, set(args.kinds.split(",")))
    print(f"official feed: {report['official_total']} notices {report['official_by_kind']}")
    print(f"in scope ({','.join(report['kinds'])}): {report['official_in_scope']}")
    if records is not None:
        print(f"scraped: {report['scraped']}  matched: {report['matched']}  missing: {report['missing_count']}  "
              f"coverage: {report['coverage']:.1%}" if report["coverage"] is not None else "")
        for notice in report["missing"][:20]:
            print(f"  MISSING {notice['id']} [{notice['kind']}] {notice['published']} {notice['url']}  {notice['title'][:70]}")
        if report["missing_count"] > 20:
            print(f"  ... {report['missing_count'] - 20} more")
    if args.csv:
        args.csv.write_text(missing_csv(report), encoding="utf-8")
        print(f"missing list written to {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
