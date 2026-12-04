"""The orchestrator must reproduce the engine exactly in rules-only mode.

Default: 4 records per script_name (fast). Set DG_FULL_PARITY=1 to check all 630 gold
records (about 15 minutes; last full run: 630/630 identical, 629 schema-valid).
"""
import json
import os
from collections import defaultdict

import pytest

from tender_extractor.attachments.downloader import Fetcher
from tender_extractor.pipeline import process_record

from app.extraction.pipeline import process

pytestmark = pytest.mark.gold


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _selection(records):
    if os.environ.get("DG_FULL_PARITY") == "1":
        return records
    per_script = defaultdict(list)
    for record in records:
        if len(per_script[record.raw.script_name]) < 4:
            per_script[record.raw.script_name].append(record)
    return [r for group in per_script.values() for r in group]


def test_rules_only_output_identical_to_engine(gold_records, offline_settings):
    selected = _selection(gold_records)
    fetcher = Fetcher(offline_settings)
    mismatches = []
    valid = 0
    try:
        for loaded in selected:
            engine = process_record(loaded.raw, offline_settings, None, fetcher)
            ours = process(loaded.raw, "rules", settings=offline_settings, fetcher=fetcher, documents=False).result
            if _dump(engine.output()) != _dump(ours.output()) or engine.status != ours.status:
                mismatches.append(loaded.raw.ref)
            valid += not ours.schema_errors
    finally:
        fetcher.close()
    assert not mismatches, f"{len(mismatches)} records differ from the engine, e.g. {mismatches[:5]}"
    print(f"\n{len(selected)} gold records identical to the engine; schema-valid: {valid}")
