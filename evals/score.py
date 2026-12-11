#!/usr/bin/env python3
"""Turn an evals/results/*.jsonl run into readable tables.

    ./evals/score.py evals/results/<file>.jsonl
    ./evals/score.py            # newest file in evals/results/
"""

import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"
CATS = ["instruct", "reason", "longctx", "tools", "code"]


def load(p):
    return [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]


def pct(n, d):
    return "  -  " if not d else f"{100 * n / d:4.0f}%"


def main():
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
    else:
        files = sorted(RESULTS.glob("*.jsonl"))
        if not files:
            sys.exit("no result files")
        path = files[-1]
    rows = load(path)
    if not rows:
        sys.exit("empty result file")

    models = []
    for r in rows:
        if r["model"] not in models:
            models.append(r["model"])

    print(f"\n{path.name}   thinking={rows[0]['thinking']}   {len(rows)} calls\n")

    # ---- per category ----
    w = max(len(m) for m in models) + 2
    print("SCORES BY CATEGORY")
    print("  " + "model".ljust(w) + "".join(f"{c:>10}" for c in CATS) + f"{'TOTAL':>10}")
    for m in models:
        line = "  " + m.ljust(w)
        tp = td = 0
        for c in CATS:
            sel = [r for r in rows if r["model"] == m and r["cat"] == c]
            p = sum(1 for r in sel if r["passed"])
            tp += p
            td += len(sel)
            line += f"{pct(p, len(sel)):>10}"
        line += f"{pct(tp, td):>10}  ({tp}/{td})"
        print(line)

    # ---- per task, side by side ----
    print("\nPER TASK")
    by_task = defaultdict(dict)
    order = []
    for r in rows:
        if r["task"] not in order:
            order.append(r["task"])
        by_task[r["task"]].setdefault(r["model"], []).append(r)
    print("  " + "task".ljust(24) + "".join(m[:16].rjust(18) for m in models))
    for t in order:
        line = "  " + t.ljust(24)
        for m in models:
            got = by_task[t].get(m, [])
            if not got:
                line += "".rjust(18)
                continue
            p = sum(1 for r in got if r["passed"])
            if len(got) == 1:
                line += ("pass" if p else "FAIL").rjust(18)
            else:
                line += f"{p}/{len(got)}".rjust(18)
        print(line)

    # ---- notes for anything that failed ----
    print("\nFAILURES")
    any_fail = False
    for t in order:
        for m in models:
            for r in by_task[t].get(m, []):
                if not r["passed"]:
                    any_fail = True
                    print(f"  {m:28s} {t:24s} {r['note'][:70]}")
    if not any_fail:
        print("  (none)")

    # ---- speed and verbosity ----
    print("\nSPEED AND VERBOSITY  (short tasks = prompt under 2k tokens)")
    hdr = (
        "  "
        + "model".ljust(w)
        + f"{'tok/s':>9}{'out tok':>10}{'reasoning':>11}{'content':>9}"
        f"{'trunc':>7}{'wall tot':>10}"
    )
    print(hdr)
    for m in models:
        sel = [r for r in rows if r["model"] == m]
        short = [r for r in sel if (r["prompt_tokens"] or 0) < 2000]
        ts = [r["tok_s"] for r in short if r["tok_s"]]
        ot = [r["completion_tokens"] for r in short if r["completion_tokens"]]
        rc = [r["reasoning_chars"] for r in short]
        cc = [r["content_chars"] for r in short]
        trunc = sum(1 for r in sel if r["finish_reason"] == "length")
        wall = sum(r["wall_s"] or 0 for r in sel)
        print(
            "  "
            + m.ljust(w)
            + f"{st.median(ts) if ts else 0:9.1f}"
            + f"{int(st.median(ot)) if ot else 0:10d}"
            + f"{int(st.median(rc)) if rc else 0:10d}ch"
            + f"{int(st.median(cc)) if cc else 0:8d}ch"
            + f"{trunc:7d}"
            + f"{wall / 60:9.1f}m"
        )

    # ---- long context detail ----
    lc = [r for r in rows if r["cat"] == "longctx"]
    if lc:
        print("\nLONG CONTEXT DETAIL")
        print(
            "  "
            + "model".ljust(w)
            + "task".ljust(24)
            + f"{'in tok':>8}{'wall':>8}{'prefill tok/s':>15}  result"
        )
        for m in models:
            for r in [x for x in lc if x["model"] == m]:
                it = r["prompt_tokens"] or 0
                # Prefer llama.cpp's own rate. Fall back to wall-clock, and
                # mark it when the prompt came mostly from a slot's cache --
                # that is a cache measurement, not a prefill measurement.
                pf = r.get("prefill_tok_s") or (it / r["wall_s"] if r["wall_s"] else 0)
                cached = r.get("cached") or 0
                flag = " CACHED" if cached > 0.5 * it else ""
                print(
                    "  "
                    + m.ljust(w)
                    + r["task"].ljust(24)
                    + f"{it:8d}{r['wall_s']:7.1f}s{pf:15.0f}{flag:8s}  "
                    + ("pass" if r["passed"] else "FAIL -> " + r["note"][:40])
                )
    print()


if __name__ == "__main__":
    main()
