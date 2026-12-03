#!/usr/bin/env python3
"""Strategy sweep from the command line, same budgets for every strategy.

    python scripts/bench.py --fixtures fx00_d1,fx04_d2 --strategies full_loop,fixed
    python scripts/bench.py --json > bench.json

Every row is oracle-verified inside qacd.lab.benchmark; nothing here self-reports.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qacd import lab  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fixtures", default="",
                    help="comma-separated fixture ids (default: all 20)")
    ap.add_argument("--strategies", default="fixed,single_update,full_loop")
    ap.add_argument("--max-rounds", type=int, default=6)
    ap.add_argument("--probe-budget", type=int, default=18)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", action="store_true", help="emit raw JSON")
    args = ap.parse_args(argv)

    ids = [s.strip() for s in args.fixtures.split(",") if s.strip()] or None
    strategies = tuple(s.strip() for s in args.strategies.split(",") if s.strip())
    t0 = time.time()
    out = lab.benchmark(fixtures=ids, strategies=strategies,
                        max_rounds=args.max_rounds,
                        probe_budget=args.probe_budget, seed=args.seed)
    if args.json:
        print(json.dumps(out, indent=2))
        return 0

    print(f"{'fixture':<10} {'d':>1} {'strategy':<14} {'solved':<6} "
          f"{'rounds':>6} {'probes':>6} {'combos':>8} {'wall_s':>7}  reason")
    print("-" * 78)
    for r in out["rows"]:
        print(f"{r['fixture']:<10} {r['difficulty']:>1} {r['strategy']:<14} "
              f"{str(r['solved']):<6} {r['rounds']:>6} {r['probe_bytes']:>6} "
              f"{r['combos']:>8} {r['wall_s']:>7}  {r['reason']}")
    print("-" * 78)
    for name, s in out["summary"].items():
        print(f"{name:<14} solved {s['solved']}/{s['n']} "
              f"({s['solve_rate']:.0%})  mean probes {s['mean_probe_bytes']:.1f}  "
              f"mean rounds {s['mean_rounds']:.1f}  mean wall {s['mean_wall_s']:.2f}s")
    print(f"\nbudget {out['budget']}  total wall {time.time() - t0:.2f}s")
    print(out["caveat"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
