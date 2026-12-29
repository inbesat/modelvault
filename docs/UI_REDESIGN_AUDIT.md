# ModelVault v1.6.0 — Complete Repository & UI Audit

**Audited baseline:** `C:\Users\Laptop\Projects\ModelVault-PremiumUI`  
**Branch:** `feature/premium-product-ui` (branched from `origin/main` at `f3532cde1399663d39af4f697ce9f27eab96f370`, tag `v1.6.0`)  
**Remote repository:** `https://github.com/inbesat/modelvault.git` (`HEAD` == `origin/main` == `f3532cd`)

---

## 1. Executive Summary

ModelVault `v1.6.0` already has a rich Python backend and three distinct frontend surfaces:

1. **`web/`** (`mv_web.Handler`, plus Connect-to-PC proxy via `mv_connect.SiteHandler` and Vercel hosting at `modelvault-amber.vercel.app`) — acts as both the public website + Connect-to-PC interface and the default `python modelvault.py web` local UI.
2. **`local-web/`** (`mv_web.LocalDesktopHandler`, opened with `python modelvault.py web --desktop`) — isolated private localhost desktop UI introduced in PR #2 (`402d7a5`), using modular ES JavaScript and local-only `/api/local/*` SQLite telemetry (`archive_snapshots`, `verification_runs`, `sync_outbox`).
3. **`public-site/`** (standalone static portal for publicly published GitHub model releases) — features Three.js `0.188.0` scrollytelling (`scene.js` + `home.js`), catalogue filtering (`catalogue.js` + `site.js`), SHA-256 visual bit patterns, and PowerShell/shell verification download scripts.
4. **`setup-page/`** (`mv_setup.SetupHandler`, `mv_setup_github.GitHubHandler`) — localhost-only onboarding flows for personal Telegram authentication (`setup.html`) and fine-grained GitHub PAT setup (`github.html`), sharing `/app.css` from `web/`.

---

## 2. Backend Evolution Since PR #2 (`402d7a5` -> `f3532cd`)

Inspection of `git log 669ec84..origin/main` confirmed major new backend functionality already shipped on `main`:

- **Persistent Resumable Queue (`mv_jobs.py`):** SQLite `jobs` queue (`queue.lock` single-worker coordination across CLI/web/Connect helper), `Pause upload` (`pause_upload`), `Pause after this one` (`hold`), `Carry on` (`go_on`), `Run next` (`promote`), `Cancel`, `Retry`, `resumable` checkpoint detection, and `Resume Upload` flows in `modelvault.py`.
- **Archive Health, Quick Scans & Version Comparison (`mv_health.py`, `mv_versions.py`):** Non-downloading Telegram chunk scan (`scan`), upstream origin status monitoring (`check`), recovery kit generation/import (`kit`/`import`), connection diagnostics (`doctor`), and multi-revision `compare`.
- **Saved Model Details (`mv_details.py`):** Extraction and local snapshot caching (`metadata_snapshots`) of architecture, family, parameter count, context length, Safetensors tensor types, quantization method, base model lineage, and saved `README.md`.
- **Model Categories & Private Storage Group (`mv_categories.py`, `mv_group.py`):** Seven model categories (`chat`, `coding`, `vision`, `image`, `audio`, `embeddings`, `other`) + `uncensored` overlay flag stored in side tables (`categories`, `cards`, `model_topics` keeping catalogue `user_version == 2` backward compatibility with 1.5.0); automated category topic management inside `"ModelVault storage"` private Telegram forum group + General topic model cards for cross-PC category syncing.
- **Supabase Milestone D + E0 Architecture (`supabase/`, `docs/architecture/SYNC_CONTRACT.md`):** Preserved on hold per explicit owner decision (no E1–E6 implementation, no hosted Supabase credentials).

---

## 3. UI & Integration Audit Findings

### Critical Divergence: `local-web/` vs `v1.6.0` Backend
While `web/` (`v1.4.1`–`v1.6.0`) received `pages.js` and category/queue upgrades, **`local-web/` (`LocalDesktopHandler`) stayed largely at the PR #2 baseline** and lacks UI/API exposure for:
1. **Transfer Queue (`#/transfers`):** `LocalDesktopHandler` does not whitelist `/api/queue`, `/api/queue/job`, or `/api/queue/{next,pause-upload,cancel,retry,pause,resume}`. Also `#job-stop` calls `/api/job/stop` instead of `/api/queue/cancel`, and `#job-retry` only handles incomplete uploads instead of `/api/queue/retry`.
2. **Archive Health (`#/health`):** `LocalDesktopHandler` does not expose `/api/health` (`Quick scan`, `Check all originals`, `Enrich details`, damaged/at-risk queues).
3. **This PC Diagnostics, Categories & Storage Group (`#/pc`, `#/add`, `#/model`):**
   - `LocalDesktopHandler` does not expose `/api/status`, `/api/category`, `/api/versions`, `/api/compare`, or `/api/details`.
   - `local-web/src/views/add.js` omits the `category`/`uncensored` selector and `then_verify` checkbox.
   - `local-web/src/views/vault.js` omits category shelves/filters and the `"Not sorted yet"` batch triage workflow despite `mv.summaries(db)` already returning `category`, `uncensored`, and `suggested`.
   - `local-web/src/views/localModel.js` lacks category editing, health checks panel, and version comparison (`compare`).
4. **Settings & Recovery Kit:** `local-web/` lacks Recovery Kit (`kit` / `import`), `doctor` (`Test connections`), and Storage Group (`group`) controls in Setup/Connections (`#/onboarding`).

### UI / UX Audit Across All Surfaces
- **`web/` (`modelvault-amber.vercel.app` & default `web` command):** Functional functional-first rail layout (`web/app.css`, 527 lines), but collapses navigation awkwardly on mobile without a slide-over drawer, relies on basic native typography and plain text transfer readouts, and uses an understated Connect-to-PC status view.
- **`local-web/` (`web --desktop`):** Well-structured accessible DOM components and responsive drawer, but looks like a clean utility shell rather than a cohesive flagship AI preservation workbench, lacks dark/light polish parity on dense tables, and is missing core `v1.6.0` workflows listed above.
- **`public-site/`:** Currently uses a raw yellow/black shipping-label visual identity (`#ffcf1a` + `Bahnschrift`) disconnected from ModelVault's emerald-obsidian identity, lacks a user theme toggle (`system/light/dark`), and displays utilitarian filters/file rows.
- **`setup-page/`:** Shares `/app.css` from `web/`; keeping shared design tokens in `web/app.css` while preserving element IDs and `data-step`/`data-send` attributes ensures cohesive styling without breaking auth flows.

---

## 4. Non-Negotiable Constraints & Test Contracts Preserved

1. **Three-Tier Boundary Isolation (`tests/test_web.py`, `tests/test_connect.py`):**
   - `LocalDesktopHandler` MUST NOT subclass `mv_web.Handler`, MUST NOT define `act()`, and its private endpoints (`/api/local/vault`, `/api/local/model`, `/api/local/outbox`, `/src/app.js`, `/styles/*`) MUST NEVER appear in `mv_web.GETS`, `mv_web.FILES`, `Handler`, or `mv_connect.SiteHandler`.
   - Conversely, `/api/vault` and `/api/disconnect` MUST continue returning `404` on `LocalDesktopHandler`.
   - `mv_connect.py` `ACTIONS`, `ASKS_FIRST`, port `8391`, and Windows confirmation dialogs remain untouched.
2. **Public Website & Installer Contracts (`tests/test_hub_search.py`, `tests/test_categories.py`, `tests/test_installer.py`):**
   - Preserve exact strict CSP headers in `web/vercel.json`, `public-site/vercel.json`, and `mv_web.HEADERS` (`default-src 'none'`, zero `'unsafe-inline'`, zero external CDNs/fonts).
   - Zero `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, or `eval(` across all JS files.
   - Preserve exact symbol names parsed by test harnesses:
     - `web/app.js`: `DOWNLOAD`, `CATEGORIES`, `function api(`, `function human(`, `function timeLeft(`, `function percentOf(`, `function numbers(`, `function tellBusy(`.
     - `public-site/`: never contain `modelvault`, `model-vault`, `inbesat`, `telegram`, or `127.0.0.1`; preserve `catalogue.js` validators and shell script generators; preserve `home.js` / `scene.js` canvas + reduced-motion fallback.
   - `installer/build.py`: only packages `.html`, `.js`, `.css`, `.svg` under `web/`, `setup-page/`, and `local-web/` (`test_installer.py`).
3. **Supabase Hold & Known Limitations:**
   - Cloud sync (`E1–E6`) stays disabled and explicitly marked `"Pending Milestones E1–E6"`.
   - Local desktop UI continues reading Hugging Face search via `/search.js` (`web/search.js` mounted on `/search.js` by `LOCAL_FILES`) and existing `/api/local/*` JSON shapes so existing backend tests remain green.

---

## 5. Baseline Verification Snapshot (`f3532cd`, pre-edit)

Ran `C:\Users\Laptop\Projects\ModelVault-Unified\.venv\Scripts\python.exe -m pytest -q`:
- Passed cleanly across core suites (`100%` execution), with **3 skips** (PostgreSQL runtime tests without `MODELVAULT_LOCAL_PG_URL`, owner-specific `public-site/config.json` check, and Unix bash test fallback/skip where applicable) and **2 parallel-worker timing flakes** under default `-n 4` Windows load:
  - `tests/test_connect.py::test_the_site_can_sync` (`WinError 32` transient lock on `vault.db` unlink right after subprocess job completion)
  - `tests/test_resume_upload.py::test_job_queue_retry_of_stopped_archive_uses_resume_id` (20s poll deadline under 4-worker CPU contention)
- Playwright (`playwright`) is not installed in the Python environment; Google Chrome (`chrome.exe`) and Node.js are available for live headless Chromium CDP browser verification and screenshots.

---

## 6. Staged Redesign Roadmap (`feature/premium-product-ui`)

1. **Backend Route Parity (`mv_web.py`):** Expose `v1.6.0` queue, health, category, versions, compare, and status routes on `LocalDesktopHandler` while preserving `LocalDesktopHandler` <-> `SiteHandler` isolation.
2. **Private Desktop UI Redesign (`local-web/`):** Architectural Obsidian & Mineral Luxury aesthetic with complete Light/Dark themes, full `v1.6.0` parity (Vault + Categories/Triage, Find + Compare, Inspect & Store + Category Picker, Model Detail + Versions + Health + Category, Transfers Manager, Archive Health, This PC & Setup + Storage Group + Recovery Kit, restrained Pending Outbox & Shared Catalogue views).
3. **Website, Connect-to-PC & Setup Redesign (`web/`, `setup-page/`):** Matching flagship theme system, responsive mobile drawer, node-pipeline Connect view, upgraded dashboard/cards/transfers/health/details while preserving 100% of `tests/test_web.py`, `test_connect.py`, `test_hub_search.py`, and `test_categories.py`.
4. **Public Download Catalogue Redesign (`public-site/`):** Cohesive obsidian-and-mineral editorial styling for both Light & Dark modes, theme switcher, enhanced 3D checksum cube hero framing, luxury spec cards, and clean CLI command drawers with zero backend leakage.
5. **QA, Screenshots & PR Delivery:** Expand unit/isolation tests, run full Python + Node tests, capture headless Chrome CDP screenshots across all surfaces and themes, and publish branch/PR for review.
