#!/bin/bash
# =============================================================================
# Intelligence Stack — Status Dashboard
# Shows health of all services, loaded models, and memory usage
# =============================================================================

BOLD='\033[1m'
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
DIM='\033[2m'
RESET='\033[0m'

# Resolve the repo even when status.sh is invoked through a symlink or from
# another directory, so the config-symlink check compares against the right path.
REPO_ROOT="$(cd "$(dirname "$(readlink "${BASH_SOURCE[0]}" || echo "${BASH_SOURCE[0]}")")" && pwd)"

ok() { echo -e "  ${GREEN}●${RESET} $1"; }
fail() { echo -e "  ${RED}●${RESET} $1"; }
warn() { echo -e "  ${YELLOW}●${RESET} $1"; }

echo ""
echo -e "${BOLD}Intelligence Stack Status${RESET}"
echo -e "${DIM}$(date '+%Y-%m-%d %H:%M:%S')${RESET}"
echo ""

# ---------------------------------------------------------------------------
# Docker services
# ---------------------------------------------------------------------------
echo -e "${BOLD}Docker Services${RESET}"
# faster-whisper dropped 2026-11-22: STT moved to whisper.cpp on the host for
# Metal (it is checked under "Native Services" below).
for svc in open-webui dashboard searxng flaresolverr playwright openedai-speech open-terminal; do
    status=$(docker inspect -f '{{.State.Status}}' "$svc" 2>/dev/null)
    if [ "$status" = "running" ]; then
        ok "$svc"
    elif [ -n "$status" ]; then
        fail "$svc ($status)"
    else
        fail "$svc (not found)"
    fi
done
echo ""

# ---------------------------------------------------------------------------
# Native (host) services — these need Metal, so they cannot live in Docker
# ---------------------------------------------------------------------------
echo -e "${BOLD}Native Services${RESET} ${DIM}(Metal; not containerised)${RESET}"
WHISPER_CODE=$(curl -s -o /dev/null -w '%{http_code}' --connect-timeout 2 http://localhost:8765/ 2>/dev/null)
if [ "$WHISPER_CODE" = "200" ]; then
    ok "whisper.cpp STT ${DIM}(port 8765, large-v3-turbo)${RESET}"
else
    fail "whisper.cpp STT (port 8765, HTTP ${WHISPER_CODE:-no response})"
    echo -e "    ${DIM}launchctl kickstart -k gui/\$(id -u)/com.intelligence-stack.whisper${RESET}"
fi
echo ""

# ---------------------------------------------------------------------------
# Config-as-code symlinks — a broken one is silent until the tool misbehaves
# ---------------------------------------------------------------------------
echo -e "${BOLD}Config symlinks${RESET} ${DIM}(repo file linked into place)${RESET}"
check_link() {
    # $1 = link path, $2 = expected target, $3 = label
    if [ ! -L "$1" ]; then
        if [ -e "$1" ]; then
            fail "$3 ${DIM}(real file, not a link — repo copy is NOT in use)${RESET}"
        else
            fail "$3 ${DIM}(missing)${RESET}"
            echo -e "    ${DIM}ln -s $2 $1${RESET}"
        fi
    elif [ "$(readlink "$1")" != "$2" ]; then
        fail "$3 ${DIM}(points at $(readlink "$1"))${RESET}"
    elif [ ! -e "$2" ]; then
        fail "$3 ${DIM}(dangling — target missing)${RESET}"
    else
        ok "$3"
    fi
}
check_link "$HOME/.config/opencode/opencode.jsonc" \
           "$REPO_ROOT/opencode/opencode.jsonc" \
           "opencode.jsonc ${DIM}(OpenCode models + endpoint)${RESET}"
echo ""

# ---------------------------------------------------------------------------
# llama-swap (llama.cpp)
# ---------------------------------------------------------------------------
echo -e "${BOLD}llama-swap${RESET} ${DIM}(llama.cpp, port 9292)${RESET}"
LS_MODELS=$(curl -s --connect-timeout 2 http://localhost:9292/v1/models 2>/dev/null)
if [ $? -eq 0 ] && echo "$LS_MODELS" | python3 -c "import sys,json; json.load(sys.stdin)" 2>/dev/null; then
    ok "Running"
    LOADED=$(curl -s --connect-timeout 2 http://localhost:9292/running 2>/dev/null | python3 -c "
import sys, json
models = json.load(sys.stdin).get('running', [])
if not models:
    print('    (no models loaded)')
else:
    for m in models:
        print(f'    {m[\"model\"]} ({m.get(\"state\",\"?\")})')
" 2>/dev/null)
    echo -e "  ${DIM}Loaded in memory:${RESET}"
    echo "$LOADED"

    AVAIL=$(echo "$LS_MODELS" | python3 -c "
import sys, json
for m in json.load(sys.stdin).get('data', []):
    print(f'    {m[\"id\"]}')
" 2>/dev/null)
    echo -e "  ${DIM}Available:${RESET}"
    echo "$AVAIL"
else
    fail "Not running"
    echo -e "  ${DIM}Start: launchctl load ~/Library/LaunchAgents/com.intelligence-stack.llama-swap.plist${RESET}"
fi
echo ""

# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------
echo -e "${BOLD}Memory${RESET}"
python3 -c "
import subprocess, json

# Get memory pressure
result = subprocess.run(['sysctl', '-n', 'hw.memsize'], capture_output=True, text=True)
total_bytes = int(result.stdout.strip())
total_gb = total_bytes / (1024**3)

# Get memory usage from vm_stat
result = subprocess.run(['vm_stat'], capture_output=True, text=True)
lines = result.stdout.strip().split('\n')
page_size = 16384  # Apple Silicon default
stats = {}
for line in lines[1:]:
    if ':' in line:
        key, val = line.split(':')
        val = val.strip().rstrip('.')
        try:
            stats[key.strip()] = int(val)
        except ValueError:
            pass

used_pages = stats.get('Pages active', 0) + stats.get('Pages wired down', 0) + stats.get('Pages speculative', 0)
used_gb = (used_pages * page_size) / (1024**3)
free_gb = total_gb - used_gb

print(f'  Total: {total_gb:.0f}GB unified memory')
print(f'  Used:  {used_gb:.1f}GB')
print(f'  Free:  {free_gb:.1f}GB (approx)')
" 2>/dev/null
echo ""

# ---------------------------------------------------------------------------
# Quick links
# ---------------------------------------------------------------------------
echo -e "${BOLD}Quick Links${RESET}"
echo -e "  Open WebUI    ${CYAN}http://localhost:3000${RESET}"
echo -e "  SearXNG       ${CYAN}http://localhost:8080${RESET}"
echo -e "  llama.cpp API ${CYAN}http://localhost:9292/v1/models${RESET}"
echo -e "  llama-swap UI ${CYAN}http://localhost:9292/ui${RESET}"
echo -e "  llama-swap log ${DIM}~/Library/Logs/intelligence-stack/llama-swap.log${RESET}"
echo ""
