# Results — Qwen4-35B-A3B against Qwen3.8-27B

Run 2026-12-11 on llama.cpp b13171, 23 tasks, temperature 0, fixed seed, both
models through `:9292`. Two full passes: thinking on and thinking off. Every
task graded by code. Re-run with `./evals/run.py`.

The longest retrieval task measured **32,065 tokens** in this run, three tokens
under the 27B's window once the answer budget was counted. It has since been
resized to ~25K (`C3_needle_25k_d50`) so a future run cannot overflow, which
means a re-run will show a shorter prompt and a shorter prefill time than the
32K figures below.

## Scores

| category | Qwen4 think-on | Qwen4 think-off | 27B think-on | 27B think-off |
|---|---|---|---|---|
| instruct (5) | 100% | 80% | 100% | 60% |
| reason (6) | 83% | 50% | **100%** | 17% |
| longctx (4) | 100% | 100% | 100% | 100% |
| tools (4) | 100% | 100% | 100% | 100% |
| code (4) | 100% | 100% | **50%** | 100% |
| **total** | **96%** (22/23) | 83% | 91% (21/23) | 70% |

With the better thinking setting picked per category, the 27B reaches 23/23 and
Qwen4 22/23 — one task apart on a 23-task suite, which is not a quality gap you
could act on. **The models are equivalent on accuracy here. What separates them
is speed and one failure mode.**

## Speed

| | Qwen4 | 27B | ratio |
|---|---|---|---|
| decode, median | 60.7 tok/s | 14.8 tok/s | 4.1x |
| prefill, 8K–32K | 801–906 tok/s | 135–157 tok/s | ~5.9x |
| 32K haystack, end to end | 37.4 s | 237.9 s | 6.4x |
| whole suite, wall | 2.8 min | 21.2 min | 7.6x |
| warm load | 0.3 s | 15.9 s | — |

## The four findings that matter

### 1. Thinking is worth more than the model choice

Turning thinking off costs Qwen4 13 points and the 27B 21 points. The 27B's
reasoning score collapses from 100% to 17% — it gets the bat-and-ball trap, the
tank arithmetic and the weekday calculation all wrong without it.

This mattered directly for the `unfiltered` and `unfiltered-4` workspace
models, which both set `enable_thinking: false` and so gave up that accuracy on
anything needing reasoning. **Both now run with thinking on and
`max_tokens: 8192`**, declared in `provision-webui.sh`. The budget matters as
much as the flag: Qwen4 with thinking on and a 40-token budget returns *empty
content*, because the budget is spent before the answer starts. That original
observation is what put `false` in the preset — a budget problem misread as a
thinking problem.

### 2. The 27B hangs on some coding tasks, and thinking is the cause

Two of four code tasks failed on the 27B with thinking on — not wrong answers,
**no answer at all**:

| budget | reasoning emitted | content | wall |
|---|---|---|---|
| 1800 tok | 5,853 / 7,050 ch | 0 ch | 126 s / 109 s |
| 4000 tok | 12,384 / 15,328 ch | 0 ch | 252 s / 242 s |
| 8192 tok (E3 only) | 28,105 ch | 0 ch | 444 s |

More room produced proportionally more reasoning and still nothing. It is a
runaway loop, not a truncation artifact — fully reproducible across both runs
and all three budgets.

The Unfiltered preset's system prompt ends with "think briefly then answer",
which helps but does not fix it. On `huihui-qwen3.8-27b-abliterated` at temp
0.7 and a 4000 budget, `E1_parse_duration` terminated *with* that prompt
(10,912 ch reasoning, 444 ch content, `stop`) and looped *without* it (13,595
ch, 0 content, `length`). `E3_rle_roundtrip` looped either way. So the preset
nudge rescues the milder case and nothing rescues the worse one — which is why
the 27B-backed preset can still hang on code-heavy requests even with the
8192 budget.

With thinking **off** the same model writes all four functions correctly in
8.6 s, 6.2 s, 11.3 s and 4.9 s. The capability was never missing.

The two that loop (`E1_parse_duration`, `E3_rle_roundtrip`) are the two with the
most edge cases in the spec; the two simpler ones never looped. Qwen4 never
looped on any of them, and is also 8x faster on code with thinking off
(19.6 s -> 2.4 s) at the same 4/4.

### 3. Qwen4's hybrid attention does not hurt retrieval

This suite was built partly to test the worry that Qwen4's architecture — only
about 10 of its 41 layers use full attention, the rest are recurrent — would
make it unreliable at pulling an exact fact out of a long context.

**It does not, up to 32K.** Both models scored 4/4 at every depth and length,
including the two-needles-and-add task. The difference is purely cost: 37 s
against 238 s for the 32K haystack. The worry was unfounded and the cheap long
context is real.

Qwen4 also handled a single 41,209-token request at 908 tok/s, and each of its
four slots carries the full `n_ctx` of 131072 — so the 128K window is genuinely
per-request, not split across slots.

### 4. The 27B is better at reading a constraint exactly

Qwen4's only loss, in both passes, was the handshake problem: it answered 22
with thinking on and 23 with it off, having let the two newcomers shake hands
with each other after the prompt said they do not. The 27B answered 20 both
times it had thinking on.

One task is not a trend, but it is the one place a dense model behaved the way
the dense-versus-MoE argument predicts, and it is a real reason to keep a
second opinion available.

## Recommendations

1. **Qwen4 as the default.** Equal accuracy, 4x the decode, 6x the prefill, no
   runaway-loop failure mode, and it loads in 0.3 s against 16 s.
2. **Leave thinking on for chat and reasoning.** It is the single largest lever
   in this whole table.
3. **Turn thinking off for code.** On the 27B it is the difference between an
   answer and a hang; on Qwen4 it is 8x faster for the same result.
4. **The Unfiltered presets now run with thinking on** and `max_tokens: 8192`,
   declared in `provision-webui.sh` rather than living only in the DB. Expect
   the 27B-backed one to hang on some code-heavy requests (see below); send
   those to Coder or Unfiltered 4.
5. **Never send the 27B a long prompt.** 238 s of prefill for 32K makes it
   unusable for RAG or document work; that is what Qwen4 is for.
6. **Keep the base 27B.** It is a genuinely different model, not a slow copy —
   it won the reasoning category and reads constraints more carefully. The
   16 GB abliterated 27B is the better deletion candidate, since the Qwen4
   abliteration covers that use at 4x the speed.

## What this suite does not tell you

- **Nothing above 32K.** The ceiling is the 27B's window, so Qwen4's 32K–128K
  range is untested.
- **No prose quality.** Every grader is exact-match or an executed test. Tone,
  translation and long-form writing are not measured, and that is where a dense
  model's advantage would most plausibly show.
- **One sample per task.** Temperature 0 and a fixed seed, so re-running gives
  the same answers, but it does not map the variance at the temperature you
  actually chat at (0.7).
- **Launch-chart claims remain unverified.** The reported DeepSWE 61.8 against
  42.2 is not something this suite reproduces or contradicts; a 4-task code
  category is not DeepSWE.
