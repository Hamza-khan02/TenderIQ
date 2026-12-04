"""Can each portal and official feed be reached from this machine, and is it blocking bots?

    python scripts/check_sources.py

Uses DG_SOURCE_PROXIES (in-country proxy per host) when configured. Diagnosis only: it reports
CAPTCHA, JavaScript bot challenges, firewalls, geo-blocks, timeouts - it never bypasses them.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from app.acquisition.health import check_all
    print(f"{'source':40} {'HTTP':>5} {'verdict':14} {'latency':>8}  detail")
    for r in check_all():
        latency = f"{r['latency_ms']}ms" if r["latency_ms"] is not None else "-"
        proxy = " (via proxy)" if r["via_proxy"] else ""
        print(f"{r['name'][:40]:40} {str(r['status_code'] or '-'):>5} {r['verdict']:14} {latency:>8}  {r['detail'][:70]}{proxy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
