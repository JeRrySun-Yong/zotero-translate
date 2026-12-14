# zotero-translate

**English** | [简体中文](README.md)

[![CI](https://github.com/JeRrySun-Yong/zotero-translate/actions/workflows/ci.yml/badge.svg)](https://github.com/JeRrySun-Yong/zotero-translate/actions/workflows/ci.yml)
[![Release](https://img.shields.io/badge/release-v0.2.0-blue.svg)](https://github.com/JeRrySun-Yong/zotero-translate/releases/tag/v0.2.0)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-orange.svg)](LICENSE)
[![Zotero 7-10](https://img.shields.io/badge/Zotero-7%E2%80%9310-red.svg)](plugin/addon/manifest.json)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)](pyproject.toml)

**zotero-translate** is a local-first academic PDF translation system for Zotero 7–10. Right-click an English paper in your Zotero library, and a local background daemon on your Mac translates the paper through your configured OpenAI-compatible Chat Completions endpoint using a modified [BabelDOC](https://github.com/funstory-ai/BabelDOC) PDF typesetting engine—then attaches two finished PDFs directly back to the original Zotero item:

- **Chinese Translation (`<filename>-中文译文.pdf`)**: a clean monolingual Simplified Chinese PDF.
- **Bilingual Side-by-Side (`<filename>-双语对照.pdf`)**: the original English page on the left paired side-by-side with the translated page on the right.

---

## Table of Contents

- [1. Architecture & Core Features](#1-architecture--core-features)
- [2. System & Endpoint Requirements](#2-system--endpoint-requirements)
- [3. Installation](#3-installation)
- [4. Usage](#4-usage)
- [5. Privacy & Local Data Boundary](#5-privacy--local-data-boundary)
- [6. Troubleshooting](#6-troubleshooting)
- [7. Maintainer Testing & Development](#7-maintainer-testing--development)
- [8. Updating & Uninstalling](#8-updating--uninstalling)
- [9. Current Scope & Roadmap](#9-current-scope--roadmap)
- [10. License & Acknowledgments](#10-license--acknowledgments)

---

## 1. Architecture & Core Features

```mermaid
flowchart LR
    Z["Zotero 7–10 Plugin<br/>Context Menu & Task UI"] -->|"1. Submit PDF via HTTP<br/>(multipart/form-data)"| D["Local Daemon<br/>127.0.0.1:8920<br/>Persistent Queue & Cache"]
    D --> S1["Stage 1: Dossier & Glossary<br/>Full-Paper Extraction + Grounded Terms"]
    S1 --> S2["Stage 2: Context-Aware Translation<br/>Batch Context + Pseudocode Preservation<br/>Primary / Secondary Hedging"]
    S2 --> S3["Stage 3: Review & Verification<br/>LLM Review + Numeric, Formula & Literal Checks"]
    S3 --> E["Modified BabelDOC Engine<br/>Layout Parsing, CoreML Cache & CJK Typesetting"]
    E -->|"2. mono.pdf & dual.pdf"| D
    D -->|"3. Re-attach to Zotero Item"| Z
```

### Translation Craft Built for Research Papers

- **Full-Paper Dossier First**: Before translating a single paragraph, `zotero-translate` extracts the entire PDF text with PyMuPDF and generates a structured dossier (title, discipline, overall summary, per-section summaries, and translation pitfalls) plus a grounded per-paper term list verified verbatim against the source text.
- **Key Concepts Preserved in English with First-Mention Glosses**: Core methodological or paper-specific concepts remain in English, accompanied by a concise Chinese gloss on their first appearance in both the abstract and body text, while foundational terms and section headings are translated into natural Chinese.
- **Pseudocode & Algorithm Preservation**: Algorithm blocks are detected separately from prose paragraphs. Line numbers, indentation, loops, and branching structure stay intact while only natural-language descriptions are translated. If a single algorithm fails validation, only that algorithm falls back to its English source.
- **Inline Formatting & Link Preservation**: Bold/italic spans, mathematical formula placeholders (`{v1}`), and PDF link annotations are preserved into the output PDFs.
- **Multi-Layer Verification & Hedging**: Every translated batch goes through an LLM review pass and deterministic mechanical checks (`checks.py`) verifying numbers, percentages, formula placeholder counts, URLs, emails, code identifiers, and versioned literals (such as `GPT-5`, `Qwen2.5-VL`, `H100`). When separate primary and secondary endpoints are configured, slow primary batch/review requests are automatically hedged to the secondary endpoint after 400 seconds.

### Crash-Safe Task Queue

- **Survives Restarts**: Unfinished tasks persist on disk and automatically resume when the daemon restarts (crash, update, or reboot).
- **Smart Retries**: Transient failures (timeouts, network drops, HTTP 429/5xx) automatically retry up to 2 times (after 60s and 300s). Permanent failures such as invalid credentials (HTTP 401/403) fail immediately without wasting retries.
- **Cancel & Duplicate-Safe Attachment**: Cancel running tasks cleanly (reaping worker subprocesses). If Zotero closes before attachments finish syncing, reopening Zotero resumes attaching only missing files without creating duplicates.

---

## 2. System & Endpoint Requirements

| Component | Requirement |
|---|---|
| **OS & Hardware** | macOS 14+ on Apple Silicon (`arm64`). Currently tested only on Apple Silicon (`onnxruntime` in `uv.lock` targets macOS `arm64`). |
| **Zotero** | Zotero 7, 8, 9, or 10 (`strict_min_version: 6.999`, `strict_max_version: 10.*`; tested on 10.0.7). |
| **[uv](https://docs.astral.sh/uv/)** | Automatically provisions and manages Python 3.12 (`requires-python == 3.12.*`). |
| **git** | Required to clone the repository. |
| **Disk Space** | ~1.5 GB for `.venv` (~0.6 GB) and `~/.cache/babeldoc` (~0.5 GB layout models, fonts, and CoreML compilation cache). Each translated paper stores ~4× its source PDF size in the task directory. At least 10 GB free recommended. |
| **Network** | During installation only: `pypi.org`, `files.pythonhosted.org`, `github.com`, `huggingface.co` (or `modelscope.cn`), and `openaipublic.blob.core.windows.net`. At runtime, the daemon communicates **only** with your configured LLM endpoints. |
| **LLM Endpoint** | One or two OpenAI-compatible `/chat/completions` endpoints with API key(s). |

### LLM Endpoint Specifications

- **Protocol**: Sends `POST <OPENAI_BASE_URL>/chat/completions` with `Authorization: Bearer <API_KEY>`, `model`, `messages`, `temperature` (`1.0`), and `reasoning_effort` (`"high"` by default; configurable via `ZT_REASONING_EFFORT`). Reads `choices[0].message.content`.
- **Automatic `reasoning_effort` Fallback**: If an OpenAI-compatible provider rejects `reasoning_effort` with HTTP 400 because it does not recognize the parameter, `zotero-translate` automatically retries the request without `reasoning_effort`.
- **Context Window**: Strong instruction-following models capable of strict JSON output and format preservation. Because Stage 1 sends the full paper text (~1,000–1,500 tokens per page), a context window of **≥ 128K tokens** is recommended.
- **Throughput & Cost**: A 22–31 page paper typically requires ~270–450 requests and finishes in ~5–9 minutes under normal endpoint latency. Default concurrency is `40` for the primary role and `16` for an independent secondary role (or shared `40` when both point to the same endpoint/key). Lower concurrency if your endpoint rate-limits.

---

## 3. Installation

Clone into a regular home directory such as `~/zotero-translate`. Avoid `~/Documents`, `~/Desktop`, `~/Downloads`, or iCloud Drive, as macOS TCC permissions may block background LaunchAgents from reading those folders at login.

### 3.1 Clone & Install Python Environment

Verify `uv` is installed (or install via `brew install uv` / `curl -LsSf https://astral.sh/uv/install.sh | sh`):

```sh
uv --version
git clone https://github.com/JeRrySun-Yong/zotero-translate.git ~/zotero-translate
cd ~/zotero-translate
uv sync --frozen
```

`--frozen` installs exact locked dependencies from `uv.lock` and creates `.venv/bin/zotero-translate`.

### 3.2 Warm Up Engine Assets

Download and verify the BabelDOC layout models and fonts into `~/.cache/babeldoc`:

```sh
.venv/bin/babeldoc --warmup
```

Wait for `Warmup completed, exiting...` (takes 1–2 minutes). After warmup, translation runs without external asset downloads.

### 3.3 Configure Model Endpoints (`0600` Permissions)

The built-in profile reads two environment files in `~/.config/zotero-translate/`. **Both files are required** (the daemon exits at startup if either is missing). Never place API keys inside the repository.

| File | Role |
|---|---|
| `model.env` | **Primary role**: batch translation, LLM review, pseudocode translation, paragraph retries. |
| `argon.env` | **Secondary / dossier role**: full-paper dossier, term list, promoted glosses, hedged/timed-out primary requests. |

Create both files with `0600` permissions before adding secrets:

```sh
mkdir -p ~/.config/zotero-translate
touch ~/.config/zotero-translate/model.env ~/.config/zotero-translate/argon.env
chmod 600 ~/.config/zotero-translate/model.env ~/.config/zotero-translate/argon.env
```

Example `~/.config/zotero-translate/model.env`:

```dotenv
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=sk-your-key-here
AI_DEFAULT_MODEL=gpt-5-mini
ZT_PROFILE_NAME=Default
ZT_REASONING_EFFORT=high
```

Example `~/.config/zotero-translate/argon.env`:

```dotenv
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=sk-your-key-here
AI_DEFAULT_MODEL=gpt-5
```

#### Environment Variables Reference

| Key | Required | Description |
|---|---|---|
| `OPENAI_BASE_URL` | Yes | Base URL of your OpenAI-compatible API (e.g., `https://api.openai.com/v1`). The client appends `/chat/completions`. |
| `OPENAI_API_KEY` | Yes | Bearer API key. |
| `AI_DEFAULT_MODEL` | Recommended | Model ID served by your endpoint. When omitted, defaults to **`gpt-5-mini`** (`model.env`) and **`gpt-5`** (`argon.env`). |
| `ZT_PROFILE_NAME` | No | (`model.env` only) Display name for the built-in profile (max 60 chars, no control characters). Defaults to **`Default`**. Read at daemon startup. |
| `ZT_REASONING_EFFORT` | No | Reasoning effort sent in `/chat/completions`: `high` (default), `medium`, `low`, or `none` / `off` (omits `reasoning_effort` from the request payload). Endpoints returning HTTP 400 for `reasoning_effort` automatically retry without it. |
| `ZT_REQUEST_TIMEOUT_SECONDS` | No | Per-request timeout in seconds (default `480`; e.g., `900` for slow reasoning models). |
| `ZT_STREAM` | No | Set to `1` to use SSE streaming (`0` or unset disables streaming). Useful when proxies drop idle non-streaming connections after ~120s (e.g., HTTP 524). |
| `ZT_CONCURRENCY` | No | (`argon.env` only) Max in-flight requests for the secondary role when using a separate endpoint (default `16`). Ignored when both files share the same `OPENAI_BASE_URL` and `OPENAI_API_KEY`. |

Primary concurrency is controlled by `zotero-translate serve --concurrency <N>` (default `40`). When both files share the same `OPENAI_BASE_URL` and `OPENAI_API_KEY`, they share a single concurrency budget (`--concurrency`) and hedging is disabled. When configured with distinct endpoints or keys, hedging duplicates slow primary batch/review calls (> 400s) to the secondary endpoint (disable with `--no-hedging`).

### 3.4 Trial Startup Verification

Verify the daemon starts cleanly using an isolated temporary directory and port `8921` (does not touch your production queue or call any LLM):

```sh
TRIAL_DIR=$(mktemp -d)
.venv/bin/zotero-translate serve --port 8921 --data-dir "$TRIAL_DIR" --profiles-dir "$TRIAL_DIR/profiles"
```

In another terminal:

```sh
curl -s http://127.0.0.1:8921/health
```

Expected response:

```json
{"service": "zotero-translate", "version": "0.2.0"}
```

Press `Ctrl-C` in the first terminal and remove `"$TRIAL_DIR"`.

### 3.5 Register macOS LaunchAgent (Auto-Start)

Run this block from the repository root (`~/zotero-translate`) to install a LaunchAgent that starts at login and restarts on crash:

```sh
mkdir -p ~/Library/LaunchAgents ~/Library/Logs/zotero-translate
REPO="$PWD"
cat > ~/Library/LaunchAgents/local.zotero-translate.service.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>local.zotero-translate.service</string>
  <key>ProgramArguments</key>
  <array>
    <string>$REPO/.venv/bin/zotero-translate</string>
    <string>serve</string>
    <string>--env-file</string>
    <string>$HOME/.config/zotero-translate/model.env</string>
    <string>--argon-env-file</string>
    <string>$HOME/.config/zotero-translate/argon.env</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$HOME/Library/Logs/zotero-translate/service.log</string>
  <key>StandardErrorPath</key>
  <string>$HOME/Library/Logs/zotero-translate/service.log</string>
</dict>
</plist>
EOF
plutil -lint ~/Library/LaunchAgents/local.zotero-translate.service.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.zotero-translate.service.plist
```

Verify the running service:

```sh
launchctl print gui/$(id -u)/local.zotero-translate.service | grep -E 'state|pid|last exit'
curl -s http://127.0.0.1:8920/health
```

Common LaunchAgent management commands:
- **Restart** (after updating code or `.env` files): `launchctl kickstart -k gui/$(id -u)/local.zotero-translate.service`
- **Stop & unload**: `launchctl bootout gui/$(id -u)/local.zotero-translate.service` (after editing the `.plist`, always `bootout` then `bootstrap`; `kill` alone is ignored due to `KeepAlive`)

### 3.6 Install the Zotero Plugin

Obtain `zotero-translate.xpi` either by downloading it from [GitHub Releases](https://github.com/JeRrySun-Yong/zotero-translate/releases) or building it locally:

```sh
.venv/bin/python plugin/build.py
# Output: plugin/dist/zotero-translate.xpi
```

In Zotero:
1. Open **Tools → Plugins**.
2. Click the gear icon in the top-right → **Install Plugin From File…** → select `zotero-translate.xpi`.
3. Open **Zotero → Settings → 中文翻译** and confirm the status banner shows green (`翻译服务在运行，当前配置：…`).

---

## 4. Usage

1. **Submit**: Select one or more items (or PDF attachments) in Zotero, right-click, and choose **翻译为中文（\<Profile Name\>）**. Built-in default profile name is `Default` (configurable via `ZT_PROFILE_NAME`).
2. **Track Progress**: Open **Tools → 翻译任务** (or right-click → **翻译任务**) to monitor active stages, progress, queue position, cancel tasks, retry failed tasks (reusing cached LLM responses), or re-trigger **继续挂回** if attachment sync was interrupted.
3. **Completion**: A notification toast lets you open the monolingual PDF (`<filename>-中文译文.pdf`), the bilingual side-by-side PDF (`<filename>-双语对照.pdf`), or reveal the item in your library.
4. **Manage User Profiles in Zotero**: In **Zotero → Settings → 中文翻译**, you can add, edit, test (`{"ok": true}` health probe using your exact translation parameters), apply, or delete custom OpenAI-compatible profiles, or switch between tested profiles from the right-click **切换模型 ▸** menu.

---

## 5. Privacy & Local Data Boundary

- **Text-Only Outbound Calls**: Only extracted paper text (never the raw PDF binary) is sent to the endpoints you configure in `model.env`, `argon.env`, or your UI profiles. No telemetry or third-party servers are contacted at runtime.
- **Strict Secret Isolation**: API keys live solely in `0600` `.env` files (`~/.config/zotero-translate/*.env` or `~/.config/zotero-translate/profiles/<id>.env`). Zotero never stores API keys on disk; the `/profiles` API returns only `{"set": true, "last4": "...."}`, and the daemon scrubs any echoed key (`[redacted]`) from HTTP error excerpts, logs, and task reports.
- **Loopback-Only Service**: The daemon binds exclusively to `127.0.0.1:8920` with `Host` header validation and custom-header CSRF protections (see [SECURITY.md](SECURITY.md) for the full threat model). Do not run on untrusted multi-user machines.
- **Local Data Directory**: Tasks, `model-cache/`, `model-profiles.json`, and `service.lock` live in `~/Library/Application Support/zotero-translate` (overridable via `--data-dir` or `ZT_DATA_DIR`). Because Zotero copies finished PDFs into its own storage, finished task directories (`succeeded`, `failed`, `cancelled` with no pending attachment cleanup) can be safely pruned after verifying no tasks are mid-attachment in the Task Manager.

---

## 6. Troubleshooting

- **Service Logs**: `~/Library/Logs/zotero-translate/service.log`
- **Per-Task Diagnostics**: `~/Library/Application Support/zotero-translate/tasks/<task_id>/report.json` (stages, timings, model metadata, `failed_batches`) and `task.log` (tracebacks).

| Symptom | Likely Cause & Resolution |
|---|---|
| Red status banner (`连不上翻译服务`) | Daemon is stopped. Check `launchctl print gui/$(id -u)/local.zotero-translate.service` and `service.log`, then `launchctl kickstart -k ...`. Verify the port in Zotero Settings → Advanced matches. |
| Repeated startup errors every 10s in `service.log` | Missing `.env` file or required key (`exit 2`), port `8920` in use (`lsof -nP -iTCP:8920 -sTCP:LISTEN`), or another instance holds `service.lock` (`exit 1`). |
| Task fails with `HTTP 429` | Upstream rate limit or exhausted quota after 2 automatic retries. Wait/top up, lower `--concurrency` (or `ZT_CONCURRENCY`), and click **Retry** (cached batches are reused). |
| Task fails with `HTTP 401` / `403` | Invalid or unauthorized API key (fails immediately without retries). Fix the key in `.env` (and `kickstart` the service) or in Zotero Settings, then click **Retry**. |
| Task fails with timeout | Increase `ZT_REQUEST_TIMEOUT_SECONDS` (e.g., `900`) and enable `ZT_STREAM=1` for slow reasoning models. |

---

## 7. Maintainer Testing & Development

Install development dependencies (editable `engine/` + `pytest` + `pytest-xdist`):

```sh
uv sync
```

Run tests:

```sh
# Offline Python test suite (~5–6 GB peak RAM with -n auto; use -n 2 if memory-constrained)
.venv/bin/pytest -n auto

# Zotero plugin unit tests (Node.js)
node --test plugin/test/*.test.js

# Optional live-API smoke test (skipped by default; consumes API credits)
ZT_REAL_MODEL_SMOKE=1 .venv/bin/pytest tests/test_real_model_smoke.py
```

When testing the daemon during development, always isolate `--port`, `--data-dir`, `--profiles-dir`, and mock `.env` files so you never touch the user's running `8920` instance or real API keys. See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md) for full contributor conventions.

---

## 8. Updating & Uninstalling

### Update

```sh
cd ~/zotero-translate
OLD=$(git rev-parse HEAD) &&
git pull --ff-only &&
uv sync --frozen &&
.venv/bin/babeldoc --warmup &&
launchctl kickstart -k gui/$(id -u)/local.zotero-translate.service &&
sleep 3 &&
curl -s http://127.0.0.1:8920/health
```

If `git diff --stat "$OLD" HEAD -- plugin/addon` shows changes, rebuild or download the latest `zotero-translate.xpi` and reinstall it in Zotero.

### Uninstall

1. Remove **Zotero Translate** from Zotero **Tools → Plugins** (attached PDFs stay in your Zotero library).
2. Stop and delete the LaunchAgent and logs:
   ```sh
   launchctl bootout gui/$(id -u)/local.zotero-translate.service
   rm ~/Library/LaunchAgents/local.zotero-translate.service.plist
   rm -r ~/Library/Logs/zotero-translate
   ```
3. Remove local data and repo directories as desired: `~/zotero-translate`, `~/Library/Application Support/zotero-translate`, `~/.config/zotero-translate`, `~/.cache/babeldoc`.

---

## 9. Current Scope & Roadmap

- **Current Scope (v0.2.0)**: Supported on **macOS 14+ (Apple Silicon)** with **Zotero 7–10**, translating **English academic PDFs into Simplified Chinese** (monolingual and side-by-side bilingual outputs).
- **Active Roadmap**:
  - Configurable target languages beyond Simplified Chinese (multi-language prompt/glossary templates and CJK/Latin font mapping).
  - Cross-platform support for Linux and Windows (`onnxruntime` dependency resolution, cross-platform daemon supervision alongside macOS LaunchAgent).
  - Expanded automated evaluation & CI regression coverage for layout edge cases and reasoning endpoints.

---

## 10. License & Acknowledgments

- Licensed under **GNU AGPL-3.0** — see [LICENSE](LICENSE).
- Powered by a modified copy of [BabelDOC](https://github.com/funstory-ai/BabelDOC) v0.6.4 (AGPL-3.0) under `engine/`. All modifications are documented in [engine/MODIFICATIONS.md](engine/MODIFICATIONS.md); `engine/babeldoc/pdfminer/LICENSE` is preserved.
- Offline test fixtures in `tests/fixtures/` use CC BY 4.0 arXiv papers; see [tests/fixtures/README.md](tests/fixtures/README.md) for attribution.
- See [SECURITY.md](SECURITY.md) for our threat model & vulnerability reporting policy, [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidelines, and [CHANGELOG.md](CHANGELOG.md) for release history.
