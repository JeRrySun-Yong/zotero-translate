### Summary & Motivation

<!-- Describe what this PR changes and why. -->

### Related Issue(s)

<!-- e.g., Closes #12 -->

### Verification & Compliance Checklist

- [ ] **Python Tests:** `.venv/bin/pytest -n 2` passes locally (or CI).
- [ ] **Plugin JS Tests & Packaging:** `node --test plugin/test/*.test.js` passes and `python3 plugin/build.py` succeeds.
- [ ] **AGPL-3.0 Notice (`engine/`):** If any files under `engine/` were modified, `engine/MODIFICATIONS.md` has been updated with a prominent notice of the changes.
- [ ] **Secret Hygiene:** No API keys, bearer tokens, `.env` files (`model.env`, `argon.env`, `profiles/*.env`), or sensitive user data are included in commits or logs.
- [ ] **Documentation:** Updated `README.md` if CLI flags, endpoints, or UI text changed.
