# ModelVault UI Redesign Report (`feature/premium-product-ui`)

**Base branch / tag:** `main` @ `f3532cde1399663d39af4f697ce9f27eab96f370` (`v1.6.0`)  
**Feature branch:** `feature/premium-product-ui`

---

## 1. Visual Identity & Theme System

Redesigned all ModelVault web surfaces around a cohesive **Obsidian Command Deck (Dark)** and **Mineral Daylight (Light)** identity with emerald status/action accents and pre-paint `theme.js` loaders (separate `localStorage` keys per surface: `mv.theme`, `theme`, `site.theme`) to prevent first-frame flicker under strict `default-src 'none'` CSP without `'unsafe-inline'`.

- **Desktop Private UI (`local-web/`):** Mineral & Obsidian CSS custom properties (`styles/tokens.css`, `styles/app.css`), responsive shell + mobile navigation drawer, telemetry/metric cards with solid `#093b2e` fallback beneath gradient surfaces, `inert`-guarded `<dialog>` confirmation modal, and pre-paint `local-web/theme.js`.
- **Public Web & Connect-to-PC (`web/`):** Unified palette in `web/app.css`, responsive slide-over mobile drawer (`#app-nav`, `#nav-open`, `#nav-close`, `#drawer-backdrop`), Connect-to-PC node route indicator (`.connect-panel`, `.route`), upgraded dashboard cards, and `web/theme.js`.
- **Setup Pages (`setup-page/`):** Branded headers in `setup.html` and `github.html`, centered card layout in `web/app.css`, sharing `/app.css`, `/icon.svg`, and `/theme.js` via `mv_setup.FILES` and `mv_setup_github.FILES`.
- **Public Download Catalogue (`public-site/`):** Obsidian & Mineral styling in `public-site/site.css`, `#theme-select` Light/Dark/System switcher (`public-site/site.js`, `public-site/theme.js`), updated `public-site/icon.svg`, and live Three.js theme recoloring (`public-site/home.js`).

---

## 2. Backend & Feature Parity Additions (`mv_web.py`, `mv_setup.py`)

Restored `v1.6.0` feature parity on `LocalDesktopHandler` while preserving route isolation from `Handler` and `mv_connect.SiteHandler`:

- Added `LOCAL_GETS` routes: `/api/details`, `/api/health`, `/api/versions`, `/api/compare`, `/api/status`.
- Added dynamic query routes via `_queue_more`: `/api/queue` and `/api/queue/job`.
- Added explicit `LOCAL_POSTS` routes via shared helpers (`_run_category_action`, `_run_queue_action`): `/api/category` and `/api/queue/{next,pause-upload,cancel,retry,pause,resume}`.
- Registered `/src/views/transfers.js`, `/src/views/health.js`, `/src/views/pc.js`, and `/theme.js` in `mv_web.LOCAL_FILES`, `/theme.js` in `mv_web.FILES` and `mv_setup.FILES` (inherited by `mv_setup_github.FILES`).
- Preserved `not issubclass(LocalDesktopHandler, Handler)`, no `act()` on `LocalDesktopHandler`, `mv_connect.py` untouched, strict CSP headers, zero `innerHTML`/`eval` sinks, and `Pending Milestones E1–E6` honesty on Supabase sync views.

---

## 3. Verification Summary

- **Full Python Test Suite (`pytest -n 2 -rs --tb=short`):** `1089 passed, 3 skipped` (the 3 skips are owner-local `public-site/config.json` checks in `tests/test_public_site.py` and disposable PostgreSQL RLS test requiring `MODELVAULT_LOCAL_PG_URL` in `tests/test_shared_catalogue_schema.py`).
- **JavaScript Syntax (`node --check`):** Passed with zero syntax errors across `web/{app,pages,search,theme}.js`, `setup-page/{setup,github}.js`, `local-web/theme.js`, `local-web/src/{app,api}.js`, `local-web/src/components/ui.js`, and `public-site/{site,home,scene,catalogue,theme}.js`.
- **Headless Chromium CDP Audit (`qa-report.json` & `qa-report-polished.json`):**
  - `0` console errors across `local-web`, `web`, `setup-page`, and `public-site`.
  - `0` WCAG contrast violations across `local-vault-light` (`108` checked, `39` skipped), `local-vault-dark` (`108`/`39`), `web-connect-light` (`17`/`76`), `web-connect-dark` (`17`/`76`), `setup-page` (`11`/`25`), `public-home-light` (`58`/`12`), and `public-home-dark` (`58`/`12`).
  - Route isolation verified (`404` on `/api/vault` from desktop origin; `200` on `/api/local/vault`, `/api/queue`, `/api/health`, `/api/status`).
  - Modal accessibility verified (`confirmDialog.open === true`, `shellInert === true`) and desktop close button hidden (`desktopNavCloseHidden === true`).

---

## 4. Known Boundaries & Follow-Up for Merge Review

- Installer packaging rules (`installer/build.py`) already bundle `web/`, `setup-page/`, and recursive `local-web/` assets cleanly (`tests/test_installer.py` passes); no installer `.exe` was built or released.
- End-to-end live Telegram Resume Upload across a Windows host reboot remains untested against live credentials (synthetic fake-service tests pass).
- `public-site/` deployment config remains untouched pending owner deployment review.
