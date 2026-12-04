"""Compare rules-only and rules+Claude against the client's gold records, per source.

Uses the engine's own comparison (tender_extractor.evaluate.compare) so the numbers are
comparable with the engine's accuracy reports.

    python scripts/evaluate.py --mode rules --limit 5            # free
    python scripts/evaluate.py --mode both --limit 5 --yes       # calls Claude (costs money)

``--limit`` is per script_name (11 sources). Claude mode refuses to run without ``--yes``
and stops when ``--max-cost`` is reached.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["rules", "claude", "litellm", "both"], default="rules",
                        help="both = rules + the configured AI provider (LLM_PROVIDER)")
    parser.add_argument("--limit", type=int, default=5, help="records per script_name (default 5)")
    parser.add_argument("--source", help="only script_names starting with this")
    parser.add_argument("--max-cost", type=float, default=5.0, help="stop Claude runs at this spend (USD)")
    parser.add_argument("--offline", action="store_true", help="no attachment downloads (cached files only)")
    parser.add_argument("--yes", action="store_true", help="confirm that Claude calls may cost money")
    parser.add_argument("--json", type=Path, help="also write the summary as JSON to this file")
    args = parser.parse_args()

    os.environ.setdefault("DG_LLM_CACHE", "1")
    from tender_extractor.evaluate.compare import accuracy, compare_records, summarise
    from tender_extractor.ingest.dedup import deduplicate

    from app.config import get_config, has_claude_credentials
    from app.engine import gold_dir, load_file, make_settings, seed_download_cache
    from app.extraction.pipeline import process

    cfg = get_config()
    ai_mode = "litellm" if cfg.llm_provider == "litellm" else "claude"
    modes = ["rules", ai_mode] if args.mode == "both" else [args.mode]
    if "claude" in modes and not has_claude_credentials():
        print("No Claude credentials (set ANTHROPIC_API_KEY in backend/.env).", file=sys.stderr)
        return 2
    if "litellm" in modes and not cfg.litellm_extraction_models:
        print("No usable LiteLLM model: " + (cfg.ai_mode_reason or "set LLM_PROVIDER=litellm and LITELLM_MODEL"),
              file=sys.stderr)
        return 2
    if any(m in modes for m in ("claude", "litellm")) and not args.yes:
        print("AI mode calls a model API (paid unless it is a local Ollama model). Re-run with --yes to confirm "
              f"(spend is capped at ${args.max_cost:.2f}).", file=sys.stderr)
        return 2

    records = []
    for path in sorted(gold_dir().glob("*.json")):
        if path.name != "schema.json":
            records.extend(load_file(path))
    records, _ = deduplicate(records)
    per_source = defaultdict(list)
    for record in records:
        name = record.raw.script_name
        if args.source and not name.startswith(args.source):
            continue
        if len(per_source[name]) < args.limit:
            per_source[name].append(record)

    settings = make_settings(offline=args.offline)
    seed_download_cache(settings)
    summary: dict = {}
    for mode in modes:
        spent = 0.0
        print(f"\n=== mode: {mode} ===")
        print(f"{'source':22} {'n':>3} {'valid':>5} {'accuracy':>9} {'review reasons (top)':40} {'cost':>8}")
        for source, group in sorted(per_source.items()):
            results, cost, valid = [], 0.0, 0
            reasons: dict[str, int] = defaultdict(int)
            for loaded in group:
                if mode != "rules" and spent >= args.max_cost:
                    print(f"  cost cap ${args.max_cost:.2f} reached - stopping", file=sys.stderr)
                    break
                outcome = process(loaded.raw, mode, settings=settings)
                results.extend(compare_records(outcome.result.record, loaded.gold))
                cost += outcome.usage.cost_usd
                spent += outcome.usage.cost_usd
                valid += outcome.status == "valid"
                for reason in outcome.result.review_reasons:
                    reasons[reason["reason"]] += 1
            table = summarise(results)
            totals = {"match": 0, "mismatch": 0, "missing": 0, "extra": 0}
            for row in table.values():
                for key in totals:
                    totals[key] += row.get(key, 0)
            acc = accuracy(totals)
            top = ", ".join(f"{k} x{v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])[:2])
            print(f"{source:22} {len(group):>3} {valid:>5} {'' if acc is None else f'{acc:8.1%}':>9} {top[:40]:40} ${cost:7.3f}")
            summary.setdefault(mode, {})[source] = {"records": len(group), "valid": valid, "accuracy": acc,
                                                    "cost_usd": round(cost, 4), "review_reasons": dict(reasons)}
        print(f"total {mode} cost: ${spent:.3f}")
    if args.json:
        args.json.write_text(json.dumps(summary, indent=1), encoding="utf-8")
        print(f"summary written to {args.json}")
    return 0


if __name__ == "__main__":
    started = time.time()
    code = main()
    print(f"({time.time() - started:.0f}s)")
    raise SystemExit(code)
