# Antigravity Review — Milestone D and Frontend Prep

**Status:** review checkpoint for owner decision. This review does **not** start Milestones E/F/G/H, connect to a hosted Supabase project, publish outbox rows, modify `web/` or Vercel, rebuild the installer, or touch real vault/Telegram/Hugging Face data.

**Post-review update (28 December 2026):** the runtime gate S3 below was subsequently closed on a disposable local **PostgreSQL 17.12** database against Milestone D test commit `ad8352f4b678a192306e46598476fd26918b4444` (test-only correction of `supabase/tests/rls_tests.sql`; parent `5cbc3404c8b8822b3823d164294362cda56af12b`). Results: complete `rls_tests.sql` exited 0 and reached `rls_tests.sql completed successfully (transaction rolled back)`; opt-in PostgreSQL pytest `1 passed, 18 deselected`; static schema tests `18 passed, 1 skipped`; full Python suite `627 passed, 1 skipped`. S3 is therefore closed for disposable local runtime; a hosted Supabase deployment remains unexecuted and unverified. Milestone E0 then finalized the synchronization contract in [`architecture/SYNC_CONTRACT.md`](architecture/SYNC_CONTRACT.md) as a documentation-only change; no E1-E6 implementation or hosted configuration exists.

**Reviewed baseline:**

- `ModelVault-App`, branch `feature/shared-catalogue-foundation`, Milestone D commit
  `4270db4a32d3d250504f54ed2569ac0ddc540721`.
- Read-only Antigravity worktree prepared on `feature/parallel-prep` at
  `108d880004e6bbbb84734ecf51966a0ed2e96d01` (no Antigravity files were changed).
- Companion narrow bridge fix: commit `a6c5c78`
  (`fix: restrict site bridge actions and scrub second-copy locators`), created
  separately from this review document.

## 0. Executive verdict

Milestone D is a coherent **local/test-only** shared-catalogue foundation: its
tables, workspace-scoped constraints, append-only evidence rules, privacy
allowlist and static contract tests are useful groundwork. At the review
baseline it was **not runtime verified** because there was no local
PostgreSQL/Supabase runtime in that environment, so the opt-in RLS integration
test was skipped. That runtime gate has since been closed on disposable local
PostgreSQL 17.12 as recorded in the post-review update above. At the review
baseline no Milestone E/F/G work was to begin until the runtime RLS/RPC suite
ran and passed and until the owner decided the unresolved taxonomy, provenance,
availability, pagination and auth questions below; the runtime gate has since
passed and Milestone E0 documentation was separately approved, while the
remaining owner decisions stay open.

Antigravity's frontend preparation is substantially useful and its reports
honestly disclose manual browser/accessibility gaps. Its key bridge findings
were correct at the baseline: the website-facing handler could reach
`POST /api/setup` and exposed raw `copies[].location`. Those two issues are now
fixed in `a6c5c78`, with live synthetic reproduction and regression tests.
Several other observations remain accurate and are **out of scope for
Milestone D** (notably destination-path validation, installer asset limits,
restore-engine gaps and the browser-only pairing model).

## 1. Scope, evidence and verification limits

### Static and local checks completed

- Milestone D static contract tests: **18 passed, 1 skipped**; the skipped test
  is the opt-in local PostgreSQL runtime test.
- Post-review disposable local PostgreSQL 17.12 runtime suite at commit
  `ad8352f4b678a192306e46598476fd26918b4444`: `rls_tests.sql` **exit 0**
  (`rls_tests.sql completed successfully (transaction rolled back)`); opt-in
  PostgreSQL pytest **1 passed, 18 deselected**; static schema tests
  **18 passed, 1 skipped**; full Python suite **627 passed, 1 skipped**. This
  closes S3 for local runtime only; no hosted Supabase project was used.
- Full existing Python suite after the bridge fix: **627 passed, 1 skipped**
  using an isolated temporary `MODELVAULT_HOME` and local/fake services only.
- Targeted bridge/web/setup tests: `tests/test_connect.py`,
  `tests/test_setup_page.py`, `tests/test_web.py` passed with no failures.
- Live temporary HTTP reproduction using synthetic data confirmed:
  - website `POST /api/setup` returns `404 {"error": "Nothing here."}` and makes
    no `start_hidden` call;
  - website `/api/vault` and `/api/model?id=1` return only
    `{kind, status, label}` for second copies and contain no drive path, mirror
    name or `location` field in the raw JSON;
  - local `/api/vault` and `/api/model` still return the local raw copy rows.
- Static SQL inspection (`pglast` parsing and contract assertions): migrations
  parse as **67 / 135 / 53 statements** (schema, security/RLS, RPCs).
- Static counts from the committed SQL: **21 tables, 35 table indexes, 21 tables
  with RLS enabled, 47 policies, 19 triggers, 15 public RPCs, 8 granted
  `app.*` helpers, 1 `catalogue_summary` view with `security_invoker = true`**.
- `supabase/queries/catalogue_queries.sql` contains **11 `SELECT` statements**.
  It uses psql variable placeholders, so it was inspected statically rather
  than parsed as raw SQL.
- Read-only Antigravity inspection: **29 non-test JS files and 4 test JS files**
  (33 total), with reported **29/29 syntax checks** and **37/37 Node tests**
  passing; the reports explicitly mark manual screen-reader, Firefox/Safari,
  physical-device, zoom and forced-colors checks as not executed.

### Checks not performed / not verified at the review baseline

- At the review baseline **runtime PostgreSQL/Supabase RLS, RPC, trigger and
  cross-workspace tests were not run**; the opt-in pytest was skipped. **Closed
  for disposable local PostgreSQL 17.12 on 28 December 2026 at commit
  `ad8352f4b678a192306e46598476fd26918b4444`** as recorded above. Hosted
  Supabase runtime RLS/RPC/trigger/cross-workspace behavior has still not been
  executed or verified.
- No hosted Supabase project, Telegram account, Hugging Face API, real
  `.modelvault`/Archive #1 data, installer build, Vercel deployment or production
  website change was used.
- Antigravity's manual accessibility and cross-browser checks remain
  unverified, as their own reports state.

## 2. U1–U9 decision matrix

The unresolved contracts come from Antigravity's
`docs/FRONTEND_DATA_CONTRACTS.md`. The recommendations below preserve the
frontend's honest-unknown posture while keeping local paths, Telegram parts and
local IDs outside the shared database.

| ID | Contract question | What Milestone D actually has | Recommended owner decision | Dependency |
|---|---|---|---|---|
| **U1** | Categories vs collections | No `categories`, `model_tags` or taxonomy table. `models.model_type` is free text (capped); `collections` are curated lists. | Keep **categories separate from collections** as a small, stable, owner-approved taxonomy. Do not overload `collections` or `model_type`. Hold category filters in Milestone F until an approved additive schema/query exists. | Owner decision; additive D/F migration if accepted |
| **U2** | Shared `source_availability` | Absent from the shared schema. Upstream check information exists only in local SQLite events/history; there is no shared observation table or field. | Show **Unknown** unless an explicit observation exists with time/source/evidence. Do not infer live/gone from presence/absence in the catalogue. If a shared projection is wanted, add a minimal sanitized observation model later. | Owner decision; D/E additive change |
| **U3** | `field_provenance` and `multimodal` | Absent from `models`. Frontend code currently defaults populated metadata to `"declared"` when provenance is missing, and treats `mmproj` presence as `"declared"`. | Fix the frontend fallback first: missing provenance is **Unknown**, never automatically `"declared"`. `mmproj` is file evidence/role, not proof of verified multimodal capability. Store provenance explicitly only if approved as additive metadata; keep claims separate from evidence. | Frontend fix before F; owner decision on additive fields |
| **U4** | Part-size strip | `archives` stores counts/bytes (`file_count`, `part_count`, `total_bytes`); `archive_files` stores `part_size`, `part_count`, `parts_sha256`. There is no `archives.part_sizes` array and no per-part rows with message IDs in shared tables. | Public website shows **file-level inventory or a single summary bar**, using `part_size`/`part_count` only as metadata. No fake part boundaries, no per-part locators. Keep the true Telegram part strip local on the PC. | F adapter/UI |
| **U5** | Pagination response shape | `catalogue_queries.sql` uses explicit `limit <= 100` and stable cursors `(updated_at, id)`; it has no exact `COUNT(*)` or total/totalPages. | Adopt **cursor pagination** (`next_cursor` / `hasNext`, explicit sort key). Add optional totals only if deliberately approved and cheap; do not make expensive exact counts a default. Update the adapter/UI pager contract. | Owner/UI decision; D/F contract update |
| **U6** | Legacy integer model IDs | No legacy ID columns in shared tables. Local SQLite already has `local_model_shared_map` (`mv_catalogue.py`). | Keep legacy IDs strictly **local**; resolve `#/model?id=<n>` through the local bridge/mapping and redirect to the shared UUID. Never persist local integer IDs or the mapping in shared rows. | E/F local bridge |
| **U7** | Workspace snapshot scaling | `public.catalogue_summary` exists (`security_invoker = true`) for active-model aggregates; detail data is relational and needs lazy queries. There is no full nested snapshot endpoint. | Use `catalogue_summary` plus cursor-paginated list; load revisions/files/variants/classifications/activity lazily in `getModel()` and supporting queries. Do not return the entire nested catalogue to the browser above small test datasets. | F adapter |
| **U8** | Second-copy privacy on the local bridge | Local SQLite owns `copies`. Companion commit `a6c5c78` now sanitizes website `/api/vault` and `/api/model` to explicit `{kind, status, label}` allowlists and strips `location` plus unknown fields; local handler keeps raw locations by design. | Accept and retain the **server-boundary sanitization**; update the frontend contract to say “site boundary fixed, local page intentionally raw.” Never construct labels from raw paths or mirror names. | Resolved in `a6c5c78`; contract-doc update |
| **U9** | Auth session, roles and PC pairing | Shared RLS is based on `auth.uid()` and `workspace_members` roles (`owner`/`editor`/`viewer`); no website auth UI, Supabase URL or anon key is present. Existing Connect pairing stores browser tokens/fingerprints, not a user/workspace identity, and has no user-bound expiry flow. | Real Supabase/GoTrue session plus token refresh and role-aware UI; **RLS is authoritative**. Pair the PC to a specific workspace/user/device with expiry/revocation before writes or restore. Do not conflate the Connect browser token with workspace auth. | F/G and owner approval; Phase 6 for restore |

## 3. Verified schema facts and documentation discrepancy

### D schema shape relevant to the frontend

- All 21 tables are workspace-scoped where applicable, with composite
  workspace foreign keys and RLS enabled.
- `revision_files` on disk has only `UNIQUE (workspace_id, revision_id, path)`.
  Its `path_key` column is indexed/checked but **intentionally has no unique
  constraint** (per `docs/architecture/SCHEMA.md`, which correctly explains
  Windows-collision handling).
- **Documentation bug (corrected in Milestone E0):** at the review baseline
  `docs/architecture/SHARED_CATALOGUE_FOUNDATION.md` section 3 overstated that
  table as unique on `(revision_id, path)` and `(revision_id, path_key)`. The
  SQL and `SCHEMA.md` are authoritative; the foundation summary now states
  `UNIQUE (workspace_id, revision_id, path)` and no unique constraint on
  `path_key`.
- `models` has `model_type` text, but no `categories`, `source_availability`,
  `field_provenance`, `modalities` or `multimodal` columns/tables.
- `variant_files.role` carries roles such as `weights`, `mmproj`, `config`,
  `tokenizer`, and `other`. `archive_files` has no `role` column.
- There are no shared legacy integer ID columns; the local SQLite
  `local_model_shared_map` remains the local-only link table.
- `collections` and `collection_items` are directly writable by owner/editor
  through grants and RLS policies; there is **no collection RPC** and no trigger
  that emits `collection.*` activity events. The activity payload validator
  allows `collection.*` and `classification.recorded`, but the 9
  `app.log_activity` call sites in the RPC migration cover model, repository,
  archive, verification, repair, merge, hide and restore events only.
- `activity_events` is select-only for ordinary members and append-only; writes
  occur internally through `SECURITY DEFINER` functions, not a direct client
  insert path.
- `catalogue_queries.sql` has 11 `SELECT`s covering model prefix listing,
  repository/alias prefix lookup, revisions, variants/files, collections/items,
  archives, the protected summary, and verification/repair history. It has no
  activity query, no total/count query, and no broad substring search.
- The `catalogue_summary` view is declared with `security_invoker = true` and
  exposes only active-model aggregate metadata. This is a static schema fact,
  not runtime RLS proof.

## 4. Actual schema-vs-frontend discrepancies

| Area | Frontend expectation / behavior | Actual D implementation | Adapter / owner action |
|---|---|---|---|
| Categories | Mock `categories[]`, `model.categories[]`, category filter and category view use keys such as `general-chat`, `coding`, `vision`, `at-risk`. | No taxonomy table/column; `model_type` and `collections` are different concepts. | Do not fabricate categories. Decide U1; until then show unresolved/empty state. |
| Source availability | Mock `source_availability` drives `sourceKind`; frontend renders unknown when null. | No shared source-availability projection; only local events. | Return null/unknown; decide U2 and add a separate observation model only if approved. |
| Provenance | Optional `field_provenance`; mock supplies values, but `deriveProvenanceForSpec()` defaults populated fields to `"declared"` when absent. | No provenance columns. | Fix frontend to return `"unknown"` when missing; keep claims/evidence distinct. |
| Multimodal | `deriveMultimodal()` derives text/image from `model_type`, `mmproj` filenames/roles, and defaults mmproj evidence to `"declared"`. | No `multimodal` field; `variant_files.role='mmproj'` may exist; archive files may contain names. | Treat missing capability metadata as unknown/inferred with explicit evidence; do not claim verified capability from a filename alone. |
| Variants | Mock/UI uses `roles`, `shard_count`, `size_bytes` and nested variants. | `model_variants` holds format/quantization/evidence; `variant_files.role` and `revision_files.size_bytes` provide file-level role/size data. | Adapter must join `variant_files` + `revision_files` and derive counts/sizes; shards and mmproj remain one variant. |
| Archive file roles | `ArchiveFile` contract expects `role`. | `archive_files` has no `role`; `role` belongs to `variant_files`. | Derive role from variant links when possible; otherwise show `other`/unknown; do not add a fake shared role by copying paths. |
| Part sizes | `Archive.part_sizes?` drives the signature strip; mock also has local draft `part_sizes`. | No `archives.part_sizes`; `archive_files` has `part_size`/`part_count`/`parts_sha256`; local parts remain local. | Use file-level or aggregate strip on the shared site (U4); keep real part plans in local bridge only. |
| Pagination | `listModels()` expects `{items, page, pageSize, total, totalPages, hasPrev, hasNext}`. | Cursor queries with `limit <= 100`, no totals. | Adapt to cursor paging or get explicit approval for a separate count mechanism (U5). |
| Snapshot | `getWorkspaceSnapshot()` returns workspace, members, devices, categories, all models with nested revisions/archives/activity, collections. | No snapshot endpoint; `catalogue_summary` only has aggregates; nested data is relational. | Compose lightweight snapshot calls and lazy detail loading (U7). |
| Search and filters | `filterModels()` matches a broad lowercase substring across name/developer/summary/architecture/type/repos/aliases/formats/quants/licenses and filters categories/source/format/quant/abliteration/manifestVersion/multimodal/collection/archiveState, with many sort modes. | Documented SQL only supports limited prefix search over model name, repository key and alias key, plus indexed list/detail queries. | Either scope the UI to supported server queries or add approved indexed queries/facets; do not download the whole nested catalogue to emulate broad search at scale. |
| Activity | `listActivity()` expects newest-first sanitized events with kind/device/search filters; mock collection mutations append `collection.*` events. | `activity_events` table and allowlist exist, but no documented activity query and no collection/classification event producer. Collection CRUD is direct table I/O. | Add an indexed activity query if needed; decide whether collection mutations must emit events via RPC/trigger. Until then, do not display events that were never recorded. |
| Collections | Frontend soft-deletes/restores collections, reorders items, edits notes. | Direct grants/policies allow insert/update/delete on `collections` and `collection_items`; a `DELETE` policy exists despite the soft-delete UI model. No collection RPC. | Adapter must gate by `owner`/`editor`; use `deleted_at` for UI soft delete. Owner should decide whether to revoke hard `DELETE` or add guarded collection RPCs/event triggers. |
| Classification reference | Mock uses `assessed_revision_sha` in a classification object. | `classifications.assessed_revision_id` is a UUID FK to a revision. | Adapter maps revision UUID to the displayed revision/commit; do not invent a SHA→UUID relation client-side. |
| Legacy IDs | `#/model?id=<n>` resolves `legacy_local_ids[]`. | Shared tables have no legacy IDs; local SQLite has `local_model_shared_map`. | Inject/populate legacy IDs only from the local bridge; redirect to UUID on shared routes (U6). |
| Local bridge extras | `LocalBridgeAdapter` expects `getDrafts`, `getOutbox`, `getTransfers` and `getStatus`. Existing `/api/vault`/`/api/job` cover some status; no new drafts/outbox endpoints exist yet. | Local schema has incomplete `archive_snapshots` and `sync_outbox`; no read-only website endpoints for drafts/outbox were added in D. | Add approved, sanitized read-only endpoints in a later bridge milestone; never return payload secrets or raw paths. |
| Auth/role | Prototype simulates `member`/`signed_out`; guide says role-aware UI in G. | RLS roles are real `owner`/`editor`/`viewer` checked in SQL; no client session yet. | Real auth session required; adapter must pass/observe role and handle `UNAUTHENTICATED`/`FORBIDDEN`. |

## 5. Review of Antigravity observations

### 5.1 Verified correct at the baseline

- **`POST /api/setup` was reachable from the paired website origin** through
  `SiteHandler.act()` falling through to `mv_web.Handler.act()`. This was a real
  security bug. **Fixed in `a6c5c78`.** `SiteHandler.act` now has an explicit
  allowlist for `/api/disconnect`, `/api/job/stop` and `/api/jobs`; all other
  POST paths, including `/api/setup`, return `404 Refused("Nothing here.")`.
  Local `mv_web.Handler` still permits `/api/setup`.
- **Raw `copies[].location` crossed the public website boundary.** It was
  present on `/api/vault` and also on `/api/model`; Antigravity flagged
  `/api/vault` and the general bridge risk. **Fixed in `a6c5c78`** with
  `public_copies()` / `public_model()` wrappers on the website-facing handler
  only. `location` and unknown fields are stripped; `kind` and `status` are
  allowlisted with neutral labels; local page responses remain raw by design.
- **`chosen_folder` lacks a destination denylist** (`mv_web.py:138-144`): it
  accepts any absolute path under 1000 characters and does not reject UNC/device
  paths, protected system directories, `MODELVAULT_HOME`, symlinks/reparse
  points, cloud-sync folders, read-only targets or path-length risk. **Still
  true; out of scope for D.** Do not enable restore/export from the website
  before hardening this boundary.
- **Installer/package constraints** (`tests/test_installer.py:36`,
  `installer/build.py:32,50-51`): the naming regex allows only flat
  `(web|setup-page)/[\w-]+.(html|js|css|svg)` entries and `app_files()` only
  reads direct children of those folders. **Still true; out of scope for D.**
  Moving Antigravity's nested `src/`/`styles/` modules into `web/` requires
  either flat/bundled filenames or an owner-approved installer/test update.
  `installer/build.py` also adds stage files by relative path, so nested layout
  needs deliberate packaging validation.
- **Restore-engine gaps:** `read_part()` has no per-part retry/`FloodWaitError`
  loop; `cmd_restore` never sets `progress.base` for resumed local-prefix
  checks; `plan_restore()` creates the folder before the space/FAT32 checks;
  disk-space math lacks safety headroom and per-file partial clamping;
  `cmd_restore` does not log a `restored` event; `cmd_restore`/`cmd_export`/
  `cmd_list` do not consistently close `db` in `finally`; there is no
  automated Telegram manifest discovery or validated binding-upgrade path for
  a second PC; `cmd_restore` accepts a repo string that may be ambiguous across
  snapshots. **Still true; out of scope for D.**
- **Pairing model gap:** `mv_connect.py` authorizes a browser token/fingerprint
  (last 10 fingerprints in `site.json`), not a workspace user/device identity,
  and has no user-bound automatic expiry/revocation UI. The reports correctly
  say not to add `restore` to `ACTIONS` and to bind pairing to a real account
  before Phase 6. **Still true.**
- **Frontend tests/report boundaries:** 29 non-test JS files and 4 test files
  were present; the reported 37/37 Node tests and syntax checks were verified
  in read-only inspection. The reports correctly state that manual
  screen-reader, Firefox/Safari, physical-device, zoom and forced-colors
  checks were not done; these remain unverified.

### 5.2 Outdated or incomplete claims after the bridge fix

- Sprint 3, Sprint 3.1 and QA reports still list `/api/setup` fallthrough and
  raw `copies[].location` as open pre-existing issues. They were open at the
  baseline, but **both website-facing issues are now resolved** in `a6c5c78`.
  The Antigravity worktree was intentionally not modified; update those prep
  notes on integration. Other items from those lists (destination denylist,
  installer regex, restore gaps, pairing model) remain open.
- `FRONTEND_DATA_CONTRACTS.md` U8 says the bridge “must scrub” raw copies and
  points at existing `mv_web.py`. That is now partially stale: the website
  handler scrubs both `/api/vault` and `/api/model`; only the local page keeps
  raw locations. The contract should describe the site-only boundary.
- Antigravity observed `/api/vault` copy leakage but not `/api/model` in the
  same finding. Live reproduction showed both routes needed the wrapper; both
  are covered by tests now.
- `FRONTEND_DATA_CONTRACTS.md` U3 suggests falling back to `"declared"` for
  missing metadata. That is **not** a safe default under the stated U3/honest-unknown
  goal; `models.js` implements that fallback today. Missing provenance
  must render `Unknown` unless evidence establishes a claim. Fix before using
  the adapter against real rows.
- `FRONTEND_INTEGRATION_GUIDE.md` states Milestone D must have “real RLS tests
  passing” as a precondition for integration. At the review baseline that
  prerequisite was not met: the static tests passed, but the runtime RLS suite
  remained skipped. **Post-review update:** the disposable local PostgreSQL 17.12
  runtime suite has since passed at commit `ad8352f4b678a192306e46598476fd26918b4444`
  (see top update), satisfying the Milestone D local-runtime precondition;
  hosted deployment and auth/adapter gates remain open.

### 5.3 Missing considerations to carry forward

- **Runtime RLS was the main review-baseline verification gap.** Static policy
  checks cannot prove that `SEPARATE`/`SECURITY DEFINER` helpers, column grants,
  composite FKs, triggers, or `security_invoker` behave as intended in
  PostgreSQL. This gap is closed for disposable local PostgreSQL 17.12 by the
  post-review runtime run; hosted runtime behavior remains unverified until a
  separately approved hosted deployment.
- **Bootstrap workspace creation needs hosting policy.** `create_workspace`
  lets any authenticated caller create a workspace; D docs flag this as
  local/test-only. Before hosted launch, gate or rate-limit it through an
  invitation/onboarding flow.
- **Collection audit and deletion semantics need an owner decision.** The UI
  promises soft delete/restore; the database currently permits hard delete by
  owners/editors and does not emit collection activity events. Decide whether
  to add guarded RPCs/triggers or explicitly document the difference.
- **Site GET surface should be audited as a whole.** `SiteHandler.gets`
  inherits `/api/inspect`, `/api/evidence` and `/api/card` from `mv_web.GETS`
  in addition to the wrapped vault/model routes. They serve repository
  inspection/card/evidence behavior needed by the existing page, but they are
  still website-origin authenticated outbound requests. Confirm they are
  intentionally exposed and bounded; the POST allowlist does not by itself
  restrict GET routes.
- **Do not leak local copy labels indirectly.** `public_copies()` uses constant
  neutral labels and allowlisted kinds; future code must not fall back to a
  path, mirror name or arbitrary database string in `label`.
- **Partner docs need parity checks.** Local Python manifest validation and SQL
  validation intentionally differ on path length/normalization (local up to
  4096; SQL source paths up to 1024, ASCII-safe `path_key` supplied by client).
  Add runtime/fixture parity tests when E publishes real rows.
- **Installer and CSP integration remains gated.** Adding nested frontend files,
  a Supabase origin to CSP, or changing `web/vercel.json`/`tests/test_hub_search.py`
  requires explicit owner approval and packaging/tests together.
- **No hosted credentials are present.** Privacy scan hits for `service_role`
  are intentional policy/migration/bootstrap references; no hosted project
  URL, real API key, token, session or personal drive path was found in the D
  artifacts or review document.

## 6. Security and privacy findings

| ID | Finding | Status | Required handling |
|---|---|---|---|
| **S1** | Website-origin `POST /api/setup` reached inherited local setup action and could launch a hidden setup server. | **Resolved in `a6c5c78`** | Keep exhaustive POST allowlist; regression tests must continue to assert `404` and zero `start_hidden` calls. |
| **S2** | Website `/api/vault` and `/api/model` exposed raw `copies[].location` (drive paths/private mirror names). | **Resolved in `a6c5c78`** | Keep server-side sanitization on every website-facing route; local page keeps raw values only on loopback; test unknown fields/values fallback to neutral `other`/`unknown`. |
| **S3** | Runtime RLS/RPC/trigger behavior not executed against PostgreSQL at review baseline. | **Resolved for disposable local runtime (28 Dec 2026)** | Run on disposable local PostgreSQL 17.12 against commit `ad8352f4b678a192306e46598476fd26918b4444`: `rls_tests.sql` exit 0, opt-in pytest `1 passed, 18 deselected`, static `18 passed, 1 skipped`, full suite `627 passed, 1 skipped`. Hosted deployment remains unexecuted/unverified and requires separate explicit approval. |
| **S4** | Pairing token authorizes browser fingerprint, not a user/workspace/device; no expiry/revocation workflow; shared browser/XSS risk. | **Reviewed, not implemented** | Real auth sessions (U9), user/workspace/device-bound pairing with expiry/revocation; do not add `restore` to `ACTIONS`. |
| **S5** | `chosen_folder` accepts arbitrary absolute paths, including UNC/device/system/protected locations; no reparse/cloud/length/writability checks. | **Reviewed, not implemented** | Hardening before any web-triggered restore/export; move validation into preflight and keep native confirmation/folder selection in Phase 6. |
| **S6** | Restore engine lacks retry/FloodWait, accurate resume ETA base, safe mkdir ordering, headroom/partial clamping, restore event, consistent DB close, manifest discovery/binding convergence and snapshot cross-checks. | **Reviewed, not implemented** | Address as independent local-engine changes with fake Telegram tests; keep restore/install preview-only until approved. |
| **S7** | Collections allow direct hard `DELETE` despite soft-delete UX, and collection mutations emit no activity events; no collection RPC. | **Reviewed, not implemented** | Decide soft-delete-only enforcement/event production; add guarded RPC/trigger or adjust contract with explicit owner acceptance. |
| **S8** | Website-facing GET surface still includes inherited `/api/inspect`, `/api/evidence`, `/api/card` (and job status). | **Reviewed, needs follow-up** | Confirm intentional need, add explicit route/bounds/rate behavior if retained, and never expose local paths in job/log payloads. |
| **S9** | `create_workspace` is an open authenticated bootstrap; `service_role` has broad admin grants in migrations/bootstrap. | **Documented D limitation** | Gate workspace creation before hosted launch; never ship `service_role` key or admin credentials to desktop/web/outbox. Static/privacy scans found no real hosted secrets. |
| **S10** | Installer path regex and direct-child staging block nested/minified frontend assets. | **Reviewed, not implemented** | Flat/bundle assets or approved `installer/build.py` + `tests/test_installer.py` update during F packaging. |

Privacy boundary check: shared tables/activity payloads contain no Telegram
channel/message IDs, session data, private mirror names, drive paths, model
bytes, or local integer IDs; the shared archive inventory is metadata only.
Keep this invariant in every adapter and publisher test.

## 7. Adapter recommendations

Implement the catalogue adapter only after S3 is closed (closed for disposable
local PostgreSQL 17.12 on 28 December 2026) and the remaining owner decisions
are recorded. Recommended shape:

1. **Auth and connection:** real authenticated session through the approved
   client (owner chooses vendored client vs minimal REST/GoTrue helper), using
   only the publishable/anon key. Never include `service_role` or database
   credentials in browser/desktop config. Treat unauthenticated/forbidden
   responses as typed adapter errors.
2. **Read list/dashboard:** query `catalogue_summary` or the documented active
   model list with explicit stable cursor pagination; do not fetch all nested
   data. Adapt pager to `nextCursor`/`hasNext` (U5) or keep exact totals out of
   scope until a separately approved count query.
3. **Lazy detail:** `getModel()` should fetch one model plus repositories/
   aliases, revisions/archives/files, verifications/repairs, variants/files,
   relationships/classifications on demand. Map `variant_files.role` to
   variant roles, derive archive file roles from variants (or display other),
   and keep part plans local.
4. **Normalization:** create pure adapter normalization functions and tests:
   missing categories/provenance/source availability/part sizes become
   unresolved/unknown, never fabricated; missing provenance is `"unknown"`;
   `mmproj` evidence is labelled as file evidence, not verified runtime
   capability; classification revision SHA is mapped to revision records/UUID
   without inventing links.
5. **Search/filter:** keep the UI search contract honest. Until additive indexed
   queries are approved, support only backend prefix/list filters or small
   explicitly bounded datasets; do not silently emulate broad substring search
   by downloading the entire nested catalogue.
6. **Collections (G):** use direct RLS writes only for permitted owner/editor
   roles; enforce UI role gating for viewer; use `deleted_at` for soft delete;
   decide whether DB hard-delete privileges/event production must change before
   enabling UI mutations. Gate positions/reorders with migration tests.
7. **Activity:** query only real `activity_events` rows with an indexed cursor
   query; sanitize payloads; until collection/classification emitters exist,
   do not promise those events in the UI.
8. **Local bridge adapter:** keep all raw `copies[].location` data on the local
   page/CLI. The website adapter receives sanitized copy objects only; never
   call `/api/setup` or hidden local setup. Add drafts/outbox read endpoints
   only after an explicit privacy review, returning counts/status only and
   never payload secrets or paths. Keep `restore`/`export` out of
   `mv_connect.ACTIONS`.
9. **Packaging:** copy pure modules into `web/` either flat or via an approved
   build/staging change; register every asset in `mv_web.FILES`; update
   installer regex/staging and CSP tests only as an explicit packaging task.
   Do not ship mock datasets, prototype banners or placeholder URLs.

## 8. D/E/F/G dependencies

| Stage | Depends on | Not allowed to start until |
|---|---|---|
| **D runtime closure (closed 28 Dec 2026)** | Local disposable PostgreSQL runtime; static schema already present | Satisfied on disposable PostgreSQL 17.12 at commit `ad8352f4b678a192306e46598476fd26918b4444` (`rls_tests.sql` exit 0, opt-in pytest passed, static/full suites passed); hosted deployment remains a separate approval gate. |
| **E — one-way outbox publisher** | D runtime closure; audited local `sync_outbox` payloads; `local_model_shared_map`; feature flag off by default | No hosted credentials in repo, sanitized-payload tests pass, offline/timeout/401/403/429/5xx tests prove local archive/verify/restore unaffected, idempotency tests pass, owner approves staging/prod target. |
| **F — website auth + read-only catalogue** | D runtime closure; owner decisions U1–U9 (especially U1, U2, U3, U5, U7, U9); E for real published data (seeded local/Supabase test data may be used for read-only adapter tests); CSP/vercel/installer decision | Auth client packaging and allowed origins approved; adapter contract updated; private path/copy tests pass; installer packaging approved; no restore/install execution exposed. |
| **G — collaborative curation + two-device convergence** | F auth/role UI and runtime RLS write tests; S7 decision on collection hard delete/activity; E publisher for cross-device catalogue sync; device lifecycle RPCs | Write RLS tests pass for owner/editor/viewer/cross-workspace; collection event/soft-delete behavior approved; device register/rename/revoke and merge flows tested; no silent overwrites or retries breaking local evidence. |
| **Post-G / Phase 6 (and any later H work)** | G device/user-bound auth, S4/S5/S6/S8/S10 closures, manifest discovery/binding upgrade design, explicit owner approval | Hardened bridge pairing/allowlist/confirmation, destination denylist/preflight, restore engine fixes, second-PC manifest convergence, packaging/tests and a fresh security review are complete. `restore` must not be added to `ACTIONS` before this gate. |

No formal Milestone H definition was found in the repository docs at the
reviewed baseline; if “H” refers to Phase 6/post-G restore/install or later
work, it inherits the same gate and is not started by this review.

## 9. Owner decisions requested

1. **U1 taxonomy:** approve a small stable categories taxonomy separate from
   collections, or explicitly postpone category filters until a later additive
   migration.
2. **U2 source availability:** confirm “Unknown unless observed” and whether a
   future sanitized observation projection is wanted.
3. **U3 provenance/multimodal:** approve fixing frontend defaults to `Unknown`
   and decide whether explicit provenance/multimodal metadata fields are added.
4. **U4 part display:** approve file-level/shared summary strip for the website
   with true Telegram parts local-only.
5. **U5 pagination:** approve cursor pagination as the primary contract; decide
   if any exact totals are required.
6. **U6 legacy IDs:** confirm local-only `local_model_shared_map` resolution and
   UUID redirects.
7. **U7 scaling:** approve summary + lazy detail queries for the real adapter.
8. **U8 bridge privacy:** accept `a6c5c78` as the website boundary (site
   sanitized, local page raw) and authorize the prep-doc wording update.
9. **U9 auth/pairing:** choose auth client packaging and CSP/website changes;
   require real user/workspace/device-bound pairing before writes/restore.
10. **S3 runtime verification:** **completed** on disposable local PostgreSQL
    17.12 at commit `ad8352f4b678a192306e46598476fd26918b4444` (results in the
    post-review update). Hosted Supabase deployment remains its own explicit
    approval gate before any hosted enablement.
11. **S7 collections:** decide whether hard delete is revoked and whether
    collection/classification activity events must be emitted.
12. **S5/S6 restore scope:** confirm these are deferred to Phase 6 and not
    partially enabled now; keep `restore` out of `ACTIONS`.
13. **Docs cleanup:** approve correcting the `revision_files` uniqueness
    sentence in `SHARED_CATALOGUE_FOUNDATION.md` and updating Antigravity's
    stale U8/open-issue notes on integration.

## 10. Safe integration order

1. **Freeze D checkpoint.** Record this review and `a6c5c78`; keep `main`
   untouched; do not touch Antigravity's worktree.
2. **Close runtime RLS gate (S3).** **Done 28 December 2026** on disposable
   local PostgreSQL 17.12 at commit `ad8352f4b678a192306e46598476fd26918b4444`:
   bootstrap → three migrations → `rls_tests.sql` exited 0, opt-in pytest
   `1 passed, 18 deselected`. For any later SQL change, rerun the disposable
   local suite and record PostgreSQL version, exit status and result.
3. **Make owner decisions U1–U9 and S7/S9/S10.** Update contract docs and tests
   first; correct the frontend U3 defaults and U8 wording; do not silently
   expand the schema.
4. **Add only approved additive D changes** (if any): categories, provenance/
   availability metadata, activity query/collection events, search/facet
   queries. Re-run static and runtime RLS tests for every change.
5. **Milestone E:** E0 finalized the synchronization contract on 28 December 2026
   as a documentation-only step; E1-E6 remain for later approval. When approved,
   implement binding/auth/change capture/pull/publisher incrementally, with the
   publisher feature-flagged off by default against the existing sanitized
   outbox and local map; test outage/auth/rate-limit/retry/idempotency/privacy
   behavior before enabling any real target.
6. **Milestone F:** implement auth + read-only catalogue adapter and local
   bridge adapter; update CSP/vercel/web/installer only with approval; run
   privacy, XSS, packaging and adapter contract tests; keep restore/install
   preview-only.
7. **Milestone G:** enable role-gated curation and device management only after
   write RLS runtime tests and S7 resolution; test cross-workspace denials,
   device revoke, merge and collection reorder/undo behavior.
8. **Post-G/Phase 6:** only after explicit new approval, harden the bridge,
   destination validation, manifest discovery/binding convergence and restore
   engine; add `restore` only through a separately reviewed allowlist and
   confirmation flow.

**Stop point:** after committing this review document, stop for owner review.
Do not begin Milestones E–H from this checkpoint.

## 11. Implementation and verification summary

| Category | Items |
|---|---|
| **Implemented and tested locally** | D local/test-only migrations/schema/RLS/RPC/query files and static contract tests; synthetic live-HTTP confirmation of bridge fixes; narrow `SiteHandler` POST allowlist and `public_copies`/`public_model` wrappers in `mv_connect.py`; regression tests in `tests/test_connect.py` and `tests/test_setup_page.py`; full existing Python suite passes; Antigravity prep files remain read-only. |
| **Runtime-verified on disposable local PostgreSQL 17.12** | PostgreSQL migrations, RLS policies, triggers, security-definer RPCs, cross-workspace constraints and `catalogue_summary` runtime behavior at commit `ad8352f4b678a192306e46598476fd26918b4444`: `rls_tests.sql` exit 0, opt-in pytest `1 passed, 18 deselected`, static `18 passed, 1 skipped`, full suite `627 passed, 1 skipped`. Hosted Supabase deployment remains unexecuted/unverified. |
| **Reviewed, not implemented** | Frontend U1–U7/U9 contract gaps (schema fields, lazy adapter, paging, search, collection events); S4 pairing/auth; S5 destination denylist; S6 restore engine/manifest discovery; S7 hard-delete/event decision; S8 site GET audit; S9 workspace bootstrap/hosting policy; S10 installer packaging; doc corrections. |
| **Proposed for approval** | All owner decisions in Section 9, additive D corrections, Milestone E publisher feature flag and Milestone F/G/Phase 6 sequence in Section 10. |
