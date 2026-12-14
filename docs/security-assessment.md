# Security Assessment: `py-herohealth` and `ha-herohealth`

> Historical assessment from 2026-12-14. Counts, release state, and recommendations below are a snapshot, not current status. The prior CodeQL false-positive conclusion is unverified: configured URLs may include sensitive path or query data, so alert #1 remains open. Do not bulk-dismiss Dependabot alerts. Claims of non-reachability and audit results below are historical findings, not independently revalidated for this closeout. SDK secret scanning and push protection were subsequently enabled. HA v0.8.0 and SDK v0.3.0 were published; HA PRs #79 and #80 and SDK PR #13 were merged. The SDK Release Please run after #13 failed with bad credentials and requires a valid repository secret.

**Assessment Date:** 2026-12-14  
**Verdict for `ha-herohealth` v0.8.0 Release:** **NOT BLOCKING (GO)** — no remediation PR is required in either repository prior to releasing `ha-herohealth` v0.8.0.

---

## 1. Executive Summary

| Repository | Open Dependabot Alerts | `pip-audit` Findings | Code Scanning (CodeQL) | Secret Scanning | `zizmor --offline` |
| --- | --- | --- | --- | --- | --- |
| `andrewtryder/py-herohealth` | **0** (alerts enabled) | **0** (latest resolution of `herohealth==0.3.0`) | **1** (`#1` high, open; false-positive conclusion unverified) | Disabled (`404`) | **0** findings |
| `andrewtryder/ha-herohealth` | **79** (7 critical, 43 high, 28 medium, 1 low) | **6** packages in `uv.lock` (`aiohttp`, `cryptography`, `orjson`, `pillow`, `pyjwt`, `uv`) | **0** | **0** | **0** findings |

### Key Findings

1. **All 79 Dependabot alerts in `ha-herohealth` reside exclusively in `uv.lock`**, which locks the repository's local development and test environment (`[tool.uv] package = false`).
2. **All 5 alerted packages originate from exact `==` constraints pinned by `homeassistant==2026.8.3`**, which is pulled transitively by the dev/test dependency `pytest-homeassistant-custom-component==0.13.357` (explicitly ignored in `.github/dependabot.yml` to preserve the deterministic minimum-supported HA 2026.8.3 CI baseline).
3. **The distributed Home Assistant integration (`custom_components/hero_health/`) ships only Python source and `manifest.json` pinning `"requirements": ["herohealth==0.3.0"]`.** On users' installations, `aiohttp`, `pillow`, `PyJWT`, `cryptography`, and `uv` are supplied and constrained by the user's Home Assistant Core version.
4. **Published `herohealth==0.3.0` is clean in standalone environments:** resolving `herohealth==0.3.0` independently yields 19 packages including `aiohttp==3.14.5` with **0 vulnerabilities** under `pip-audit`.
5. **Raising the `aiohttp` floor in `py-herohealth` (`>=3.14.4`) would break HA compatibility:** `homeassistant` `2026.8.3` through `2026.9.4` pin `aiohttp==3.14.3`, so raising the floor in `herohealth` would make `ha-herohealth` uninstallable on the declared minimum supported HA version (`"homeassistant": "2026.8.3"` in `hacs.json`).
6. **Direct code audit (`grep`)** confirms neither `custom_components/hero_health/` nor `py-herohealth/src/` imports `PIL`/`Pillow`, `jwt`/`PyJWT`, `cryptography`, `orjson`, or `uv`. Only `aiohttp` is used (strictly as an HTTPS/WSS **client** against fixed HeroConnect endpoints).

---

## 2. `ha-herohealth` Dependabot & `pip-audit` Assessment (Grouped by Package)

All 79 alerts target `manifest_path: uv.lock`, `relationship: transitive`. Although GitHub labels `uv.lock` entries as `scope: runtime`, `[tool.uv] package = false` means `ha-herohealth` does not publish a package from `pyproject.toml`; in practice, `homeassistant==2026.8.3` and its dependencies are **development/testing** dependencies in `uv.lock` (pulled via `[dependency-groups] dev` → `pytest-homeassistant-custom-component==0.13.357`), and **HA Core runtime** dependencies on end-user systems.

| Package & Locked Version | Open Alerts (Severity Breakdown) | Fixed Version(s) | Dependency Origin | Scope in Repo vs. Runtime | Reachable via Integration / SDK? | Originates from HA Core Pin? | Affects Published `herohealth`? | Remediation & Compatibility Implications |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **`Pillow` `12.3.0`** | **43** (5 Critical, 24 High, 14 Medium) | `13.0.0` | Transitive via `pytest-homeassistant-custom-component==0.13.357` → `homeassistant==2026.8.3` | Dev/test lock only (HA Core on user systems) | **No.** Zero imports of `PIL`/`Pillow` or image decoding in `custom_components/hero_health` or `herohealth`. | **Yes** (`pillow==12.3.0`) | **No** | End users receive `pillow==13.0.0` on **HA Core ≥ `2026.11.0`**. Repo lock stays at `2026.8.3` unless minimum HA version is bumped. |
| **`PyJWT` `2.13.0`** | **15** (1 Critical, 6 High, 8 Medium) | `2.14.0` (12), `2.15.0` (2), `none` (1: `GHSA-gvp8-978c-rx2q` affects `2.11.0..2.13.0`) | Transitive via `homeassistant==2026.8.3` (and `hass-nabucasa`, `pycognito`, `pygithub`) | Dev/test lock only (HA Core on user systems) | **No.** Zero imports of `jwt`/`PyJWT` in `custom_components/hero_health` or `herohealth`. | **Yes** (`PyJWT==2.13.0`) | **No** | End users receive `PyJWT==2.15.1` on **HA Core ≥ `2026.10.0`** (outside `<=2.13.0` for all 15 advisories). |
| **`aiohttp` `3.14.3`** | **17** (11 High, 5 Medium, 1 Low) | `3.14.4` | Transitive via `homeassistant==2026.8.3` (and `herohealth==0.3.0`, `hass-nabucasa`, `aiogithubapi`, `aiohasupervisor`, `pytest-aiohttp`, `snitun`, etc.) | Dev/test lock; on user systems constrained by HA Core | **Server-side (9 alerts): No.** **Client/WS/Cookie (8 alerts): Only via malicious/compromised upstream HeroConnect server.** See §2.1. | **Yes** (`aiohttp==3.14.3`) | **Only when co-installed with HA 2026.8.x–2026.9.x.** Standalone `herohealth==0.3.0` resolves `aiohttp==3.14.5` (0 alerts). | End users receive `aiohttp==3.14.4` on **HA Core ≥ `2026.10.0`** and `3.14.5` on **≥ `2026.10.2`**. Raising `herohealth`'s floor to `>=3.14.4` would break HA `2026.8.3`–`2026.9.4` compatibility. |
| **`cryptography` `48.0.1`** | **3** (2 High, 1 Medium) | `49.0.0` (2), `50.0.0` (1) | Transitive via `homeassistant==2026.8.3` (and `acme`, `pyopenssl`, `securetar`, `hass-nabucasa`, `josepy`, `snitun`, `bluetooth-data-tools`) | Dev/test lock only (HA Core on user systems) | **No.** Zero direct imports; neither `herohealth` nor `ha-herohealth` calls PKCS#7 decryption (`GHSA-g6cj-pr64-35w5`) or custom `cryptography` X.509 `permittedSubtrees`/chain verification (`GHSA-jwv3-5hgf-82ww`, `GHSA-m2h6-j472-rp4c`). | **Yes** (`cryptography==48.0.1`) | **No** | End users receive `cryptography==50.0.1` on **HA Core ≥ `2026.10.0`** (`50.0.2` on `≥ 2026.11.0`). |
| **`uv` `0.11.31`** | **1** (1 Critical: `GHSA-hq85-5cpj-mr62`) | `0.13.4` | Transitive via `homeassistant==2026.8.3` (`uv==0.11.31`) | Dev/test lock only (HA Core on user systems) | **No.** Neither integration nor SDK invokes `uv`. CI uses the `astral-sh/setup-uv` v10.4.2 binary (`0.13.x`), not the locked `uv` wheel. | **Yes** (`uv==0.11.31`) | **No** | End users receive `uv==0.13.5+` on **HA Core ≥ `2026.10.3`**. |
| **`orjson` `3.11.9`** *(via `pip-audit` only; 0 Dependabot alerts)* | **0** Dependabot (`3` `pip-audit`: `PYSEC-2026-4405`, `PYSEC-2026-4403`, `PYSEC-2026-4406`) | None published | Transitive via `homeassistant==2026.8.3`, `aiohasupervisor`, `webrtc-models` | Dev/test lock only | **No.** Not imported by `ha-herohealth` or `herohealth` (both use stdlib `json`). | **Yes** (`orjson==3.11.9`) | **No** | No upstream fix exists; not reachable by integration or SDK. |

### 2.1 Detailed Reachability Breakdown for `aiohttp==3.14.3` (17 Alerts)

Both `custom_components/hero_health/session.py` (`async_create_clientsession` with isolated `aiohttp.CookieJar()`) and `herohealth` (`AsyncHeroClient`, `AsyncHeroOAuthClient`, `dispense.py` WebSocket client) use `aiohttp` **exclusively as an HTTPS/WSS client** connecting to fixed HeroConnect origins (`api.herohealth.com`, `rtm.herohealth.com`, `login.herohealth.com`). Neither runs an `aiohttp.web` server or processes untrusted URLs.

- **Server-side only — Not reachable (9 alerts):**
  - `#80` High `GHSA-28qf-cpwq-vmc2` (`CVE-2026-128130`): Pure-Python server parser request replay behind declined upgrade
  - `#79` High `GHSA-jm3w-gw2p-xjfj` (`CVE-2026-128124`): `Application.add_domain()` wildcard ReDoS
  - `#78` High `GHSA-pw86-h8fm-j323` (`CVE-2026-128129`): Server upgrade request unbounded buffering
  - `#77` High `GHSA-24c4-3p7v-29cm` (`CVE-2026-128127`): Server `BodyPartReader.read_chunk()` base64 multipart bypass
  - `#74` High `GHSA-xgw8-8ccx-rmqh` (`CVE-2026-128126`): Server `Request.post()` form-field quadratic MultiDict insertion
  - `#22` High `GHSA-9xw5-w5jj-pvcg` (`CVE-2026-111066`): Server multipart `Request.post()` FD exhaustion
  - `#20` High `GHSA-5wr8-gcqf-gqf3` (`CVE-2026-111064`): Server initial request/header timeout missing
  - `#26` Medium `GHSA-f9xw-jh8m-3mwq` (`CVE-2026-111748`): Server absolute-form target `Request.scheme` spoofing
  - `#23` Medium `GHSA-pqxq-w44r-73xw` (`CVE-2026-111750`): Server pure-Python parser request smuggling
- **Client / WebSocket / CookieJar — Low practical risk (8 alerts; requires malicious/compromised upstream HeroConnect server):**
  - `#76` High `GHSA-3rp8-rxj8-mvjw` (`CVE-2026-128128`): WebSocket `max_msg_size` 64-bit integer overflow in C extension (requires malicious WS server frame)
  - `#72` High `GHSA-5rmc-48h2-hvcm` (`CVE-2026-128132`): WebSocket receive queue bypass via small/compressed messages (requires malicious WS server)
  - `#18` High `GHSA-2g87-pp6c-29x5` (`CVE-2026-123817`): WebSocket fragmented frame memory overhead (requires malicious WS server)
  - `#73` High `GHSA-h4cc-hm5h-fmm9` (`CVE-2026-128131`): Concatenated compressed streams CPU exhaustion (requires malicious server response)
  - `#75` Medium `GHSA-5pv8-vvhc-h7jv` (`CVE-2026-128125`): Unbounded `Set-Cookie` storage in client `CookieJar` (requires malicious server `Set-Cookie` headers)
  - `#24` Medium `GHSA-6cjc-53gc-5rqm` (`CVE-2026-111065`): Connector pool exhaustion via `Max-Age` overflow
  - `#19` Medium `GHSA-494j-54xm-rwp3` (`CVE-2026-111063`): `Secure` attribute not enforced for shared cookie (integration uses HTTPS/WSS only)
  - `#25` Low `GHSA-gx76-c99x-2c96` (`CVE-2026-111749`): Subdomain cookie removing Host-Only scope

---

## 3. Complete Alert Identifier Index (`ha-herohealth`)

- **Pillow (`12.3.0` → `13.0.0`, 43 alerts):**
  - **Critical (5):** `#27` `GHSA-8g5g-8vmr-9782`, `#36` `GHSA-w889-685w-c8fh`, `#53` `GHSA-332p-7hrc-92wf`, `#59` `GHSA-v9pv-5gc8-w2m6`, `#68` `GHSA-5x8w-8jj5-q52h`
  - **High (24):** `#28` `GHSA-c6hw-5grf-ff96`, `#30` `GHSA-p4wg-p73j-c528`, `#31` `GHSA-pchr-8j38-3x4p`, `#32` `GHSA-q45j-58j2-45rg`, `#34` `GHSA-65qm-jvmh-6pqg`, `#35` `GHSA-58r4-6rv3-gfh8`, `#38` `GHSA-7mwm-ghpf-9vrm`, `#39` `GHSA-j4m9-6w36-pw47`, `#40` `GHSA-cp9v-662q-vvx9`, `#41` `GHSA-27h8-gf7j-v5hc`, `#43` `GHSA-22hg-r758-rrw9`, `#48` `GHSA-jg86-v3jv-hrpm`, `#49` `GHSA-gg2r-wvfm-q9rx`, `#50` `GHSA-5xm2-6676-qcp9`, `#51` `GHSA-f2g6-542v-9j58`, `#57` `GHSA-g842-9rc4-69pw`, `#60` `GHSA-mrfp-p49p-3hf2`, `#62` `GHSA-3j72-p6qg-6xp7`, `#63` `GHSA-g4qv-2jxx-769h`, `#64` `GHSA-9v9v-9qvf-h2hj`, `#65` `GHSA-g7cr-3p24-7wf7`, `#66` `GHSA-78g4-xqwv-q3g8`, `#69` `GHSA-xvh5-g6gv-559v`, `#70` `GHSA-xcvg-w56q-r89m`
  - **Medium (14):** `#29` `GHSA-462x-pgg6-55fp`, `#33` `GHSA-vx6w-vv9f-6gvg`, `#37` `GHSA-4558-3h8r-v8xp`, `#42` `GHSA-fc9g-5qg7-mf45`, `#44` `GHSA-74r2-7ff9-mjj2`, `#45` `GHSA-rfgq-q3w2-pmv2`, `#46` `GHSA-xgh8-jp6q-p5x8`, `#47` `GHSA-254f-3936-288h`, `#52` `GHSA-4rr5-89j8-mwwm`, `#56` `GHSA-p8hx-v2p6-rp84`, `#58` `GHSA-24rc-8hj2-v98c`, `#61` `GHSA-4rm8-3hmm-39fg`, `#67` `GHSA-654x-cwwv-5j9c`, `#71` `GHSA-wqgw-9xfh-qf2g`
- **PyJWT (`2.13.0` → `2.14.0` / `2.15.0` / `none`, 15 alerts):**
  - **Critical (1):** `#10` `GHSA-ffc3-869f-jxw9`
  - **High (6):** `#6` `GHSA-r6x4-923q-g947`, `#7` `GHSA-p4g4-x82p-q773`, `#8` `GHSA-9v7f-9g4p-ffgj`, `#9` `GHSA-w2cx-738m-mc7w`, `#13` `GHSA-9j54-fg26-wv3r`, `#55` `GHSA-pxh4-856f-4h89`
  - **Medium (8):** `#4` `GHSA-w6j9-cwv2-h6wq`, `#5` `GHSA-2gx3-rcp4-g85q`, `#11` `GHSA-hxm8-2xgr-2p9m`, `#12` `GHSA-8wjv-2p76-3863`, `#14` `GHSA-jwrc-g2q2-pq5p`, `#15` `GHSA-42vr-xj54-vc7v`, `#16` `GHSA-gvp8-978c-rx2q` (`fixed: none`), `#17` `GHSA-x33g-cr3x-6449`
- **`aiohttp` (`3.14.3` → `3.14.4`, 17 alerts):** listed in §2.1.
- **`cryptography` (`48.0.1` → `49.0.0` / `50.0.0`, 3 alerts):** `#1` High `GHSA-g6cj-pr64-35w5`, `#2` High `GHSA-jwv3-5hgf-82ww`, `#3` Medium `GHSA-m2h6-j472-rp4c`.
- **`uv` (`0.11.31` → `0.13.4`, 1 alert):** `#21` Critical `GHSA-hq85-5cpj-mr62`.

---

## 4. Home Assistant Core Compatibility Matrix (PyPI `requires_dist`)

| HA Core Version | `aiohttp` | `PyJWT` | `cryptography` | `Pillow` | `uv` | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| `2026.8.3` *(current CI & `hacs.json` floor)* | `3.14.3` | `2.13.0` | `48.0.1` | `12.3.0` | `0.11.31` | Current `ha-herohealth` `uv.lock` baseline |
| `2026.9.0` – `2026.9.4` | `3.14.3` | `2.13.0` | `48.0.1` | `12.3.0` | `0.12.5` | Still pins vulnerable `aiohttp`, `PyJWT`, `cryptography`, `Pillow`, `uv` |
| `2026.10.0` – `2026.10.1` | `3.14.4` | `2.15.1` | `50.0.1` | `12.3.0` | `0.12.23` | Fixes `aiohttp`, `PyJWT`, `cryptography` |
| `2026.10.3` – `2026.10.4` | `3.14.5` | `2.15.1` | `50.0.1` | `12.3.0` | `0.13.5` | Also fixes `uv`; `pytest-homeassistant-custom-component` `0.13.375` targets `2026.10.4` |
| **`2026.11.0` – `2026.12.2`** | `3.14.5` | `2.15.1` | `50.0.2` | `13.0.0` | `0.13.6`–`0.13.8` | **Fixes all 79 Dependabot alerts** |

---

## 5. `py-herohealth` Security Status

- **Dependabot:** 0 open alerts (alerts enabled).
- **`pip-audit` on `herohealth==0.3.0` (latest resolution):** 0 vulnerabilities across all 19 resolved dependencies (`aiohttp==3.14.5`, `httpx==0.29.0`, `websockets==17.4`, `python-dotenv==1.2.4`, `filelock==4.6.0`, etc.).
- **Workflow security (`zizmor --offline .github/workflows`):** 0 findings in both repositories.
- **CodeQL (`py-herohealth`):** 1 open alert (`#1`, high, `py/clear-text-logging-sensitive-data` at `src/herohealth/cli.py:115`). The probe prints configured URLs. HTTPS origin validation rejects embedded credentials, but does not establish that paths and query strings contain no sensitive values. The alert remains open.

---

## 6. Remediation & Maintainer Options

**No remediation PR is required for v0.8.0.** The earlier review did not establish exploitability through the integration or SDK, and changing `aiohttp` or `uv.lock` right now would either break HA `2026.8.3` compatibility or alter the deliberate minimum-supported HA baseline.

After releasing `ha-herohealth` v0.8.0, the maintainer has two clean paths (approval required before changing alerts or baseline):

1. **Option A — Keep the HA `2026.8.3` minimum-support floor (Recommended if 2026.8 users are still supported):**
   - Review the dev/test `uv.lock` Dependabot alerts individually ("Dev/test lockfile pins from Home Assistant Core 2026.8.3 baseline; not shipped in integration and not reachable") referencing this assessment, and optionally document in `README.md` that users should run HA Core ≥ `2026.11.0` (or ≥ `2026.10.0` for `aiohttp`/`PyJWT`/`cryptography` fixes).
2. **Option B — Bump minimum supported HA version in a future minor release:**
   - Raise `"homeassistant"` in `hacs.json` and `pytest-homeassistant-custom-component` in `pyproject.toml`/`uv.lock` to HA `2026.11.0+` (when `pytest-homeassistant-custom-component` tracks ≥ `2026.11.0`; current PyPI latest `0.13.375` tracks `2026.10.4`, which clears `aiohttp`, `PyJWT`, `cryptography`, and `uv`, leaving only `Pillow`).
