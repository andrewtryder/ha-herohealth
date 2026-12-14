# Hero Health Release Closeout & Security Review Report

> Historical assessment from 2026-12-14. Counts, release state, and recommendations below are a snapshot, not current status. The prior CodeQL false-positive conclusion is unverified: configured URLs may include sensitive path or query data, so alert #1 remains open. Do not bulk-dismiss Dependabot alerts. Claims of non-reachability and audit results below are historical findings, not independently revalidated for this closeout. SDK secret scanning and push protection were subsequently enabled. HA v0.8.0 and SDK v0.3.0 were published; HA PRs #79 and #80 and SDK PR #13 were merged. The SDK Release Please run after #13 failed with bad credentials and requires a valid repository secret.

**Date:** 2026-12-14  
**Architecture Preserved:** `ha-herohealth → herohealth → HeroConnect API`

---

## 1. Security Alert Assessment & Remediation PRs

Full details are documented in security-assessment.md.

- **`py-herohealth`:**
  - **0** open Dependabot alerts (alerts enabled).
  - **0** vulnerabilities in `pip-audit` against the standalone `herohealth==0.3.0` resolution (19 packages, `aiohttp==3.14.5`).
  - **0** `zizmor --offline .github/workflows` findings.
  - **1** open CodeQL alert (`#1`, high, `py/clear-text-logging-sensitive-data` at cli.py): configured URLs are printed and may contain sensitive path or query data. The false-positive claim is unverified; the alert remains open.
  - **Secret scanning** is disabled on `py-herohealth` (`HTTP 404`); recommended to enable (requires maintainer approval).
- **`ha-herohealth`:**
  - **79** open Dependabot alerts (7 critical, 43 high, 28 medium, 1 low): **43** `Pillow` (`12.3.0`), **17** `aiohttp` (`3.14.3`), **15** `PyJWT` (`2.13.0`), **3** `cryptography` (`48.0.1`), **1** `uv` (`0.11.31`).
  - **All 79 alerts** target `uv.lock` (local dev/test environment with `[tool.uv] package = false`) and originate transitively from exact `==` constraints in `homeassistant==2026.8.3` pulled by `pytest-homeassistant-custom-component==0.13.357`.
  - **Shipped integration impact:** The distributed integration ships only `custom_components/hero_health` with `"requirements": ["herohealth==0.3.0"]`; on users' systems those packages are supplied by HA Core. Neither `ha-herohealth` nor `herohealth` imports `Pillow`, `PyJWT`, `cryptography`, `orjson`, or `uv`. Only `aiohttp` is used (strictly as an HTTPS/WSS client to fixed HeroConnect endpoints).
  - **Why no remediation PR is opened:** Raising `herohealth`'s `aiohttp` floor to `>=3.14.4` would break installability on HA `2026.8.3`–`2026.9.4` (including `hacs.json`'s declared minimum `"homeassistant": "2026.8.3"`). End users on HA Core `≥ 2026.10.0` get patched `aiohttp`, `PyJWT`, and `cryptography`; `≥ 2026.10.3` also patches `uv`; `≥ 2026.11.0` clears all 79 alerts (`Pillow==13.0.0`).
  - **Release verdict for HA v0.8.0:** **NOT BLOCKING (GO).** No remediation PR is required.

---

## 2. Corrected PR #80 (`ha-herohealth`)

- **PR:** https://github.com/andrewtryder/ha-herohealth/pull/80 (`ci/harden-sdk-update-workflow`)
- **New Head Commit SHA:** `c8c9d043f61545fb3bb0393df108ba020b94ba36`
- **Changes Applied:**
  - .github/workflows/update-herohealth-sdk.yml:
    - Replaced `.sdk-update-artifact` with non-hidden `sdk-update-artifact` across preparation, upload, download, validation, and `rm -rf` cleanup.
    - Added `if: github.ref == 'refs/heads/main'` to `prepare-and-validate` and `open-pr`.
    - Added `steps.plan.outputs.action == 'skip_stale_base'` to the warning step condition.
    - Added `echo "::add-mask::${AUTH_HEADER}"` before `GIT_CONFIG_VALUE_0` and replaced `git -c ...` CLI args with `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_0`/`GIT_CONFIG_VALUE_0` env vars.
  - scripts/update_sdk.py:
    - Added `base_on_main` ancestry verification against `refs/remotes/origin/main` (raises `ValueError` if false) and `main_changed_managed_files` detection (`skip_stale_base` if `main` updated SDK-managed files after validation).
  - tests/test_sdk_update_workflow.py:
    - Added regression tests for non-hidden staging paths, privilege separation & non-execution of artifact code in `open-pr`, `AUTH_HEADER` masking, `refs/heads/main` guards, no-op gating, and `skip_stale_base`/non-main `base_sha` rejection.
- **Authorship Note:** Commits `fe4873d` and `c8c9d04` on `ci/harden-sdk-update-workflow` were committed with the workspace's pre-existing git identity (`openhands <openhands@all-hands.dev>`). Squash-merging PR #80 will make the maintainer the author of the resulting commit on `main`.
- **Local Verification:**
  - `uv run --locked pre-commit run --all-files`: passed
  - `uv run --locked ruff check .` & `ruff format --check .`: passed
  - `uv run --locked pytest --disable-socket --allow-unix-socket`: **293 passed**, **96.55%** coverage (threshold 95%)
  - `zizmor --offline .github/workflows`: 0 findings
- **PR #80 CI Checks (`c8c9d04`):** All **7** checks passed (`Analyze (actions)`, `Analyze (python)`, `CodeQL`, `Validate/hacs`, `Validate/hassfest`, `Validate/tests`, `Semantic PR title/semantic-pr-title`).
- **Real GitHub Actions Verification:**
  - **Artifact Round-Trip Probe:** Run [`49374199857`](https://github.com/andrewtryder/ha-herohealth/actions/runs/49374199857) succeeded (`upload` and `download` jobs passed). Positive control (`sdk-update-artifact`) preserved all 3 non-symlink files (`manifest.json`, `pyproject.toml`, `uv.lock`) with matching SHA-256 digest `52449262f5a9e156c5779c2675dcca90f96ae639646cbf1798bb61817d42b6b1`; negative control (`.sdk-update-artifact`) failed as expected (`No files were found with the provided path: .sdk-update-artifact. No artifacts will be uploaded.`). Temporary probe branch deleted. *(Earlier attempt `49373750672` failed YAML parsing due to an unquoted `: ` on line 45 of the probe file.)*
  - **Non-`main` Dispatch Guard:** `gh workflow run update-herohealth-sdk.yml --ref ci/harden-sdk-update-workflow -f version=0.3.0` produced run [`49373733316`](https://github.com/andrewtryder/ha-herohealth/actions/runs/49373733316), which completed with `conclusion: skipped` on both `prepare-and-validate` and `open-pr`. Confirmed no `deps/*` branches or PRs were created.

---

## 3. `py-herohealth` PR #13 Secret Prerequisite & Release Maintenance

- **PR:** https://github.com/andrewtryder/py-herohealth/pull/13 (`ci/release-please-token-native-triggers`) — `OPEN`, `MERGEABLE`, all checks green.
- **Secret Status (`RELEASE_PLEASE_TOKEN`):** **MISSING.** `gh secret list -R andrewtryder/py-herohealth` and `gh secret list -R andrewtryder/py-herohealth --env pypi` both returned `no secrets found`. PR #13 was left open as requested.
- **Maintainer Action Required:** Create a fine-grained PAT scoped to `andrewtryder/py-herohealth` with `Contents: Read and write` and `Pull requests: Read and write`, and save it as repository Actions secret `RELEASE_PLEASE_TOKEN` before merging PR #13.
- **Workflow Review:**
  - `release-please.yml` uses `secrets.RELEASE_PLEASE_TOKEN` and `release-please-config.json` excludes `.github`, `docs`, `tests`, `CONTRIBUTING.md`, `AGENTS.md`, and `release-please-config.json` (plus `ci:`, `docs:`, `test:`, `chore:` hidden/non-releasing).
  - `release.yml` triggers natively on `push: tags: ['v*']`, runs `ci.yml`, verifies checksums and PyPI non-existence, and publishes via PyPI Trusted Publishing (`id-token: write`, `environment: pypi`).
  - `pypi` environment protection retains `required_reviewers: ["andrewtryder"]` and custom branch policy.
  - Note: `release.yml` does not send a `repository_dispatch` (`herohealth-released`) to `ha-herohealth`; downstream `ha-herohealth` checks PyPI on its daily schedule (`15 7 * * *` UTC, ≤24h latency) or manual `workflow_dispatch` on `main`.

---

## 4. `ha-herohealth` v0.8.0 Release Readiness (PR #79)

- **PR:** https://github.com/andrewtryder/ha-herohealth/pull/79 (`chore(main): release 0.8.0`)
- **Recommendation:** **GO** for releasing v0.8.0.
- **Verified:**
  - `custom_components/hero_health/manifest.json`: `"version": "0.8.0"`, `"requirements": ["herohealth==0.3.0"]`.
  - `.release-please-manifest.json`: `{".":"0.8.0"}`.
  - `scripts/check_sdk_pin.py` run on PR #79 head (`ab97e46dc7940bc034b0732b7055956bcaa95b35`): `Verified herohealth==0.3.0` (`manifest.json`, `pyproject.toml`, and `uv.lock` agree).
  - `CHANGELOG.md`: records `0.8.0` (`v0.7.0...v0.8.0`) referencing `#78` (`feat: migrate Hero integration to herohealth 0.3.0 SDK`, `b631f18`).
  - PR is `MERGEABLE` on current `main` (`b631f18`) with all **7** CI checks passing (`hacs`, `hassfest`, `tests`, `semantic-pr-title`, `CodeQL`, `Analyze (python)`, `Analyze (actions)`).
  - Security review clears v0.8.0 with no blocking findings.

---

## 5. Published Versions & URLs

- **`herohealth` v0.3.0 (Published):**
  - PyPI: https://pypi.org/project/herohealth/0.3.0/
  - GitHub Release: https://github.com/andrewtryder/py-herohealth/releases/tag/v0.3.0
- **`ha-herohealth` v0.8.0 (Pending maintainer merge of PR #79):**
  - Current published release remains `v0.7.0`; PR #79 (`ab97e46`) is ready to merge for `v0.8.0`.

---

## 6. Integration Verification

- **Independent SDK CLI install:** `uvx --from herohealth==0.3.0 herohealth --help` succeeded cleanly (19 packages installed).
- **No HA dependency in SDK:** `grep -rn "homeassistant"` across `py-herohealth/src` and `py-herohealth/pyproject.toml` returned zero matches.
- **No duplicated Hero protocol in HA:** `grep` in `ha-herohealth/custom_components/` confirmed protocol/OAuth delegation exclusively via `self._sdk.oauth` (`AsyncHeroClient`).
- **Cross-repo compatibility test (`ha-compat.yml`):** Latest `main` run [`49370343974`](https://github.com/andrewtryder/py-herohealth/actions/runs/49370343974) checked out `ha-herohealth`, installed local `py-herohealth`, verified `herohealth==0.3.0`, and executed the full HA offline suite (**281 passed**, **96.55%** coverage).
- **Documentation:** `CONTRIBUTING.md` and `README.md` in both repositories document independent versioning, SDK-first ownership, release sequencing, and local cross-repo testing.
- **Main branch workflows:** Latest `main` runs on both repositories (`HA Compatibility`, `CI`, `Release Please`, `CodeQL`, `Validate`, `release-please`, `Dependency Graph`) are all green.

---

## 7. Recommended `ha-herohealth` `main` Branch Ruleset

Prepared in ha-main-ruleset.json (not applied; awaiting explicit approval):

- Target: `branch` (`~DEFAULT_BRANCH`), enforcement `active`, `bypass_actors: []`.
- Rules: `deletion`, `non_fast_forward`, `required_linear_history`, `pull_request` (`required_approving_review_count: 0`, `allowed_merge_methods: ["squash", "rebase"]`), `required_status_checks` (`strict_required_status_checks_policy: true`, contexts `hacs`, `hassfest`, `tests`, `semantic-pr-title` with `integration_id: 15368`), `code_scanning` (`CodeQL`, `security_alerts_threshold: high_or_higher`, `alerts_threshold: errors`).
- **Automation compatibility:**
  - `ha-herohealth` `Allow squash merging` and `Allow rebase merging` are enabled, and CodeQL default setup (`python`, `actions`) is `configured`.
  - Release Please PRs, Dependabot PRs, and `update-herohealth-sdk.yml` PRs (created with `RELEASE_PLEASE_TOKEN` PAT) all trigger `pull_request` workflows so required checks run normally; `v*` tag/release creation by Release Please does not push directly to `main`.

---

## 8. Remaining Maintainer Approvals & Unverified Post-Merge Items

### Maintainer Approvals Needed (Recommended Order)
1. **Merge `ha-herohealth` PR #79** (`chore(main): release 0.8.0`) and verify the resulting GitHub Release `v0.8.0` and HACS metadata.
2. **Update `ha-herohealth` PR #80** against the updated `main` (after #79 merges), confirm CI passes, and **squash-merge PR #80**.
3. **Configure `RELEASE_PLEASE_TOKEN` secret** in `andrewtryder/py-herohealth`, then **squash-merge PR #13**.
4. **Apply the `ha-herohealth` `main` ruleset** via `gh api -X POST repos/andrewtryder/ha-herohealth/rulesets --input ha-main-ruleset.json`.
5. **Security housekeeping (optional, requires approval):** Review individual alerts as appropriate; preserve the HA baseline unless a concrete issue warrants a change. CodeQL alert #1 remains open.

### Live Automation Items Unverifiable Until After Merges
- `py-herohealth` Release Please execution on `main` after `RELEASE_PLEASE_TOKEN` is added and PR #13 merges (and confirming `ci:` commits do not open a release PR).
- `ha-herohealth` `v0.8.0` GitHub Release creation and HACS release metadata after PR #79 merges.
- Live `update-herohealth-sdk.yml` no-op run on `main` after PR #80 merges and end-to-end PR creation upon the next published `herohealth` release on PyPI.
