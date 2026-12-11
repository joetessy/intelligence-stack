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
./evals/run.py --no-thinking      # matches the Unfiltered workspace presets
./evals/run.py --repeat 2         # same tasks twice, to see what is stable
```

Then:

```bash
./evals/score.py
```

which reads the newest file in `evals/results/` and prints per-category scores,
a per-task comparison, every failure note, and the speed and verbosity figures.

## Things worth knowing before trusting a run

- **Tasks are grouped by model, not interleaved.** llama-swap would otherwise
  reload the model on every call, which costs ~18 s for the 27B.
- **Both models see byte-identical prompts.** The long-context filler is
  generated once per run and reused across models.
- **Thinking is matched.** Both templates accept `enable_thinking`, so the
  default run gives each model its best effort rather than comparing one
  model's reasoning against another's bare answer. `reasoning_effort: "off"`
  returns HTTP 500 on Qwen4 — use the boolean.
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
- **`evals/results/` is gitignored.** Raw runs are regenerable and would
  accumulate; the findings worth keeping live in `RESULTS.md`.

## Re-run it when the build changes

A llama.cpp upgrade can change output quality, not just speed — this is the
check that a build move did not cost anything. Worth re-running after any
change to the `server-*` macros in `llama-swap/config.yaml`.
