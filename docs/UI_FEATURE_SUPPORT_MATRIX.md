# ModelVault — UI Feature & Truthful Support Matrix

**Baseline:** v1.6.0 (`f3532cd`) + `feature/premium-product-ui`  
**Rule of truth:** every screen renders only data returned by real local/remote APIs or jobs. Nothing is fabricated, and unavailable capabilities (Supabase cloud sync, Milestones E1–E6) are displayed as **On Hold / Pending**, never simulated.

Legend: **Full** = real backend, exercised in UI · **Limited** = real but bounded (explained) · **On Hold** = intentionally not implemented (explicit notice shown) · **N/A** = not applicable to that surface.

---

## 1. Private desktop UI (`local-web/`, `modelvault.py web --desktop`)

| Surface / route | Feature coverage | Data source (real) | Status |
|---|---|---|---|
| `#/vault` (default) | Overview telemetry (capacity, verified integrity, awaiting checks, incomplete drafts, attention bar), collections (verified/stored/damaged/incomplete/public/lost/important), category filter + sidebar categories, search, format filter, sort, pagination, Telegram connect/setup card, HF link inspect, sync action, bookmarks | `/api/local/vault`, `/api/publishing`, `/api/status`, `/api/jobs` | **Full** |
| Categories & triage | Category badges/filters; uncategorized queue with HF suggestions; save per-model or bulk (`chat/coding/vision/image/audio/embeddings/other` + `uncensored` overlay) | `/api/local/vault`, `/api/category` | **Full** |
| `#/find` | Live Hugging Face search (sort/format/task/license/hide-gated/hide-saved/abliterated), evidence badges, copy link, bookmark, side-by-side compare up to 3 (fetches HF facts on demand) | `/search.js` (`HubSearch`, `hubFacts`), `/api/evidence`, `/api/mark` | **Full** (needs internet) |
| `#/add?link=` | Inspect repo, choose weight variants, category picker when HF states none, verify-after-archive, model card preview, bandwidth estimate, start archive job | `/api/inspect`, `/api/card`, `/api/jobs` | **Full** |
| `#/model?id=` | Status/action (resume/verify/repair), part coverage strip, technical specs & provenance, health panel, file inventory (search + pagination), versions + compare, verification history + timeline, saved model card, category editor, restore to folder / export second copy, GitHub publish panel, second copies, bookmark | `/api/local/model`, `/api/health`, `/api/versions`, `/api/compare`, `/api/card?id=`, `/api/category`, `/api/publishing`, `/api/jobs`, `/api/queue/*` | **Full** |
| `#/transfers` | Transfer Manager: active queue + history, queue position, live progress, pause-after-this hold + Carry on, Run next, Pause upload, Stop/Cancel, Retry, terminal output per job | `/api/queue`, `/api/queue/job`, `/api/queue/{next,pause-upload,cancel,retry,pause,resume}`, `/api/job` | **Full** |
| `#/health` | Archive Health: summary counts, Needs help / At risk / Healthy buckets, per-model remedy actions (repair/continue/verify/check), fleet checks (quick scan, look up originals, fill details), in-flight filtering against queue | `/api/health`, `/api/queue`, `/api/jobs` | **Full** |
| `#/pc` (and `#/onboarding`) | This PC & Setup: runtime/telegram/group/publishing status, doctor diagnostics, sync, private storage group create/refresh, Telegram & GitHub setup launchers, recovery kit save/import, machine & privacy summary | `/api/status`, `/api/jobs`, `/api/setup`, `/api/github` | **Full** |
| `#/sync` | Sync & Outbox telemetry (manifest v2 snapshots, outbox counts/rows), Telegram sync action | `/api/local/outbox`, `/api/jobs` | **Limited** — cloud outbox is explicitly **On Hold (E1–E6)** |
| `#/shared`, `#/shared/model` | Shared Catalogue | none (notice only) | **On Hold (E1–E6)** — no fake records |

## 2. Public website + loopback web UI (`web/`)

| Feature | Coverage | Status |
|---|---|---|
| Connect-to-PC experience | Handshake, waiting for approval, countdown, Stop waiting, retry, first-time install steps, Disconnect; origin/token/allowlist enforced by `mv_connect.py` | **Full** |
| Vault dashboard | Overview metrics (archive size, verified %, awaiting checks, unfinished), attention notices, shelves + categories filters, model rows, transfers/health/pc pages (feature-gated by `/api/vault` `features`) | **Full** |
| Find models / add / model detail | HF search, inspect & store, model page (about, files, checksum, versions/compare, category, health, publish, restore/export/kit/import actions), PC-only actions gated on the website with "Open ModelVault on this PC" | **Full** |
| Transfers / Health / This PC | Transfers queue with queue-controls feature gating, hold/resume, health page (quick scan / check / enrich), This PC status + doctor + storage group + recovery kit (local) | **Full** |
| Theme | System / light / dark with no-flash bootstrap (`/theme.js`), persisted | **Full** |

## 3. Onboarding pages (`setup-page/`)

| Flow | Coverage | Status |
|---|---|---|
| Telegram setup (`/`, `setup.html` + `setup.js`) | Existing-login detection, phone → code → 2FA/password → channel selection, friendly errors; credentials stay on localhost | **Full** |
| GitHub publishing setup (`github.html` + `github.js`) | Fine-grained PAT validation, repo link, save/remove, DPAPI-protected on Windows | **Full** |
| Shared assets | `/app.css`, `/icon.svg`, `/theme.js` from `web/`, strict CSP + `X-ModelVault-Token` | **Full** |

## 4. Public download catalogue (`public-site/`, standalone static site)

| Feature | Coverage | Status |
|---|---|---|
| Model catalogue | Published list, search, sort/filter, model detail with files, checksums, download commands (PowerShell/shell) | **Full** |
| Home story | Scroll chapters + 3D checksum cube (`scene.js`, `/three.js` deployed separately) with reduced-motion fallback | **Full** |
| Theme | System / light / dark switcher + no-flash bootstrap (`/theme.js`) | **Full** |
| Privacy boundary | No reference to the private project, vault, accounts, Telegram, or localhost; enforced by `test_public_site.py` | **Enforced** |

---

## 5. Known limitations (shown truthfully in UI)

1. **Cloud sync / shared catalogue (Supabase, Milestones E1–E6)** — on hold per owner decision; local `sync_outbox` is recorded but never pushed; Shared Catalogue views show an explicit on-hold notice.
2. **Multi-PC discovery today** — via the same private Telegram channel (`Sync Telegram channel`) and, optionally, the private Telegram storage group category topics.
3. **No disk staging of weights** — archives stream Hugging Face → PC → Telegram in memory; restore/export writes checked files to a chosen folder.
4. **Public publishes** — GitHub publishing requires a configured repo/PAT and explicit confirmation; nothing is uploaded automatically.
5. **Browser-harness scope** — Playwright checks (`browser_phase2.py`, `browser_phase3.py`, `browser_categories.py`, plus the redesign QA script) run against fake services only; they are not part of the pytest suite.
