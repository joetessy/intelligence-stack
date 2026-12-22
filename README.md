# Intelligence Stack

A fully self-hosted, offline-capable AI stack on Apple Silicon. No accounts, no cloud, no data leaving your machine.

## Prerequisites

- macOS with Apple Silicon (M-series chip)
- [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- **llama.cpp + llama-swap** for GGUF model inference and embeddings:
  ```bash
  brew install llama.cpp                       # llama-server, llama-cli, llama-mtmd-cli
  # llama-swap: the multi-model hot-swap proxy. Prebuilt binary (most reliable):
  #   download llama-swap_<ver>_darwin_arm64.tar.gz from
  #   github.com/mostlygeek/llama-swap/releases, then install the binary to
  #   /opt/homebrew/bin. (Homebrew tap also exists but builds from source.)
  ```
  GGUF models live in `~/models` as `<name>.gguf` (+ `<name>.mmproj.gguf` for
  vision). llama-swap serves them on http://localhost:9292 over the OpenAI API
  and hot-swaps them on demand; what's served is declared in
  `llama-swap/config.yaml`.

## Setup

```bash
# 1. Copy env file and fill in your secret keys
cp .env.example .env
# Generate keys with: openssl rand -hex 32

# 2. Start Docker services
docker compose up -d

# 3. llama-swap starts automatically via its LaunchAgent
#    Manual: launchctl load ~/Library/LaunchAgents/com.intelligence-stack.llama-swap.plist

# 4. Open http://localhost:3000 and create an admin account

# 5. Check everything
./status.sh
```

The dashboard is at **http://localhost:3001**.

---

## UIs

| Interface | URL | Purpose |
|-----------|-----|---------|
| **Open WebUI** | http://localhost:3000 | Chat, RAG, voice, web search |
| **Dashboard** | http://localhost:3001 | Service health + model browser |
| **SearXNG** | http://localhost:8080 | Search engine (direct access) |
| **OCR** | http://localhost:5005 | Document OCR web UI (images and PDFs) |
| **Open Terminal** | http://localhost:3000 | Web terminal (via Open WebUI sidebar) |

## Screenshots

| | |
|---|---|
| ![Open WebUI](docs/webui.png) | ![Dashboard](docs/dashboard.png) |
| **Open WebUI** — chat interface with all local models (llama.cpp) | **Dashboard** — live service health at a glance |
| ![SearXNG](docs/searchxng.png) | ![Status](docs/status_command.png) |
| **SearXNG** — self-hosted metasearch with category tabs | **`./status.sh`** — terminal health check |

---

## Architecture

```
Docker:
  Open WebUI (3000)  ----->  SearXNG (8080)  ----->  FlareSolverr (internal)
       |                         search engine         cloudflare bypass
       |                              |
       |                              +------>  Playwright (internal)
       |                                        JS-rendered page loader
       |
       +--->  Faster-Whisper (8765)    speech-to-text (large-v3-turbo)
       +--->  openedai-speech (8880)   text-to-speech
       +--->  Open Terminal (8888)     web terminal (shell access)

  Dashboard (3001)   health monitor + model browser

Native on host:
  llama-swap (9292)   llama.cpp GGUF models + embeddings (bge-m3), hot-swapped
                      on demand behind one OpenAI-compatible endpoint
  Tools UI (5005)     OCR web UI (Gradio) — also converts sheet music to MuseScore

Optional (host-native):
  MCP Filesystem (8901)  file read/write for Open WebUI models
```

## Services

| Service | Purpose | Port |
|---------|---------|------|
| [Open WebUI](https://github.com/open-webui/open-webui) | Chat interface, RAG, tools | 3000 |
| Dashboard | Service health monitor + model browser | 3001 |
| [SearXNG](https://github.com/searxng/searxng) | Self-hosted metasearch (web grounding) | 8080 |
| [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) | Cloudflare bypass proxy for SearXNG | internal |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) | Local speech-to-text — **runs on the host, not in Docker** (Metal) | 8765 |
| [openedai-speech](https://github.com/matatonic/openedai-speech) | Local Piper-based text-to-speech | 8880 |
| [Open Terminal](https://github.com/open-webui/open-terminal) | Web-based terminal with shell access | 8888 |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) + [llama-swap](https://github.com/mostlygeek/llama-swap) | GGUF model inference + embeddings, multi-model hot-swap | 9292 |
| Tools UI | OCR web UI (Gradio) + Finder Quick Actions | 5005 |

---

## Web Search (SearXNG + Open WebUI)

SearXNG is a self-hosted metasearch engine that queries Brave, DuckDuckGo, Google, Bing, and others simultaneously and deduplicates the results. It runs entirely locally — no search query leaves your machine.

Open WebUI is wired directly to SearXNG via its internal Docker network (`searxng:8080`). When web search is active in a chat, Open WebUI sends the user's query to SearXNG's JSON API, injects the returned results into the model's context window, and the model answers with live web grounding.

**To use web search in a chat:**
1. Click the **+** icon in the message input bar
2. Toggle **Web Search** on
3. Ask anything — the model will search before answering and cite its sources

To enable web search by default for all chats: Admin Panel → Settings → Web Search → toggle on.

**Direct SearXNG access** at http://localhost:8080 gives you the full search UI with category tabs (General, Images, Videos, News, Science, Map) — useful for browsing results directly without going through a model.

---

## Voice (speech-to-text + text-to-speech)

Voice needs no setup. `docker-compose.yml` registers both engines with
Open WebUI (the `AUDIO_STT_*` and `AUDIO_TTS_*` variables):

- **Speech-to-text** — Faster-Whisper (`large-v3-turbo`) on port 8765
- **Text-to-speech** — openedai-speech (Piper voices, default `nova`) on port 8880

**To dictate a message:**
1. Click the microphone icon in the message bar.
2. Speak. The transcript appears in the input box.

**To hold a spoken conversation:**
1. Click the call icon at the right end of the message bar.
2. Talk normally. Whisper transcribes you, the model answers, and
   openedai-speech reads the reply aloud.

To change the voice or the STT model: Admin Panel → Settings → Audio.

---

## RAG — chat with your documents

Embeddings come from `bge-m3`, served by llama-swap and pinned always-on, so
retrieval never waits for a model load (`RAG_EMBEDDING_ENGINE` in
`docker-compose.yml`).

**To ask about one file:** click **+** in the message bar, upload the file, and
ask your question.

**To build a reusable knowledge base:**
1. Open **Workspace → Knowledge** and create a collection.
2. Upload your documents.
3. In any chat, type `#` and select the collection to search it — or attach
   the collection to a workspace model so that model always uses it.

The **Vault** collection holds every note in `~/Projects/yusuf-vault`
(`#Vault` in any chat). Re-upload a note after editing it; Open WebUI keeps
its own copy.

Indexing a big collection fires dozens of parallel embedding calls, so
`bge-m3` runs with four slots and `concurrencyLimit: 64` in llama-swap —
below that, llama-swap answered the overflow with 429.

---

## Models (llama-swap)

`llama-swap/config.yaml` is the source of truth for what is served on :9292.
One chat model is loaded at a time; idle chat models unload after 5 minutes
(`globalTTL: 300`). The embedding model (`bge-m3`) and the small task model
(`qwen3.5-2b`, which generates chat titles, tags and search queries for Open
WebUI) are pinned always-on so they never wait for a load and are never
evicted by a chat model.

| Model | Use |
|-------|-----|
| `qwen4-35b-a3b` | **Default chat pick**: sparse MoE, 3B of 35B active, vision, 128K ctx. ~80 tok/s |
| `qwen3.8-27b` | Previous flagship: dense 27B, chat, vision, tool calling, thinking. ~20 tok/s |
| `huihui-qwen4-35b-a3b-abliterated` | Abliterated Qwen4 (huihui, layers 3–31) — backs **Unfiltered 4** and **Unfiltered 4 (fast)**. ~75 tok/s |
| `huihui-qwen3.8-27b-abliterated` | Abliterated 27B — backs **Unfiltered** and **Unfiltered (fast)**. Used to run away on code prompts; fixed by `reasoning_effort: "low"`, see `evals/RESULTS.md` |

### Turning thinking off

Each abliterated model is exposed twice, because reasoning can take longer than
the answer: **Unfiltered 4** thinks first, **Unfiltered 4 (fast)** does not, and
the same for the 27B pair. Switch in the model picker. Measured on the same
coding prompt: 7.2s with 138 characters of reasoning against 7.2s with none on
Qwen4, and 29.1s/413ch against 22.6s/0ch on the 27B — both produced working code.

Thinking is on by default because it is worth real accuracy — on the eval suite
the *base* models scored 96% against 83% (Qwen4) and 91% against 70% (27B) with
thinking on versus off. Those runs were on the base models, not these
abliterated ones, so treat them as the reason for the default rather than as a
measurement of this pair. A hard prompt can cost 80s and 16k characters of
reasoning, so reach for the fast variant when you want the answer now.

Two things that are not the knob you want:

- **`reasoning_effort` is advisory.** It injects a sentence asking for less
  thinking and the model may ignore it — at `low`, Qwen4 still produced 16,542
  characters of reasoning on one prompt. It also has no "off": these templates
  accept `low`, `high` and `xhigh`, reject anything else with a 400, and accept
  `"off"` while silently ignoring it. Only `enable_thinking: false` actually
  turns reasoning off.
- **Open WebUI's Advanced Params → Reasoning Effort** does reach the template,
  so it works per-chat for `low`/`high`/`xhigh` — but by the point above it
  cannot turn thinking off.

`--reasoning-budget N` on the llama-server command line is the third option: a
server-enforced token cap that closes the thinking tag and forces an answer.
Not currently set on any model — it would need measuring against the eval suite
before it goes in, since it truncates reasoning mid-thought.
| `qwen3-coder-30b-a3b` | MoE coder for agents — 3B active, ~90 tok/s |
| `inkling-2-mini` | 26B looped MoE. Short prompts only — ~37 tok/s prefill, see the config |
| `deepseek-v4-pro-9b`, `ornith-1.5-9b` | Small 9B VL models |
| `command-r7b-arabic` | Arabic 7B for the Prisoners pipeline, 4 parallel slots |
| `bge-m3`, `nomic-embed-text` | Embeddings |

`qwen4-35b-a3b` supersedes `qwen3.8-27b` for most chat: ~4x the decode speed,
a 128K window that is actually usable (~1190 tok/s prefill), and stronger
reported agentic scores. The 27B stays because it is dense — a different
failure mode — and because the Qwen4 numbers above are measured while its
quality is not.

### Speculative decoding

The chat and coder models run with `--spec-type ngram-mod`: llama.cpp drafts
tokens from n-grams already in the context and verifies them in one pass. The
output is identical to plain decoding; the cost when nothing matches is nil.
It pays off whenever the answer repeats the prompt — code edits, rewrites,
quoted RAG passages, tool results echoed back. Measured on this machine
(llama.cpp b10360, M4 Max 48 GB): the coder went from 89 to 308 tok/s on a
rename-a-symbol task and the flagship from 20 to 75 tok/s on the same task;
free-form prose was unchanged.

The Qwen3.8 MTP draft head (`--spec-type draft-mtp`) was tested and rejected:
13–21 tok/s against 20 plain, because multi-token verification through the
hybrid Gated-DeltaNet layers is not cheap on Metal. Re-test after a llama.cpp
upgrade.

### Memory management

Unified memory is shared by everything on the machine. Metal's working-set
limit is about 36 GB of the 48 GB, so an 18 GB chat model plus the ~3 GB of
pinned models leaves room for exactly one big model at a time — which is why
`verify-models.sh` drains llama-swap before loading anything itself. MoE
models use far less bandwidth than their parameter count suggests (the 30B
coder runs at 3B-active speed).

---

## OCR — Unlimited-OCR (document parsing)

[Unlimited-OCR](https://huggingface.co/baidu/Unlimited-OCR) is Baidu's 3B
vision-language OCR model (DeepSeek-V2 + SAM/CLIP encoders, MIT) — the successor
to DeepSeek-OCR. It turns single images and **whole multi-page PDFs in one pass**
into layout-aware Markdown with bounding boxes.

It is **not a GGUF** and cannot run on llama-swap: it ships custom
`trust_remote_code` modeling code, not a llama.cpp architecture. So it lives as a
stand-alone, on-demand CLI (`ocr`) with its own Python 3.12 venv under `ocr/` —
loaded per-invocation and freed on exit, not a persistent service.

On Apple Silicon it runs on the **MPS** backend via the community
[Universal fork](https://huggingface.co/sabafallah/Unlimited-OCR-Universal)
(unchanged Baidu weights; code patched for MPS and forced to **fp32**, because
bf16 drifts into repeated garbage through the MoE router). Budget **~13 GB**
unified RAM while a job runs.

### Setup (one-time, ~6.7 GB download)

```bash
./ocr/setup.sh                          # Py3.12 venv + pinned deps + model
ln -sf "$PWD/bin/ocr" ~/.local/bin/ocr  # optional: put `ocr` on PATH
```

### Usage

```bash
ocr scan.jpg                 # parse one image -> Markdown on stdout
ocr scan.jpg --task text     # plain-text extraction (no layout)
ocr scan.png --mode base     # single-scale (faster; clean pages)
ocr report.pdf               # multi-page PDF -> one-shot parse
ocr report.pdf --pages 1-5   # subset of pages (--dpi 200 default)
ocr scan.jpg --save out/     # also write result.md + boxed image
```

`--mode gundam` (default) uses hi-res tiling for dense/small text; `--mode base`
is single-scale and faster. Run `ocr --help` for all flags.

---

## OCR web UI + Quick Actions

Two point-and-click front-ends wrap the `ocr` and `sheet2mscz` CLIs:

- **Web UI** (`tools-ui/`) — a local Gradio app on **http://localhost:5005** with
  two tabs: drag in an image/PDF → OCR text, or a sheet-music image/PDF → a
  downloadable `.mscz`. Linked from the dashboard as **OCR**. Runs
  host-native (reuses the OCR venv, keeps the model warm) via a LaunchAgent, and
  shells out to `musescore/omr/sheet2mscz` for scores (music logic stays there).

  ```bash
  ./tools-ui/setup.sh    # adds gradio<6 to the OCR venv (pins hub<1.0)
  cp com.intelligence-stack.tools-ui.plist ~/Library/LaunchAgents/
  launchctl load ~/Library/LaunchAgents/com.intelligence-stack.tools-ui.plist
  ```
- **Finder Quick Actions** — right-click a file → **OCR to text** (writes
  `<name>.ocr.txt`) or **Sheet music to MuseScore** (writes to `omr-out/`):

  ```bash
  python3 tools-ui/make-quick-actions.py
  ```
  Enable in System Settings ▸ Login Items & Extensions ▸ Quick Actions if they
  do not appear immediately.

---

## Coding agent (OpenCode)

OpenCode is the stack's coding agent. Aider and Continue were uninstalled on
2026-12-22 — both had been configured against MLX-LM `:5001` and Ollama, engines
removed on 2026-09-14 and 2026-06-15, so neither had worked for months. Their
configs and Continue's chat sessions are archived under
`~/Documents/intelligence-stack-backups/retired-coding-agents-20261222/`.

Config lives in the repo at `opencode/opencode.jsonc` and is **symlinked** to
`~/.config/opencode/opencode.jsonc`, the path OpenCode reads — the same pattern
as `bin/llm`. Editing either path edits the same file, so the measurements in
its comments are version-controlled rather than stranded in a dotfile. Only the
config is linked: `service.json` next to it is runtime state OpenCode writes
itself and stays local. `status.sh` checks the link and prints the `ln -s` to
repair it, because a config that has quietly reverted to a real file looks
exactly like a working one until a model goes missing.

```bash
ln -s "$PWD/opencode/opencode.jsonc" ~/.config/opencode/opencode.jsonc
opencode reload      # tell the running background service to re-read it
```

It points at `http://127.0.0.1:9292/v1` with no API key. Five models are
declared; switch with `--model local/<name>`:

| name | model | context | notes |
|------|-------|---------|-------|
| `coder` *(default)* | `qwen3-coder-30b-a3b` | 32K | ~100 tok/s, no reasoning |
| `qwen4-long` | `qwen4-35b-a3b` | **128K** | ~71 tok/s, thinking forced off |
| `chat-27b` | `qwen3.8-27b` | 32K | dense + vision, ~20 tok/s |
| `ornith-9b`, `deepseek-9b` | 9B VL | 32K | vision and one-shot questions |

```bash
opencode                                   # TUI in the current directory
opencode run "add a docstring to foo()"    # one-shot; prompt is positional
opencode run --model local/qwen4-long "summarize every file in src/"
```

**Why `coder` is the default rather than the newer Qwen4.** Measured
2026-12-22 on fresh prompts (`cache_n` ~ 0): the coder decodes at ~100 tok/s
against Qwen4's ~71, and it emits no reasoning at all, because
`enable_thinking` is a no-op on its chat template. Qwen4's template defaults
reasoning effort to high, and reasoning shares the output budget with the
answer — a 900-token budget produced 3,507 characters of reasoning and **zero
content**, `finish_reason=length`. In an agent loop that is a turn that returns
nothing, which is why `qwen4-long` pins `enable_thinking: false` in its
per-model `body`. Reach for it when 32K is the binding constraint, not for
speed.

Per-model `body` is plumbed straight into the request. Verified by running one
prompt twice with `--thinking`: an `enable_thinking: true` probe printed
thinking blocks, `qwen4-long` printed none.

Reality check: a 4-bit 30B coder is genuinely useful for scoped edits,
refactors, and test generation, but trails frontier models on large multi-file
agentic tasks. The pragmatic play is hybrid — local for private/offline/bulk
work, a frontier model for the hard changes.

---

## Configuration

| File | Purpose |
|------|---------|
| `.env` | Secret keys (gitignored) |
| `.env.example` | Template for `.env` |
| `docker-compose.yml` | Docker service definitions |
| `searxng/settings.yml` | SearXNG engines, timeouts, proxy config |
| `llama-swap/config.yaml` | llama.cpp models served + hot-swap/pin policy — the source of truth for what's available on :9292 |
| `opencode/opencode.jsonc` | OpenCode's models and endpoint — symlinked to `~/.config/opencode/opencode.jsonc`, so the repo copy is the live file |
| `bin/llm` | `ollama run`-style CLI (symlinked to `~/.local/bin/llm`) |
| `ocr/` | Unlimited-OCR tool: `setup.sh` (Py3.12 venv + model), `ocr.py` (CLI), pinned `requirements.txt` |
| `bin/ocr` | `ocr`-style CLI for Unlimited-OCR document parsing (symlink to `~/.local/bin/ocr`) |
| `tools-ui/` | OCR web UI (Gradio, :5005): `app.py`, `setup.sh`, `make-quick-actions.py` |
| `migrate-ollama-gguf.py`, `verify-models.sh` | One-time Ollama→llama.cpp migration: clone GGUFs out of Ollama's blob store and verify they load |
| `mcp-servers.sh` | MCP tool servers for Open WebUI (optional) |
| `provision-webui.sh` | Registers MCP servers and Open Terminal with Open WebUI |
| `com.intelligence-stack.*.plist` | LaunchAgent templates for llama-swap, mcp-servers, provision-webui, pin-embeddings, tools-ui |
| `status.sh` | Stack health dashboard |
| `pin-embeddings.sh` | Warms `bge-m3` in llama-swap at login (pinning itself is declared in `llama-swap/config.yaml`) |
| `backup.sh` | Snapshots open-webui-data volume + secrets to `~/Documents/intelligence-stack-backups/` |

### Environment variables

| Variable | Purpose |
|----------|---------|
| `WEBUI_SECRET_KEY` | Open WebUI JWT signing key |
| `SEARXNG_SECRET` | SearXNG CSRF protection key |
| `OPEN_TERMINAL_API_KEY` | Bearer key securing the Open Terminal server |

### LaunchAgents (auto-start on login)

| Plist | Purpose |
|-------|---------|
| `~/Library/LaunchAgents/com.intelligence-stack.tools-ui.plist` | OCR web UI on port 5005 |
| `~/Library/LaunchAgents/com.intelligence-stack.llama-swap.plist` | llama-swap on port 9292 (llama.cpp, flash attention + q8 KV cache) |
| `~/Library/LaunchAgents/com.intelligence-stack.pin-embeddings.plist` | Warms `bge-m3` in llama-swap at login |
| `~/Library/LaunchAgents/com.intelligence-stack.mcp-servers.plist` | MCP filesystem server on port 8901 (optional) |
| `~/Library/LaunchAgents/com.intelligence-stack.provision-webui.plist` | Auto-provisions Open WebUI integrations on login (optional) |

LaunchAgent logs live in `~/Library/Logs/intelligence-stack/` (persists across reboots).

---

## Commands

```bash
# Start/stop Docker services
docker compose up -d
docker compose down

# Stack status (all services, models, memory)
./status.sh

# Restart a single service
docker compose restart open-webui

# Tail logs
docker compose logs open-webui -f

# LaunchAgent logs (llama-swap, mcp, provision, pin-embeddings)
tail -f ~/Library/Logs/intelligence-stack/llama-swap.log

# Back up Open WebUI data + secrets
./backup.sh --keep 7

# Restart llama-swap (re-reads config; --watch-config also hot-reloads edits)
launchctl kickstart -k gui/$(id -u)/com.intelligence-stack.llama-swap

# Update all Docker images
docker compose pull && docker compose up -d

# Run a model in the terminal (ollama-run style)
llm                       # list models
llm coder "hello"         # one-shot answer (via the shared llama-swap server)
llm qwen3.8-27b           # interactive chat REPL (flagship chat + vision)
llm ps                    # which models are loaded in memory

# Restart llama-swap (it also hot-reloads config.yaml via --watch-config)
launchctl kickstart -k gui/$(id -u)/com.intelligence-stack.llama-swap
```

---

## Open Terminal

Open Terminal is a web-based shell that runs inside Docker and connects to Open WebUI. It gives models (and you) a real terminal in the browser.

It starts automatically with `docker compose up -d` and is registered with Open WebUI by `./provision-webui.sh`. No manual setup needed beyond that.

Access it via the **terminal icon** in the Open WebUI sidebar. It is secured with a Bearer key (`OPEN_TERMINAL_API_KEY` in `.env`).

The dashboard shows its live health status and latency.

### Usage examples

**As a user** — click the terminal icon in the Open WebUI sidebar to get a live shell:

```bash
# You're now in a bash session inside the open-terminal container
ls ~/Projects
docker ps
htop
```

**Via a model** — ask the model to run commands for you (requires terminal access enabled for the model):

```
Run `docker ps` and tell me which containers are currently running.
```
```
Check disk usage with df -h and summarise the results.
```
```
List running processes sorted by memory usage.
```

The terminal runs inside Docker but has access to the host via `host.docker.internal`.

---

## MCP Tool Servers (optional)

The filesystem MCP server gives models in Open WebUI the ability to read and write files on your Mac — ~/Documents, ~/Projects, and ~/Downloads. Off by default.

**Prerequisite:** Node.js must be installed (`brew install node`).

### Setup

```bash
# Start the servers (foreground — Ctrl-C stops both)
./mcp-servers.sh

# Then register them in Open WebUI (auto-detects running servers)
./provision-webui.sh

# Auto-start servers + auto-provision on every login
cp com.intelligence-stack.mcp-servers.plist ~/Library/LaunchAgents/
cp com.intelligence-stack.provision-webui.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.intelligence-stack.mcp-servers.plist
launchctl load ~/Library/LaunchAgents/com.intelligence-stack.provision-webui.plist
```

The provision LaunchAgent re-registers the integrations every time you log in. This ensures they come back automatically after Open WebUI updates or container recreations, which can wipe the stored config.

After provisioning, activate the tools for a model: **Workspace → Models → (select model) → Tools → enable Filesystem**.

The dashboard (http://localhost:3001) shows live MCP server status and has copy buttons for the SSE URLs.

### Usage examples

```
Read ~/Projects/my-app/main.py and explain what it does.
```
```
List the markdown files in ~/Documents/notes.
```
```
Write a summary of our conversation to ~/Documents/ai-session.md.
```
