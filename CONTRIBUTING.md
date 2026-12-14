# Contributing to zotero-translate

Thank you for contributing to **zotero-translate**! This project is licensed under **GNU AGPL-3.0** (see [LICENSE](LICENSE)) and welcomes bug reports, engine typesetting improvements, documentation updates, and cross-platform work.

---

## 1. Development Environment Setup

### Prerequisites
- **macOS 14+ (Apple Silicon / `arm64`)** — required by the locked `onnxruntime` wheel in `uv.lock`
- **[uv](https://docs.astral.sh/uv/)** (manages Python `3.12`)
- **Node.js** (for running Zotero plugin unit tests via `node --test`)
- **Zotero 7–10** (for manual end-to-end plugin verification)

### Setup

```sh
git clone https://github.com/JeRrySun-Yong/zotero-translate.git
cd zotero-translate
uv sync
```

> Use `uv sync` (without `--frozen` when updating dependencies, or `uv sync --frozen` for reproducible installs). This installs `zotero_translate` in `src/zotero_translate/`, editable `babeldoc` from `engine/`, and the `dev` dependency group (`pytest`, `pytest-xdist`).

To run PDF/layout integration tests or translate real PDFs, download the BabelDOC assets once:

```sh
.venv/bin/babeldoc --warmup
```

---

## 2. Running Tests

### Python Offline Test Suite

Run targeted test files while iterating, then run the full parallel suite before opening a PR:

```sh
# Single test file
.venv/bin/pytest tests/test_service_api.py

# Full offline test suite (uses --dist loadfile from pyproject.toml)
.venv/bin/pytest -n auto
```

- **Memory note**: `.venv/bin/pytest -n auto` defaults to multiple worker processes and can reach ~5–6 GB peak RAM. Use `-n 2` on memory-constrained machines.
- **Isolation**: Use the `start_service` and `tmp_path` fixtures in `tests/conftest.py` for new integration tests—never bind `127.0.0.1:8920` or touch `~/Library/Application Support/zotero-translate` in tests.
- **`ZT_TEST_*` variables**: Environment variables prefixed with `ZT_TEST_` exist strictly for test determinism and must never be enabled in production configs.

### Zotero Plugin Unit Tests

Pure JavaScript logic and wiring tests run offline with Node's built-in test runner:

```sh
node --test plugin/test/*.test.js
```

### Real-Model Smoke Tests (Opt-In)

`tests/test_real_model_smoke.py` is skipped by default. Only run it locally when you intentionally want to spend API credits against real endpoints:

```sh
ZT_REAL_MODEL_SMOKE=1 .venv/bin/pytest tests/test_real_model_smoke.py
```

---

## 3. Building the Zotero Plugin (`.xpi`)

```sh
.venv/bin/python plugin/build.py
```

This writes `plugin/dist/zotero-translate.xpi` and `plugin/dist/update.json` (git-ignored). Install the `.xpi` via Zotero **Tools → Plugins → Install Plugin From File…** to verify UI changes.

---

## 4. Running a Local Dev Daemon Safely

Never test against your live production daemon on port `8920` or real `~/.config/zotero-translate/*.env` credentials. Start an isolated instance with mock `.env` files pointing to a closed local port:

```sh
DEV_DIR=$(mktemp -d)
.venv/bin/zotero-translate serve \
  --port 8941 \
  --data-dir "$DEV_DIR" \
  --profiles-dir "$DEV_DIR/profiles" \
  --env-file /path/to/mock-model.env \
  --argon-env-file /path/to/mock-argon.env
```

---

## 5. AGPL-3.0 Compliance (`engine/` Modifications)

`engine/` contains a modified copy of **BabelDOC v0.6.4** (AGPL-3.0). Per AGPL-3.0 Section 5(a) and `tests/test_licensing.py`:

- Any code change inside `engine/` **must** be accompanied by an updated directory-level entry (in both the **English** and **中文** sections) in [engine/MODIFICATIONS.md](engine/MODIFICATIONS.md).
- Do not include internal ticket numbers or decision logs in `engine/MODIFICATIONS.md`.
- Run `.venv/bin/pytest tests/test_licensing.py` to verify license and attribution checks pass.

---

## 6. Secret Hygiene & Pull Request Checklist

- **Never commit secrets**: Never commit `.env` files, real API keys, `~/Library/Logs/zotero-translate/`, or real `model-cache/` / `tasks/` artifacts.
- **Keep docs synchronized**: When changing CLI flags, HTTP endpoints, `.env` keys, or Zotero UI labels, update [README.md](README.md), [README.en.md](README.en.md), [AGENTS.md](AGENTS.md), and [CHANGELOG.md](CHANGELOG.md) as applicable.
- **Security review**: Review [SECURITY.md](SECURITY.md) before modifying HTTP handlers, CORS/`Host` checks, credential storage, or GitHub Actions workflows.
- **Before opening a PR**:
  1. `.venv/bin/pytest -n auto` passes without skipped/relaxed assertions (except `test_real_model_smoke.py` and `test_plugin_package.py` dev-tool skips).
  2. `node --test plugin/test/*.test.js` passes.
  3. `engine/MODIFICATIONS.md` is updated if `engine/` was touched.
