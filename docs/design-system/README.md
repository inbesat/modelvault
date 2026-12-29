# ModelVault Design System — Mineral & Obsidian

**Status:** Active (v1.6.0 premium product UI redesign, branch `feature/premium-product-ui`)  
**Applies to:** `web/` (public website + Connect + classic local UI + setup pages), `local-web/` (private desktop UI), `public-site/` (standalone download catalogue)

---

## 1. Visual direction

**Mineral & Obsidian** — a hybrid of architectural calm and an advanced AI command centre:

- **Light ("Mineral Paper"):** warm mineral-grey surfaces, ink-black typography, forest-emerald signature accent.
- **Dark ("Obsidian Deck"):** deep obsidian-emerald floor, glass-edge borders, luminous mint-emerald accent.
- **Command surfaces:** a single contrast-locked emerald hero surface (`--hero-surface`) anchors the primary metric card / key action band in both themes, so light and dark feel like one product.
- **Typography:** Segoe UI Variable Display for headings and tabular figures, Segoe UI Variable Text for body, Cascadia Mono for hashes/paths/logs. Zero web-font downloads; zero CDN dependencies.
- **Motion:** restrained and purposeful only (progress transitions, drawer slide). All animation respects `prefers-reduced-motion: reduce`.

---

## 2. Token architecture & parity

Every surface uses the **same hexadecimal palette values** in both themes. Token names differ only where historical test contracts require it (e.g. `web/app.css` must keep `--ground`; `local-web` must keep `--bg-app`).

| Role | Light | Dark |
|---|---|---|
| App ground | `#f3f5f2` | `#070a09` |
| Rail / sidebar | `#ebeeea` | `#0b100e` |
| Surface / panel | `#fdfdfc` | `#101715` |
| Elevated | `#ffffff` | `#141d1a` |
| Subtle | `#e9ece7` | `#16201d` |
| Hover | `#dfe5df` | `#1c2924` |
| Active | `#d5ded6` | `#23332d` |
| Ink primary | `#0d1411` | `#edf3f0` |
| Ink secondary | `#2e3b35` | `#beccc5` |
| Muted ink | `#51615a` | `#84968e` |
| Border subtle | `#d9dfd9` | `#1d2823` |
| Border strong | `#aeb9b1` | `#32443c` |
| Focus ring | `#09634c` | `#4cd6a5` |
| Accent | `#09634c` | `#4cd6a5` |
| Accent hover | `#064b39` | `#73e3ba` |
| Accent soft | `#dff1ea` | `#0f2b22` |
| Accent border | `#8ecbb9` | `#205c47` |
| On accent | `#ffffff` | `#041912` |
| OK | `#09634c` | `#4cd6a5` |
| Warn | `#804e00` | `#eab754` |
| Bad | `#a1201a` | `#f28b82` |
| Info | `#184b7a` | `#7db8ea` |
| Hero surface | `#0b4a3a → #072c22` | `#102a22 → #091713` |
| Hero ink / muted | `#f4faf7` / `#b7ded0` | `#eef6f2` / `#98c7b6` |

### Token name maps

| Role | `web/` + `setup-page/` | `local-web/` | `public-site/` |
|---|---|---|---|
| Ground | `--ground` | `--bg-app` | `--ground` |
| Rail | `--rail` | `--bg-rail` | — |
| Surface | `--surface` | `--bg-surface` | `--surface` |
| Elevated | `--elevated` | `--bg-elevated` | `--elevated` |
| Subtle | `--subtle` | `--bg-subtle` | `--subtle` |
| Hover | `--hover` | `--bg-hover` | `--hover` |
| Ink | `--ink` | `--text-primary` | `--ink` |
| Ink 2 | `--ink-2` | `--text-secondary` | `--ink-2` |
| Muted | `--muted` | `--text-muted` | `--muted` |
| Line | `--line` | `--border-subtle` | `--line` |
| Edge | `--edge` | `--border-strong` | `--edge` |
| Accent | `--accent` | `--accent` | `--accent` |
| Hero | `--hero` | `--hero-surface` | `--hero-surface` |

### Geometry & elevation

- Radii: `sm 4px`, `md 7px`, `lg 10px`.
- Elevation: hairline-bordered surfaces in light; inset-top highlight + deeper shadow in dark.
- Numeric data always uses `font-variant-numeric: tabular-nums`.

---

## 3. Theme system (no flash)

- Theme choice: `system` (default) / `light` / `dark`, persisted in `localStorage`.
- **No-flash bootstrap:** every HTML document loads an external, synchronous, same-origin `theme.js` in `<head>` **before** the stylesheet. It sets `<html data-theme="light|dark">` from storage before first paint. Strict CSP (`style-src 'self'`, `script-src 'self'`, no `unsafe-inline`) forbids inline scripts/styles, so the bootstrap must remain an external asset.
- Storage keys are per-surface so a shared loopback port never mixes settings:
  - `web/` + `setup-page/`: `theme` (`web/theme.js`, also served by `mv_setup.FILES`)
  - `local-web/`: `mv.theme` (`local-web/theme.js`)
  - `public-site/`: `site.theme` (`public-site/theme.js`)
- Runtime switches live in `web/app.js`, `local-web/src/app.js`, and `public-site/site.js`; CSS uses `:root[data-theme=...]` and `@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) }`.
- Contract test: `tests/test_web.py::test_theme_bootstrap_is_external_and_runs_before_stylesheets`.

---

## 4. Component & interaction patterns

All DOM is built with `h()` / DOM APIs only. **No HTML sinks** (`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`) are permitted in any UI script; enforced across `local-web/`, `web/`, `setup-page/`, `public-site/` by `tests/test_local_web_ui.py` and `tests/test_web.py`.

- **Surfaces & cards:** `.panel` with `.section-head` (title + right badge/actions), `.metric` / `.metric.primary` hero telemetry, `.stat-grid` secondary telemetry.
- **Status language:** `.badge` tones `neutral | ok | warn | bad | info | cat`; archive states Verified / Stored (unverified) / Damaged / Incomplete draft / Draft · not sealed.
- **Actions:** primary filled accent button; ghost/secondary; `.danger` for destructive confirms; `data-starts` marks job-starting controls (busy handling); `data-unsaved` marks dirty form state so polling never redraws a form mid-edit.
- **Dialogs:** `<dialog>` via `openConfirmDialog` — focus returns to trigger, backdrop click / Escape cancels, underlying shell marked `inert` while open.
- **Live status:** `role="status"` and `aria-live="polite"` regions; `role="alert"` for errors; progress bars expose `role="progressbar"` + `aria-valuenow`.
- **Toasts:** `#toast-region` (`aria-live="polite"`), auto-dismiss 4.2 s, dismiss button.
- **Transfer rows:** state badge, queue position, numbers line, progress track, terminal output `<details>`, contextual controls (Run next, Pause upload, Stop/Cancel, Retry).
- **Navigation:**
  - `web/`: header rail with mobile slide-over (`#nav-open`, `#nav-close`, `#drawer-backdrop`), shelf/category links in `#shelves`.
  - `local-web/`: sidebar with grouped nav (Archive & Discovery / Operations / Categories / System & Sync), mobile drawer, category link list, contextual chrome (vault count, health badge, transfers live badge, sync outbox state).
- **Truthful state:** every surface shows only real backend data. Pending cloud capabilities (Supabase / E1–E6) are labelled “On Hold / Pending E1–E6” and never populated with synthetic records.

---

## 5. Surface architecture boundaries

| Surface | Served by | Static layout | Isolation rule |
|---|---|---|---|
| `web/` | `mv_web.Handler` (loopback), `mv_connect.SiteHandler` (public Connect), Vercel | flat files (installer copies `*.html/*.js/*.css/*.svg`) | never exposes local-only endpoints/assets |
| `local-web/` | `mv_web.LocalDesktopHandler` (`modelvault.py web --desktop`) | nested `src/`, `styles/`, `views/` | standalone handler: no `Handler` inheritance, no `act()`, no `GETS`/`FILES` mutation |
| `public-site/` | Vercel (standalone) | flat | must never contain private project/account strings; privacy scan enforced |
| `setup-page/` | `mv_setup.SetupHandler`, `mv_setup_github.GitHubHandler` | flat | shares `/app.css` + `/theme.js` from `web/`; credentials never leave localhost |

New local desktop routes are added only to `LOCAL_GETS` / `LOCAL_POSTS` / `LOCAL_FILES` in `mv_web.py` (or dedicated helpers shared with `Handler`), never by touching `Handler.act`/`GETS`/`FILES` for local-only features.

---

## 6. Accessibility & responsive baseline

- Semantic landmarks (`header`, `nav`, `main`, `footer`, `section`, headings in order), skip links on every page, visible `:focus-visible` rings, labelled form controls, `aria-current="page"` on active nav.
- Layouts verified at wide desktop, 1366×768, 1280×800, 1440×900, tablet, 390×844, and narrower — no horizontal overflow (`table-wrap` scroll containers for dense tables; wrapping badges/toolbars).
- WCAG AA contrast for text and status colors in both themes; status is never conveyed by color alone (text labels alongside tones).
- `prefers-reduced-motion: reduce` disables transitions/animations.

---

## 7. Change history

| Date | Change |
|---|---|
| 2026-12-29 | Initial design-system spec (Mineral & Obsidian), token parity tables, theme bootstrap, component patterns, surface boundaries. |
