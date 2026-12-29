# UI Redesign — Browser QA, Accessibility & Responsive Report

**Branch:** `feature/premium-product-ui` (base `main` @ `f3532cd`, v1.6.0)  
**Method:** real headless Chromium (Playwright) over **isolated fake services only** — no real vault, Telegram account, GitHub or internet.  
**Artifacts:** `docs/qa/redesign/` — 49 screenshots (PNG) + `qa-report.json` (machine-readable audit).

---

## 1. Reproduce

```powershell
# isolated venv with dev + browser extras (gitignored)
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt playwright
.venv\Scripts\python -m playwright install chromium

# functional browser harnesses (existing)
.venv\Scripts\python -B tests\browser_phase2.py
.venv\Scripts\python -B tests\browser_phase3.py
.venv\Scripts\python -B tests\browser_categories.py

# redesign QA: screenshots + audit report
.venv\Scripts\python -B tests\browser_ui_qa.py docs/qa/redesign
```

`tests/browser_ui_qa.py` launches `tests/local_web_demo_server.py` (private desktop UI), `tests/demo_web.py` (classic web UI) and `tests/demo_public.py` (public catalogue), each on disposable `MODELVAULT_HOME` directories with `tests/fake_cli.py`. Hugging Face is mocked at the browser route layer so the whole run is offline.

---

## 2. Functional browser harnesses

| Harness | Result |
|---|---|
| `tests/browser_phase2.py` — Connect-to-PC handshake/approval/waiting/Stop waiting, queue controls, hold/Carry on, feature gating | **PASS** |
| `tests/browser_phase3.py` — dashboard, shelves/filters, model details/files/checksum, Find Models + compare, choices/size math, mobile dark + drawer | **PASS** (mobile step opens the new `#nav-open` drawer) |
| `tests/browser_categories.py` — uncategorised triage, saves, shelves, storage-group invite, add-page category requirement, model page save, phone overflow | **PASS** |

## 3. Redesign QA run (`docs/qa/redesign/qa-report.json`)

| Check | Result |
|---|---|
| Screenshots captured | **49** (desktop 1440×900 + phone 390×844, dark + light) |
| Unresolved console / page errors | **0** |
| Expected demo-service noise | 5 × `400` from `/api/evidence` for mocked search repos (fake hub has no evidence rows) |
| Horizontal overflow (`scrollWidth > innerWidth`) | **0 screens** |
| Extra viewport sweep (1366×768, 1280×800, 768×1024 tablet, 320×640; 68 page × viewport combos across all three surfaces) | **0 overflows** |
| WCAG text-contrast checks | **3,648 elements checked, 0 failures** (4.5:1 normal / 3:1 large; gradients skipped) |

### Screenshot coverage vs. brief

| Brief requirement | Screenshots |
|---|---|
| Dashboard | `local-dashboard-{dark,light}`, `web-dashboard-{dark,light}`, `mobile-local-dashboard-{dark,light}`, `mobile-web-dashboard-dark` |
| Find Models / results | `local-find-results-{dark,light}`, `local-find-compare-dark`, `web-find-results-{dark,light}`, `mobile-local-find-results-dark` |
| Model details | `local-model-details-{dark,light}`, `web-model-details-{dark,light}`, `mobile-local-model-details-{dark,light}` |
| Transfer Manager | `local-transfers-hold-dark` (pause-after-this hold + queued job), `local-transfers-running-dark` (live verify + Stop), `local-transfers-light`, `mobile-local-transfers-dark` |
| Stopped / resumable job | `local-transfers-stopped-dark` (Stopped + Resume), `local-model-resumable-dark` (incomplete draft + Resume Upload) |
| Archive Health | `local-archive-health-{dark,light}`, `web-archive-health-{dark,light}`, `mobile-local-archive-health-dark` |
| Telegram categories | `local-categories-telegram-{dark,light}` (uncategorised triage), sidebar category links, category panel in model details |
| Setup / onboarding & settings | `local-setup-settings-{dark,light}` (This PC & Setup, storage group, recovery kit), `web-setup-settings-{dark,light}`, `local-sync-outbox-{dark,light}` (honest "On Hold E1–E6") |
| Public website | `public-home-{dark,light}`, `public-models-{dark,light}`, `public-model-details-{dark,light}`, `mobile-public-home-dark`, `mobile-public-models-dark` |
| Mobile navigation | `mobile-local-nav-dark`, `mobile-web-nav-dark` (slide-over drawers, focus-managed) |

## 4. Accessibility & responsive notes

- **Navigation:** skip links on every surface; slide-over mobile drawers (`aria-expanded`, `aria-controls`, Close button, backdrop, Escape/route change closes); `aria-current="page"` on active nav; grouped sidebar sections.
- **Live regions:** `role="status"` on progress/queue summaries and form results; `role="alert"` on errors; `role="progressbar"` with `aria-valuenow` on transfer bars.
- **Dialogs:** native `<dialog>` via `openConfirmDialog`, with shell `inert` while open and focus return on close.
- **Theme:** external same-origin `theme.js` in `<head>` before CSS sets `data-theme` from storage before first paint (no flash); system/light/dark selectable; strict CSP has no `unsafe-inline`.
- **Reduced motion:** transitions/animations disabled under `prefers-reduced-motion: reduce`.
- **Responsive:** screenshots at 1440×900 and 390×844; overflow sweep verified 1366×768, 1280×800, 768×1024 tablet and 320×640 small phone across vault, categories/triage, find, model details, transfers, health, setup/settings, sync, web and public routes; dense tables scroll inside `.table-wrap`; zero horizontal overflow at every audited size.
- **Bugs found & fixed during QA:** inline `style` attribute in `pc.js` (blocked by strict CSP → moved to `.rule-divider`); `add.js` paren imbalance; missing `.grid` rule; sidebar context/header pill/footer empty after hard-reloading a non-vault route (chrome hydration added in `app.js`).

## 5. Known limitations (unchanged by design)

- Supabase cloud sync / Shared Catalogue (Milestones E1–E6) remain **On Hold** and explicitly labelled; no synthetic data is shown.
- `browser_ui_qa.py` and the three browser harnesses are standalone scripts, not part of the pytest suite.
- End-to-end live Telegram resume/restore across a real host reboot remains untested against real credentials (fake-service tests cover the flows).
