#!/usr/bin/env python3
"""Run the eval suite against models served by llama-swap on :9292.

Every task is graded by code (see tasks.py), so a run is reproducible and no
third model's judgement enters the score. Tasks are grouped by model so each
model loads once instead of once per task -- llama-swap would otherwise pay the
load cost on every call.

    ./evals/run.py                              # both base Qwens, all tasks
    ./evals/run.py --models qwen4-35b-a3b       # one model
    ./evals/run.py --cats reason,code           # a subset
    ./evals/run.py --no-thinking                # no reasoning at all
    ./evals/run.py --reasoning-effort low       # cap the reasoning instead
    ./evals/run.py --repeat 2                   # stability check

Thinking is ON by default, which matches the Unfiltered presets. Note that
"on" is not one setting: the Qwen templates resolve reasoning_effort to
'xhigh' when nothing asks for less, so a plain thinking-on run is a MAXIMUM
effort run. --reasoning-effort is how you measure the cheaper rungs.

Results land in evals/results/<timestamp>.jsonl; score.py turns them into a
table.
"""

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tasks as T  # noqa: E402

BASE = "http://127.0.0.1:9292"
DEFAULT_MODELS = ["qwen4-35b-a3b", "qwen3.8-27b"]
RESULTS = Path(__file__).resolve().parent / "results"


def _page_counters():
    """Cumulative swapin/swapout page counts.

    Sampled around every call so a task that ran while the host was paging is
    visible in the record instead of silently inflating wall_s. This is the
    same check bench-specdec.py gates on: what corrupts timing is the paging
    RATE, not how much swap file is occupied (macOS never returns that).
    """
    out = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    si = int(re.search(r"Swapins:\s+(\d+)", out).group(1))
    so = int(re.search(r"Swapouts:\s+(\d+)", out).group(1))
    return si, so


SWAP_RATE_LIMIT = 50  # pages/sec; above this a sample is marked dirty


def _paging(pg0, wall):
    """Paging rates observed across one call, plus a dirty flag."""
    si, so = _page_counters()
    w = max(wall, 0.001)
    si_r = (si - pg0[0]) / w
    so_r = (so - pg0[1]) / w
    return {
        "swapin_rate": round(si_r, 1),
        "swapout_rate": round(so_r, 1),
        "dirty": max(si_r, so_r) > SWAP_RATE_LIMIT,
    }


def post(path, payload, timeout):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def ask(model, prompt, max_tok, tools=None, thinking=True, effort=None, timeout=900):
    """One completion. Returns the resp dict graders expect, plus telemetry."""
    ctk = {"enable_thinking": bool(thinking)}
    # Only send it when asked for: an unsupported value makes the template
    # raise, which llama.cpp returns as HTTP 500 before generating anything.
    # The supported set differs per template (the 27B takes xhigh/medium/low,
    # Qwen4 takes xhigh/high/low), so there is no value safe to send always.
    if effort:
        ctk["reasoning_effort"] = effort
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "top_p": 1,
        "seed": 1234,
        "max_tokens": max_tok,
        "stream": False,
        "chat_template_kwargs": ctk,
    }
    if tools:
        body["tools"] = tools
    pg0 = _page_counters()
    t0 = time.time()
    try:
        d = post("/v1/chat/completions", body, timeout)
    except urllib.error.HTTPError as e:
        return {
            "content": "",
            "reasoning": "",
            "tool_calls": [],
            "finish_reason": f"http_{e.code}",
            "error": (e.read()[:400].decode("utf-8", "replace")),
            "wall_s": round(time.time() - t0, 2),
            "prompt_tokens": None,
            "completion_tokens": None,
            **_paging(pg0, time.time() - t0),
        }
    except Exception as e:
        return {
            "content": "",
            "reasoning": "",
            "tool_calls": [],
            "finish_reason": "error",
            "error": f"{type(e).__name__}: {e}",
            "wall_s": round(time.time() - t0, 2),
            "prompt_tokens": None,
            "completion_tokens": None,
            **_paging(pg0, time.time() - t0),
        }
    wall = time.time() - t0
    ch = (d.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    usage = d.get("usage") or {}
    ct = usage.get("completion_tokens")
    # llama.cpp reports how much of the prompt it actually prefilled versus
    # reused from a slot's cache. Without this a cache hit looks like a very
    # fast prefill, which is how the first version of this suite reported
    # 20,000 tok/s on a 16K prompt.
    tm = d.get("timings") or {}
    return {
        "content": msg.get("content") or "",
        "reasoning": msg.get("reasoning_content") or "",
        "tool_calls": msg.get("tool_calls") or [],
        "finish_reason": ch.get("finish_reason"),
        "error": None,
        "wall_s": round(wall, 2),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": ct,
        "tok_s": round(ct / wall, 1) if ct and wall > 0 else None,
        "prefilled": tm.get("prompt_n"),
        "cached": tm.get("cache_n"),
        "prefill_tok_s": (
            round(tm["prompt_per_second"], 1) if tm.get("prompt_per_second") else None
        ),
        **_paging(pg0, wall),
    }


def main():
    # A full run takes tens of minutes; line-buffer so progress is visible
    # when stdout is a file or a pipe rather than a terminal.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(DEFAULT_MODELS))
    ap.add_argument("--cats", default=",".join(T.CATEGORIES))
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--no-thinking", action="store_true")
    ap.add_argument(
        "--reasoning-effort",
        default=None,
        choices=["xhigh", "high", "medium", "low"],
        help="unset = the template's default, which is xhigh on both Qwens. "
        "The 27B takes xhigh/medium/low; Qwen4 takes xhigh/high/low. Sending "
        "a value its template does not know is HTTP 500, not a fallback.",
    )
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    cats = [c.strip() for c in args.cats.split(",") if c.strip()]
    todo = [t for t in T.ALL_TASKS if t["cat"] in cats]
    thinking = not args.no_thinking
    effort = args.reasoning_effort
    if effort and not thinking:
        sys.exit("--reasoning-effort does nothing with --no-thinking")

    if not todo:
        sys.exit(f"no tasks match {cats}")

    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}{'-' + args.tag if args.tag else ''}.jsonl"
    out = RESULTS / name

    # Prompts are built once and reused across models, so both models see
    # byte-identical input (the long-context filler is generated, not fixed).
    prompts = {t["id"]: T.get_prompt(t) for t in todo}

    total = len(models) * len(todo) * args.repeat
    print(f"{len(todo)} tasks x {len(models)} models x {args.repeat} = {total} calls")
    eff = effort or "(template default: xhigh)"
    print(f"thinking: {'on' if thinking else 'off'}   effort: {eff}")
    print(f"  ->  {out}\n")

    fh = out.open("w")
    done = 0
    for model in models:
        print(f"=== {model} " + "=" * (56 - len(model)))
        t0 = time.time()
        w = ask(model, "Reply with the single word: ready", 16, thinking=False, timeout=600)
        print(f"  warmup/load {time.time() - t0:5.1f}s  ({w['finish_reason']})")
        if w.get("error"):
            print(f"  !! warmup failed: {w['error'][:200]}")

        for rep in range(args.repeat):
            for t in todo:
                done += 1
                r = ask(
                    model,
                    prompts[t["id"]],
                    t["max_tok"],
                    tools=t.get("tools"),
                    thinking=thinking,
                    effort=effort,
                )
                if r.get("error"):
                    ok, note = False, f"ERROR {r['error'][:70]}"
                else:
                    try:
                        ok, note = t["grade"](r)
                    except Exception as e:
                        ok, note = False, f"grader raised {type(e).__name__}: {e}"
                mark = "PASS" if ok else "FAIL"
                print(
                    f"  [{done:3d}/{total}] {mark} {t['id']:22s} "
                    f"{r['wall_s']:6.1f}s  in={r['prompt_tokens'] or 0:6d} "
                    f"out={r['completion_tokens'] or 0:5d} "
                    f"rsn={len(r['reasoning']):5d}ch  {note[:58]}"
                    + (
                        f"  [PAGING {r['swapin_rate']:.0f}/{r['swapout_rate']:.0f}/s]"
                        if r.get("dirty")
                        else ""
                    )
                )
                fh.write(
                    json.dumps(
                        {
                            "model": model,
                            "rep": rep,
                            "task": t["id"],
                            "cat": t["cat"],
                            "thinking": thinking,
                            # what went on the wire; null means nothing was
                            # sent, so the template picked (xhigh on the Qwens)
                            "effort": effort,
                            "passed": bool(ok),
                            "note": note,
                            "wall_s": r["wall_s"],
                            "tok_s": r.get("tok_s"),
                            "prompt_tokens": r["prompt_tokens"],
                            "completion_tokens": r["completion_tokens"],
                            "prefilled": r.get("prefilled"),
                            "cached": r.get("cached"),
                            "prefill_tok_s": r.get("prefill_tok_s"),
                            # Timing taken while the host was paging is noise.
                            # Recorded per call so a comparison between two
                            # runs can drop contaminated tasks instead of
                            # attributing the slowdown to whatever changed.
                            "swapin_rate": r.get("swapin_rate"),
                            "swapout_rate": r.get("swapout_rate"),
                            "dirty": r.get("dirty"),
                            "reasoning_chars": len(r["reasoning"]),
                            "content_chars": len(r["content"]),
                            "finish_reason": r["finish_reason"],
                            "content": r["content"][:4000],
                            "reasoning_head": r["reasoning"][:600],
                        }
                    )
                    + "\n"
                )
                fh.flush()
        print()
    fh.close()
    print(f"wrote {out}")
    print(f"score with:  ./evals/score.py {out}")


if __name__ == "__main__":
    main()
