# ModelVault — Unified Integration Status & Collaboration Guide

> **After merging into `main` (1.4.0, 28 December 2026).** `main` uses `web/` as the default interface for both the
> website and the local page (`python modelvault.py web`), and also keeps `local-web/` under
> `python modelvault.py web --desktop`, served by the isolated `LocalDesktopHandler`. Both layouts start work through
> the shared `mv_jobs.Queue` transfer queue. Everything below describes the pull request branch as it was before that merge.

**Integration branch:** `integration/modelvault-unified`  
**Isolated integration checkout:** `C:\Users\Laptop\Projects\ModelVault-Unified`  
**Original OpenCode working tree:** Preserved untouched at `C:\Users\Laptop\Projects\ModelVault-App`  

---

## 1. Starting Checkpoints & Attribution

| Source | Starting Reference | Key Scope Integrated |
|---|---|---|
| **Friend's GitHub Backend (`origin/main`)** | `07e142ca0fbbcf5d7bfc257bcbda1d61db9b5177` (tags `v1.0.0`..`v1.3.0`) | Already merged PR #1 (`5cbc340`) via `bbe6521`; added `mv_sync.py` (Telegram channel multi-PC sync), `mv_catalogue.py` sync helpers (`write_v1_snapshot`, `move_binding`, `was_checked`, `model_row`), `b2ec9d4` interrupted upload continuation, `mv_publish.py` + `mv_setup_github.py` + `public-site/` + `setup-page/github.*`, and `web/app.js` / `mv_connect.py` progress/version improvements (`4bfdf58`, `07e142c`). |
| **OpenCode Backend (`feature/shared-catalogue-foundation`)** | Common base `5cbc3404c8b8822b3823d164294362cda56af12b`, committed HEAD `ad8352f4b678a192306e46598476fd26918b4444` | `supabase/migrations/*`, `supabase/tests/rls_tests.sql` cross-workspace merge fix (`ad8352f`), SQLite migrations, Manifest v2, `verification_runs`, and local `sync_outbox`. |
| **OpenCode Uncommitted E0 Draft** | Preserved verbatim from `ModelVault-App` working tree at commit `d06224e` | `docs/architecture/SYNC_CONTRACT.md` (untracked) + 9 modified docs (`docs/ANTIGRAVITY_REVIEW.md`, `docs/architecture/{DECISIONS,PRIVACY_ALLOWLIST,README,SCHEMA,SHARED_CATALOGUE_FOUNDATION,SQLITE_MIGRATIONS,STATUS_AND_VERIFICATION,SYNC_OUTBOX}.md`). Marked explicitly as E0 Draft pending reconciliation. |
| **Antigravity Private Desktop UI Integration** | Adapted from `scratch/modelvault-local-ux` into `local-web/` at commit `620b664` (`620b66438ee9750ab775fd27b4a1d38bbaaecca2`) | Private localhost UI (`local-web/`), isolated private Python API endpoints (`mv_web.py` `LOCAL_FILES` / `LOCAL_GETS`), installer asset packaging (`installer/build.py`), regression tests, and CDP browser QA. |

### Conflict Resolution & Preservation Summary
- **`git merge-base origin/main opencode-local/feature/shared-catalogue-foundation`** resolved to `5cbc340`.
- `5cbc340..ad8352f` changed only `supabase/tests/rls_tests.sql`; `5cbc340..07e142c` changed 42 other files (`mv_connect.py`, `mv_sync.py`, `mv_publish.py`, `web/`, `public-site/`, etc.). Merging `ad8352f` via `8a8143a` had **zero Git merge conflicts**.
- OpenCode's 10 uncommitted E0 documentation files did not overlap any file modified in `5cbc340..07e142c` and were preserved verbatim in commit `d06224e`.
- **Three-Tier Frontend & Publishing Separation Preserved vs `origin/main` (`07e142c`):**
  1. **`public-site/`** (introduced in `b53377e` / `v1.3.0`, live at `https://open-model-downloads.vercel.app/`), `mv_publish.py`, and `mv_setup_github.py` — strictly unmodified.
  1. **`public-site/`** (introduced in `b53377e` / `v1.3.0`), `mv_publish.py`, and `mv_setup_github.py` — strictly unmodified.
  2. **`web/`** (`web/vercel.json`, `web/app.js`, `web/search.js`, `web/index.html`, `web/app.css` for Connect-to-PC and legacy fallback `mv_web.Handler`), `mv_connect.py`, and `setup-page/` — strictly unmodified (`mv_web.FILES` and `mv_web.GETS` untouched).
  3. **`local-web/`** (private desktop/admin UI) — isolated under standalone `mv_web.LocalDesktopHandler`.

---

## 2. Files Added or Modified Across Integration Commits (`620b664`, `41be28a`, `0a9ee62`)

- **`mv_web.py` (`620b664`, `41be28a`, `0a9ee62`)**
  - Kept `mv_web.FILES`, `mv_web.GETS`, and `mv_web.Handler` unchanged (`Handler.act` reads an independent `_LEGACY_POSTS = dict(LOCAL_POSTS)` copy) so `mv_connect.SiteHandler` (`mv_connect.py`) and `mv_setup.SetupHandler` (`mv_setup.py`) inherit zero new private routes or files.
  - Added an independent `LocalDesktopHandler(_LoopbackHandler)` (not a subclass of `mv_web.Handler`, with no `act()` method) and `make_local_server(port)` used by `cmd_web` and `tests/local_web_demo_server.py`, while leaving `make_server(port)` defaulting to `Handler`.
  - Added an independent `LocalDesktopHandler(_LoopbackHandler)` (not a subclass of `mv_web.Handler`, with no `act()` method) and `make_local_server(port)` used by `web --desktop` and `tests/local_web_demo_server.py`. Plain `web` still opens the page in `web/`, while leaving `make_server(port)` defaulting to `Handler`.
  - Scoped `LOCAL_FILES` (`local-web/` + `/search.js` alias to `web/search.js`), explicit `LOCAL_GETS` (`/api/local/vault`, `/api/local/model`, `/api/local/outbox`, `/api/inspect`, `/api/evidence`, `/api/card`, `/api/publishing`, `/api/job`), and separate `LOCAL_POSTS` (`/api/jobs`, `/api/job/stop`, `/api/mark`, `/api/setup`, `/api/github`) exclusively to `LocalDesktopHandler`, enforced with `127.0.0.1` loopback, `X-ModelVault-Token`, `Host`/`Origin`/`Sec-Fetch-Site` checks, and `is_relative_to()` static-file root confinement.
- **`local-web/` (new private desktop UI)**
  - `index.html`, `icon.svg`, `styles/tokens.css`, `styles/app.css`
  - `src/api.js`, `src/app.js`, `src/components/ui.js`
  - `src/views/vault.js`, `find.js`, `add.js`, `localModel.js`, `sharedCatalogue.js`, `syncDashboard.js`, `onboarding.js`
  - Connected directly to existing Python endpoints and CLI job worker (`/api/local/vault`, `/api/local/model`, `/api/local/outbox`, `/api/inspect`, `/api/evidence`, `/api/card`, `/api/publishing`, `/api/job`, `/api/jobs`, `/api/job/stop`, `/api/mark`, `/api/setup`, `/api/github`) plus live `/search.js` (`HubSearch`).
  - Zero synthetic fixtures remain; unimplemented E1–E6 cloud sync features (`Shared Catalogue`, cloud sync worker, workspace sign-in) are explicitly labeled as pending E1–E6 while surfacing real local SQLite `local_identity` + `sync_outbox` rows and working Telegram channel `sync`.
- **`installer/build.py`**
  - Updated `PAGES` and `app_files()` to recursively include `.html`, `.js`, `.css`, `.svg` files from `local-web/` alongside `web/` and `setup-page/`.
- **`tests/`**
  - Updated `tests/test_web.py`, `tests/test_connect.py` (verifying `404` on `/api/local/*` and `/src/app.js`), `tests/test_installer.py`.
  - Added `tests/test_local_web_ui.py` (Node ESM syntax check + DOM helper unit checks + fixture/XSS hygiene) and `tests/local_web_demo_server.py` (isolated synthetic server for browser QA).

---

## 3. Running Locally (Isolated & Safe)

### Option A — Real CLI Web UI (your own local setup/vault)
```powershell
python modelvault.py web --desktop
```
Opens `http://127.0.0.1:8377/#token=...` automatically.

### Option B — Isolated Test Server (Fake Services, Safe Temp `MODELVAULT_HOME`)
```powershell
.\.venv\Scripts\python.exe -u tests\local_web_demo_server.py
```
Prints JSON `{"url": "http://127.0.0.1:<port>/#token=...", "home": "..."}` using `tests/fake_cli.py` and `mv_web.make_local_server(0)` without touching real archives, Telegram sessions, or `.modelvault`.

### Running Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -n 2 -rs
```
*(Note: `tests/test_limits.py` runs `stream_probe.py` with a 120s timeout; `-n 2` avoids worker CPU contention during full runs.)*

---

## 4. Verified Test & Browser QA Summary

- **Full Python suite (`620b664`, `pytest -n 2 -rs`):** `849 passed, 2 skipped`
  - Skipped `tests/test_shared_catalogue_schema.py:760` (`set MODELVAULT_LOCAL_PG_URL` for PostgreSQL RLS runtime tests — PostgreSQL server not installed in environment)
  - Skipped `tests/test_public_site.py:169` (`the account is only named on the owner's PC` — `public-site/config.json` absent by design)
- **Architectural acceptance & isolation suite after `LocalDesktopHandler` isolation (`41be28a`):** `376 passed, 1 skipped in 253.89s` across `tests/test_public_site.py`, `tests/test_publish.py`, `tests/test_setup_page.py`, `tests/test_connect.py`, `tests/test_installer.py`, `tests/test_web.py`, `tests/test_local_web_ui.py`, `tests/test_hub_search.py`, and `tests/test_setup_github.py` (`test_public_site.py:169` skipped because account is configured only on the owner's PC).
- **Headless Chromium CDP End-to-End & Route Isolation Check (`verify_desktop_cdp.mjs` against `local_web_demo_server.py` + `fake_cli.py` at `41be28a`):**
  - Route isolation verified live on `LocalDesktopHandler`: `/api/vault` (`404`), `/api/disconnect` (`404`), `/api/local/vault` (`200`)
  - `9` route/theme checks across Desktop (`1440×900`) and Mobile (`390×844`)
  - Verified live `Verify again` job start -> subprocess progress -> completion -> auto-refresh (`verifyRunCount: 2`), Repair confirmation `<dialog>` open (`repairDialogOpen: true`), `/search.js` + `/api/evidence` rendering (`findHasEvidence: true`), `0` horizontal overflow (`hScroll <= 0`), `0` broken images, `0` undefined labels, `0` undersized mobile touch targets (`>= 44px`), `0` console errors, `0` unexpected external network requests.

---

## 5. Remaining Work Before Production / Sync Release

1. **Reconcile OpenCode E0 Draft (`docs/architecture/SYNC_CONTRACT.md` + siblings):** Resolve `held` vs `sync_outbox_approval`, `remote_cache.db` vs `shared_entity_cache`, `p_device_id` replacement mapping (`§5`), member display-name freshness & repo rename propagation (`§13`), and define concrete Python HTTP DTO endpoints before starting E1 migrations.
2. **PostgreSQL 17 RLS Verification:** Re-run `pytest -k pg` with `MODELVAULT_LOCAL_PG_URL` pointed at a disposable PostgreSQL instance.
3. **Implement Milestones E1–E6:** Wire `Shared Catalogue`, workspace onboarding/auth (DPAPI + memory token), outbox approval & background push/pull workers into `mv_web.py` and `local-web/` once contracts stabilize.
4. **Milestone F & Production Releases:** Public Vercel website catalogue/auth work (deferred to Milestone F), Inno Setup `ModelVault-Setup.exe` build with Python `3.14.2`, and public-site deployment only upon explicit owner approval.

---

## 6. Collaborating on GitHub (Owner-Approval Required Commands)

Do **not** push directly to `main`, force-push, or deploy Vercel/installers without review. After reviewing `integration/modelvault-unified`:

```powershell
# 1. Review commits since origin/main
git -C C:\Users\Laptop\Projects\ModelVault-Unified log --oneline origin/main..integration/modelvault-unified

# 2. Push ONLY the dedicated integration branch updates for review (requires owner approval)
git -C C:\Users\Laptop\Projects\ModelVault-Unified push origin integration/modelvault-unified

# 3. Create Pull Request into main using GitHub CLI (if authenticated)
gh pr create --repo inbesat/modelvault --base main --head integration/modelvault-unified --title "Integrate unified backend, E0 draft preservation, and private local-web UI"
```
