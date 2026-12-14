# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-14

### Changed
- Updated built-in default profile ID and display name to **`default`** / **`"Default"`**, and updated default fallback models when `AI_DEFAULT_MODEL` is omitted to **`gpt-5-mini`** (primary `model.env`) and **`gpt-5`** (secondary/dossier `argon.env`) for standard OpenAI Chat Completions endpoints.
- Updated `README.md` and `AGENTS.md` to reflect `0.2.0`, OpenAI-compatible defaults (`https://api.openai.com/v1`, `gpt-5-mini`, `gpt-5`, `Default` / `"default"`), and `ZT_REASONING_EFFORT`.

### Added
- Optional `.env` setting **`ZT_REASONING_EFFORT`** supporting `high` (default), `medium`, `low`, and `none` / `off` (omits `reasoning_effort` from `/chat/completions` payloads).
- Automatic fallback for OpenAI-compatible endpoints that reject `reasoning_effort` with `HTTP 400`, automatically retrying without `reasoning_effort`.
- Flagship English documentation ([README.en.md](README.en.md)) with architecture diagram, setup guide, privacy boundaries, troubleshooting, and roadmap.
- Security governance and threat model documentation ([SECURITY.md](SECURITY.md)), contributor guide ([CONTRIBUTING.md](CONTRIBUTING.md)), and release changelog ([CHANGELOG.md](CHANGELOG.md)).
- GitHub Actions automation workflows: `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `.github/workflows/maintainer-smoke-eval.yml`, and `.github/workflows/issue-triage.yml`.

## [0.1.0] - 2026-11-06

### Added
- Initial public AGPL-3.0 release of `zotero-translate` for macOS Apple Silicon (14+) and Zotero 7–10.
- Local loopback HTTP daemon (`127.0.0.1:8920`) with persistent task queue, crash recovery, automatic retries (up to 2 transient retries, immediate stop on HTTP 401/403), single-instance `service.lock`, and macOS LaunchAgent supervision.
- 3-stage academic PDF translation pipeline: full-paper dossier and verbatim-grounded term list, context-aware batch & pseudocode-preserving translation (with dual-endpoint hedging and optional `ZT_STREAM=1`), and LLM review plus deterministic numeric/formula/literal verification.
- Modified [BabelDOC](https://github.com/funstory-ai/BabelDOC) v0.6.4 PDF engine (`engine/`) with CoreML compiled-model caching, source link annotation preservation, CJK typography improvements, and monolingual (`mono.pdf`) + side-by-side bilingual (`dual.pdf`) PDF generation.
- Zotero 7–10 plugin (`plugin/`) with context-menu submission, Task Manager UI, completion notifications, and Settings UI for managing custom local model profiles (`••••last4` key masking, `0600` storage, `Host` & `X-Zotero-Translate: 1` protections).
