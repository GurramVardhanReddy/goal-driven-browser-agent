"""Run the task suite.

  python scripts/run_eval.py                       # heuristic policy, clean site, writes a step-by-step trace
  python scripts/run_eval.py --chaos-study         # success vs. server failure rate, recovery on and off
  LLM_MODEL=... LLM_API_KEY=... python scripts/run_eval.py --policy llm
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from webagent.policies import HeuristicPolicy, LLMPolicy  # noqa: E402
from webagent.runner import run_suite, write_trace_html  # noqa: E402


def summarise(rows):
    n = len(rows)
    ok = sum(r["success"] for r in rows)
    return {"tasks": n, "passed": ok, "success_rate": round(100 * ok / n, 1),
            "mean_steps": round(sum(r["steps"] for r in rows) / n, 1),
            "mean_seconds": round(sum(r["seconds"] for r in rows) / n, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=["heuristic", "llm"], default="heuristic")
    ap.add_argument("--chaos-study", action="store_true")
    ap.add_argument("--seeds", type=int, default=3)
    a = ap.parse_args()
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)

    def make(recovery=True):
        return (lambda: HeuristicPolicy(recovery=recovery)) if a.policy == "heuristic" else (lambda: LLMPolicy())

    if not a.chaos_study:
        tdir = out / "trace"
        rows = run_suite(make(), trace_dir=tdir)
        write_trace_html(rows, tdir / "index.html", f"Browser agent trace ({a.policy} policy)")
        s = summarise(rows)
        (out / f"eval_{a.policy}.json").write_text(json.dumps({"summary": s, "runs": rows}, indent=1, default=str))
        for r in rows:
            print(f"{'PASS' if r['success'] else 'FAIL'}  {r['task']:<16} {r['status']:<16} steps={r['steps']:<3} answer={r['answer']!r}  {r['reason'][:70]}")
        print(s)
        return
    results = []
    for chaos in (0.0, 0.15, 0.3):
        for recovery in (True, False):
            for seed in range(a.seeds):
                rows = run_suite(make(recovery), chaos=chaos, seed=seed, recovery=recovery)
                for r in rows:
                    r.pop("trace")
                results += rows
            sub = [r for r in results if r["chaos"] == chaos and r["recovery"] == recovery]
            print(f"chaos={chaos:<5} recovery={recovery!s:<5} {summarise(sub)}", flush=True)
    table = []
    for chaos in (0.0, 0.15, 0.3):
        for recovery in (True, False):
            sub = [r for r in results if r["chaos"] == chaos and r["recovery"] == recovery]
            table.append({"chaos": chaos, "recovery": recovery, **summarise(sub),
                          "reloads": sum(r["recoveries"]["reloads"] for r in sub)})
    (out / f"chaos_study_{a.policy}.json").write_text(json.dumps({"seeds": a.seeds, "table": table, "runs": results}, indent=1, default=str))


if __name__ == "__main__":
    main()
