# Shared catalogue foundation (Milestone D)

**Status: local/test-only implementation checkpoint, runtime-verified on
disposable PostgreSQL 17.12 at test commit
`ad8352f4b678a192306e46598476fd26918b4444`. Not applied to a hosted Supabase
project.** The migrations, read queries and local test harness were run against
a fresh disposable local PostgreSQL 17.12 database: the complete
`rls_tests.sql` script exited 0 and reached `rls_tests.sql completed
successfully (transaction rolled back)`, the opt-in PostgreSQL pytest reported
`1 passed, 18 deselected`, the static schema tests reported `18 passed, 1
skipped`, and the complete Python suite reported `627 passed, 1 skipped` (see
Section 6). The historical "not executed / not verified" runtime status that
appeared when this checkpoint was prepared is superseded for disposable local
PostgreSQL; hosted Supabase deployment remains not executed and not verified.

This document describes the implementation in `supabase/` and the static
contract tests in `tests/test_shared_catalogue_schema.py`. The authoritative data
dictionary remains [`SCHEMA.md`](SCHEMA.md); the privacy rules remain
[`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md); the finalized Milestone E0
synchronization contract is [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md).

## 1. Shared/local boundary

ModelVault keeps a hard **shared/local boundary**:

- **Local system of record:** local SQLite (`$MODELVAULT_HOME/vault.db`), local
  manifests/exports and the owner's private Telegram channel continue to own
  archive, verify and restore behavior. They work without any Supabase
  connection.
- **Shared projection:** the shared PostgreSQL schema is a replaceable metadata
  projection of the workspace catalogue. It stores identifiers, source
  metadata, classification evidence, archive inventory metadata, verification
  and repair evidence, and sanitized activity events only.
- **No hosted coupling:** no Supabase project URL, anon/service key, database
  URL, CLI config, website code, auth UI, Vercel config or live outbox publisher
  is added by this milestone. Creating a workspace or archiving locally never
  contacts a hosted service.

### Prohibited data and never-sync fields

The following are **prohibited** in shared tables, activity payloads, shared
views and future shared queries, and local code must **never sync** them into
the shared catalogue:

- Telegram channel/peer IDs, message IDs, `part_messages`, manifest message IDs,
  login codes, phone numbers, `api_id`/`api_hash`, session strings or
  `telegram.session`, tokens or secrets.
- Local `.modelvault` contents, local SQLite files/rows, local destination or
  drive paths, private mirror URLs/names or credentials, and local integer
  model/file/part identifiers.
- Model weights, tensors, part bytes, archive bytes, full model cards or other
  file contents; only length-capped metadata and short classification quotes
  are accepted.
- Machine fingerprints, hostnames, IP/MAC addresses, Windows usernames, serial
  numbers, or installer/Connect tokens. `devices` stores only a user-chosen
  label, platform and app version.
- Raw outbox payloads or any outbox table. The sync **outbox** stays local and
  contains only the already-sanitized allowlisted payload shapes. The shared
  schema has no raw outbox dump; `activity_events` is a small, validated event
  metadata log (4096-byte cap), not an outbox replay table.

One deliberate, narrow exception exists for verification failures: a sanitized,
capped `failure_summary` may be stored on `archive_verifications` and accepted
by `record_verification`, but only from a short fixed category list (`part
missing`, `part hash mismatch`, `file hash mismatch`, `archive totals
mismatch`, `connection failed`, `Telegram request failed`, `verification could
not start`, `unexpected verification error`). It is never copied into
`activity_events` and never contains raw exception text, tracebacks, paths or
Telegram identifiers.

## 2. Files in this milestone

| Path | Purpose |
|---|---|
| `supabase/migrations/20261227000001_shared_catalogue_schema.sql` | Versioned schema: `app` helpers, 21 tables, constraints, indexes, schema hygiene |
| `supabase/migrations/20261227000002_workspace_rls_and_security.sql` | Membership helpers, validation/immutability triggers, RLS policies, `catalogue_summary`, baseline grants |
| `supabase/migrations/20261227000003_shared_catalogue_rpcs.sql` | Inventory normalization, all 15 RPCs, failure-summary guard, final privilege sweep |
| `supabase/queries/catalogue_queries.sql` | Documented, indexed read queries for the protected catalogue and history |
| `supabase/tests/local_bootstrap.sql` | Local/test-only roles and minimal `auth.users`/`auth.uid()` stub |
| `supabase/tests/rls_tests.sql` | Self-contained rollback RLS/RPC integration script (passed on disposable PostgreSQL 17.12; see Section 6) |
| `tests/test_shared_catalogue_schema.py` | Static contract tests plus opt-in local PostgreSQL integration test |

Each migration is wrapped in `begin; ... commit;`, is ordering-stable by
filename, never drops existing objects and contains no hosted project
credentials. The schema uses built-in `gen_random_uuid()` and does not install
extensions or connect anywhere.

## 3. Shared schema (21 tables)

All tables live in `public`. Workspace-owned rows carry `workspace_id` and use
workspace-scoped composite foreign keys so a row cannot silently point at a
model, archive, device, collection or classification in another workspace.

| Table | Columns | Purpose and key rules |
|---|---|---|
| `workspaces` | `id`, `name`, `created_at` | Tenant boundary. `name` is 1..120 characters. |
| `profiles` | `user_id`, `display_name`, `created_at` | Minimal profile keyed to `auth.users(id)`; no email or auth secrets; `display_name` capped at 120. |
| `workspace_members` | `workspace_id`, `user_id`, `role`, `joined_at` | Membership and role (`owner`, `editor`, `viewer`); primary key `(workspace_id, user_id)`. |
| `devices` | `id`, `workspace_id`, `user_id`, `label`, `platform`, `app_version`, `last_seen_at`, `revoked_at`, `created_at` | User-owned client device; `(workspace_id, id)` unique; workspace member FK; no hardware fingerprint columns. |
| `models` | `id`, `workspace_id`, `name`, `developer`, `summary`, `model_type`, `architecture`, `parameter_count`, `context_length`, `state`, `slug`, `merged_into_model_id`, `created_by`, `created_at`, `updated_at` | One logical model per workspace; `state` is `active`, `hidden` or `merged`; stable `slug`; merged source points at target; no hard delete. |
| `repositories` | `id`, `workspace_id`, `model_id`, `provider`, `repo_id`, `repo_key`, `first_seen_at`, `last_seen_at`, `created_at` | A model's public source repository; unique `(workspace_id, provider, repo_key)`; workspace-scoped model FK. |
| `repository_aliases` | `workspace_id`, `provider`, `alias`, `alias_key`, `repository_id`, `first_seen_at`, `last_seen_at` | Historical repository names so renames never create duplicate models; PK `(workspace_id, provider, alias_key)` and unique `(workspace_id, repository_id, alias_key)`. |
| `revisions` | `id`, `workspace_id`, `repository_id`, `commit_sha`, `license_raw`, `license_spdx`, `gated`, `source_published_at`, `first_seen_at` | Immutable source revision; unique `(workspace_id, repository_id, commit_sha)`; workspace-scoped repository FK. |
| `revision_files` | `id`, `workspace_id`, `revision_id`, `path`, `path_key`, `size_bytes`, `sha256`, `git_sha1`, `created_at` | Public repo-relative file metadata; unique `(workspace_id, revision_id, path)`; intentionally **no** unique constraint on `(revision_id, path_key)` (see [`SCHEMA.md`](SCHEMA.md)); hashes nullable only when genuinely unknown. |
| `model_variants` | `id`, `workspace_id`, `model_id`, `label`, `format`, `quantization`, `parameter_count`, `is_primary`, `evidence_kind`, `evidence_note`, `derived_from_variant_id`, `created_at`, `updated_at` | Format/quantization variant of a model, not a second model row; unique `(workspace_id, model_id, label)`; one primary per model via partial unique index; `evidence_kind` is `declared`, `inferred_filename` or `manual`; derived-from FK is same workspace/model and deferred for atomic merges. |
| `variant_files` | `workspace_id`, `variant_id`, `revision_file_id`, `role` | Links a variant to one or more revision files; `role` is `weights`, `config`, `tokenizer`, `mmproj`, `adapter`, `index` or `other` (shards are multiple files of one variant; `mmproj` is a role, not a model). |
| `model_relationships` | `id`, `workspace_id`, `model_id`, `related_model_id`, `related_repo_id`, `relation`, `evidence_url`, `created_at` | Relationship claims (`base_model`, `finetune`, `adapter`, `merge`, `same_as`) against a model or public repo, with optional public evidence URL; unique relation-target index. |
| `classifications` | `id`, `workspace_id`, `model_id`, `scheme`, `method_version`, `label`, `assessed_revision_id`, `assessed_by`, `assessed_at`, `notes` | Versioned classification claim; unique `(workspace_id, model_id, scheme, method_version)`. For `abliteration_evidence`, labels are limited to `documented`, `claimed`, `unclear`, `contradicted` or `not_mentioned`; the schema never auto-labels a model `abliterated`. |
| `classification_evidence` | `id`, `workspace_id`, `classification_id`, `kind`, `quote`, `source_url`, `source_revision_id`, `captured_at`, `content_sha256` | Append-only evidence supporting a claim; `kind` is `model_name`, `tag`, `card_quote`, `denial_quote`, `file_inventory`, `manual` or `runtime_test`; no update/delete. |
| `collections` | `id`, `workspace_id`, `name`, `slug`, `description`, `created_by`, `created_at`, `updated_at`, `deleted_at` | Curated model list; unique slug per workspace; soft delete via `deleted_at`. |
| `collection_items` | `workspace_id`, `collection_id`, `model_id`, `position`, `note`, `added_by`, `added_at` | Ordered collection membership; PK `(collection_id, model_id)`; workspace-scoped collection/model FKs. |
| `archives` | `id`, `workspace_id`, `revision_id`, `inventory_sha256`, `state`, `file_count`, `part_count`, `total_bytes`, `manifest_version`, `manifest_sha256`, `created_by`, `created_by_device_id`, `recorded_at`, `stored_at`, `last_verified_at` | Immutable archive snapshot identity and state cache; `state` is `stored`, `verified` or `damaged`; `verified` requires `last_verified_at`; no private storage binding. |
| `archive_files` | `id`, `workspace_id`, `archive_id`, `revision_file_id`, `path`, `path_key`, `size_bytes`, `sha256`, `git_sha1`, `part_size`, `part_count`, `parts_sha256` | Exact selected file/part inventory of an archive; unique `(archive_id, path)`, `(archive_id, path_key)` and `(archive_id, revision_file_id)`; part count derived from size/part size. |
| `archive_verifications` | `id`, `workspace_id`, `archive_id`, `device_id`, `client_run_id`, `source_kind`, `result`, `checked_files`, `checked_parts`, `checked_bytes`, `tool_version`, `failure_summary`, `started_at`, `finished_at`, `recorded_at` | Append-only verification evidence; `source_kind` must be `telegram`; `result` is `passed`, `failed` or `error`; unique `(workspace_id, client_run_id)`; a passed run forbids `failure_summary`. |
| `archive_repairs` | `id`, `workspace_id`, `archive_id`, `device_id`, `client_repair_id`, `parts_replaced`, `tool_version`, `recorded_at` | Append-only repair evidence; unique `(workspace_id, client_repair_id)`; `parts_replaced >= 1`; no replacement locators. |
| `activity_events` | `id`, `workspace_id`, `actor_user_id`, `device_id`, `kind`, `model_id`, `archive_id`, `collection_id`, `payload`, `created_at` | Append-only product activity metadata; per-kind payload allowlist, object-only, 4096-byte cap, no locators or `failure_summary`. |

### Schema invariants

- **Workspace-scoped integrity:** every workspace-owned table has an explicit
  workspace FK and composite FKs to referenced rows (for example repository,
  revision, variant, classification, collection, archive, device and revision
  file ownership). Cross-workspace references fail at the database boundary.
- **No duplicate models for identity churn:** repository identity is
  `(workspace_id, provider, repo_key)`; aliases resolve old names to the same
  repository; revisions are unique by repository commit; model slugs are unique
  per workspace; variants and relationships are constrained rather than cloned
  as new models.
- **Variants are file selections:** there is no `model_shards` table. Shards are
  multiple `variant_files`/`revision_files` and parts are represented by
  `part_size`, `part_count` and `parts_sha256`; `mmproj` is a file role.
- **Immutable archive snapshots:** an archive is identified by its UUID.
  Selecting different files creates a new archive UUID; `archives` has no
  `(revision_id, inventory_sha256)` uniqueness constraint. Reusing the same
  archive UUID with different content is rejected, while another UUID for the
  same revision/inventory is accepted and reported as a possible duplicate.
  `record_archive` stores logical inventory only, never a storage binding.
- **Append-only evidence:** `classification_evidence`, `archive_verifications`,
  `archive_repairs` and `activity_events` reject updates/deletes (triggers and
  missing write grants). Archive identity columns are immutable; only guarded
  state transitions change `state`/`last_verified_at`. Models cannot be
  hard-deleted; hide/restore/merge use RPCs and merged sources retain history.
- **Claims are separate from evidence:** classifications carry versioned claims
  and labels; `classification_evidence` holds the supporting quote/source. No
  default or trigger promotes evidence to `abliterated`.
- **Indexed reads:** the schema includes workspace/state/model indexes plus
  prefix indexes (`models_workspace_updated_idx`,
  `models_workspace_name_prefix_idx`, `repositories_workspace_key_prefix_idx`,
  `repository_aliases_prefix_idx`, `revisions_repository_first_seen_idx`,
  `model_variants_workspace_model_idx`, `variant_files_workspace_variant_idx`,
  `revision_files_revision_idx`, `collections_workspace_active_idx`,
  `collection_items_position_idx`,
  `archives_workspace_revision_recorded_idx`,
  `archives_workspace_state_idx`, `archive_verifications_archive_recorded_idx`,
  `archive_repairs_archive_recorded_idx`, and related lookup indexes).
  `supabase/queries/catalogue_queries.sql` contains the corresponding limited,
  stable-cursor queries for active models, model/repo prefix search (including
  aliases), revisions, variants/files, collections, archive status, protected
  summary and verification/repair history.

### Validator notes

- SQL repository validation (`app.is_valid_repo_id`) accepts only **ASCII**
  `[A-Za-z0-9_.-]` owner/name segments (optional single slash), 1..256
  characters, and rejects reserved top-level names and `.`/`..` segments.
- SQL source-path checks cap paths at **1024** characters (`app.is_safe_source_path`),
  while the local Python manifest validator also accepts paths up to **4096**
  characters. Paths must be relative public repo paths with no backslash,
  leading slash, control/reserved characters or empty/`.`/`..` segments. The
  stored `path_key` must pass the stricter lowercase ASCII/segment check.
- Unicode **NFKC** and casefold normalization of `path_key` (and repository keys)
  is performed client-side by the local validators; the SQL helpers do not
  attempt locale/Unicode normalization and intentionally enforce only the
  canonical ASCII-safe form the client supplies. The shared inventory
  normalizer caps input at 16 MiB and sorts files with explicit `COLLATE "C"`.

## 4. Membership, privileges and RLS

### Roles and membership model

Roles are `owner`, `editor` and `viewer`, stored in `workspace_members` rows
(never trusted from JWT metadata). There is no open signup or anonymous
membership path.

- `public.create_workspace(p_name)` is the **bootstrap** path: an authenticated
  user can create an isolated workspace and becomes its first `owner` (and gets
  a minimal profile row if needed). It is local/test-only for now; before a
  hosted launch, the owner must either replace/guard this bootstrap or wrap it
  in a controlled invitation/onboarding flow so arbitrary authenticated callers
  cannot create unlimited workspaces. Milestone E0 locks Supabase Auth with
  manually provisioned accounts and public signup disabled; the bootstrap guard
  remains a pre-launch gate recorded in
  [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §4.1 and §13.
- Owner-only RPCs manage membership: `add_workspace_member`,
  `update_workspace_member_role`, `remove_workspace_member`, and
  `list_workspace_members` (owner/editor/viewer readable). Direct table writes
  to `workspace_members` are not granted to authenticated users, preventing
  self-promotion.
- Every workspace must retain at least one owner: both the role-change and
  removal RPCs reject removing/demoting the last owner
  (`workspace_requires_an_owner`), with a trigger guard as backup.
- Device RPCs (`register_device`, `rename_device`, `revoke_device`) let a
  member manage only their own labelled devices; revoking a device stops
  future RPC attribution but never deletes archive/verification evidence.
  Removing a member whose device/evidence relationship would violate
  immutability is rejected with `member_has_immutable_evidence`.

### Row Level Security

**Row Level Security (RLS)** is enabled on every one of the 21 public tables.
All policies target `authenticated` only; `anon` receives no table, view or
function privileges.

- **Read:** workspace members can select workspace-owned rows through
  `app.is_member(workspace_id)`. `profiles` is self-only for select/update of
  `display_name`; `workspace_members` allows own row or co-members through the
  membership helper; co-member display names are exposed through
  `list_workspace_members`.
- **Catalogue writes:** `owner`/`editor` members may insert/update
  `models`, `repositories` and `repository_aliases`, and insert/update/delete
  `model_variants`, `variant_files`, `model_relationships`, `classifications`,
  `collections` and `collection_items` as allowed by policy. `viewer` is
  read-only. `models` has column-level grants limited to metadata columns;
  `state`, `merged_into_model_id`, identity columns and audit columns are not
  directly writable, so hide/restore/merge must use guarded RPCs.
- **Evidence and history:** `revisions`, `revision_files`, `archives`,
  `archive_files`, `archive_verifications`, `archive_repairs` and
  `activity_events` are select-only for ordinary members; writes are only
  through `SECURITY DEFINER` RPCs with explicit role, active-device and
  workspace checks. `classification_evidence` allows editor insert and member
  select only; triggers and grants deny update/delete.
- **Membership/device tables:** `workspaces`, `workspace_members` and `devices`
  are select-only for ordinary members; all mutations go through the RPCs
  above with owner or device-owner checks.
- **Non-recursive helpers:** membership is resolved through
  `app.is_member`, `app.has_role`, `app.require_role`,
  `app.require_active_device` and `app.log_activity`. These functions are
  `SECURITY DEFINER` with `set search_path = ''`, fully schema-qualified, and
  query `public.workspace_members` as the migration owner so RLS policy
  evaluation cannot recurse. No policy embeds a direct recursive
  `workspace_members` subquery.
- **Protected summary view:** `public.catalogue_summary` is created with
  `with (security_invoker = true)` so base-table RLS applies as the invoking
  user. It exposes active models only and aggregate counts/timestamps/bytes
  (repository/revision/variant counts, latest archive state, last verified time,
  total archived bytes); it has no locator, Telegram, path, session or token
  columns.
- **Privilege baseline:** both migrations revoke all privileges from
  `public`, `anon` and `authenticated` first; `authenticated` receives only
  required select/column grants and allowlisted function execute grants. The
  final sweep revokes function execute from public/anon/authenticated, revokes
  schema `CREATE`, then grants execute only on the 15 documented RPCs and the
  eight policy/validation helpers. `service_role` receives admin privileges for
  migrations/operations only and must never be shipped in desktop, website or
  outbox configuration.

## 5. RPC contracts

All RPCs are `SECURITY DEFINER`, use `set search_path = ''`, fully qualify
objects, check `auth.uid()`, and run atomically. Client-supplied IDs make
archive/verification/repair retries idempotent; differing content on the same
ID is rejected as a conflict.

- `ensure_repository_revision(p_workspace_id, p_provider, p_repo_id,
  p_commit_sha, p_license_raw, p_gated, p_model_id default null,
  p_model_name default null, p_previous_repo_id default null)` — resolves
  aliases first, creates/links repository and revision without duplicating a
  model, records rename aliases atomically, and returns stable UUIDs.
- `record_archive(p_archive_id, p_workspace_id, p_revision_id,
  p_inventory_sha256, p_manifest_version, p_inventory, p_created_by_device_id,
  p_tool_version)` — validates/normalizes the inventory (array or wrapper
  object), lazily aligns `revision_files`, inserts immutable archive and files,
  reports possible duplicate or conflicts, and logs sanitized activity.
- `record_verification(p_client_run_id, p_workspace_id, p_archive_id,
  p_device_id, p_source_kind, p_result, p_checked_files, p_checked_parts,
  p_checked_bytes, p_tool_version, p_failure_summary, p_started_at,
  p_finished_at)` — enforces Telegram-only source, exact counts for `passed`,
  bounded counts for `failed`/`error`, fixed failure-summary categories, state
  transitions (`verified`/`damaged`, error leaves state unchanged) and
  append-only evidence.
- `record_repair(p_client_repair_id, p_workspace_id, p_archive_id,
  p_device_id, p_parts_replaced, p_tool_version)` — requires a damaged archive
  and `parts_replaced >= 1`, appends a repair, sets state back to `stored` and
  clears `last_verified_at`.
- `merge_models(p_source_model_id, p_target_model_id)`, `hide_model`,
  `restore_model` — owner-only/editor guarded curation; merge moves repositories
  and remaining linked records to the target, collapses duplicates, retains
  merged source history and archives, and never deletes archive/evidence rows.
- `create_workspace`, `add_workspace_member`,
  `update_workspace_member_role`, `remove_workspace_member`,
  `list_workspace_members`, `register_device` (optional trailing `p_device_id`),
  `rename_device`, `revoke_device` — membership/device controls described above.

## 6. Local PostgreSQL test instructions

### Recorded disposable PostgreSQL 17.12 verification (28 December 2026)

The complete runtime suite was executed on a fresh disposable **local**
PostgreSQL 17.12 database against Milestone D test commit
`ad8352f4b678a192306e46598476fd26918b4444` (parent
`5cbc3404c8b8822b3823d164294362cda56af12b`; that test-only commit corrected
shared-catalogue merge RLS expectations in `supabase/tests/rls_tests.sql`):

- complete `supabase/tests/rls_tests.sql` via `psql -v ON_ERROR_STOP=1`:
  **exit 0**, reached `rls_tests.sql completed successfully (transaction rolled
  back)`;
- opt-in PostgreSQL pytest (`tests/test_shared_catalogue_schema.py -k opt_in`):
  **`1 passed, 18 deselected`**;
- static schema contract tests (`tests/test_shared_catalogue_schema.py`):
  **`18 passed, 1 skipped`** (the skipped test is the opt-in runtime test when
  no database URL is set);
- complete Python test suite: **`627 passed, 1 skipped`**.

This closes the Milestone D local-runtime verification gate. The migrations, RLS,
RPCs, triggers and view behavior are runtime-verified for disposable local
PostgreSQL 17.12. They have **not** been applied to a hosted Supabase project;
hosted deployment and hosted runtime behavior remain **not executed** and **not
verified** until a separate explicit owner approval and deployment. The static
contract tests still parse/check the committed SQL and do not replace a live run;
rerun the local suite after any SQL change.

### Static contract tests (run anywhere)

```powershell
$env:MODELVAULT_HOME = "$env:TEMP\modelvault-catalogue-dev"
python -m pytest tests/test_shared_catalogue_schema.py
```

The opt-in integration test is skipped unless `MODELVAULT_LOCAL_PG_URL` is set
and `psql` is on `PATH`.

### Disposable local PostgreSQL run

Use a disposable **local PostgreSQL** database (for example one created with
`createdb modelvault_catalogue_test`); never point this at a hosted Supabase
project. `local_bootstrap.sql` creates test-only `anon`, `authenticated` and
`service_role` roles plus minimal `auth.users`/`auth.uid()` stubs.

```powershell
$env:LOCAL_PG_URL = "postgresql://postgres:postgres@localhost:5432/modelvault_catalogue_test"
psql $env:LOCAL_PG_URL -v ON_ERROR_STOP=1 -f supabase/tests/local_bootstrap.sql
psql $env:LOCAL_PG_URL -v ON_ERROR_STOP=1 -f supabase/migrations/20261227000001_shared_catalogue_schema.sql
psql $env:LOCAL_PG_URL -v ON_ERROR_STOP=1 -f supabase/migrations/20261227000002_workspace_rls_and_security.sql
psql $env:LOCAL_PG_URL -v ON_ERROR_STOP=1 -f supabase/migrations/20261227000003_shared_catalogue_rpcs.sql
psql $env:LOCAL_PG_URL -v ON_ERROR_STOP=1 -f supabase/tests/rls_tests.sql
```

`rls_tests.sql` runs inside a transaction and ends with `rollback`, so it leaves
the test database unchanged. It exercises synthetic workspace A/B/E fixtures,
owner/editor/viewer permissions, anonymous denials, cross-workspace isolation,
classification evidence append-only rules, membership/device RPCs, merge
behavior, protected summary visibility, activity payload rejects and
`service_role` trigger behavior. Alternatively run the opt-in pytest with the
database URL set:

```powershell
$env:MODELVAULT_LOCAL_PG_URL = $env:LOCAL_PG_URL
python -m pytest tests/test_shared_catalogue_schema.py -k opt_in
```

Record the actual exit status, `psql` output and PostgreSQL version for every
rerun. The recorded disposable PostgreSQL 17.12 run above is the verification
baseline for this checkpoint; the earlier pending-runtime note is historical,
and no hosted Supabase runtime verification has been performed.
