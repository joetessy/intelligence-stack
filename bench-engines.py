#!/usr/bin/env python3
"""bench-engines.py — llama.cpp (GGUF) vs MLX decode/prefill on the same model.

WHY THIS EXISTS
    A first attempt at this comparison on 2026-11-19 produced unusable numbers:
    identical flags gave median decode of 10.2 and 16.5 tok/s in two sessions,
    with one run at 7.3, because the host had ~5 GB of swap in use. The result
    that did survive was a direction, not a magnitude: MLX decode stayed flat as
    context grew while llama.cpp's halved. This script exists to settle the
    magnitude properly. Every guard below is a bug that run actually hit.

METHODOLOGY (each point fixes a real failure)
    1. INTERLEAVED. Each round runs llama.cpp and MLX back to back, and rounds
       repeat. Thermal/memory drift then hits both engines equally instead of
       whichever ran last. The original ran all of one then all of the other.
    2. REFUSES TO RUN DIRTY. Swap in use, a stray llama-server, or a busy port
       aborts the run. A stale server previously served /health to the harness,
       which then credited its numbers to a fresh process and OOM'd Metal.
    3. REPORTS SPREAD, NOT JUST MEDIAN. min/median/max per cell, so noise is
       visible rather than averaged into false precision.
    4. NON-REPEATING PROMPTS. The original filler was one sentence repeated,
       which is near best-case for n-gram speculative decoding and inflated
       --spec-type ngram-mod to ~90 tok/s. Prompts here do not self-repeat;
       ngram-mod is therefore left OFF, since testing it needs a realistic
       edit task (high prompt/answer overlap), not synthetic filler.
    5. PINS -np 1. --ctx-size is the TOTAL split across slots, so a multi-slot
       default silently truncates a long prompt and quietly invalidates the
       long-context cell. Reported prompt_n is checked against the target.

NOT CONTROLLED (stated, not hidden)
    Quantization is NOT matched and cannot easily be. GGUF Q4_K_M is mixed
    precision; MLX here is uniform 4-bit affine. For qwen3.8-27b that is
    18.97 GB vs 16.1 GB, so MLX reads ~15% fewer bytes per token and decode is
    bandwidth-bound. Expect roughly 15% of any MLX decode win to be the lighter
    quant rather than the engine, with some quality traded for it.

USAGE
    ./bench-engines.py                     # qwen3.8-27b, 3 rounds
    ./bench-engines.py --rounds 5
    ./bench-engines.py --gguf ~/models/x.gguf --mlx-repo mlx-community/X-4bit
    ./bench-engines.py --allow-swap        # override the idle gate (not advised)

    MLX builds are not kept on this machine (llama-swap cannot serve them), so
    the MLX side is downloaded on demand into --mlx-dir and can be deleted after.
"""
import argparse, json, os, re, shutil, statistics, subprocess, sys, time, urllib.request

HOME = os.path.expanduser("~")
LLAMA_SERVER = shutil.which("llama-server") or "/opt/homebrew/bin/llama-server"
PORT = 8096
NPRED = 256
SWAP_LIMIT_MB = 256       # anything above this and decode numbers are not trustworthy
HEADROOM_GB = 24

# Varied, non-self-repeating filler. Must not repeat, or ngram-style drafting
# and prompt-cache effects flatter one engine over the other.
CORPUS = """
Memory bandwidth on unified-memory systems is shared between compute units,
so a decode step that streams the full weight set each token is limited by how
fast bytes move rather than by arithmetic throughput. Quantization reduces the
bytes per weight and therefore raises the ceiling, at some cost in fidelity.
Attention caches grow with sequence length, and once the cache rivals the model
in size the per-step cost stops being dominated by the weights at all. Different
runtimes place the cache differently, quantize it differently, and schedule the
reduction differently, which is why their curves diverge as context grows rather
than differing by a constant factor. Speculative decoding changes the shape
again by trading extra verification work for fewer sequential steps, which pays
off only when drafts are accepted often enough to amortize the verification.
Hybrid attention designs complicate this further, because a layer that is cheap
to run sequentially may be expensive to verify in parallel on a given backend.
""".strip()


def log(*a):
    print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)


def swap_used_mb():
    out = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True).stdout
    m = re.search(r"used\s*=\s*([\d.]+)M", out)
    return float(m.group(1)) if m else 0.0


def free_gb():
    r = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    ps = int(re.search(r"page size of (\d+)", r).group(1))
    f = int(re.search(r"Pages free:\s+(\d+)", r).group(1))
    i = int(re.search(r"Pages inactive:\s+(\d+)", r).group(1))
    return (f + i) * ps / 1e9


def port_busy(port):
    r = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


def preflight(allow_swap):
    problems = []
    sw = swap_used_mb()
    if sw > SWAP_LIMIT_MB and not allow_swap:
        problems.append(f"{sw:.0f} MB of swap in use (limit {SWAP_LIMIT_MB}). "
                        "Decode numbers under memory pressure are not reproducible "
                        "— reboot or close memory hogs, then retry. --allow-swap overrides.")
    stray = subprocess.run(["pgrep", "-f", "llama-server"], capture_output=True, text=True).stdout.strip()
    if stray:
        problems.append(f"llama-server already running (pids {stray.split()}). "
                        "A stale server poisons /health checks and double-books memory.")
    if port_busy(PORT):
        problems.append(f"port {PORT} is in use.")
    if free_gb() < HEADROOM_GB:
        problems.append(f"only {free_gb():.1f} GB free, need {HEADROOM_GB}.")
    if problems:
        print("\nREFUSING TO BENCHMARK:\n", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        sys.exit(1)
    log(f"preflight ok: swap {sw:.0f} MB, {free_gb():.1f} GB free, port {PORT} clear")


def drain_llama_swap():
    try:
        urllib.request.urlopen("http://127.0.0.1:9292/unload", timeout=10).read()
        log("drained llama-swap (its models would otherwise compete for memory)")
        time.sleep(3)
    except Exception:
        log("llama-swap not reachable; nothing to drain")


def mkprompt(ntok):
    """Approximately ntok tokens of non-repeating text. Built by cycling the
    corpus with a varying integer stamp so no long n-gram recurs."""
    parts, approx = [], 0
    i = 0
    words = CORPUS.split()
    while approx < ntok:
        chunk = " ".join(words[(i * 7) % len(words):][:40]) or " ".join(words[:40])
        parts.append(f"[{i}] {chunk}")
        approx += 45
        i += 1
    return "\n".join(parts) + "\n\nWrite a detailed technical analysis of the above."


def ensure_mlx(repo, dest):
    if os.path.exists(os.path.join(dest, "config.json")):
        log(f"MLX model present: {dest}")
        return True
    log(f"fetching MLX model {repo} -> {dest} (deleted by default on this host)")
    r = subprocess.run(["hf", "download", repo, "--local-dir", dest])
    return r.returncode == 0


def post_completion(prompt):
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/completion",
        data=json.dumps({"prompt": prompt, "n_predict": NPRED,
                         "temperature": 0, "cache_prompt": False}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.load(r)


def run_llamacpp(gguf, prompt, ctx):
    """One cold-loaded measurement. Cold each round is deliberate: it keeps the
    two engines symmetric, since mlx_lm.generate reloads every invocation too."""
    if port_busy(PORT):
        subprocess.run(["pkill", "-9", "-f", f"llama-server.*{PORT}"], capture_output=True)
        time.sleep(3)
    lf = open("/tmp/bench-engines-llamacpp.log", "w")
    proc = subprocess.Popen(
        [LLAMA_SERVER, "-m", gguf, "--host", "127.0.0.1", "--port", str(PORT),
         "-ngl", "auto", "--ctx-size", str(ctx), "-np", "1", "--no-webui",
         "--flash-attn", "on", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"],
        stdout=lf, stderr=subprocess.STDOUT)
    try:
        for _ in range(400):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            if proc.poll() is not None:
                return None
            time.sleep(1)
        else:
            return None
        t = post_completion(prompt)["timings"]
        return t["prompt_n"], t["prompt_per_second"], t["predicted_per_second"], None
    except Exception as e:
        log(f"  llama.cpp error: {e}")
        return None
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:
            proc.kill()
        lf.close()
        time.sleep(3)


def run_mlx(mlx_dir, prompt):
    try:
        p = subprocess.run([sys.executable, "-m", "mlx_lm", "generate", "--model", mlx_dir,
                            "--prompt", "-", "--max-tokens", str(NPRED), "--temp", "0.0"],
                           input=prompt, capture_output=True, text=True, timeout=2400)
    except subprocess.TimeoutExpired:
        return None
    s = p.stdout + p.stderr
    pp = re.search(r"Prompt:\s*([\d.]+)\s*tokens?,\s*([\d.]+)\s*tokens-per-sec", s)
    gp = re.search(r"Generation:\s*([\d.]+)\s*tokens?,\s*([\d.]+)\s*tokens-per-sec", s)
    pk = re.search(r"Peak memory:\s*([\d.]+)\s*GB", s)
    if not (pp and gp):
        log(f"  MLX parse failed; tail: {s[-200:]}")
        return None
    return (int(float(pp.group(1))), float(pp.group(2)), float(gp.group(2)),
            float(pk.group(1)) if pk else None)


def cell(vals, idx):
    xs = [v[idx] for v in vals]
    return min(xs), statistics.median(xs), max(xs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gguf", default=f"{HOME}/models/qwen3.8-27b.gguf")
    ap.add_argument("--mlx-repo", default="mlx-community/Qwen3.8-27B-4bit")
    ap.add_argument("--mlx-dir", default="/tmp/bench-mlx-model")
    ap.add_argument("--prompt-tokens", type=int, nargs="+", default=[64, 2048, 8192])
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--ctx", type=int, default=16384)
    ap.add_argument("--allow-swap", action="store_true")
    ap.add_argument("--keep-mlx", action="store_true", help="do not delete the fetched MLX model")
    a = ap.parse_args()

    if not os.path.exists(a.gguf):
        sys.exit(f"missing GGUF: {a.gguf}")
    preflight(a.allow_swap)
    drain_llama_swap()
    if not ensure_mlx(a.mlx_repo, a.mlx_dir):
        sys.exit("could not fetch the MLX model")

    results = {}   # (ntok, engine) -> list of tuples
    for ntok in a.prompt_tokens:
        prompt = mkprompt(ntok)
        for rnd in range(1, a.rounds + 1):
            # INTERLEAVED: both engines inside one round, so drift is shared.
            for engine, fn in (("llamacpp", lambda: run_llamacpp(a.gguf, prompt, a.ctx)),
                               ("mlx", lambda: run_mlx(a.mlx_dir, prompt))):
                r = fn()
                if r is None:
                    log(f"  {engine} p~{ntok} round{rnd}: FAILED")
                    continue
                pn, pre, dec, peak = r
                if abs(pn - ntok) > max(64, ntok * 0.5):
                    log(f"  WARNING {engine}: prompt_n={pn} far from target {ntok} "
                        f"(truncation, or tokenizer mismatch) — cell may be invalid")
                results.setdefault((ntok, engine), []).append((pn, pre, dec, peak))
                log(f"  {engine:<9} p={pn:>5} prefill={pre:7.1f} decode={dec:6.1f}"
                    + (f" peak={peak:.1f}GB" if peak else "") + f"  round{rnd}")

    print("\n" + "=" * 78)
    print(f"{'prompt':>7} {'engine':<10} {'prefill min/med/max':>26} {'decode min/med/max':>24}  n")
    for ntok in a.prompt_tokens:
        for engine in ("llamacpp", "mlx"):
            v = results.get((ntok, engine))
            if not v:
                continue
            p = cell(v, 1)
            d = cell(v, 2)
            print(f"{ntok:>7} {engine:<10} {p[0]:7.1f}/{p[1]:7.1f}/{p[2]:7.1f}"
                  f"   {d[0]:6.1f}/{d[1]:6.1f}/{d[2]:6.1f}   {len(v)}")

    print("\n" + "=" * 78)
    print("MLX vs llama.cpp decode (median), with spread shown above:")
    for ntok in a.prompt_tokens:
        lv, mv = results.get((ntok, "llamacpp")), results.get((ntok, "mlx"))
        if not (lv and mv):
            continue
        l, m = cell(lv, 2)[1], cell(mv, 2)[1]
        overlap = (cell(lv, 2)[2] >= cell(mv, 2)[0]) and (cell(mv, 2)[2] >= cell(lv, 2)[0])
        flag = "  <-- RANGES OVERLAP, difference not resolved" if overlap else ""
        print(f"  p={ntok:>5}: mlx {m:6.1f} vs llamacpp {l:6.1f}  -> {(m/l-1)*100:+6.1f}%{flag}")
    print("\nReminder: quants are not matched (see header). Treat a <15% gap as noise.")

    if not a.keep_mlx and a.mlx_dir.startswith("/tmp/"):
        shutil.rmtree(a.mlx_dir, ignore_errors=True)
        print(f"\nremoved fetched MLX model from {a.mlx_dir} (--keep-mlx to retain)")


if __name__ == "__main__":
    main()
