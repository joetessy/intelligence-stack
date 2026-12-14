# Model evals

A small suite for deciding which locally served model to reach for. It exists
because the speed numbers in `llama-swap/config.yaml` are measured but the
quality claims in the model cards are not — the Qwen4 figures that the launch
charts report (DeepSWE 61.8 against the 27B's 42.2) are secondary sources, and
they say nothing about the work this stack actually does.

## What it measures

23 tasks in five categories, each graded by code:

| category | tasks | what it probes | how it is graded |
|---|---|---|---|
| `instruct` | 5 | obeying a hard format constraint | item counts, forbidden words, JSON schema |
| `reason` | 6 | multi-step reasoning with one right answer | the number or name must appear |
| `longctx` | 4 | retrieval from 8K–28K of filler | the buried value must come back |
| `tools` | 4 | calling the right tool with the right args, and *not* calling one when the question needs no tool | tool name and parsed arguments |
| `code` | 4 | writing and fixing small functions | the model's code is executed against hidden tests |

There is no model-as-judge anywhere. Every grader is a function, so a score is
reproducible and does not depend on a third model's opinion. `tasks.py` carries
a self-check: each grader is exercised against a known-good and a known-bad
answer, so a grader that accepts everything cannot pass silently.

## Running it

```bash
./evals/run.py
```

Defaults to `qwen4-35b-a3b` and `qwen3.8-27b`, all tasks, thinking enabled,
temperature 0 and a fixed seed. Useful variations:

```bash
./evals/run.py --models qwen4-35b-a3b,huihui-qwen4-35b-a3b-abliterated
./evals/run.py --cats reason,code
./evals/run.py --no-thinking              # no reasoning at all
./evals/run.py --reasoning-effort low     # reasoning, but capped
./evals/run.py --repeat 2                 # same tasks twice
```

Then:

```bash
./evals/score.py
```

which reads the newest file in `evals/results/` and prints per-category scores,
a per-task comparison, every failure note, and the speed and verbosity figures.

Two more scripts cover what `score.py` cannot:

```bash
./evals/compare.py evals/results/*-eff-*.jsonl     # several runs side by side
./evals/sample.py 5 <model> high,low A4_three_words  # one task, temp 0.7, N times
```

`compare.py` lines up runs of the same tasks in columns, one per setting — that
is how the reasoning_effort sweep was read. `sample.py` re-tests named tasks at
temp 0.7 without a seed, which is the only way to tell a real regression from
one unlucky deterministic sample.

## Things worth knowing before trusting a run

- **Tasks are grouped by model, not interleaved.** llama-swap would otherwise
  reload the model on every call, which costs ~18 s for the 27B.
- **Both models see byte-identical prompts.** The long-context filler is
  generated once per run and reused across models.
- **Thinking is on by default, but "on" is not one setting.** Both templates
  accept `enable_thinking`, and both *also* resolve `reasoning_effort` when
  nothing asks for less — the 27B to `xhigh`, which is its maximum, and Qwen4
  to `high`, which is not. So a plain thinking-on run is not matched across the
  two models, and the first version of these results compared the 27B at full
  effort against Qwen4 one rung down. `--reasoning-effort` makes it explicit.
- **Supported effort values differ per template, and a wrong one is fatal.**
  The 27B takes `xhigh`/`medium`/`low`, Qwen4 takes `xhigh`/`high`/`low`/`off`.
  An unsupported value hits `raise_exception` in the Jinja template, which
  llama.cpp returns as HTTP 500 before generating a token — there is no
  fallback. `medium` on the 27B injects no instruction at all; `low` injects a
  short one, and `xhigh` a long one, which you can see in `prompt_tokens`
  (11, 41 and 53 for a one-word prompt).
- **`reasoning_effort: "off"` is not broken on Qwen4**, despite what an earlier
  version of this file said. Its template rejects `enable_thinking: true`
  *together with* `reasoning_effort: "off"` as contradictory — a 500 from
  sending both, not from the value. Use the boolean anyway; it is the control
  both templates share.
- **A `length` finish is recorded, not hidden.** A truncated answer scores as a
  fail, but `score.py` reports the truncation count separately so a budget
  problem is not mistaken for a reasoning problem.
- **The `code` category executes model output.** It runs in a throwaway
  directory with `python3 -I -S` and a 15 s timeout. That is a guard against a
  runaway loop, not a security boundary.
- **Context ceiling.** The 28K long-context task is sized to fit the 27B's
  32K window, so both models get the same test. Qwen4 serves 128K, which this
  suite does not reach.
- **Each run gets a fresh haystack.** llama-server runs **4 slots** per model
  and each slot keeps its own prompt cache, so a long-context prompt an earlier
  run already processed returns in 0.7 s with `cache_n` covering nearly all of
  it. The first version of this suite reported 20,000 tok/s on a 16K prompt for
  exactly that reason. Every run now stamps its filler with a nonce, and
  `score.py` marks any row whose prompt came mostly from cache. Set
  `EVAL_NONCE` to pin the haystack when you *want* the cached path.
- **Every call records the paging rate.** `swapin_rate`, `swapout_rate` and
  `dirty` come from `vm_stat` counters sampled around the request, and a
  contaminated call prints `[PAGING n/n/s]` inline. Timing taken while the host
  is paging is noise: one task in an MTP comparison collapsed to 1.3 tok/s on
  byte-identical output purely from memory pressure, which read as a cost of
  the thing under test. Gate on the **rate**, not on `vm.swapusage used` —
  macOS never returns swap once allocated, so occupancy marks a machine dirty
  forever while saying nothing about the present moment.
- **Comparing two configs needs counterbalanced order.** Back-to-back passes
  are not comparable: the second inherits the first's pressure. Run the arms
  ABBA (A, B, B, A) so each sits once early and once late, settle memory to a
  floor between passes, and drop tasks that came back `dirty`. See the MTP
  section in `RESULTS.md` for a worked example, including the wrong answer the
  uncounterbalanced version produced.
- **`evals/results/` is gitignored.** Raw runs are regenerable and would
  accumulate; the findings worth keeping live in `RESULTS.md`.

## Re-run it when the build changes

A llama.cpp upgrade can change output quality, not just speed — this is the
check that a build move did not cost anything. Worth re-running after any
change to the `server-*` macros in `llama-swap/config.yaml`.
