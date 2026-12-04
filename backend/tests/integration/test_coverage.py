"""Coverage reconciliation: logic offline, plus real official-feed checks (DG_NETWORK_TESTS=1)."""
import json
import os
from datetime import date

import pytest

from app.coverage.official import OfficialNotice, ted_url
from app.coverage.reconcile import missing_csv, notice_id, reconcile
from app.engine import gold_dir


def test_ids_and_reconcile_logic():
    assert notice_id("eu_tedeuropa", "https://ted.europa.eu/en/notice/-/detail/00057562-2026") == "57562-2026"
    assert notice_id("gb_findtenserv", "https://www.find-tender.service.gov.uk/Notice/006864-2026?origin=x") == "006864-2026"
    assert ted_url("57212-2026") == "https://ted.europa.eu/en/notice/-/detail/00057212-2026"
    official = [OfficialNotice("gb_findtenserv", i, f"https://x/{i}", k, "t", "2026-01-26") for i, k in
                [("000001-2026", "ca"), ("000002-2026", "ca"), ("000003-2026", "spn"), ("000004-2026", "planning")]]
    scraped = [{"notice_url": "https://www.find-tender.service.gov.uk/Notice/000001-2026", "script_name": "gb_findtenserv_ca"},
               {"notice_url": "https://www.find-tender.service.gov.uk/Notice/000009-2026", "script_name": "gb_findtenserv_ca"}]
    report = reconcile("gb_findtenserv", date(2026, 1, 26), date(2026, 1, 26), scraped, {"ca"}, official=official)
    assert report["official_in_scope"] == 2 and report["matched"] == 1 and report["coverage"] == 0.5
    assert [m["id"] for m in report["missing"]] == ["000002-2026"]
    assert report["extra_not_in_feed"] == ["000009-2026"]
    assert missing_csv(report).splitlines()[1].startswith("gb_findtenserv,000002-2026,ca")


network = pytest.mark.skipif(os.environ.get("DG_NETWORK_TESTS") != "1", reason="set DG_NETWORK_TESTS=1 to call official feeds")


@network
@pytest.mark.gold
def test_find_a_tender_real_feed_against_gold_scrape():
    gb = json.loads(next(gold_dir().glob("gb_findtenserv_ca*.json")).read_text(encoding="utf-8"))
    report = reconcile("gb_findtenserv", date(2026, 1, 26), date(2026, 1, 26), gb, {"ca"})
    assert report["official_in_scope"] >= 280 and report["coverage"] >= 0.9
    print(f"\nFTS 2026-01-26 awards: official {report['official_in_scope']}, scraped {report['scraped']}, "
          f"matched {report['matched']}, missing {report['missing_count']}: {[m['id'] for m in report['missing']]}")


@network
@pytest.mark.gold
def test_ted_real_feed_against_gold_scrape():
    ted = json.loads(next(gold_dir().glob("eu_tedeuropa_2026*.json")).read_text(encoding="utf-8"))
    report = reconcile("eu_tedeuropa", date(2026, 1, 27), date(2026, 1, 27), ted)
    assert report["official_total"] > 3000 and report["matched"] == report["scraped"]
    print(f"\nTED 2026-01-27: official {report['official_total']}, scraped {report['scraped']}, matched {report['matched']}")
