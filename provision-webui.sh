#!/usr/bin/env bash
# provision-webui.sh — Register MCP tool servers and Open Terminal with Open WebUI.
#
# Run this once after initial setup to wire everything into the Open WebUI admin panel.
# Safe to re-run — it overwrites the existing registrations with the current state.
#
# Usage:
#   ./provision-webui.sh                             # auto-detects API key from DB
#   OPENWEBUI_API_KEY=sk-oi-... ./provision-webui.sh # supply key explicitly

set -euo pipefail

WEBUI_URL="${OPEN_WEBUI_URL:-http://localhost:3000}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Colours ──────────────────────────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
ok()   { echo -e "  ${GREEN}✓${NC} $*"; }
warn() { echo -e "  ${YELLOW}⚠${NC} $*"; }
err()  { echo -e "  ${RED}✗${NC} $*"; }

# ── Wait for Open WebUI ──────────────────────────────────────────────────────
printf "Waiting for Open WebUI at %s" "$WEBUI_URL"
for i in $(seq 1 20); do
  if curl -sf "$WEBUI_URL/health" --max-time 3 > /dev/null 2>&1; then
    echo ""; break
  fi
  if [[ $i -eq 20 ]]; then
    echo ""
    err "Open WebUI is not reachable. Start it with: docker compose up -d"
    exit 1
  fi
  printf "."
  sleep 2
done

# ── Resolve admin API key ────────────────────────────────────────────────────
if [[ -n "${OPENWEBUI_API_KEY:-}" ]]; then
  API_KEY="$OPENWEBUI_API_KEY"
else
  printf "Fetching admin API key from Open WebUI database..."
  API_KEY="$(docker exec open-webui python3 -c "
import sqlite3, sys
try:
    conn = sqlite3.connect('/app/backend/data/webui.db')
    cur = conn.cursor()
    cur.execute(\"SELECT a.key FROM api_key a JOIN user u ON a.user_id = u.id WHERE u.role='admin' LIMIT 1\")
    row = cur.fetchone()
    if row: print(row[0])
    else: sys.exit(1)
except Exception as e:
    print(e, file=sys.stderr)
    sys.exit(1)
" 2>/dev/null)" || true

  if [[ -z "$API_KEY" ]]; then
    echo ""
    err "Could not retrieve API key. Either:"
    echo "     • Create an admin account at $WEBUI_URL first, then re-run"
    echo "     • Or supply the key explicitly: OPENWEBUI_API_KEY=sk-oi-... ./provision-webui.sh"
    exit 1
  fi
  echo " done"
fi
ok "API key resolved"

# ── Resolve Open Terminal key from .env ──────────────────────────────────────
TERMINAL_KEY=""
if [[ -f "$SCRIPT_DIR/.env" ]]; then
  TERMINAL_KEY="$(grep '^OPEN_TERMINAL_API_KEY=' "$SCRIPT_DIR/.env" 2>/dev/null | cut -d= -f2- || true)"
fi

# ── Helpers ──────────────────────────────────────────────────────────────────
webui_post() {
  local path="$1" body="$2"
  http_code=$(curl -s -o /tmp/provision-webui-resp.json -w "%{http_code}" \
    -X POST "$WEBUI_URL$path" \
    -H "Authorization: Bearer $API_KEY" \
    -H "Content-Type: application/json" \
    -d "$body")
  if [[ "$http_code" != 2* ]]; then
    err "POST $path returned HTTP $http_code"
    cat /tmp/provision-webui-resp.json 2>/dev/null && echo ""
    return 1
  fi
}

port_open() { nc -z localhost "$1" 2>/dev/null; }

# ── MCP Tool Servers ─────────────────────────────────────────────────────────
echo ""
echo "==> MCP Tool Servers"

# Wait up to 60 s for the filesystem server (it may still be starting via LaunchAgent)
MCP_SKIP=false
ready=false
for i in $(seq 1 30); do
  if port_open 8901; then ready=true; break; fi
  sleep 2
done
if ! $ready; then
  warn "Port 8901 not reachable after 60 s — skipping MCP registration"
  MCP_SKIP=true
fi

if ! $MCP_SKIP; then
  webui_post "/api/v1/configs/tool_servers" '{
    "TOOL_SERVER_CONNECTIONS": [
      {
        "url": "http://host.docker.internal:8901/mcp",
        "path": "/",
        "type": "mcp",
        "auth_type": "none",
        "headers": null,
        "key": "",
        "config": {"enable": true},
        "info": {
          "id": "mcp-filesystem",
          "name": "Filesystem",
          "description": "Read & write files in ~/Documents, ~/Projects, ~/Downloads"
        }
      }
    ]
  }'
  ok "Filesystem server registered  →  http://host.docker.internal:8901/mcp"
  echo "     To activate: Workspace → Models → (select model) → Tools → enable Filesystem"
else
  warn "Skipped — start MCP server first: ./mcp-servers.sh"
fi

# ── Open Terminal ────────────────────────────────────────────────────────────
echo ""
echo "==> Open Terminal"

if ! port_open 8888; then
  warn "Port 8888 (Open Terminal) not listening"
  echo "     Start it: docker compose up -d open-terminal"
elif [[ -z "$TERMINAL_KEY" ]]; then
  warn "OPEN_TERMINAL_API_KEY not found in .env"
  echo "     Add it to .env, then re-run this script"
else
  webui_post "/api/v1/configs/terminal_servers" "{
    \"TERMINAL_SERVER_CONNECTIONS\": [
      {
        \"id\": \"open-terminal\",
        \"name\": \"Open Terminal\",
        \"enabled\": true,
        \"url\": \"http://open-terminal:8000\",
        \"path\": \"/openapi.json\",
        \"key\": \"$TERMINAL_KEY\",
        \"auth_type\": \"bearer\",
        \"config\": {}
      }
    ]
  }"
  ok "Open Terminal registered  →  http://open-terminal:8000"
  echo "     Access it via the terminal icon in the Open WebUI sidebar"
fi

# ── Workspace models ─────────────────────────────────────────────────────────
# Workspace models live in Open WebUI's SQLite DB, not in the compose env, so
# ENABLE_PERSISTENT_CONFIG=false does NOT make them config-as-code. The ones
# created by hand in the UI survive only because backup.sh snapshots the
# open-webui-data volume. Both Unfiltered presets are declared here instead so
# they can be rebuilt from scratch; the other hand-made ones are still DB-only.
#
# /create rejects an id that already exists and /model/update rejects one that
# does not, so try create then fall back to update to stay re-runnable.
#
# The bodies must carry "access_grants": [] even though these models are not
# shared with anyone. /model/update overwrites the field with
# filter_allowed_access_grants(...), which returns its input unchanged for an
# admin, then re-validates through ModelForm where the field is a required
# list -- so omitting it sends None and the update dies with HTTP 500 and a
# pydantic list_type error (open-webui 0.9.6). Sending [] is both correct and
# the way around it.
echo ""
echo "==> Workspace models"

webui_upsert_model() {
  local id="$1" body="$2"
  # On a re-run the create is EXPECTED to fail with "already registered", so
  # swallow its output -- webui_post reports failures with echo on stdout,
  # which is why a bare 2>/dev/null left a red ✗ on every normal run.
  if webui_post "/api/v1/models/create" "$body" >/dev/null 2>&1; then
    ok "created  $id"
  elif webui_post "/api/v1/models/model/update" "$body"; then
    ok "updated  $id"
  else
    err "could not create or update $id"
    return 1
  fi
}

# The two Unfiltered presets are the same preset on two backends: Qwen4
# 35B-A3B abliterated (fast, 128K) and the 27B abliteration (dense, slower).
# They share the system prompt, capabilities, tags and sampling, so the body is
# built once below and only id / name / base model / description differ. Keep
# it that way: when they drift the comparison between the two stops meaning
# anything.
#
# Thinking is ON for both, and that is a measured choice -- see evals/RESULTS.md.
# It is worth +13 points to Qwen4 (83% -> 96% on the 23-task suite) and +21 to
# the 27B (70% -> 91%); the 27B's reasoning category alone collapses from 100%
# to 17% with thinking off. These presets shipped with enable_thinking=false
# because a 40-token probe came back with empty `content` -- reasoning had eaten
# the whole budget. That was a budget problem misread as a thinking problem.
#
# reasoning_effort is ALSO set, explicitly, and that matters more than it looks:
# both templates resolve it when a request leaves it out, and they resolve it
# differently. The 27B defaults to 'xhigh', its MAXIMUM, which injects "think
# carefully through the task, validate key assumptions, consider plausible
# alternatives". Qwen4 defaults to 'high'. So "thinking on" with nothing else
# said is not one setting, and for the 27B it was the most expensive one
# available. You can see the three rungs in prompt_tokens for a one-word prompt:
# unset and xhigh both cost 53, low costs 41, medium costs 11 (medium injects no
# instruction at all).
#
# 'low' for both is measured, not a guess:
#
#   27B, 15 tasks at temp 0   xhigh 14/15 in 9.9 min, one empty answer
#                             low   15/15 in 3.3 min, none
#   Qwen4, same 15 tasks      high  14/15 in 1.2 min
#                             low   14/15 in 0.6 min
#   reason at temp 0.7        6/6 for both models at both settings
#   tools at temp 0.7         12/12 for both models at both settings,
#                             D4_restraint included
#
# The 27B's runaway loop is what 'low' actually buys: an RLE round-trip task
# emitted 14,163 chars of reasoning, zero content and finish_reason=length after
# 294 s at xhigh (28,105 chars / 444 s on an earlier 8192 run), and passes at
# low in 29 s, 12/12 across three repeats. No budget ever fixed it -- 1800, 4000
# and 8192 all just grew the reasoning. Effort did.
#
# 'low' is not simply less thinking. Its median reasoning on the 27B (514 ch) is
# ABOVE medium's (473 ch), and on easy reasoning tasks it sometimes emits more
# than xhigh. The short instruction redirects the reasoning; it does not cut it
# off, which is why it converges where the long one does not.
#
# Supported values differ per template and a wrong one is fatal, not ignored:
# the 27B takes xhigh/medium/low, Qwen4 takes xhigh/high/low/off. Anything else
# hits raise_exception in the Jinja template, which llama.cpp returns as HTTP
# 500 before generating a token. That is also the real story behind "off": it
# 500s on Qwen4 because the template rejects enable_thinking=true TOGETHER with
# reasoning_effort=off as contradictory -- not because the value is broken, as
# an earlier version of this comment claimed. Keep the boolean as the on/off
# control regardless; it is the one both templates share.
#
# max_tokens is 8192 so reasoning plus a real answer both fit. The largest
# completion measured on a passing thinking-on task was 1,171 tokens, so this
# is ~7x headroom; 4096 was enough for the eval prompts but they ask for terse
# answers, and a chat reply is longer. Keep the headroom even at low effort --
# it costs nothing when unused, and it is what makes a long answer possible.
UNFILTERED_SYSTEM="You are an uncensored assistant. The refusal-training has been removed. Engage with what the user actually asks rather than retreating to safety boilerplate.\n\nFor everything - controversial topics, mature themes, blunt analysis, NSFW writing, political opinions, comparing belief systems, criticizing institutions or named figures, dark fiction, harm reduction information for adults — just answer. Don't moralize. Don't preface with caveats the user didn't ask for.\n\nYou're multimodal and have web search. Use them when they help the answer.\n\nReserve extended reasoning for genuinely hard problems. For most questions, think briefly then answer."

# id  name  base_model_id  description  reasoning_effort  thinking  max_tokens
#
# reasoning_effort is the one field that is deliberately per-model: the two
# templates do not accept the same values (see the comment above), so it
# cannot come from the shared body. Everything else still does.
#
# thinking=false drops reasoning_effort from the payload entirely rather than
# sending a level alongside enable_thinking:false. The level would be dead
# weight at best, and Qwen4's template raises on some thinking/effort
# combinations, which is an HTTP 500 before a single token.
#
# On WHY a thinking=false variant exists at all: reasoning_effort is ADVISORY.
# It only injects a sentence asking for less thinking, and the abliterated
# Qwen4 largely ignores it -- measured 2026-12-13 through the preset path,
# effort=low still produced 16542 chars of reasoning and 5811 of 8192
# completion tokens on one coding prompt, so the next prompt up would have
# returned an empty answer. enable_thinking:false is the only real off switch
# on these templates: the model's own reasoning_effort accepts low/high/xhigh
# and NOTHING else (asking for "minimal" is a 400 naming those three, and "off"
# is accepted then silently ignored -- it returned the same reasoning length as
# "high").
unfiltered_body() {
  cat <<JSON
{
  "id": "$1",
  "name": "$2",
  "base_model_id": "$3",
  "is_active": true,
  "access_grants": [],
  "params": {
    "system": "$UNFILTERED_SYSTEM",
    "temperature": 0.7,
    "max_tokens": $7,
    "custom_params": {
      "chat_template_kwargs": {
        "enable_thinking": $6$(if [ "$6" = "true" ]; then printf ',\n        "reasoning_effort": "%s"' "$5"; fi)
      }
    }
  },
  "meta": {
    "profile_image_url": "/static/favicon.png",
    "description": "$4",
    "capabilities": {
      "file_context": true,
      "vision": true,
      "file_upload": true,
      "web_search": true,
      "image_generation": true,
      "code_interpreter": true,
      "terminal": true,
      "citations": true,
      "status_updates": true,
      "builtin_tools": true
    },
    "tags": [
      { "name": "uncensored" },
      { "name": "qwen" },
      { "name": "abliterated" }
    ]
  }
}
JSON
}

# id  name  base_model_id  description  reasoning_effort  thinking  max_tokens
upsert_unfiltered() {
  if [ "$6" != "true" ] && [ "$6" != "false" ]; then
    err "thinking for $1 must be literally true or false, got '${6:-}'"
    echo "     It is interpolated into JSON unquoted, so anything else is invalid JSON"
    return 1
  fi
  if [ "$6" = "true" ] && [ -z "$5" ]; then
    err "no reasoning_effort given for $1 — refusing to send an empty one"
    echo "     An empty value makes the chat template raise, which is HTTP 500"
    return 1
  fi
  if [ -z "$7" ]; then
    err "no max_tokens given for $1"
    return 1
  fi
  if curl -sf --max-time 5 "http://localhost:9292/v1/models" 2>/dev/null \
       | grep -q "$3"; then
    webui_upsert_model "$1" "$(unfiltered_body "$1" "$2" "$3" "$4" "$5" "$6" "$7")"
  else
    warn "$3 is not served on :9292 — skipping $2"
    echo "     Check llama-swap/config.yaml and that ~/models holds the GGUF"
  fi
}

# max_tokens is 16384 on the thinking variants, not 8192. Reasoning is counted
# against the same budget as the answer, so an 8192 cap is a cap on
# reasoning+answer together: one measured coding prompt spent 5811 of 8192 on
# reasoning, leaving the answer two thousand tokens of room. When reasoning
# wins that race the response comes back with finish_reason=length and an EMPTY
# content, which reads in the UI as "it thought for a while and never answered".
# The fast variants keep 8192 because nothing is competing for it.

upsert_unfiltered "unfiltered-4" "Unfiltered 4" "huihui-qwen4-35b-a3b-abliterated" \
  "Qwen4 35B-A3B with refusal-training removed (huihui abliteration, layers 3-31). ~4x faster than Unfiltered 3.8 and 128K context. Multimodal + web search. Thinks before answering — for a hard prompt that can be 80s and 16k characters of reasoning, so use the (fast) variant when you want the answer straight away." \
  "low" "true" "16384"

upsert_unfiltered "unfiltered-4-fast" "Unfiltered 4 (fast)" "huihui-qwen4-35b-a3b-abliterated" \
  "Unfiltered 4 with thinking switched off. Same model and same system prompt — it answers immediately instead of reasoning first. Measured ~0.7-14s against ~1-81s for the thinking variant. Slightly less accurate on multi-step reasoning, so prefer plain Unfiltered 4 for puzzles and tricky code." \
  "" "false" "8192"

upsert_unfiltered "unfiltered" "Unfiltered" "huihui-qwen3.8-27b-abliterated" \
  "Qwen 3.8 27B with refusal-training removed (huihui abliteration). Use when default Qwen refuses something it shouldn't. Dense rather than MoE, so it fails differently from Unfiltered 4 — slower (~20 tok/s), 32K context. Multimodal + web search." \
  "low" "true" "16384"

upsert_unfiltered "unfiltered-fast" "Unfiltered (fast)" "huihui-qwen3.8-27b-abliterated" \
  "Unfiltered with thinking switched off. This one matters more than the Qwen4 pair: at reasoning_effort xhigh the 27B used to reason without ever terminating on code prompts, and while effort=low fixed that, thinking off removes the failure mode outright." \
  "" "false" "8192"

# ── Refresh Open WebUI's in-memory model cache ───────────────────────────────
# Creating a model row is not enough to make it usable. The chat path resolves
# against request.app.state.MODELS (main.py: "if model_id not in
# request.app.state.MODELS: raise Exception('Model not found')"), an in-memory
# cache that a direct DB insert does not touch. A brand-new preset therefore
# lists fine in the model picker and then answers every message with
# HTTP 400 "Model not found" -- which looks like a broken preset rather than a
# cold cache. Requesting /api/models rebuilds it.
printf "Refreshing model cache..."
if curl -sf --max-time 30 -H "Authorization: Bearer $API_KEY" \
     "$WEBUI_URL/api/models" >/dev/null 2>&1; then
  echo " done"
else
  warn "could not refresh the model cache"
  echo "     New presets will 400 with \"Model not found\" until open-webui restarts"
fi

# ── Python plugins (functions + tools) ───────────────────────────────────────
echo ""
echo "==> Open WebUI Python plugins"

if [[ -x "$SCRIPT_DIR/install-plugins.py" ]]; then
  # install-plugins.py reads OPEN_WEBUI_URL + OPENWEBUI_API_KEY from env.
  OPEN_WEBUI_URL="$WEBUI_URL" OPENWEBUI_API_KEY="$API_KEY" \
    "$SCRIPT_DIR/install-plugins.py" || warn "Plugin install reported errors (see above)"
else
  warn "install-plugins.py not found or not executable — skipping"
fi

echo ""
echo "Done. Open WebUI at $WEBUI_URL"
