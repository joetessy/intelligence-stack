#!/usr/bin/env python3
"""Compare several evals/results/*.jsonl runs of the same tasks side by side.

score.py reads one run. This reads many and lines them up, which is what a
reasoning_effort sweep needs: same model, same tasks, one column per setting.
Columns are labelled by what the run actually sent -- an effort value, or
"default" when nothing was sent, or "off" for a --no-thinking run.

    ./evals/compare.py evals/results/*-eff-*.jsonl

The sections that earn their keep are EMPTY ANSWERS, which catches the 27B's
runaway loop (reasoned for minutes, returned nothing, finish_reason=length),
and CHANGED VERDICTS, which is the only place a setting's real cost shows up.

A caution the 27B sweep taught: run.py pins temp 0 and seed 1234, so repeats
are near-deterministic -- three reps came back with byte-identical reasoning
lengths. That makes this the right tool for an A/B of one parameter, and the
wrong tool for judging how reliable a single task is. A task that flips here
needs re-testing at the temperature the preset actually uses before you
believe it; one such flip reversed completely at temp 0.7.
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

CATS = ["instruct", "reason", "longctx", "tools", "code"]


def load(p):
    return [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]


def label(rows, path):
    if not rows:
        return Path(path).stem
    r = rows[0]
    if not r["thinking"]:
        return "off"
    return r.get("effort") or "default"


def main():
    paths = sys.argv[1:]
    if not paths:
        sys.exit("give me result files")

    runs = []  # (label, rows)
    for p in paths:
        rows = load(p)
        if rows:
            runs.append((label(rows, p), rows))
    if not runs:
        sys.exit("no rows")

    models = sorted({r["model"] for _, rows in runs for r in rows})
    labels = [l for l, _ in runs]
    print(f"\nmodels: {', '.join(models)}")
    print(f"runs:   {', '.join(labels)}\n")

    # ---- accuracy by category ----
    print("ACCURACY BY CATEGORY  (reasoning_effort across the top)")
    print("  " + "category".ljust(12) + "".join(f"{l:>12}" for l in labels))
    cats_present = [c for c in CATS if any(r["cat"] == c for _, rows in runs for r in rows)]
    for c in cats_present:
        line = "  " + c.ljust(12)
        for _, rows in runs:
            sel = [r for r in rows if r["cat"] == c]
            p = sum(1 for r in sel if r["passed"])
            line += f"{(str(p) + '/' + str(len(sel))) if sel else '-':>12}"
        print(line)
    line = "  " + "TOTAL".ljust(12)
    for _, rows in runs:
        p = sum(1 for r in rows if r["passed"])
        line += f"{f'{p}/{len(rows)}  {100*p/len(rows):.0f}%':>12}"
    print(line)

    # ---- cost ----
    print("\nCOST  (median over short prompts; trunc = finish_reason length)")
    print(
        "  "
        + "effort".ljust(12)
        + f"{'reasoning':>12}{'content':>10}{'out tok':>9}"
        f"{'wall med':>10}{'wall max':>10}{'trunc':>7}{'wall tot':>10}"
    )
    for l, rows in runs:
        short = [r for r in rows if (r["prompt_tokens"] or 0) < 2000]
        rc = [r["reasoning_chars"] for r in short] or [0]
        cc = [r["content_chars"] for r in short] or [0]
        ot = [r["completion_tokens"] for r in short if r["completion_tokens"]] or [0]
        wl = [r["wall_s"] or 0 for r in rows] or [0]
        trunc = sum(1 for r in rows if r["finish_reason"] == "length")
        print(
            "  "
            + l.ljust(12)
            + f"{int(st.median(rc)):10d}ch"
            + f"{int(st.median(cc)):8d}ch"
            + f"{int(st.median(ot)):9d}"
            + f"{st.median(wl):9.1f}s"
            + f"{max(wl):9.1f}s"
            + f"{trunc:7d}"
            + f"{sum(wl)/60:9.1f}m"
        )

    # ---- empty answers: the failure mode that matters ----
    print("\nEMPTY ANSWERS  (reasoned and returned nothing)")
    for l, rows in runs:
        # A tools task answers with tool_calls and no content, which is
        # correct; everything else returning nothing is the failure mode.
        bad = [r for r in rows if r["content_chars"] == 0 and r["cat"] != "tools"]
        if bad:
            for r in bad:
                print(f"  {l:10} {r['task']:22} {r['wall_s']:7.1f}s  "
                      f"rsn={r['reasoning_chars']:6d}ch  {r['finish_reason']}")
        else:
            print(f"  {l:10} (none)")

    # ---- per task ----
    print("\nPER TASK")
    by_task = defaultdict(dict)
    order = []
    for l, rows in runs:
        for r in rows:
            if r["task"] not in order:
                order.append(r["task"])
            by_task[r["task"]][l] = r
    print("  " + "task".ljust(22) + "".join(f"{l:>12}" for l in labels)
          + "   wall / reasoning per setting")
    for t in order:
        line = "  " + t.ljust(22)
        for l in labels:
            r = by_task[t].get(l)
            line += f"{('pass' if r['passed'] else 'FAIL') if r else '-':>12}"
        detail = "  ".join(
            f"{by_task[t][l]['wall_s']:.0f}s/{by_task[t][l]['reasoning_chars']}ch"
            for l in labels if l in by_task[t]
        )
        print(line + "   " + detail)

    # ---- disagreements ----
    print("\nCHANGED VERDICTS  (a setting that flipped a task)")
    any_flip = False
    for t in order:
        got = {l: by_task[t][l]["passed"] for l in labels if l in by_task[t]}
        if len(set(got.values())) > 1:
            any_flip = True
            print(f"  {t:22} " + "  ".join(f"{l}={'pass' if v else 'FAIL'}"
                                           for l, v in got.items()))
            for l in labels:
                r = by_task[t].get(l)
                if r and not r["passed"]:
                    print(f"       {l:8} -> {r['note'][:80]}")
    if not any_flip:
        print("  (none - every setting agreed on every task)")
    print()


if __name__ == "__main__":
    main()
