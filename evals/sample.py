#!/usr/bin/env python3
"""Sample a few named tasks repeatedly at the temperature a preset uses.

    ./evals/sample.py <N> <model> <effort[,effort]> <task_id[,task_id]>
    ./evals/sample.py 5 huihui-qwen4-35b-a3b-abliterated high,low A4_three_words

run.py pins temp 0 and seed 1234 so an A/B of one parameter is clean. The cost
is that a repeat there is near-deterministic -- three reps of the code category
returned byte-identical reasoning lengths -- so a single temp-0 result is not
evidence about how reliable a task is. This script drops the seed and uses
temp 0.7, which is what the Unfiltered presets run at.

That distinction is not academic. A4_three_words failed once at temp 0 on
Qwen4 with effort=low, which read as "low hurts instruction following". At
temp 0.7 over five samples, low scored 5/5 and *high* scored 2/5 -- the
opposite conclusion. Re-test anything that flips in compare.py with this
before acting on it.
"""
import json, sys, time, urllib.request, urllib.error
from pathlib import Path

# resolve from this file, not a hard-coded path, so the script survives a move
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tasks as T  # noqa: E402

BASE = "http://127.0.0.1:9292"
BY_ID = {t["id"]: t for t in T.ALL_TASKS}

if len(sys.argv) < 5:
    sys.exit(
        "usage: sample.py <N> <model> <effort[,effort]> <task_id[,task_id]>\n"
        "  e.g. sample.py 5 huihui-qwen4-35b-a3b-abliterated high,low "
        "A4_three_words\n\n"
        "tasks: " + ", ".join(sorted(BY_ID))
    )

N = int(sys.argv[1])
MODEL = sys.argv[2]
EFFORTS = sys.argv[3].split(",")
TASK_IDS = sys.argv[4].split(",")

unknown = [t for t in TASK_IDS if t not in BY_ID]
if unknown:
    sys.exit(f"unknown task(s): {', '.join(unknown)}\nknown: {', '.join(sorted(BY_ID))}")


def ask(model, prompt, max_tok, effort, tools=None, timeout=900):
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,          # the preset's value, not the harness's
        "max_tokens": max_tok,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": True, "reasoning_effort": effort},
    }
    if tools:
        body["tools"] = tools
    t0 = time.time()
    req = urllib.request.Request(BASE + "/v1/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"content": "", "reasoning": "", "tool_calls": [],
                "finish_reason": f"http_{e.code}", "wall_s": time.time() - t0,
                "err": e.read()[:200].decode("utf-8", "replace")}
    except Exception as e:
        return {"content": "", "reasoning": "", "tool_calls": [],
                "finish_reason": "error", "wall_s": time.time() - t0,
                "err": f"{type(e).__name__}: {e}"}
    ch = (d.get("choices") or [{}])[0]
    m = ch.get("message") or {}
    return {"content": m.get("content") or "", "reasoning": m.get("reasoning_content") or "",
            "tool_calls": m.get("tool_calls") or [], "finish_reason": ch.get("finish_reason"),
            "wall_s": time.time() - t0, "err": None}


print(f"{MODEL}  temp 0.7, no seed, {N} samples per cell\n")
for tid in TASK_IDS:
    t = BY_ID[tid]
    prompt = T.get_prompt(t)
    print(f"  {tid}  (max_tok={t['max_tok']})")
    for eff in EFFORTS:
        res = []
        for i in range(N):
            r = ask(MODEL, prompt, t["max_tok"], eff, tools=t.get("tools"))
            if r["err"]:
                ok, note = False, r["err"][:50]
            else:
                try:
                    ok, note = t["grade"](r)
                except Exception as e:
                    ok, note = False, f"grader {type(e).__name__}"
            res.append((ok, r, note))
        npass = sum(1 for ok, _, _ in res if ok)
        walls = [r["wall_s"] for _, r, _ in res]
        rsn = [len(r["reasoning"]) for _, r, _ in res]
        empty = sum(1 for _, r, _ in res if not r["content"] and not r["tool_calls"])
        print(f"    {eff:7} {npass}/{N} pass   wall {min(walls):5.1f}-{max(walls):6.1f}s   "
              f"reasoning {min(rsn):5d}-{max(rsn):6d}ch   empty answers {empty}")
        for ok, r, note in res:
            if not ok:
                print(f"            FAIL  {r['finish_reason']:8} {r['wall_s']:6.1f}s "
                      f"rsn={len(r['reasoning']):6d}ch  {note[:60]}")
    print()
