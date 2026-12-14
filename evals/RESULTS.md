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
anything needing reasoning. **Both now run with thinking on,
`max_tokens: 8192` and an explicit `reasoning_effort`**, declared in
`provision-webui.sh`. The budget matters as much as the flag: Qwen4 with
thinking on and a 40-token budget returns *empty content*, because the budget
is spent before the answer starts. That original observation is what put
`false` in the preset — a budget problem misread as a thinking problem.

One caveat on the table above, which the effort sweep in finding 2 exposed:
these two columns are **not a matched comparison**. "Thinking on" means
whatever each template defaults to, and the defaults differ — `xhigh` for the
27B, `high` for Qwen4. So the 27B ran at its ceiling and Qwen4 one rung below
its own. The headline conclusion survives (thinking beats model choice either
way), but the 13-against-21 gap is partly an artifact of that asymmetry, not
purely a property of the models.

### 2. The 27B hangs on some coding tasks — and the cause is *maximum* effort, not thinking

Two of four code tasks failed on the 27B with thinking on — not wrong answers,
**no answer at all**:

| budget | reasoning emitted | content | wall |
|---|---|---|---|
| 1800 tok | 5,853 / 7,050 ch | 0 ch | 126 s / 109 s |
| 4000 tok | 12,384 / 15,328 ch | 0 ch | 252 s / 242 s |
| 8192 tok (E3 only) | 28,105 ch | 0 ch | 444 s |

More room produced proportionally more reasoning and still nothing. It is a
runaway loop, not a truncation artifact — reproducible across every budget.

**This was originally written up as the price of thinking. It is not.** Both
Qwen templates resolve `reasoning_effort` when a request does not set it, and
the 27B's default is `xhigh` — its *maximum*, which injects "think carefully
through the task, validate key assumptions, consider plausible alternatives."
So every thinking-on run above, and the preset as first shipped, was a maximum
effort run. Proof is in `prompt_tokens` for a one-word prompt: unset and
`xhigh` both cost 53, `low` 41, `medium` 11 (medium injects nothing at all).

Sweeping the three settings on `huihui-qwen3.8-27b-abliterated` over
`instruct` + `reason` + `code` (15 tasks, temp 0) settles it:

| effort | score | median reasoning | longest call | empty answers | total wall |
|---|---|---|---|---|---|
| `xhigh` (the default) | 14/15 | 697 ch | 293.7 s | **1** | 9.9 min |
| `medium` | 14/15 | 473 ch | 75.2 s | 0 | 5.1 min |
| **`low`** | **15/15** | 514 ch | 45.0 s | **0** | **3.3 min** |

`E3_rle_roundtrip` — 294 s and 14,163 chars of reasoning for nothing at
`xhigh` — passes at `low` in 29 s, and 12/12 across three repeats. `low` is
the only setting that scores everything, and it is 3x faster.

Note that `low` is not simply less thinking: its median reasoning (514 ch)
is *above* `medium`'s (473 ch), and on easy reasoning tasks it sometimes
emits more than `xhigh` does (B4_ordering: 1,024–1,776 ch against 885–1,027).
The short instruction redirects the reasoning rather than truncating it, which
is why it converges where the long one does not.

With thinking **off** the same model also writes all four functions correctly,
so the capability was never missing — but `low` keeps the +21 points that
thinking buys. The reasoning category holds 6/6 at `low` at temp 0.7, same as
`xhigh`. There is no longer a reason to choose between an answer and a hang.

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
3. **Set `reasoning_effort: "low"`, and never leave it unset.** This replaces
   the earlier advice to turn thinking off for code, which traded away the +21
   points to dodge the hang. `low` keeps both: on the 27B it scores 15/15
   against `xhigh`'s 14/15 and is 3x faster, and it is the setting that ends
   the runaway loop. On Qwen4 it matches `high` for accuracy at half the wall
   time and a fifth of the reasoning. Leaving it unset is not neutral — it
   means `xhigh` on the 27B.
4. **The Unfiltered presets now run thinking on, `reasoning_effort: "low"` and
   `max_tokens: 8192`**, declared in `provision-webui.sh` rather than living
   only in the DB. Verified through Open WebUI's own API, not just against
   llama-swap: the preset's `prompt_tokens` is 171 for a one-word message,
   matching a direct `low` call (171) and not a direct `xhigh` one (183), so
   the value really does survive the hop. `E3_rle_roundtrip` through the
   preset answered 6/6 times at temp 0.7 on the 27B — all `stop`, 22–52 s, no
   empty replies — and was correct in 5 of those 6. A wrong answer in 23
   seconds you can read is a different thing from a five-minute wait for
   nothing, which is what the same request used to do.
5. **Never send the 27B a long prompt.** 238 s of prefill for 32K makes it
   unusable for RAG or document work; that is what Qwen4 is for.
6. **Keep the base 27B.** It is a genuinely different model, not a slow copy —
   it won the reasoning category and reads constraints more carefully. The
   abliterated 27B was the obvious deletion candidate when it ran at ~13 tok/s;
   with the MTP head it decodes about twice as fast, which weakens that case
   enough that it should not be deleted on speed grounds alone.

## Using the suite as an A/B harness: the MTP head

Re-run of the question the suite was first pointed at outside the model
comparison — does the stock 27B's multi-token-prediction head help the
abliterated 27B? Measured 2026-12-14, all 23 tasks, four passes in
**ABBA order** (with-head, no-head, no-head, with-head) so each arm sits once
early and once late and any monotonic drift cancels.

| | pass 1 | pass 2 | pass 3 | pass 4 | mean |
|---|---|---|---|---|---|
| with-head | 898 s | — | — | 1338 s | **1118 s** |
| no-head | — | 1474 s | 1574 s | — | 1524 s |

Median decode over the 18 tasks never contaminated by paging: **22.2 tok/s with
the head against 12.6 without, 1.99x**, faster on 17 of 18. Draft acceptance
96.5–98.6%, so ablating layers 3–31 did not hurt drafting. Enabled on
`huihui-qwen3.8-27b-abliterated` as a result.

**This reverses an earlier result of mine, and the reversal is the point.** The
first attempt ran no-head first and with-head second. With-head inherited the
memory pressure the first pass left and came out 18.0 m against 13.8 m, with
one task collapsing to 1.3 tok/s on byte-identical output. That is a run-order
confound, not a measurement — `bench-specdec.py` alternates arms for exactly
this reason and the eval runner did not. What makes the new direction safe to
believe is not the ABBA means alone but that the **contaminated** with-head
pass (5 tasks paging, one at 648/1587 pages/s) still beat both clean no-head
passes on every short task.

`run.py` now samples the swapin/swapout rate around every call and records
`swapin_rate` / `swapout_rate` / `dirty` per task, printing `[PAGING n/n/s]`
inline. Gate on the paging **rate**, never on swap-file occupancy: macOS never
returns swap once allocated, so occupancy marks a machine dirty forever while
saying nothing about whether it is paging right now.

Two costs, both real. The head adds **~2.1 GB resident** (21.8 → 23.9 GB). And
speculative decoding is **not bit-exact on this model** — 4 of 10 prose prompts
diverge at synonym level from the no-head output, deterministically, so it is a
systematic difference rather than sampling noise. Graded accuracy did not
suffer: 22/23 with the head against 21/23 without, both passes of each arm
agreeing. Those runs were at the template default `xhigh`, not the `low` the
presets now send, so both failures are the runaway loop from finding 2 rather
than a wrong answer.

## What this suite does not tell you

- **Nothing above 32K.** The ceiling is the 27B's window, so Qwen4's 32K–128K
  range is untested.
- **No prose quality.** Every grader is exact-match or an executed test. Tone,
  translation and long-form writing are not measured, and that is where a dense
  model's advantage would most plausibly show.
- **One sample per task, in the main table.** Temperature 0 and a fixed seed,
  so a repeat returns byte-identical output — three reps of the code category
  came back with the same reasoning length to the character. That makes it a
  clean A/B of one parameter and useless for judging a single task's
  reliability, and the difference is not academic: `A4_three_words` failed once
  on Qwen4 at `low`, which read as a regression, and over five samples at
  temp 0.7 scored **5/5 at `low` against 2/5 at `high`** — the opposite
  conclusion. `evals/sample.py` exists for that re-test; anything that flips in
  `compare.py` should go through it before it is believed.
- **Launch-chart claims remain unverified.** The reported DeepSWE 61.8 against
  42.2 is not something this suite reproduces or contradicts; a 4-task code
  category is not DeepSWE.
