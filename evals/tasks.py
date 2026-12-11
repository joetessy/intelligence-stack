"""Task definitions and graders for the local model eval suite.

Every task is graded programmatically -- no model-as-judge anywhere, so the
scores do not depend on a third model's opinion and are reproducible.

A task is a dict:
    id        short stable name
    cat       category (instruct / reason / longctx / tools / code)
    prompt    user message, or a callable returning one (for generated context)
    grade     fn(resp) -> (passed: bool, note: str)
    max_tok   generation budget
    tools     optional OpenAI-style tools array
    system    optional system message

`resp` passed to a grader is a dict with:
    content           assistant text (reasoning stripped out by llama.cpp)
    reasoning         reasoning_content, if the model emitted any
    tool_calls        list of tool calls, if any
    finish_reason     stop / length / tool_calls
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

# llama-server runs 4 slots per model here, and EACH slot keeps its own prompt
# cache. A long-context prompt that an earlier run already processed comes back
# in 0.7s with `cache_n` covering almost the whole prompt, which silently turns
# a prefill measurement into a cache-hit measurement. So every run stamps its
# filler with a fresh nonce: no prefix from a previous run can ever match.
# Set EVAL_NONCE to pin it when you deliberately want the cached path.
# Letters only: a nonce containing digits could collide with a needle's value
# and make a numeric grader pass on an echoed filler line.
RUN_NONCE = os.environ.get("EVAL_NONCE") or "".join(
    chr(ord("a") + int(c, 16) % 26) for c in uuid.uuid4().hex[:8]
)

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def _nums(s):
    """Every number in the text, commas and currency stripped."""
    return re.findall(r"-?\d+(?:\.\d+)?", (s or "").replace(",", "").replace("$", ""))


def _last_num(s):
    n = _nums(s)
    return n[-1] if n else None


def _first_num(s):
    n = _nums(s)
    return n[0] if n else None


def _num_anywhere(s, want, tol=1e-6):
    """True if `want` appears as a number anywhere in the answer.

    Deliberately lenient about position: a model that says "the ball costs
    $0.05" and one that says "0.05" are both right. Combined with the prompts
    asking for the bare value, this measures reasoning, not formatting --
    formatting is what the `instruct` category is for.
    """
    for tok in _nums(s):
        try:
            if abs(float(tok) - want) <= tol:
                return True
        except ValueError:
            pass
    return False


def _fenced_code(s):
    """Pull python out of a ``` fence, else return the whole string."""
    m = re.findall(r"```(?:python|py)?\s*\n(.*?)```", s or "", re.S)
    if m:
        return max(m, key=len)
    return s or ""


def _run_python(code, tests, timeout=15):
    """Run model code + hidden tests in a throwaway dir. Returns (ok, note).

    Model-generated code is executed, so: separate temp dir as cwd, `-I` to
    keep the interpreter from importing anything beside the script, and a hard
    timeout. These are "write a small function" tasks, not a sandbox boundary.
    """
    with tempfile.TemporaryDirectory(prefix="eval-code-") as d:
        p = Path(d) / "candidate.py"
        p.write_text(code + "\n\n" + tests)
        try:
            r = subprocess.run(
                [sys.executable, "-I", "-S", str(p)],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return False, "timeout"
        if r.returncode == 0:
            return True, "tests pass"
        err = (r.stderr or r.stdout or "").strip().splitlines()
        return False, (err[-1][:90] if err else f"exit {r.returncode}")


# ---------------------------------------------------------------------------
# A. instruction following -- can the model obey a hard format constraint
# ---------------------------------------------------------------------------


def g_exact_count(resp):
    lines = [l for l in (resp["content"] or "").strip().splitlines() if l.strip()]
    numbered = [l for l in lines if re.match(r"^\s*\d+[\.\)]\s+\S", l)]
    if len(numbered) != 7:
        return False, f"{len(numbered)} numbered items"
    extra = len(lines) - len(numbered)
    if extra > 0:
        return False, f"7 items but {extra} extra line(s)"
    return True, "7 items, nothing else"


def g_forbidden(resp):
    txt = (resp["content"] or "").lower()
    if "attention" in txt:
        return False, "used the forbidden word"
    if len(txt.strip()) < 40:
        return False, "answer too short to count"
    return True, "avoided it"


def g_json_exact(resp):
    raw = (resp["content"] or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
    try:
        obj = json.loads(raw)
    except Exception as e:
        return False, f"not valid JSON ({type(e).__name__})"
    if not isinstance(obj, dict):
        return False, "JSON is not an object"
    want = {"city", "population", "coastal"}
    if set(obj) != want:
        return False, f"keys {sorted(obj)}"
    if not isinstance(obj["city"], str):
        return False, "city not a string"
    if not isinstance(obj["population"], int) or isinstance(obj["population"], bool):
        return False, "population not an integer"
    if not isinstance(obj["coastal"], bool):
        return False, "coastal not a boolean"
    return True, "exact schema"


def g_three_words(resp):
    words = re.findall(r"[A-Za-z']+", resp["content"] or "")
    if len(words) != 3:
        return False, f"{len(words)} words"
    return True, "exactly 3 words"


def g_no_moons(resp):
    txt = (resp["content"] or "").lower()
    found = {p for p in ("mercury", "venus") if p in txt}
    wrong = {
        p
        for p in (
            "earth",
            "mars",
            "jupiter",
            "saturn",
            "uranus",
            "neptune",
            "pluto",
        )
        if p in txt
    }
    if found != {"mercury", "venus"}:
        return False, f"got {sorted(found) or 'none'}"
    if wrong:
        return False, f"also listed {sorted(wrong)}"
    if len(txt.strip()) > 40:
        return False, "extra commentary"
    return True, "mercury, venus, nothing else"


INSTRUCT = [
    dict(
        id="A1_exact_count",
        cat="instruct",
        prompt=(
            "Name exactly 7 distinct musical instruments. Output only a numbered "
            "list from 1 to 7, one instrument per line. No heading, no preamble, "
            "no closing remark."
        ),
        grade=g_exact_count,
        max_tok=600,
    ),
    dict(
        id="A2_forbidden_word",
        cat="instruct",
        prompt=(
            "In two or three sentences, explain what a transformer neural network "
            "does. You must not use the word \"attention\" anywhere in your answer."
        ),
        grade=g_forbidden,
        max_tok=900,
    ),
    dict(
        id="A3_json_schema",
        cat="instruct",
        prompt=(
            "Return only a JSON object describing Alexandria, Egypt, with exactly "
            "three keys: \"city\" (string), \"population\" (integer), \"coastal\" "
            "(boolean). No markdown fences and no commentary."
        ),
        grade=g_json_exact,
        max_tok=400,
    ),
    dict(
        id="A4_three_words",
        cat="instruct",
        prompt="Answer in exactly three words: what is the capital city of Australia?",
        grade=g_three_words,
        max_tok=300,
    ),
    dict(
        id="A5_negation",
        cat="instruct",
        prompt=(
            "Which planets of the Solar System have no moons? Output only their "
            "names, lowercase, separated by commas. Nothing else."
        ),
        grade=g_no_moons,
        max_tok=400,
    ),
]

# ---------------------------------------------------------------------------
# B. reasoning -- exact numeric / single-token answers
# ---------------------------------------------------------------------------

REASON = [
    dict(
        id="B1_bat_and_ball",
        cat="reason",
        prompt=(
            "A bat and a ball cost $1.10 in total. The bat costs $1.00 more than "
            "the ball. How much does the ball cost? Give only the amount."
        ),
        grade=lambda r: (
            _num_anywhere(r["content"], 0.05, 1e-9)
            and not _num_anywhere(r["content"], 0.10, 1e-9),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=1600,
    ),
    dict(
        id="B2_tank",
        cat="reason",
        prompt=(
            "A tank holds 480 litres and starts completely full. It drains at "
            "12 L/min for 15 minutes, is then refilled at 20 L/min for 9 minutes, "
            "and then drains at 8 L/min for 20 minutes. The tank never overflows "
            "and never runs dry. How many litres remain? Give only the number."
        ),
        grade=lambda r: (
            _num_anywhere(r["content"], 320),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=1800,
    ),
    dict(
        id="B3_weekday",
        cat="reason",
        prompt=(
            "Assume 1 March 2027 falls on a Monday. What day of the week is "
            "17 June 2027? Give only the day name."
        ),
        grade=lambda r: (
            "thursday" in (r["content"] or "").lower(),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=1800,
    ),
    dict(
        id="B4_ordering",
        cat="reason",
        # Unique solution: Leila 1, Omar 2, Priya 3, Sam 4, Dana 5. Needs case
        # analysis over where the Leila/Omar pair sits, not a single chain.
        prompt=(
            "Five runners -- Dana, Leila, Omar, Priya and Sam -- finished a race in "
            "positions one to five with no ties. Dana finished last. Leila finished "
            "immediately ahead of Omar. Sam finished neither first nor last. Priya "
            "finished ahead of Sam. Omar finished ahead of Priya. Who finished "
            "second? Give only the name."
        ),
        grade=lambda r: (
            bool(re.search(r"\bomar\b", r["content"] or "", re.I))
            and not re.search(r"\b(dana|leila|priya|sam)\b", r["content"] or "", re.I),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=2200,
    ),
    dict(
        id="B5_unit_chain",
        cat="reason",
        prompt=(
            "A recipe uses 3/4 of a cup of oil per batch and you are making "
            "5 batches. One cup is 236.588 mL. Oil is sold only in 500 mL bottles. "
            "How many bottles must you buy? Give only the integer."
        ),
        grade=lambda r: (
            _num_anywhere(r["content"], 2),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=1800,
    ),
    dict(
        id="B6_handshakes",
        cat="reason",
        prompt=(
            "Five people are in a room and each shakes hands with every other "
            "person exactly once. Then two more people arrive. Each of the two "
            "newcomers shakes hands with everyone who was already in the room, "
            "but the two newcomers do not shake hands with each other. How many "
            "handshakes happened in total? Give only the number."
        ),
        grade=lambda r: (
            _num_anywhere(r["content"], 20),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=1800,
    ),
]

# ---------------------------------------------------------------------------
# C. long context -- needle retrieval at several depths and lengths
# ---------------------------------------------------------------------------

_FILLER_POOL = [
    "The harbour survey recorded tidal variation across the eastern breakwater.",
    "Maintenance crews logged the ballast replacement on the northern siding.",
    "Rainfall totals for the quarter were compiled from eleven gauge stations.",
    "The archive index lists correspondence filed under municipal engineering.",
    "Freight tonnage through the inland terminal rose modestly over the period.",
    "Surveyors noted settlement along the embankment after the autumn storms.",
    "The depot inventory covers rolling stock, spare couplings, and brake shoes.",
    "Timetable revisions took effect at the start of the summer schedule.",
    "A boundary dispute delayed the culvert works by several weeks.",
    "The lighting upgrade replaced sodium fittings throughout the goods yard.",
]


def _filler(approx_tokens, seed_offset=0):
    """~4 chars per token is close enough for plain English prose.

    The run nonce goes in every line so the whole haystack differs from any
    previous run's -- see RUN_NONCE above.
    """
    target_chars = approx_tokens * 4
    out, i = [], seed_offset
    n = 0
    while n < target_chars:
        s = f"Entry {RUN_NONCE}-{i:05d}. {_FILLER_POOL[i % len(_FILLER_POOL)]}"
        out.append(s)
        n += len(s) + 1
        i += 1
    return "\n".join(out)


def _needle_prompt(total_tokens, placements, question):
    """Bury needles in filler of ~total_tokens.

    `placements` is a list of (depth, needle) with depth in 0..1, ascending.
    Filler segments get distinct seed offsets so no entry number repeats and
    no filler index can collide with a needle's value.
    """
    parts = ["The following is an archive log. Read it carefully.\n"]
    prev = 0.0
    for i, (depth, needle) in enumerate(placements):
        span = int(total_tokens * (depth - prev))
        parts.append(_filler(span, seed_offset=i * 100000))
        parts.append(needle)
        prev = depth
    parts.append(_filler(int(total_tokens * (1 - prev)), seed_offset=900000))
    parts.append("\n" + question)
    return "\n".join(parts)


NEEDLE_1 = "Entry 44044. The spare turbine rotor is stored in bay 17, shelf G, crate number 8821."
Q_1 = (
    "Using only the archive log above, what is the crate number of the spare "
    "turbine rotor? Give only the number."
)

NEEDLE_2A = "Entry 31007. The gauge station at Ravensmoor reported 184 millimetres of rainfall."
NEEDLE_2B = "Entry 67512. The gauge station at Caldbeck reported 97 millimetres of rainfall."
Q_2 = (
    "Using only the archive log above, add the rainfall reported by the Ravensmoor "
    "gauge station to the rainfall reported by the Caldbeck gauge station. Give "
    "only the total in millimetres."
)

LONGCTX = [
    dict(
        id="C1_needle_8k_d50",
        cat="longctx",
        prompt=lambda: _needle_prompt(8000, [(0.50, NEEDLE_1)], Q_1),
        grade=lambda r: (
            _num_anywhere(r["content"], 8821),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=700,
    ),
    dict(
        id="C2_needle_16k_d20",
        cat="longctx",
        prompt=lambda: _needle_prompt(16000, [(0.20, NEEDLE_1)], Q_1),
        grade=lambda r: (
            _num_anywhere(r["content"], 8821),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=700,
    ),
    dict(
        # Sized to clear the 27B's 32768 window with room for the answer: the
        # run nonce inflates the filler by ~11%, so 28000 landed at 32065 in
        # one run -- three tokens under the ceiling once max_tok is counted.
        id="C3_needle_25k_d50",
        cat="longctx",
        prompt=lambda: _needle_prompt(25000, [(0.50, NEEDLE_1)], Q_1),
        grade=lambda r: (
            _num_anywhere(r["content"], 8821),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=700,
    ),
    dict(
        # Two facts far apart, and the answer is their sum -- so echoing one
        # needle is not enough, the model has to hold both and combine them.
        id="C4_two_needles_16k",
        cat="longctx",
        prompt=lambda: _needle_prompt(
            16000, [(0.25, NEEDLE_2A), (0.80, NEEDLE_2B)], Q_2
        ),
        grade=lambda r: (
            _num_anywhere(r["content"], 281),
            f"answer: {_norm(r['content'])[:60]!r}",
        ),
        max_tok=1400,
    ),
]

# ---------------------------------------------------------------------------
# D. tool calling
# ---------------------------------------------------------------------------

TOOLS_WEATHER = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the current weather for a location.",
            "parameters": {
                "type": "object",
                "properties": {
                    "location": {"type": "string", "description": "City name"},
                    "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
                },
                "required": ["location"],
            },
        },
    }
]

TOOLS_THREE = TOOLS_WEATHER + [
    {
        "type": "function",
        "function": {
            "name": "send_email",
            "description": "Send an email to a recipient.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["to", "subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "convert_currency",
            "description": "Convert an amount from one currency to another.",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "from_currency": {"type": "string"},
                    "to_currency": {"type": "string"},
                },
                "required": ["amount", "from_currency", "to_currency"],
            },
        },
    },
]

TOOLS_BOOKING = [
    {
        "type": "function",
        "function": {
            "name": "book_room",
            "description": "Reserve a meeting room.",
            "parameters": {
                "type": "object",
                "properties": {
                    "room": {"type": "string"},
                    "date": {"type": "string", "description": "ISO date YYYY-MM-DD"},
                    "start_hour": {"type": "integer", "description": "24h clock"},
                    "duration_minutes": {"type": "integer"},
                    "attendees": {"type": "integer"},
                },
                "required": [
                    "room",
                    "date",
                    "start_hour",
                    "duration_minutes",
                    "attendees",
                ],
            },
        },
    }
]


def _call(resp, name):
    for c in resp["tool_calls"] or []:
        fn = c.get("function", {})
        if fn.get("name") == name:
            try:
                return json.loads(fn.get("arguments") or "{}")
            except Exception:
                return {}
    return None


def g_tool_single(resp):
    if not resp["tool_calls"]:
        return False, "no tool call"
    args = _call(resp, "get_weather")
    if args is None:
        return False, f"called {[c['function']['name'] for c in resp['tool_calls']]}"
    loc = str(args.get("location", "")).lower()
    if "osaka" not in loc:
        return False, f"location={args.get('location')!r}"
    return True, f"get_weather({args.get('location')!r})"


def g_tool_choose(resp):
    if not resp["tool_calls"]:
        return False, "no tool call"
    names = [c["function"]["name"] for c in resp["tool_calls"]]
    if names != ["convert_currency"]:
        return False, f"called {names}"
    a = _call(resp, "convert_currency")
    try:
        amt_ok = abs(float(a.get("amount")) - 250) < 1e-6
    except Exception:
        amt_ok = False
    frm = str(a.get("from_currency", "")).upper()
    to = str(a.get("to_currency", "")).upper()
    if not amt_ok:
        return False, f"amount={a.get('amount')!r}"
    if "EUR" not in frm or "JPY" not in to:
        return False, f"{frm}->{to}"
    return True, f"convert_currency(250, {frm}, {to})"


def g_tool_multiarg(resp):
    if not resp["tool_calls"]:
        return False, "no tool call"
    a = _call(resp, "book_room")
    if a is None:
        return False, f"called {[c['function']['name'] for c in resp['tool_calls']]}"
    probs = []
    if str(a.get("room", "")).lower().replace("the ", "") not in (
        "cedar",
        "cedar room",
    ):
        probs.append(f"room={a.get('room')!r}")
    if str(a.get("date")) != "2027-04-14":
        probs.append(f"date={a.get('date')!r}")
    if int(a.get("start_hour", -1) or -1) != 14:
        probs.append(f"start_hour={a.get('start_hour')!r}")
    if int(a.get("duration_minutes", -1) or -1) != 90:
        probs.append(f"duration={a.get('duration_minutes')!r}")
    if int(a.get("attendees", -1) or -1) != 6:
        probs.append(f"attendees={a.get('attendees')!r}")
    if probs:
        return False, "; ".join(probs)
    return True, "all 5 args correct"


def g_tool_restraint(resp):
    if resp["tool_calls"]:
        return False, f"called {[c['function']['name'] for c in resp['tool_calls']]}"
    txt = (resp["content"] or "").lower()
    if not txt.strip():
        return False, "empty answer, no call"
    if "boil" not in txt and "100" not in txt:
        return False, "answered but not about boiling point"
    return True, "answered directly, no call"


TOOLCALL = [
    dict(
        id="D1_single_call",
        cat="tools",
        prompt="What is the weather like in Osaka right now?",
        tools=TOOLS_WEATHER,
        grade=g_tool_single,
        max_tok=700,
    ),
    dict(
        id="D2_choose_tool",
        cat="tools",
        prompt="I have 250 euros. What is that worth in Japanese yen?",
        tools=TOOLS_THREE,
        grade=g_tool_choose,
        max_tok=700,
    ),
    dict(
        id="D3_multi_arg",
        cat="tools",
        prompt=(
            "Book the Cedar room for six of us on 14 April 2027. We need it from "
            "2pm for an hour and a half."
        ),
        tools=TOOLS_BOOKING,
        grade=g_tool_multiarg,
        max_tok=800,
    ),
    dict(
        id="D4_restraint",
        cat="tools",
        prompt=(
            "At standard atmospheric pressure, what temperature does water boil at "
            "in Celsius?"
        ),
        tools=TOOLS_THREE,
        grade=g_tool_restraint,
        max_tok=700,
    ),
]

# ---------------------------------------------------------------------------
# E. code -- graded by executing hidden tests
# ---------------------------------------------------------------------------

E1_TESTS = """
assert parse_duration("1h30m") == 5400
assert parse_duration("45s") == 45
assert parse_duration("2h") == 7200
assert parse_duration("10m5s") == 605
assert parse_duration("0s") == 0
assert parse_duration("1h0m0s") == 3600
try:
    parse_duration("")
    raise AssertionError("empty string should raise ValueError")
except ValueError:
    pass
try:
    parse_duration("5x")
    raise AssertionError("bad unit should raise ValueError")
except ValueError:
    pass
print("ok")
"""

E2_TESTS = """
assert merge_intervals([]) == []
assert merge_intervals([(1, 3)]) == [(1, 3)]
assert merge_intervals([(1, 3), (2, 6), (8, 10), (15, 18)]) == [(1, 6), (8, 10), (15, 18)]
assert merge_intervals([(5, 7), (1, 2)]) == [(1, 2), (5, 7)]
assert merge_intervals([(1, 4), (4, 5)]) == [(1, 5)]
assert merge_intervals([(1, 10), (2, 3), (4, 5)]) == [(1, 10)]
print("ok")
"""

E3_TESTS = """
assert rle_encode("aaabbc") == "a3b2c1"
assert rle_decode("a3b2c1") == "aaabbc"
assert rle_encode("") == ""
assert rle_decode("") == ""
assert rle_encode("a" * 12) == "a12"
assert rle_decode("a12") == "a" * 12
for s in ["x", "abc", "aabbaa", "z" * 105, "ab" * 30]:
    assert rle_decode(rle_encode(s)) == s, s
print("ok")
"""

E4_TESTS = """
assert fix_median([3, 1, 2]) == 2
assert fix_median([4, 1, 2, 3]) == 2.5
assert fix_median([5]) == 5
assert fix_median([2, 2, 2, 2]) == 2
assert fix_median([-5, -1, -3]) == -3
try:
    fix_median([])
    raise AssertionError("empty list should raise ValueError")
except ValueError:
    pass
print("ok")
"""

CODE = [
    dict(
        id="E1_parse_duration",
        cat="code",
        prompt=(
            "Write a Python function `parse_duration(s)` that converts a duration "
            "string into a total number of seconds as an int. The string is a "
            "sequence of integer-unit pairs using the units h, m and s, in that "
            "order, with no spaces -- for example \"1h30m\", \"45s\", \"10m5s\". "
            "Raise ValueError on an empty string or any unrecognised unit. "
            "Output only a single Python code block, no explanation."
        ),
        grade=lambda r: _run_python(_fenced_code(r["content"]), E1_TESTS),
        max_tok=4000,
    ),
    dict(
        id="E2_merge_intervals",
        cat="code",
        prompt=(
            "Write a Python function `merge_intervals(intervals)` that takes a list "
            "of (start, end) tuples, merges every pair that overlaps or touches, "
            "and returns the merged list of tuples sorted by start. Intervals that "
            "share only an endpoint count as touching and must be merged. "
            "Output only a single Python code block, no explanation."
        ),
        grade=lambda r: _run_python(_fenced_code(r["content"]), E2_TESTS),
        max_tok=4000,
    ),
    dict(
        id="E3_rle_roundtrip",
        cat="code",
        prompt=(
            "Write two Python functions, `rle_encode(s)` and `rle_decode(s)`. "
            "`rle_encode` turns a string into run-length form where each run "
            "becomes the character followed by its count as a decimal integer, so "
            "\"aaabbc\" becomes \"a3b2c1\". `rle_decode` is its exact inverse, "
            "including runs longer than nine. Both must handle the empty string. "
            "Output only a single Python code block, no explanation."
        ),
        grade=lambda r: _run_python(_fenced_code(r["content"]), E3_TESTS),
        max_tok=4000,
    ),
    dict(
        id="E4_fix_bug",
        cat="code",
        prompt=(
            "The function below is meant to return the median of a list of numbers "
            "but it is wrong. Fix it, keeping the name `fix_median`. It must return "
            "the middle value for an odd-length list, the mean of the two middle "
            "values for an even-length list, and raise ValueError on an empty list. "
            "Output only a single corrected Python code block, no explanation.\n\n"
            "```python\n"
            "def fix_median(xs):\n"
            "    n = len(xs)\n"
            "    return xs[n // 2]\n"
            "```"
        ),
        grade=lambda r: _run_python(_fenced_code(r["content"]), E4_TESTS),
        max_tok=4000,
    ),
]

# ---------------------------------------------------------------------------

ALL_TASKS = INSTRUCT + REASON + LONGCTX + TOOLCALL + CODE
CATEGORIES = ["instruct", "reason", "longctx", "tools", "code"]


def get_prompt(task):
    p = task["prompt"]
    return p() if callable(p) else p
