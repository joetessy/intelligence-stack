#!/usr/bin/env python3
"""bench-specdec.py — is --spec-type ngram-mod still worth it on this build?

WHY THIS EXISTS
    llama-swap/config.yaml turns ngram-mod on for five models on the strength of
    one measurement: qwen3-coder-30b-a3b going 88.9 -> 308 tok/s on a
    rename-a-symbol task, 91% of drafts accepted. That was taken on b10360,
    which no longer exists on this machine -- brew's llama.cpp died when the
    shared ggml formula moved, and the stack now runs a self-contained build.
    The config has carried a "THESE NUMBERS ARE STALE" banner ever since. This
    settles it, and is re-runnable at the next build bump.

WHAT IT MEASURES
    Decode tok/s with ngram-mod on against off, on two prompt shapes:

      edit   a real source file plus "rename this symbol, return the whole
             file". The answer is ~95% a copy of the prompt, which is the case
             ngram-mod exists for -- it drafts from n-grams already in the
             context, so a near-copy is nearly free.
      prose  a question whose answer shares almost nothing with the prompt.
             This is the control. ngram-mod should do nothing here, and if it
             shows a large win something is wrong with the test.

    ngram-mod is a launch flag, so each setting needs its own server. Rounds
    alternate on/off and repeat, so thermal and memory drift land on both
    settings rather than on whichever ran last -- the same discipline
    bench-engines.py uses, and for the same reason.

ON THE IDLE GATE
    bench-engines.py refuses to run with any swap in use. That gate is too
    strict, and it is why these numbers went unmeasured for three weeks: macOS
    does not return swap after it is allocated, so a machine that paged once
    stays "dirty" until it reboots. What corrupts timing is ACTIVE paging, not
    swap-file occupancy. This checks the swapin/swapout RATE instead, which is
    the thing that actually matters, and reports occupancy for the record.

USAGE
    ./bench-specdec.py                          # coder, 3 rounds, both shapes
    ./bench-specdec.py --rounds 5
    ./bench-specdec.py --model qwen3.8-27b      # the other claim in the header
    ./bench-specdec.py --shapes edit            # skip the control
"""

import argparse
import json
import re
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path.home()
LLAMA = HOME / "opt/llama.cpp-b13171/llama-b13171/llama-server"
MODELS = HOME / "models"
PORT = 9411  # deliberately not 9292 and not any llama-swap child port
SWAP_RATE_LIMIT = 50  # pages/sec of swapin or swapout; above this, abort

# Flags copied from the server-chat macro in llama-swap/config.yaml. If that
# macro changes, change these too or the numbers describe a different server.
BASE_FLAGS = [
    "--host", "127.0.0.1",
    "--flash-attn", "on",
    "--cache-type-k", "q8_0",
    "--cache-type-v", "q8_0",
    "--jinja",
    "-ngl", "auto",
    "-np", "1",  # --ctx-size is the TOTAL across slots; >1 would truncate
]


def log(*a):
    print(*a, flush=True)


def _page_counters():
    out = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    si = int(re.search(r"Swapins:\s+(\d+)", out).group(1))
    so = int(re.search(r"Swapouts:\s+(\d+)", out).group(1))
    return si, so


def free_gb():
    out = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    ps = int(re.search(r"page size of (\d+)", out).group(1))
    free = int(re.search(r"Pages free:\s+(\d+)", out).group(1))
    spec = int(re.search(r"Pages speculative:\s+(\d+)", out).group(1))
    inact = int(re.search(r"Pages inactive:\s+(\d+)", out).group(1))
    # inactive pages are reclaimable without paging, so they count as available
    return (free + spec + inact) * ps / 1073741824


def swap_rate():
    """pages/sec of swapin and swapout, sampled over 3 s."""
    a = _page_counters()
    time.sleep(3)
    b = _page_counters()
    return (b[0] - a[0]) / 3.0, (b[1] - a[1]) / 3.0


def settle(need_gb, timeout=120):
    """Wait for the host to give memory back between model loads.

    Terminating a server does not make macOS reclaim its 18 GB immediately, and
    starting the next load on top of the previous mapping is how a run ends up
    thrashing. Cheap insurance: wait until enough is actually available.
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        avail = free_gb()
        if avail >= need_gb:
            return avail, time.time() - t0
        time.sleep(3)
    return free_gb(), time.time() - t0


def swap_used_mb():
    out = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True).stdout
    m = re.search(r"used\s*=\s*([\d.]+)M", out)
    return float(m.group(1)) if m else 0.0


def port_busy(port):
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def preflight(allow_paging):
    problems = []
    if not LLAMA.exists():
        problems.append(f"no llama-server at {LLAMA}")
    if port_busy(PORT):
        problems.append(f"port {PORT} is busy; a stale server there would be "
                        "measured instead of a fresh one")
    if subprocess.run(["pgrep", "-f", f"llama-server.*--port {PORT}"],
                      capture_output=True).returncode == 0:
        problems.append(f"a llama-server is already bound to {PORT}")
    si, so = swap_rate()
    if (si > SWAP_RATE_LIMIT or so > SWAP_RATE_LIMIT) and not allow_paging:
        problems.append(
            f"actively paging ({si:.0f} swapin/s, {so:.0f} swapout/s, limit "
            f"{SWAP_RATE_LIMIT}). Timing taken while paging is noise -- close "
            "memory hogs and retry. --allow-paging overrides.")
    if problems:
        for p in problems:
            log(f"  !! {p}")
        sys.exit("preflight failed")
    log(f"preflight ok: paging {si:.0f}/{so:.0f} pages/s, "
        f"{swap_used_mb():.0f} MB swap occupied (occupancy is not the gate)")


def drain_llama_swap():
    try:
        urllib.request.urlopen("http://127.0.0.1:9292/unload", timeout=10).read()
        log("drained llama-swap so its models do not compete for memory")
        time.sleep(2)
    except Exception:
        log("llama-swap not reachable; nothing to drain")


def start_server(gguf, ctx, spec, log_path, spec_args=None):
    cmd = [str(LLAMA), "--port", str(PORT), *BASE_FLAGS,
           "--ctx-size", str(ctx), "-m", str(gguf)]
    if spec:
        cmd += spec_args or ["--spec-type", "ngram-mod"]
    fh = open(log_path, "w")
    proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT)
    t0 = time.time()
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            fh.close()
            tail = Path(log_path).read_text()[-600:]
            sys.exit(f"server exited during load (spec={spec}):\n{tail}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                if json.loads(r.read()).get("status") == "ok":
                    return proc, fh, time.time() - t0
        except Exception:
            time.sleep(1)
    proc.kill(); fh.close()
    sys.exit("server never became healthy")


def stop_server(proc, fh):
    proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    fh.close()
    time.sleep(1)


def complete(prompt, max_tok):
    body = {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0, "top_p": 1, "seed": 1234,
        "max_tokens": max_tok, "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    # Page counters around the call. Checking paging only at startup is not
    # enough and that mistake cost a whole run: the preflight passed at 0
    # pages/s on an idle machine, then loading an 18 GB model six times drove
    # the host into thrashing and the 27B reported 0.3 tok/s decode with 1
    # tok/s prefill. The control prompt coming back at 0.1 tok/s is what gave
    # it away. A sample is only trustworthy if the machine was not paging
    # WHILE it was taken.
    pg0 = _page_counters()
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.loads(r.read())
    wall = time.time() - t0
    pg1 = _page_counters()
    span = max(wall, 0.001)
    paging = ((pg1[0] - pg0[0]) / span, (pg1[1] - pg0[1]) / span)
    tm = d.get("timings") or {}
    u = d.get("usage") or {}
    msg = (d.get("choices") or [{}])[0].get("message") or {}
    return {
        "wall": wall,
        "content": msg.get("content") or "",
        "prompt_n": tm.get("prompt_n"),
        "predicted_n": tm.get("predicted_n") or u.get("completion_tokens"),
        "decode_tps": tm.get("predicted_per_second"),
        "prefill_tps": tm.get("prompt_per_second"),
        "draft_n": tm.get("draft_n"),
        "draft_accepted": tm.get("draft_n_accepted"),
        "timing_keys": sorted(tm),
        "swapin_rate": paging[0],
        "swapout_rate": paging[1],
        "dirty": max(paging) > SWAP_RATE_LIMIT,
    }


# ---------------------------------------------------------------- prompts
def edit_prompt():
    """A real file from this repo plus a rename. The answer is ~a copy of the
    input, which is exactly the shape ngram-mod is supposed to win on. Using a
    real file matters: synthetic filler that repeats itself is near-best-case
    for n-gram drafting and is how the original 2026-11 run inflated this."""
    src = Path(__file__).resolve().parent / "evals" / "tasks.py"
    text = src.read_text()
    # keep it comfortably inside a 32K window after templating
    text = "\n".join(text.splitlines()[:260])
    return (
        "Rename the function `get_prompt` to `build_prompt` everywhere it "
        "appears in this file, including call sites and any docstring that "
        "mentions it. Change nothing else. Return the complete file in one "
        "python code block, no commentary.\n\n```python\n" + text + "\n```"
    )


def prose_prompt():
    return (
        "Explain, in about 300 words and without any code, why speculative "
        "decoding helps more on memory-bandwidth-bound hardware than on "
        "compute-bound hardware. Write continuous prose."
    )


SHAPES = {
    "edit": (edit_prompt, 6000),
    "prose": (prose_prompt, 600),
}


def cell(vals):
    vals = [v for v in vals if v]
    if not vals:
        return "     -      "
    if len(vals) == 1:
        return f"{vals[0]:11.1f} "
    return f"{min(vals):5.1f}/{statistics.median(vals):5.1f}/{max(vals):5.1f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3-coder-30b-a3b")
    ap.add_argument("--ctx", type=int, default=32768)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--shapes", default="edit,prose")
    ap.add_argument("--allow-paging", action="store_true")
    ap.add_argument("--keep-logs", action="store_true")
    # Anything other than ngram-mod needs a head on disk. b13171 REMOVED
    # --draft-n / --draft-max, so the flags the config's 2026-09 MTP test used
    # no longer parse; these map onto the current names.
    ap.add_argument("--spec-type", default="ngram-mod",
                    help="spec-type to test against off (default ngram-mod)")
    ap.add_argument("--draft-model", default=None,
                    help="GGUF for a draft-* spec type, e.g. the MTP head")
    ap.add_argument("--spec-n-max", type=int, default=None,
                    help="--spec-draft-n-max (llama.cpp default 3)")
    ap.add_argument("--spec-p-min", type=float, default=None,
                    help="--spec-draft-p-min (llama.cpp default 0.00)")
    args = ap.parse_args()

    gguf = MODELS / f"{args.model}.gguf"
    if not gguf.exists():
        sys.exit(f"no GGUF at {gguf}")

    # --spec-type is a comma-separated LIST; ngram-mod,draft-mtp runs both, so
    # the draft-model check has to look at the components, not the whole string
    parts = [p.strip() for p in args.spec_type.split(",") if p.strip()]
    spec_args = ["--spec-type", args.spec_type]
    if any(p.startswith("draft-") for p in parts):
        if not args.draft_model:
            sys.exit(f"--spec-type {args.spec_type} needs --draft-model")
        dm = Path(args.draft_model).expanduser()
        if not dm.exists():
            sys.exit(f"no draft model at {dm}")
        spec_args += ["--spec-draft-model", str(dm)]
    elif args.draft_model:
        sys.exit(f"--spec-type {args.spec_type} takes no draft model")
    if args.spec_n_max is not None:
        spec_args += ["--spec-draft-n-max", str(args.spec_n_max)]
    if args.spec_p_min is not None:
        spec_args += ["--spec-draft-p-min", str(args.spec_p_min)]
    shapes = [s.strip() for s in args.shapes.split(",") if s.strip() in SHAPES]
    if not shapes:
        sys.exit(f"no known shapes in {args.shapes!r}; known: {', '.join(SHAPES)}")

    label = args.spec_type
    log(f"\nbench-specdec: {args.model}  ctx={args.ctx}  rounds={args.rounds}")
    log(f"  testing: {' '.join(spec_args)}")
    log(f"  build: {LLAMA.parent.name}")
    log(f"  shapes: {', '.join(shapes)}\n")
    preflight(args.allow_paging)
    drain_llama_swap()

    logdir = Path("/private/tmp/claude-501/s/242246989694/scratchpad")
    logdir.mkdir(parents=True, exist_ok=True)
    results = {(s, spec): [] for s in shapes for spec in (True, False)}
    accept = []
    keys_seen = set()
    dropped = []

    for rnd in range(args.rounds):
        # alternate which setting leads, so a warm-up advantage does not always
        # land on the same one
        order = [True, False] if rnd % 2 == 0 else [False, True]
        for spec in order:
            need = gguf.stat().st_size / 1073741824 * 1.15
            avail, waited = settle(need)
            if waited > 1:
                log(f"      settled {waited:.0f}s for memory "
                    f"({avail:.1f} GB available, wanted {need:.1f})")
            if avail < need:
                log(f"      !! only {avail:.1f} GB available for a "
                    f"{need:.1f} GB load; samples may be contaminated")
            lp = logdir / f"specdec-{args.model}-{'on' if spec else 'off'}-{rnd}.log"
            proc, fh, load = start_server(gguf, args.ctx, spec, lp, spec_args)
            log(f"  round {rnd+1}  {label} {'ON ' if spec else 'OFF'}  "
                f"loaded in {load:5.1f}s")
            try:
                for s in shapes:
                    mk, maxtok = SHAPES[s]
                    r = complete(mk(), maxtok)
                    if r["dirty"]:
                        dropped.append((rnd + 1, s, spec, r))
                    else:
                        results[(s, spec)].append(r["decode_tps"])
                    keys_seen.update(r["timing_keys"])
                    extra = ""
                    if spec and r["draft_n"] and not r["dirty"]:
                        rate = 100.0 * (r["draft_accepted"] or 0) / r["draft_n"]
                        accept.append((s, rate))
                        extra = f"  drafts {r['draft_accepted']}/{r['draft_n']} = {rate:.0f}%"
                    if r["dirty"]:
                        extra += (f"  DROPPED: paging {r['swapin_rate']:.0f}/"
                                  f"{r['swapout_rate']:.0f} pages/s during the call")
                    log(f"      {s:6} in={r['prompt_n'] or 0:6d} "
                        f"out={r['predicted_n'] or 0:5d}  "
                        f"{r['decode_tps'] or 0:7.1f} tok/s decode  "
                        f"{r['prefill_tps'] or 0:7.0f} prefill{extra}")
            finally:
                stop_server(proc, fh)
                if not args.keep_logs:
                    lp.unlink(missing_ok=True)

    if dropped:
        log(f"\n  !! {len(dropped)} of {args.rounds * len(shapes) * 2} samples "
            "DROPPED for paging during the call:")
        for rnd, s, spec, r in dropped:
            log(f"       round {rnd} {s:6} ngram-mod {'ON ' if spec else 'OFF'}  "
                f"{r['decode_tps'] or 0:6.1f} tok/s reported, paging "
                f"{r['swapin_rate']:.0f}/{r['swapout_rate']:.0f} pages/s")
        log("     Those numbers measure the host swapping, not the engine.")

    log(f"\n  decode tok/s, min/median/max over {args.rounds} rounds")
    log(f"    {'shape':8}{label+' OFF':>20}{label+' ON':>20}{'change':>12}")
    thin = False
    for s in shapes:
        off = [v for v in results[(s, False)] if v]
        on = [v for v in results[(s, True)] if v]
        if off and on:
            ch = f"{statistics.median(on)/statistics.median(off):.2f}x"
        else:
            ch = "-"
        if len(off) < 2 or len(on) < 2:
            thin = True
            ch += " *"
        log(f"    {s:8}{cell(off):>20}{cell(on):>20}{ch:>12}")
    if thin:
        log("    * fewer than 2 clean samples on one side — not a result yet, "
            "re-run on a quieter host")

    if accept:
        log("\n  draft acceptance by shape")
        for s in shapes:
            rates = [r for sh, r in accept if sh == s]
            if rates:
                log(f"    {s:8} {statistics.median(rates):5.1f}%  "
                    f"(n={len(rates)})")
    elif any(results[(s, True)] for s in shapes):
        log("\n  !! no draft counters in the timings object; this build reports "
            f"only: {', '.join(sorted(keys_seen))}")

    log("\n  re-pin the always-on models when done:  ./pin-embeddings.sh\n")


if __name__ == "__main__":
    main()
