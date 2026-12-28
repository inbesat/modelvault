# Independent Review — ModelVault Shared Catalogue Foundation

**Scope.** Read-only review of the public clone at `C:\Users\Laptop\AppData\Local\Temp\opencode\modelvault-audit-8ca61a8` (commit `8ca61a8`, tag `v1.0.0`). I inspected `modelvault.py`, `mv_connect.py`, `mv_web.py`, `mv_setup.py`, `mv_copies.py`, `mv_watch.py`, `mv_search.py`, `web/`, `installer/`, and the test harness. No files were changed and no real services were contacted.

**Overall verdict.** The shared-catalogue direction is sound, but the proposed entity list is not yet a design. It mixes three different things that need different homes: shared catalogue metadata, device-local state, and portable archive manifests. It also under-models the two things that make ModelVault trustworthy — **immutable archive inventory** and **verification evidence** — and over-models things that should stay local (`transfer_jobs`, `runtime_profiles`, raw `storage_copies`). Build the local archive snapshot and manifest v2 first; treat Supabase as a replaceable, eventually consistent projection of that truth.

---

## 1. Key mistakes, gaps, and risks

### 1.1 The current `models` table is not a model, and the proposed `models` entity cannot be migrated mechanically

In `modelvault.py`, a `models` row is effectively **one repository revision, in one Telegram channel, with one mutable file selection**:

```sql
UNIQUE(repo, commit_id, channel)
```

It has an auto-increment integer ID used by CLI commands and website URLs (`#/model?id=1`, `verify 1`, `restore 1 ...`). It is not a logical model, not a model family, and not an archive. The manifest does not contain that integer ID, so every imported copy gets a new local number.

Consequences for the new direction:

- Shared UUIDs must be added as a mapping (`local numeric id → shared UUID`), not swapped in as the local primary key. Renumbering would break scripts, browser bookmarks, manifest-import expectations, and user habits.
- The same revision archived later under a different channel currently creates a separate local row. The shared catalogue must not inherit `channel` or the local integer into archive identity.
- One logical model with several repositories, and one repository with several revisions, requires the proposed `models → repositories → revisions → archives` split. That split is correct; the migration into it is the risky part.

### 1.2 Archives are mutable, not immutable snapshots

`cmd_archive` resumes an `incomplete` row for `(repo, channel)` without checking that the row’s `commit_id` is still the commit the user meant. More importantly, running `archive` for a different file selection on the same repo/revision reuses the existing row and inserts additional `files` rows. The archive’s inventory grows, its old manifest is overwritten locally, and a new manifest is posted to Telegram with the same `modelvault: 1` shape.

That may be convenient behaviour, but it is incompatible with “archive tied to an exact source revision and file inventory.” An archive must be an immutable snapshot: revision + exact selected file list + hashes + part plan. Archiving more files from the same revision should create another snapshot/archive record (or explicitly version one), not silently mutate the old inventory.

### 1.3 “Verified” is modeled as a mutable status flag, not as evidence

Current state handling mixes several independent facts:

- `models.status` holds `incomplete`, `stored`, `verified`, or `damaged`.
- `models.verified_at` is a single timestamp.
- `events` is a free-text history.

Concrete problems:

- Real archive #1 is `stored`, not `verified`; that is correctly displayed, but the schema cannot answer “verified by which device, when, against which file/part inventory, using which tool version, from which copy?”
- `cmd_verify` sets `status='damaged'` on mismatch but does **not** clear `verified_at`. A previously verified then damaged row retains its old successful timestamp.
- `post_manifest` always resets `status='stored'` and clears `verified_at`, including after repair. Repair therefore correctly requires another verify, but there is no record of *what was repaired* or *which manifest superseded which*.
- A network failure during verification leaves state unchanged, which is good, but there is no first-class “verification attempt: error” record; it is only an exception/log.
- Source availability (`live`, `changed`, `gone`, `unknown`) is already separate in `events`, yet UI code has to reconstruct it. The shared schema must keep source health separate from archive health and copy health.

The shared catalogue needs `archive_verifications` (or equivalent), not just `archive.verified_at`. “Verified” should mean **a recorded full read-back of every archived byte from the primary Telegram copy, with every file/part checksum matching**. A manifest upload, an HF-published hash, or a local upload-time hash check is not read-back verification.

### 1.4 Manifest v1 is Telegram-specific and not portable enough to be the shared archive identity

`make_manifest()` emits:

```json
{"modelvault": 1, "repo": ..., "commit": ..., "license": ..., "channel": ..., "created": ..., "files": [...]}
```

Each file has `path`, `size`, `sha256`, `git_sha1`, `part_size`; each part has `idx`, `offset`, `size`, `sha256`, `message_id`.

Gaps:

- No archive UUID, no manifest ID/revision, no `inventory_sha256`, no parent/supersedes pointer, no app/tool version, no archive file count/total bytes digest.
- The implicit local model number is not present, which is good, but there is no replacement stable identity.
- Non-LFS files have `sha256: null` in the manifest even though `FileHash` computes SHA-256 while reading the file. They can only be verified later via `git_sha1`. A self-contained archive should record SHA-256 for every archived file where it can be computed.
- `channel` and `message_id` are inseparable from the logical archive. Message IDs are meaningful only inside that channel. Forwarding the manifest document, moving channels, or displaying it on a website breaks restore.
- `cmd_import` validates only `d["modelvault"] == 1` and then inserts values. It does not validate paths, hash formats, part coverage/offsets, duplicate paths, manifest size, or whether the manifest’s channel is usable by this login. `safe_targets()` runs only at archive/restore time, not on import.
- Import is not idempotent in a useful way: a second import hits `UNIQUE(repo, commit, channel)` and returns “already in the catalogue” rather than reusing or refreshing the existing record.
- Repair posts another v1 manifest with the same local filename pattern (`repo-<first8>.modelvault.json`) and same keys. Old manifests remain in the channel. Nothing in the document says which one supersedes which, or whether the message ID set is current.

A v2 manifest should separate **portable logical archive content** from **storage locator bindings**, and v1 must remain readable as a legacy import.

### 1.5 Putting Supabase in the archive/restore path would violate the core promise

The current app works with local SQLite and Telegram. Supabase is a free third-party service that can be paused, rate-limited, unreachable, migrated, or lost. If an archive cannot finish, a manifest cannot be written, or restore cannot start because the catalogue is down, the new feature has made the product worse.

Required boundary:

- Local SQLite is the system of record for local archive/transfer/restore operations.
- A shared-catalogue write is an **outbox side effect after the local transaction commits**.
- Shared catalogue publication failure is visible as “not yet published,” never as archive failure.
- A device can restore using local DB + Telegram/portable manifest without Supabase being reachable.

### 1.6 The proposed entity list has missing entities, wrong boundaries, and premature entities

Missing or under-specified:

- Exact archive file snapshot and verification runs.
- Repository aliases/rename history (HF repositories get renamed; `mv_watch.look_up()` only records “renamed to …” as an event).
- File-to-variant roles and model-to-model lineage (`base_model`, fine-tune, merge, adapter, quantized-from).
- Classification evidence (the existing labeler produces *claims* from names/tags/card text, not ground truth).
- Per-revision license/gated state (license can change between revisions; storing one license on a logical model loses that).
- Soft delete/merge redirects and idempotency strategy.

Wrong boundaries:

- `model_files` should be `revision_files`, with archive file snapshots separate.
- `users` should not duplicate Supabase Auth. Use `profiles` keyed by `auth.users.id`, no emails/passwords in a public table.
- `storage_copies` as a raw shared table invites leaking local drive paths, private HF mirror names, Telegram channel/message IDs, and account-specific copy usability. The friend cannot use the owner’s private HF mirror, even if the shared catalogue says “mirror ready.”
- `transfer_jobs` is device-local state. A shared table creates stale “running” rows, false cancel semantics, and cross-device ownership bugs for a two-user product.
- `runtime_profiles` is premature and should never store executable scripts or arbitrary command lines. Keep it local or purely declarative later.
- `archive_parts` in the shared database is unnecessary in v1 if it contains only part hashes, and dangerous if someone later adds `message_id`/`channel`. The portable manifest and local DB can own parts; the shared archive snapshot can store `part_count` and `parts_sha256`.

### 1.7 Shared tenancy and RLS are easy to get subtly wrong

For a two-person workspace, full multi-tenant ACLs are unnecessary, but the baseline must still be correct:

- Add `workspace_id` to every workspace-owned table, not only top-level tables. Without it, RLS on child rows requires joins and is easier to bypass accidentally.
- A policy on `workspace_members` that queries `workspace_members` recursively causes infinite recursion. Use a `SECURITY DEFINER` helper with a fixed `search_path`, owned by a role that bypasses RLS.
- RLS does not validate foreign keys across workspaces. Use composite FKs such as `(workspace_id, model_id) REFERENCES models(workspace_id, id)` so a row in workspace A cannot reference a parent in workspace B.
- Views can bypass RLS unless created with `security_invoker = true` on PostgreSQL 15+.
- `anon` should have no table privileges at all. Supabase’s public/anon key is public by design; RLS is the only barrier. `service_role` or any Supabase secret key must never appear in the website, desktop bundle, logs, or shared catalogue.
- A custom `security definer` RPC is part of the API surface. Put it in the exposed schema, validate callers and inputs, and revoke default execute.

### 1.8 The Connect bridge and website auth solve different problems and must not be conflated

The current Connect bridge authorizes **a browser**, not a ModelVault user or workspace:

- The site stores a 43-character token in `localStorage` under `"code"`.
- The PC stores only SHA-256 fingerprints in `site.json`, up to the last 10 fingerprints.
- The PC trusts an exact `Origin` (`site.json["site"]`) plus the token.
- The helper does not know which Supabase user is calling. On a shared browser, one signed-in catalogue user inherits another user’s local PC pairing.
- The token does not automatically expire; it is revoked by changing site, `connect --remove`, or reaching the 10-entry limit.

Also, `SiteHandler.act()` restricts only `/api/jobs` to `ACTIONS = ("archive", "continue", "verify")`. `/api/setup` falls through to the base handler and can start the local Telegram setup page; `/api/disconnect` and `/api/job/stop` are also allowed. No secret is returned to the site, but this shows the action whitelist is not actually exhaustive. Adding `"restore"` to `ACTIONS` for the future Restore & Install feature would be a serious escalation: a compromised website plus paired browser could ask the helper to write arbitrary absolute folders. Restore needs a stronger, device/user-bound, per-action-confirmed protocol and a locally chosen destination, not one more string in a tuple.

### 1.9 Website/CSP/static-hosting assumptions will change

The website is static `web/` with a strict CSP in `web/vercel.json`:

```
default-src 'none'; script-src 'self'; ... connect-src http://127.0.0.1:8391 https://huggingface.co
```

Adding Supabase needs at least `connect-src` updates for the Supabase project URL (Auth + REST). `script-src 'self'` forbids loading `supabase-js` from a CDN. If the library is added, it should be self-hosted and pinned, and the local web file map, CSP tests, and installer’s allowed web extensions need to be updated. The local desktop HTTP server currently serves only five hard-coded files. The installer’s `app_files()` copies only `.html`, `.js`, `.css`, `.svg` from `web/` (and `.html`/`.js` from `setup-page/`); new config JSON or other extensions would silently not ship.

### 1.10 Navigation risks blurring “catalogue” with “everything on Hugging Face”

The proposed nav (Discover, Catalogue, Collections, Transfers, Storage, Settings) is reasonable, but only if:

- **Discover** searches live Hugging Face (as `web/search.js` does now) and never auto-creates catalogue rows.
- **Catalogue** contains only deliberately added models (archived, explicitly saved, or imported), never all HF.
- **Transfers** and **Storage** are explicitly device-scoped. The shared catalogue can show “archive verified by device X,” but live transfer progress, drive locations, private mirrors, and Telegram message IDs are local-only. Without a connected PC, those pages should explain that rather than show stale shared state.
- **Settings** separates account/workspace controls (Supabase user, workspace members, devices) from local controls (Telegram setup, Connect-to-PC, local `MODELVAULT_HOME`).
- A catalogue entry has an explicit state: saved/catalogued, with archive status derived from archives; an empty catalogue entry is not a failed archive.

### 1.11 Free-tier and scale risks are small but real

For two users and hundreds of models this is a tiny dataset. Do not solve scale prematurely, but avoid basics that fail later:

- PostgREST returns at most a configured row limit (often 1,000) per request; every list endpoint needs explicit pagination.
- Avoid N+1 queries: a catalogue list should use a `security_invoker` summary view or one embedded query, not one archive query per model.
- Supabase free projects can pause or be rate-limited; auth email has quotas. A local-first outbox and retry/backoff handles this.
- Free-tier backups are limited. Provide a logical catalogue export (JSON) and test importing it into a fresh schema. Do not treat Supabase as the only copy of curation work; local DB and channel manifests remain the recovery path.

---

## 2. Improved normalized schema

### 2.1 Design principles

1. **Local archive truth, shared catalogue projection.** Local SQLite owns in-progress work, part message IDs, drive paths, Telegram config, and restore state. Supabase owns shared, sanitized catalogue metadata.
2. **Archive = immutable snapshot.** `archives` belongs to one `revision`; `archive_files` freezes exactly which files and hashes were stored. More files from the same revision is a different archive snapshot.
3. **Three identity layers.** Logical `models` have UUIDs independent of HF names; `repositories` are provider source locations with aliases; `revisions` are immutable commits under a repository. Archive UUIDs are generated locally and embedded in manifests.
4. **Honest state.** Archive health, source availability, copy health, and transfer progress are separate dimensions.
5. **Evidence over assertions.** Classifications, quantization labels, licenses, and lineage store source, method version, and evidence level. “Unknown” is a valid value.
6. **No private locators in shared metadata.** No Telegram channel/message IDs, drive paths, private HF mirror names, local folders, tokens, session data, or machine paths in Supabase.

### 2.2 Lifecycle and status model

Do not keep one `status` column that means different things in different places.

| Dimension | Stored where | Values | Rules |
|---|---|---|---|
| Catalogue entry | Shared `models.state` | `active`, `hidden`, `merged` | Hidden = soft delete. Merged points to `merged_into_model_id`. Deletion never removes archives/files. |
| Repository name | Shared `repositories` + `repository_aliases` | current `repo_id`, historical aliases | Rename updates current name and adds old key as alias; never creates a new model/revision. |
| Archive | Shared `archives.state` | `stored`, `verified`, `damaged` | Incomplete archives are local only. `stored → verified` only via a passed full Telegram read-back RPC. Any verified hash mismatch marks `damaged`. Network/API errors do not change state. Successful repair sets `stored` and clears current verified status. |
| Source availability | Local check log; optional shared activity projection | `live`, `changed`, `gone`, `unknown` | Never changes archive state. Derived from `mv_watch` observations. |
| Copy health | Local SQLite only in v1 | `pending`, `ready`, `partial`, `damaged`, `missing`, `unknown` | A private HF mirror or drive is user/device-specific; it must not be presented as usable by the other member. |
| Transfer job | Local SQLite only | local job state | Never shared. |
| Verification run | Shared `archive_verifications` | `passed`, `failed`, `error` | Append-only. Only `source_kind='telegram'` with exact full counts may set archive state `verified`. `error` is not damage. |

`verified_at` on `archives` is a convenience cache of the latest passing full verification. The authoritative evidence is the `archive_verifications` rows.

### 2.3 Table-by-table recommendations

Every table below lives in the shared database unless marked local. Every workspace-owned table has `workspace_id uuid not null`; parent tables have `UNIQUE (workspace_id, id)`, and children use composite foreign keys `(workspace_id, parent_id)` to prevent cross-workspace linking. Use `timestamptz default now()` for server-authoritative timestamps; keep client timestamps separately named `client_*_at` if needed. Prefer `text + CHECK` over PostgreSQL enums for values likely to evolve.

#### Tenancy and identity

**`workspaces`** — minor changes.
- `id uuid PK`, `name text not null` (length-capped), `created_at`.
- No Telegram IDs, channel IDs, emails, or HF tokens.
- One shared workspace for owner + friend initially; table exists so a future personal workspace does not require a rewrite.
- RLS: select/update only where `app.is_member(id)`; creation via controlled bootstrap/admin, not open signup.

**`profiles`** (replaces proposed `users`) — important change.
- `user_id uuid PK REFERENCES auth.users(id) ON DELETE CASCADE`, `display_name text`, `created_at`.
- Supabase Auth is the identity source. Do **not** copy `email`, password hashes, provider tokens, or MFA secrets into a public table.
- RLS: a user can read/update own profile; reading co-members’ display names can go through a narrow view or helper. No anonymous access.
- Disable open public signup after creating the two accounts, or gate membership separately; authenticated-but-not-a-member users must see zero rows.

**`workspace_members`** — keep, tighten.
- `PK (workspace_id, user_id)`, `role text CHECK (role IN ('owner','editor','viewer'))`, `joined_at`.
- Index `(user_id)` for “my workspaces.”
- RLS: member can select own membership and co-members in workspaces they belong to. All inserts/updates/deletes through owner-only RPC; enforce at least one owner remains.
- For two users, do not build invitations, teams, or per-model ACLs yet. Owner inserts the friend’s `user_id` once.

**`devices`** — keep minimal; reserve pairing for later.
- `id uuid PK`, `workspace_id`, `user_id` (owner), `label text`, `platform text`, `app_version text`, `last_seen_at`, `revoked_at`, `created_at`.
- No secret token, pairing code, or hardware serial in the shared table. If pairing codes are added later, store only a hash with expiry in a separate short-lived table or local state.
- Unique label per user is optional; labels are user-chosen, non-sensitive (“Owner PC”, “Friend laptop”).
- Index `(workspace_id, revoked_at)`, `(user_id)`.
- RLS: workspace members can select devices; only owner of device (via RPC) can rename/revoke.

#### Catalogue

**`models`** — keep as logical model; define semantics.
- `id uuid PK` (server-generated; for offline-created drafts, local UUID mapping is fine), `workspace_id`, `name text not null`, `developer text`, `summary text`, `model_type text`, `architecture text`, `parameter_count bigint CHECK (parameter_count >= 0)`, `context_length integer CHECK (context_length > 0)`, `state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','hidden','merged'))`, `merged_into_model_id uuid`, `slug text`, `created_by uuid`, `created_at`, `updated_at`.
- `CHECK (state <> 'merged' OR merged_into_model_id IS NOT NULL)` and `CHECK (merged_into_model_id IS NULL OR merged_into_model_id <> id)`.
- `UNIQUE (workspace_id, slug) WHERE slug IS NOT NULL`; slug is a convenience URL alias, never identity. Do not hard-unique `name`: two different workspaces/models can legitimately share a name, and dedupe is a curation decision.
- Indexes: `(workspace_id, state)`, `(workspace_id, updated_at DESC, id)`, optionally `(workspace_id, lower(name) text_pattern_ops)` for prefix search.
- No `archive_status`, `verified`, `license`, `repo`, or channel columns here. Those are derived or belong to child tables.
- RLS: select workspace; insert/update by owner/editor; hidden/merged changes via RPC or guarded update. Hard delete denied.

**`repositories`** — keep, add canonical key.
- `id uuid PK`, `workspace_id`, `model_id uuid not null`, `provider text NOT NULL DEFAULT 'huggingface' CHECK (provider = 'huggingface')`, `repo_id text not null` (canonical case as returned by provider), `repo_key text not null` (normalized key; likely lower-case — confirm HF’s current case semantics before freezing), `first_seen_at`, `last_seen_at`, `created_at`.
- `UNIQUE (workspace_id, provider, repo_key)`; index `(workspace_id, model_id)`.
- One repository belongs to one logical model in v1. A model can have many repositories. If a rare repo truly contains multiple models, create separate models later; do not add a many-to-many now.
- RLS: select workspace; write owner/editor. Repository creation/rename through an `ensure_repository` RPC so canonical-key upsert and alias handling are atomic.
- Renaming: update `repo_id`/`repo_key` and insert old key into `repository_aliases` in one RPC. Never create a second repository for a redirect observed in `mv_watch`.

**`repository_aliases`** — new.
- `workspace_id`, `repository_id`, `provider`, `alias text`, `alias_key text`, `first_seen_at`, `last_seen_at`.
- `PK (workspace_id, provider, alias_key)` prevents two repositories claiming the same alias in a workspace. `UNIQUE (workspace_id, repository_id, alias_key)`.
- Index `repository_id`.
- RPC must also reject an alias whose key equals another repository’s current `repo_key`; cross-table uniqueness needs the RPC or a trigger because a plain FK/unique cannot span both tables. This is acceptable for a trusted two-user workspace.

**`revisions`** — keep, add per-revision source facts.
- `id uuid PK`, `workspace_id`, `repository_id`, `commit_sha char(40) NOT NULL CHECK (commit_sha = lower(commit_sha) AND commit_sha ~ '^[0-9a-f]{40}$')`, `license_raw text`, `license_spdx text`, `gated boolean not null default false`, `source_published_at timestamptz`, `first_seen_at timestamptz not null default now()`.
- `UNIQUE (workspace_id, repository_id, commit_sha)`; index `(repository_id, first_seen_at DESC)`.
- License is per revision because a model card can change it. `license_raw` is what the source stated; `license_spdx` is only a normalized candidate, not a legal conclusion. Do not create a license lookup table in v1.
- Revisions are immutable after registration. If a re-inspection returns a different file list for the same `(repository_id, commit_sha)`, flag a conflict rather than updating files silently.

**`revision_files`** (replaces `model_files`) — keep as source inventory.
- `id uuid PK`, `workspace_id`, `revision_id`, `path text not null`, `path_key text not null`, `size_bytes bigint not null CHECK (size_bytes >= 0)`, `sha256 char(64) CHECK (sha256 IS NULL OR (sha256 = lower(sha256) AND sha256 ~ '^[0-9a-f]{64}$'))`, `git_sha1 char(40) CHECK (git_sha1 IS NULL OR (git_sha1 = lower(git_sha1) AND git_sha1 ~ '^[0-9a-f]{40}$'))`, `created_at`.
- `UNIQUE (revision_id, path)`; `CHECK (path <> '' AND length(path) <= 1024)`; `CHECK (sha256 IS NOT NULL OR git_sha1 IS NOT NULL)`.
- Do **not** make `(revision_id, path_key)` unique here: a source revision may contain two files that collide only on Windows, and the user may archive a safe subset. Put the unique `path_key` constraint on `archive_files`, where only selected/restorable files live.
- Indexes: `(revision_id)`, `(workspace_id, sha256) WHERE sha256 IS NOT NULL` for duplicate/lineage queries. This gives content dedupe without a separate `blobs` table in v1.
- For small non-LFS files, `sha256` is legitimately null until archived. When archived, compute and store SHA-256 in the archive snapshot (and optionally backfill `revision_files.sha256` after a successful read; that is a derived improvement, not required for identity).
- No file bytes, no download URLs, no local cache paths.

**`model_variants`** — keep, define evidence.
- `id uuid PK`, `workspace_id`, `model_id`, `label text not null` (e.g. “GGUF Q4_K_M”), `format text NOT NULL CHECK (format IN ('safetensors','gguf','pytorch','onnx','mlx','other'))`, `quantization text`, `parameter_count bigint CHECK (parameter_count >= 0)`, `is_primary boolean not null default false`, `evidence_kind text NOT NULL CHECK (evidence_kind IN ('declared','inferred_filename','manual'))`, `evidence_note text`, `derived_from_variant_id uuid`, `created_at`, `updated_at`.
- `UNIQUE (workspace_id, model_id, label)`; `UNIQUE (workspace_id, id)`; partial unique `(model_id) WHERE is_primary`.
- Composite self-FK `(workspace_id, derived_from_variant_id)`; check self-reference disallowed.
- `derived_from_variant_id` is the only quantization-lineage relation in v1 (e.g. Q4_K_M derived from F16). Do not force it when inferred; null means unknown. If lineage edges become richer later, migrate to an edge table.
- Variant labels are curated/inferred metadata, not archive identity. Never infer “Q4_K_M is best for 8 GB” as fact.

**`variant_files`** — new.
- `workspace_id`, `variant_id`, `revision_file_id`, `role text NOT NULL DEFAULT 'other' CHECK (role IN ('weights','config','tokenizer','mmproj','adapter','index','other'))`.
- `PK (variant_id, revision_file_id)`; indexes `(revision_file_id)`, `(workspace_id, variant_id)`.
- A variant can be represented in multiple revisions; connection is through immutable revision files. Sharded GGUF (`-00001-of-00003`) and sharded safetensors belong to one variant with multiple files; `mmproj` gets role `mmproj`, not its own variant. A `variant_files` row must not mix files from different models; enforce in RPC/trigger (the revision_file → revision → repository → model chain).

**`model_relationships`** — new, small.
- `id uuid PK`, `workspace_id`, `model_id`, `related_model_id uuid`, `related_repo_id text`, `relation text NOT NULL CHECK (relation IN ('base_model','finetune','adapter','merge','same_as'))`, `evidence_url text`, `created_at`.
- `CHECK (num_nonnulls(related_model_id, related_repo_id) = 1)`; check not self.
- Unique expression index on `(workspace_id, model_id, relation, coalesce(related_model_id::text, lower(related_repo_id)))`.
- This lets a model record “base is an unarchived public repo” without creating a hidden catalogue row for every base model. If the base is later catalogued, link it via an RPC and optionally keep the external ref as evidence.
- RLS workspace; write editor.

#### Classification and curation

**`classifications`** — keep, add scheme/method/evidence level.
- `id uuid PK`, `workspace_id`, `model_id`, `scheme text NOT NULL` (e.g. `abliteration_evidence`), `method_version integer NOT NULL`, `label text NOT NULL` (for this scheme: `documented`, `claimed`, `unclear`, `contradicted`, `not_mentioned`), `assessed_revision_id uuid`, `assessed_by uuid`, `assessed_at timestamptz`, `notes text`.
- `UNIQUE (workspace_id, model_id, scheme, method_version)`. A new algorithm version creates a new row, preserving history. Latest per scheme is what the UI shows.
- `label` validity is per scheme and enforced by RPC/app check rather than one global CHECK that becomes wrong when a new scheme appears.
- Indexes: `(workspace_id, scheme, label)`, `(model_id, scheme, method_version DESC)`.
- Do not store numeric confidence unless there is a real calibration method; false precision is worse than evidence level.

**`classification_evidence`** — new.
- `id uuid PK`, `workspace_id`, `classification_id`, `kind text NOT NULL CHECK (kind IN ('model_name','tag','card_quote','denial_quote','file_inventory','manual','runtime_test'))`, `quote text` (length-capped, e.g. 1,000 chars), `source_url text`, `source_revision_id uuid`, `captured_at timestamptz`, `content_sha256 char(64)`.
- Index `classification_id`.
- For the existing labeler, store the exact matched snippet, the rule/method version, and whether it was a name/tag/card/denial hit. `contradicted` and `not_mentioned` must not collapse into one “unclear” bucket.
- Model-card text is untrusted. Store capped evidence quotes, not full 200 KB HTML cards. Render as text only. Never execute or follow instructions from cards.
- “Abliterated” remains a claim/documentation classification; no row may say “tested” until a real test exists. `runtime_test` is reserved for future manual evidence.

**`collections`** — keep simple.
- `id uuid PK`, `workspace_id`, `name text not null` (length-capped), `slug text`, `description text`, `created_by uuid`, `created_at`, `updated_at`, `deleted_at timestamptz`.
- Partial unique `(workspace_id, slug) WHERE deleted_at IS NULL`; no hard delete requirement.
- RLS: select workspace; write owner/editor. Soft delete via update; activity event records it.

**`collection_items`** (replaces `collection_models`) — keep simple.
- `workspace_id`, `collection_id`, `model_id`, `position integer NOT NULL DEFAULT 0 CHECK (position >= 0)`, `note text`, `added_by uuid`, `added_at`.
- `PK (collection_id, model_id)` prevents duplicates.
- Index `(collection_id, position, added_at)`, `(workspace_id, model_id)`.
- No unique on `(collection_id, position)` in v1; reordering is easier without deferrable constraints. Add `model_id` to a collection only; revisions/archives are chosen later.
- When models merge, repoint `collection_items` to the canonical model and drop duplicates; record in activity.

#### Archive, files, verification

**`archives`** — keep, split from revision and make identity explicit.
- `id uuid PK` — generated locally when the archive is created (UUIDv7 preferred) and written into manifest v2, so archive identity survives Supabase outage and works offline. Server RPC accepts it; a retry with the same `id` and same payload is a no-op; different payload is a conflict.
- `workspace_id`, `revision_id uuid not null`, `inventory_sha256 char(64) NOT NULL`, `state text NOT NULL DEFAULT 'stored' CHECK (state IN ('stored','verified','damaged'))`, `file_count integer not null CHECK (file_count > 0)`, `part_count integer not null CHECK (part_count >= 0)`, `total_bytes bigint not null CHECK (total_bytes >= 0)`, `manifest_version smallint not null default 2`, `manifest_sha256 char(64)`, `created_by uuid`, `created_by_device_id uuid`, `recorded_at timestamptz default now()`, `stored_at timestamptz`, `last_verified_at timestamptz`.
- `UNIQUE (workspace_id, id)`; index `(workspace_id, revision_id, recorded_at DESC)`, `(workspace_id, state)`, `(revision_id, inventory_sha256)` **non-unique**. Do not add a hard unique `(revision_id, inventory_sha256)`: two devices archiving offline can legitimately create two archive instances of the same inventory. Detect duplicates with this index and show “same inventory already archived as X” before upload when online.
- `inventory_sha256` is the SHA-256 of canonical JSON over sorted archive file entries and their part plans (paths, sizes, hashes, part sizes, part hashes). The manifest uses the same algorithm. The server cannot recompute part hashes unless parts are posted, but it can validate file count, total bytes, and that `archive_files` totals match.
- RLS: select workspace. Insert/update only through `record_archive` / `record_verification` RPCs; archives and file snapshots are immutable after registration except state/last_verified_at through those RPCs. No client direct UPDATE.
- No channel, message IDs, Telegram peer, drive path, or mirror repo.

**`archive_files`** — new, the exact snapshot.
- `id uuid PK`, `workspace_id`, `archive_id`, `revision_file_id`, `path text not null` (snapshot of revision path), `path_key text not null` (Windows-safe normalized key), `size_bytes bigint not null CHECK (size_bytes >= 0)`, `sha256 char(64)`, `git_sha1 char(40)`, `part_size bigint not null CHECK (part_size > 0)`, `part_count integer not null CHECK (part_count >= 0)`, `parts_sha256 char(64)` (digest of ordered `(idx, offset, size, sha256)` tuples).
- `UNIQUE (archive_id, path)`, `UNIQUE (archive_id, path_key)`, `UNIQUE (archive_id, revision_file_id)`; index `(revision_file_id)`.
- `CHECK (sha256 IS NOT NULL OR git_sha1 IS NOT NULL)`. For new/verified archives require `sha256`; allow legacy v1 imports where only `git_sha1` exists and mark `manifest_version = 1` on the archive. Never fabricate a missing SHA-256.
- Restorability checks belong here: no empty path, no absolute path, no backslash, no `..`/`.` segments, no control characters, no Windows reserved device names or trailing dot/space per segment. The client computes `path_key` with Unicode normalization + casefold and rejects collisions; the shared DB enforces uniqueness on `path_key`. (SQL cannot perfectly reproduce Python `casefold`, so the RPC should validate shape and uniqueness while the client is responsible for the canonicalization algorithm; test both sides with the same fixtures.)
- `part_count` and `parts_sha256` let the UI and RPC check that a manifest/verification covers the same part plan without putting every part row in the shared database.
- RLS: select workspace; immutable; insert only as part of `record_archive`.

**`archive_parts`** — deliberately **not** a shared v1 table.
- The logical part plan belongs in the portable manifest and local SQLite. It adds tens to hundreds of rows per large file for no shared-catalogue query benefit.
- If a later feature needs shared part-level health, add a separate table containing only `(archive_file_id, idx, offset, size, sha256)` and no `message_id`, `channel`, or upload URL. Until then, keep parts local. Never copy the current `parts` table into Supabase.

**`archive_verifications`** — new, essential.
- `id uuid PK`, `workspace_id`, `archive_id`, `device_id uuid not null`, `client_run_id uuid not null`, `source_kind text NOT NULL DEFAULT 'telegram' CHECK (source_kind IN ('telegram'))`, `result text NOT NULL CHECK (result IN ('passed','failed','error'))`, `checked_files integer not null CHECK (checked_files >= 0)`, `checked_parts integer not null CHECK (checked_parts >= 0)`, `checked_bytes bigint not null CHECK (checked_bytes >= 0)`, `tool_version text`, `failure_summary text` (capped, no secrets), `started_at timestamptz`, `finished_at timestamptz`, `recorded_at timestamptz NOT NULL DEFAULT now()`.
- `UNIQUE (workspace_id, client_run_id)` for retry idempotency. Index `(archive_id, recorded_at DESC)`, `(workspace_id, result, recorded_at DESC)`.
- Insert via `record_verification` RPC only. RPC loads the archive and enforces:
  - `checked_files = archive.file_count`, `checked_parts = archive.part_count`, `checked_bytes = archive.total_bytes` for a `passed` result; otherwise it is recorded as `failed` or rejected.
  - `source_kind='telegram'` in v1; drive/mirror checks are not archive verification.
  - `passed` sets `archives.state='verified'`, `last_verified_at=recorded_at`.
  - `failed` with a hash/length mismatch sets `archives.state='damaged'`; `error` leaves state unchanged.
- No `UPDATE`/`DELETE` for clients. This gives auditable “who verified what, when, on which device, against how many bytes.”
- Do not trust device clocks for ordering: use server `recorded_at`; keep client timestamps as informational fields only.

**`storage_copies`** — deliberately local in v1.
- Existing local `copies(id, model_id, kind, location, commit_id, status, created)` already stores paths/mirror repos. Those are exactly the private locators that must stay out of the shared DB.
- The friend cannot use the owner’s private HF mirror, and drive letters/paths differ per PC. A shared “mirror ready” row would be misleading.
- If a later shared UI wants to show copy counts, add a sanitized projection `archive_copies(id, workspace_id, archive_id, kind, label, state, last_checked_at, checked_by_device_id)` with no location and a unique `(archive_id, kind, label)`; do not migrate the current `copies` table wholesale.

**`transfer_jobs`** — local only.
- Progress, retries, stop flags, message IDs, partial offsets, session ownership, and folder destinations are device-local. Sharing them creates phantom jobs and cross-device cancellation mistakes.
- Shared visibility comes from `activity_events` plus `archives.state` / `archive_verifications`, written after local transitions, not from a shared job queue.

**`runtime_profiles`** — not v1; if added later, declarative only.
- It is not needed for archiving, cataloguing, or metadata. The product explicitly does not run models or execute repo scripts.
- If added later for Restore & Install, store only validated enums/preferences (runtime kind, format, quantization preference, destination suggested by local app, context size, GPU/CPU hints). Never store command lines, scripts, URLs to executables, `trust_remote_code`, or arbitrary launch flags from model metadata. Launch snippets are generated by trusted client code and shown for confirmation.

**`activity_events`** — keep, append-only, sanitized.
- `id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY` (ordered stream; UUID not needed here), `workspace_id`, `actor_user_id uuid`, `device_id uuid`, `kind text not null`, `model_id uuid`, `archive_id uuid`, `collection_id uuid`, `payload jsonb NOT NULL DEFAULT '{}'`, `created_at timestamptz NOT NULL DEFAULT now()`.
- Index `(workspace_id, id DESC)`, optional `(workspace_id, created_at DESC)`.
- Payload allowlist per event kind; no message IDs, channel IDs, paths, tokens, card HTML, or exception dumps. Cap payload size in the RPC.
- Grants: select workspace; insert via RPC or insert policy with `actor_user_id = auth.uid()`; no update/delete. This is a product activity feed, not tamper-proof security audit. Do not market it as an audit log.

#### Local SQLite additions (not in shared ER)

Keep local schema versioning and sync state here:

- `PRAGMA user_version` migration runner; backup `vault.db` before applying migrations.
- `local_model_shared_map(local_model_id, shared_model_uuid, shared_repository_uuid, shared_revision_uuid, synced_at)` or columns on local rows; never replace local integer IDs.
- `local_archive_snapshots` / `local_archive_files` mirroring the immutable snapshot before manifest v2 exists; every new archive gets a local UUID and frozen inventory.
- `local_verifications` or equivalent run records before publishing.
- `sync_outbox(id uuid PK, entity_kind, local_id, operation, payload jsonb, attempts, next_attempt_at, last_error, created_at)`; retry with exponential backoff, coalesce updates where safe, never block foreground work.
- `local_copy_locations` using existing `copies` plus privacy note; `transfer_jobs`, `runtime_profiles` local tables when needed.

### 2.4 RLS and tenancy pattern

Use one workspace-membership predicate everywhere; do not duplicate logic or trust JWT user metadata for roles.

```sql
create function app.is_member(w uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (
    select 1 from public.workspace_members m
    where m.workspace_id = w and m.user_id = (select auth.uid())
  );
$$;

revoke all on function app.is_member(uuid) from public, anon;
grant execute on function app.is_member(uuid) to authenticated;
```

Then:

- `workspaces`: `USING (app.is_member(id))`.
- Every workspace-owned table: `USING (app.is_member(workspace_id)) WITH CHECK (app.is_member(workspace_id))`.
- Editor writes additionally require a helper such as `app.has_role(workspace_id, array['owner','editor'])`.
- `workspace_members` SELECT policy: `user_id = auth.uid() OR app.is_member(workspace_id)`; writes through owner-checked RPC. Because `app.is_member` is `SECURITY DEFINER`, its inner query bypasses RLS on `workspace_members`, avoiding recursion.
- `profiles`: self-select/update; a narrow view or RPC exposes co-member display names. Do not create a broad profile policy that recursively calls membership through an RLS-protected table without the helper.
- Views: `CREATE VIEW ... WITH (security_invoker = true)`; otherwise the view owner may bypass RLS. Test with an actual `authenticated` JWT for user A and user B, plus `anon`.
- Grants: `revoke all on all tables in schema public from anon;` (and explicitly grant only needed SELECT/RPC to `authenticated`). RLS is not a substitute for table privileges. Keep `service_role` only for migrations/admin scripts, never in website or desktop code.
- Composite FKs and RLS both matter: RLS checks the row’s `workspace_id`; the composite FK makes it impossible for that row to point at another workspace’s parent.
- Keep the shared schema out of any public “share link” feature in v1. Authenticated members only.

### 2.5 Constraints, indexes, and performance, without over-engineering

**Must-have indexes** (in addition to PK/unique indexes):

- `workspace_members(user_id)`
- `models(workspace_id, state)`, `models(workspace_id, updated_at DESC, id)`
- `repositories(workspace_id, model_id)`
- `revisions(repository_id, first_seen_at DESC)`
- `revision_files(revision_id)`, `revision_files(workspace_id, sha256) WHERE sha256 IS NOT NULL`
- `variant_files(revision_file_id)`
- `model_relationships(workspace_id, model_id)`
- `classifications(workspace_id, scheme, label)`, `classifications(model_id, scheme, method_version DESC)`
- `collection_items(workspace_id, model_id)`, `collection_items(collection_id, position, added_at)`
- `archives(workspace_id, revision_id, recorded_at DESC)`, `archives(workspace_id, state)`, `archives(revision_id, inventory_sha256)`
- `archive_files(revision_file_id)`
- `archive_verifications(archive_id, recorded_at DESC)`, `archive_verifications(workspace_id, result, recorded_at DESC)`
- `activity_events(workspace_id, id DESC)`
- `devices(workspace_id, revoked_at)`, `devices(user_id)`

**Useful summary view**: `catalogue_summary` (`security_invoker`) joining each active model to repository count, revision count, latest archive state, last full verification, total archived bytes, and variant count. This avoids N+1 in the website and keeps `models` free of derived status columns. Revisit materialization only if it becomes slow; at this scale it will not.

**Search**: start with indexed equality filters (format, quantization, state, developer) and `ILIKE` on name/developer. Add `pg_trgm` GIN or PostgreSQL FTS only after there are enough catalogue rows to justify it. Do not add Elasticsearch, vector search, or denormalized JSON search documents.

**Pagination**: always cursor/page with explicit limit; never rely on PostgREST’s default row cap. Stable sort keys `(updated_at, id)` or `(name, id)`.

**Do not over-engineer yet**

- No separate `blobs` table or content-addressed storage service; `sha256` columns plus indexes are enough.
- No shared `archive_parts`, `storage_copies`, `transfer_jobs`, or `runtime_profiles`.
- No public/anonymous access, share links, comments, follows, ratings, recommendations, or social features.
- No per-model ACLs or nested organizations; one workspace, two roles (`owner`, `editor`), optional `viewer` for tests.
- No full Hugging Face mirror, background HF crawler, or auto-created model rows from Discover.
- No materialized views, partitions, read replicas, Redis, queues, edge functions with service keys, or realtime subscriptions.
- No `jsonb` dumping ground for model metadata; use columns for things users filter on.
- No runtime execution/evaluation/quantization conversion in the foundation.
- No Postgres enum types for volatile values; use CHECK constraints.

### 2.6 Portable manifest v2 and idempotent publication

Define this before building tables, because `archive_id` and `inventory_sha256` are shared between manifest and database.

**Logical manifest content (what `inventory_sha256` covers)**:

```json
{
  "manifest_version": 2,
  "archive_id": "uuid-generated-when-archive-is-created",
  "inventory_sha256": "hex",
  "created_at": "RFC3339 UTC",
  "source": {
    "provider": "huggingface",
    "repo": "owner/model",
    "revision": "40-hex",
    "license": "raw value or null",
    "gated": false
  },
  "files": [
    {
      "path": "model-Q4_K_M.gguf",
      "size": 123,
      "sha256": "64-hex",
      "git_sha1": "40-hex-or-null",
      "part_size": 1887436800,
      "part_count": 1,
      "parts_sha256": "64-hex",
      "parts": [{"idx": 0, "offset": 0, "size": 123, "sha256": "64-hex"}]
    }
  ],
  "parts": "above per-file parts are the portable part plan"
}
```

**Storage bindings (outside the logical hash)**:

```json
{
  "storage": {
    "kind": "telegram",
    "channel": -100...,
    "manifest_message_id": 123,
    "part_messages": {"path#idx": 456}
  }
}
```

- `inventory_sha256` = SHA-256 of canonical JSON of the logical content only, with sorted file paths and part indices, fixed key order, UTF-8, no insignificant whitespace (define `sort_keys`, separators, escaping in a spec fixture).
- `archive_id` is generated locally (UUIDv7) before manifest writing and is the same in shared `archives.id`; this works even if Supabase is down.
- If repair re-uploads parts, the logical archive (`archive_id`, `inventory_sha256`) stays the same, but the storage binding changes. Reissue a manifest with a monotonically increasing `binding_revision` and `supersedes_manifest_sha256`, and store the new manifest message. Do not overwrite the old one in the channel; the newest binding is discoverable by `archive_id` + `binding_revision`.
- v1 manifest import remains supported: detect `modelvault: 1`, validate path/hash/part structure, treat `channel` + `message_id` as a local binding for this device, assign an archive UUID during the next publication, and record it as legacy `manifest_version = 1`. Never post v1-shaped manifests from new code.
- Local manifest filenames should include `archive_id` (and not just first 8 hex of commit) to avoid collisions/overwrites.

**Idempotent shared writes**:

- `ensure_repository_revision(...)`: upsert repository by `(workspace_id, provider, repo_key)` and revision by `(workspace_id, repository_id, commit_sha)`; handles rename detection and alias insertion; returns canonical UUIDs. A retry returns the same IDs.
- `record_archive(archive_id, revision_id, inventory_sha256, manifest_version, inventory, ...)`: insert `archives` + all `archive_files` in one transaction. If `archive_id` exists with identical inventory, return success/no-op. If `archive_id` exists with a different payload, return conflict. Validate counts, hashes, total bytes, no duplicate `path_key`/`path`.
- `record_verification(client_run_id, archive_id, ...)`: idempotent by `(workspace_id, client_run_id)`; enforces state transitions and counts as above.
- `merge_models(source_id, target_id)`: owner-only; repoints repositories/variants/relationships/collection items/classifications as appropriate, sets source `state='merged'`, records activity. Never delete archives/files.
- Membership/device changes and `record_archive`/`record_verification` are RPCs; other curation writes can use table policies for editors. Do not create one RPC per table.
- Local outbox entry has its own UUID; publication retries never happen inside a foreground archive transaction.

---

### 2.7 Improved ER diagram

This shows the **shared Postgres schema**. `workspace_id` is present on every workspace-owned table; only top-level workspace edges are drawn to keep the diagram readable. `profiles` maps to Supabase `auth.users`. Local-only tables (`local outbox`, `transfer_jobs`, `runtime_profiles`, `storage_copies` with locations, `archive_parts` with message IDs) are intentionally not in this ER.

```mermaid
erDiagram
  WORKSPACES {
    uuid id PK
    text name
    timestamptz created_at
  }
  PROFILES {
    uuid user_id PK
    text display_name
    timestamptz created_at
  }
  WORKSPACE_MEMBERS {
    uuid workspace_id PK
    uuid user_id PK
    text role
    timestamptz joined_at
  }
  DEVICES {
    uuid id PK
    uuid workspace_id
    uuid user_id
    text label
    text platform
    timestamptz last_seen_at
    timestamptz revoked_at
  }
  MODELS {
    uuid id PK
    uuid workspace_id
    text name
    text developer
    text architecture
    bigint parameter_count
    int context_length
    text state
    uuid merged_into_model_id
    timestamptz created_at
  }
  REPOSITORIES {
    uuid id PK
    uuid workspace_id
    uuid model_id FK
    text provider
    text repo_id
    text repo_key
  }
  REPOSITORY_ALIASES {
    uuid workspace_id PK
    text provider PK
    text alias_key PK
    uuid repository_id FK
    text alias
  }
  REVISIONS {
    uuid id PK
    uuid workspace_id
    uuid repository_id FK
    char40 commit_sha
    text license_raw
    text license_spdx
    bool gated
  }
  REVISION_FILES {
    uuid id PK
    uuid workspace_id
    uuid revision_id FK
    text path
    text path_key
    bigint size_bytes
    char64 sha256
    char40 git_sha1
  }
  MODEL_VARIANTS {
    uuid id PK
    uuid workspace_id
    uuid model_id FK
    text label
    text format
    text quantization
    text evidence_kind
    uuid derived_from_variant_id FK
  }
  VARIANT_FILES {
    uuid workspace_id PK
    uuid variant_id PK
    uuid revision_file_id PK
    text role
  }
  MODEL_RELATIONSHIPS {
    uuid id PK
    uuid workspace_id
    uuid model_id FK
    uuid related_model_id FK
    text related_repo_id
    text relation
  }
  CLASSIFICATIONS {
    uuid id PK
    uuid workspace_id
    uuid model_id FK
    uuid assessed_revision_id FK
    text scheme
    int method_version
    text label
    timestamptz assessed_at
  }
  CLASSIFICATION_EVIDENCE {
    uuid id PK
    uuid workspace_id
    uuid classification_id FK
    text kind
    text quote
    uuid source_revision_id FK
    char64 content_sha256
  }
  COLLECTIONS {
    uuid id PK
    uuid workspace_id
    text name
    text slug
    uuid created_by
    timestamptz deleted_at
  }
  COLLECTION_ITEMS {
    uuid workspace_id PK
    uuid collection_id PK
    uuid model_id PK
    int position
    text note
  }
  ARCHIVES {
    uuid id PK
    uuid workspace_id
    uuid revision_id FK
    char64 inventory_sha256
    text state
    int file_count
    int part_count
    bigint total_bytes
    smallint manifest_version
    timestamptz last_verified_at
  }
  ARCHIVE_FILES {
    uuid id PK
    uuid workspace_id
    uuid archive_id FK
    uuid revision_file_id FK
    text path
    text path_key
    bigint size_bytes
    char64 sha256
    char40 git_sha1
    int part_count
    char64 parts_sha256
  }
  ARCHIVE_VERIFICATIONS {
    uuid id PK
    uuid workspace_id
    uuid archive_id FK
    uuid device_id FK
    uuid client_run_id
    text source_kind
    text result
    int checked_files
    int checked_parts
    bigint checked_bytes
    timestamptz recorded_at
  }
  ACTIVITY_EVENTS {
    bigint id PK
    uuid workspace_id
    uuid actor_user_id FK
    uuid device_id FK
    text kind
    jsonb payload
    timestamptz created_at
  }

  WORKSPACES ||--o{ WORKSPACE_MEMBERS : has
  PROFILES ||--o{ WORKSPACE_MEMBERS : joins
  PROFILES ||--o{ DEVICES : registers
  WORKSPACES ||--o{ DEVICES : scopes
  WORKSPACES ||--o{ MODELS : catalogues
  MODELS ||--o{ REPOSITORIES : "has source repo"
  REPOSITORIES ||--o{ REPOSITORY_ALIASES : "was named"
  REPOSITORIES ||--o{ REVISIONS : "has commit"
  REVISIONS ||--o{ REVISION_FILES : inventories
  MODELS ||--o{ MODEL_VARIANTS : "has representation"
  MODEL_VARIANTS ||--o{ VARIANT_FILES : bundles
  REVISION_FILES ||--o{ VARIANT_FILES : "file role"
  MODELS ||--o{ MODEL_RELATIONSHIPS : subject
  MODELS ||--o{ CLASSIFICATIONS : assessed
  REVISIONS |o--o{ CLASSIFICATIONS : "evidence at revision"
  CLASSIFICATIONS ||--o{ CLASSIFICATION_EVIDENCE : "supported by"
  REVISIONS |o--o{ CLASSIFICATION_EVIDENCE : "quoted from"
  WORKSPACES ||--o{ COLLECTIONS : curates
  COLLECTIONS ||--o{ COLLECTION_ITEMS : lists
  MODELS ||--o{ COLLECTION_ITEMS : included
  REVISIONS ||--o{ ARCHIVES : "snapshotted as"
  ARCHIVES ||--|{ ARCHIVE_FILES : freezes
  REVISION_FILES ||--o{ ARCHIVE_FILES : "selected from"
  ARCHIVES ||--o{ ARCHIVE_VERIFICATIONS : "read back by"
  DEVICES ||--o{ ARCHIVE_VERIFICATIONS : performs
  WORKSPACES ||--o{ ACTIVITY_EVENTS : records
  PROFILES |o--o{ ACTIVITY_EVENTS : actor
  DEVICES |o--o{ ACTIVITY_EVENTS : originates
```

Notes on the diagram:

- `MODEL_RELATIONSHIPS.related_model_id` is nullable and points back to `MODELS` conceptually; `related_repo_id` covers unarchived base models without a model row.
- `COLLECTION_ITEMS.position` is not unique; ordering is (`position`, `added_at`).
- `ARCHIVE_FILES` is the exact immutable inventory. `ARCHIVE_VERIFICATIONS` does not store per-part rows; `parts_sha256` plus counts tie it to the portable manifest part plan.
- `ACTIVITY_EVENTS` is append-only and sanitized; it is not the archive audit source of truth.

---

## 3. Prioritized improvements

Importance: **Critical** = needed before any shared production data; **High** = needed for a trusted v1; **Medium** = valuable soon after. Complexity: S/M/L. Risk = implementation risk if done casually. Phase labels refer to Section 4.

| Rank | Improvement | Why (user value) | Importance | Complexity | Risk | v1 / later |
|---:|---|---|---|---|---|---|
| 1 | **Keep local SQLite + Telegram as the system of record for all archive/verify/restore work. Use an outbox for best-effort Supabase publication.** | The archive promise survives Supabase outages, pauses, auth expiry, and project loss. Users can always store and restore. | Critical | M | Low | **v1 foundation** (Phase 1–3) |
| 2 | **Make archives immutable snapshots: `archives` per revision, `archive_files` exact inventory with counts, hashes, `inventory_sha256`; archiving more files creates another snapshot.** | Fixes silent inventory mutation and stale resume. Model detail can truthfully show which files were preserved. | Critical | M | Med | **v1 foundation** |
| 3 | **Manifest v2: local archive UUID, inventory hash, SHA-256 for all archived files, canonical deterministic JSON; storage bindings separate; v1 remains readable; repair reissues a superseding binding.** | Makes archives portable across two PCs without Supabase and without leaking Telegram IDs into the shared DB. Avoids corrupt/ambiguous recovery. | Critical | M | Med | **v1 foundation** |
| 4 | **Record full read-back verification runs with device, tool version, counts, and result; derive archive `verified` only from a passing full Telegram read-back RPC.** | One verified record can be trusted by both users. Stops stale `verified_at` or “manifest posted = verified” confusion. | Critical | M | Low | **v1 foundation** |
| 5 | **Canonical repository identity: provider repo key, aliases/renames, UUID IDs; idempotent `ensure_repository_revision`; explicit duplicate/merge flow for logical models.** | Prevents duplicate models from case differences, redirects, or two devices adding the same repo. Stable links survive repo renames. | Critical | M | Med | **v1 foundation** |
| 6 | **Workspace RLS baseline: `workspace_id` everywhere, composite FKs, non-recursive helper, `security_invoker` views, no anon grants, no service key in clients, invite-only accounts.** | Only the two intended users can read or change the catalogue; a public anon key cannot leak data. | Critical | M | Med | **v1 foundation** |
| 7 | **Hard privacy boundary: never put Telegram channel/message IDs, drive paths, private mirror names, local folders, tokens, or session data in shared tables; sanitize activity payloads.** | Shared DB compromise or accidental RLS mistake does not expose storage infrastructure or private locations. Keeps friend-visible data honest. | Critical | S | Low | **v1 foundation** |
| 8 | **Per-revision license/gated facts, `model_relationships` lineage, length caps and text-only rendering for all untrusted model/card content; store evidence quotes, not full cards.** | Accurate provenance per version; avoids stale license on logical model and reduces XSS/prompt-injection/abuse surface. | High | S | Low | **v1 foundation** |
| 9 | **Schema constraints and indexes: natural uniques, FK indexes, pagination indexes, `catalogue_summary` view, cursor pagination.** | Keeps website fast at two-user scale and prevents duplicate invitations/archive files/collection entries. Avoids later migration pain. | High | M | Low | **v1 foundation** |
| 10 | **Local DB migration runner with `user_version`, backup before upgrade, fixture from real v1.0 schema, plus shared SQL migration/export/restore drill.** | Existing installs upgrade without losing catalogue; recoverable checkpoints become real, not a promise. | High | M | Med | **v1 foundation** |
| 11 | **Classification as claims + evidence: scheme, method version, evidence level, separate evidence rows; split “no claim found” from “contradicted”; never say tested.** | Users can see why a model is labeled abliterated and distinguish documentation from a filename/tag claim. Stops the labeler becoming false authority. | High | M | Low | **v1 foundation** (minimal) |
| 12 | **Variants tied to files: format, quantization, evidence kind, file roles, shard grouping, optional derived-from variant.** | Powers useful format/quantization browsing and future storage estimates without pretending filename guesses are facts. | Medium | M | Med | **v1** minimal; parser later |
| 13 | **Collections: workspace-owned, unique model per collection, soft delete, simple ordering; no sharing links/permissions yet.** | Lets both users curate “best abliterated 7B” lists before archiving; simple enough to finish. | Medium | S | Low | **v1** |
| 14 | **Separate Discover (live HF, no persistence) from Catalogue (archived/saved only); publish a model only after deliberate save/import; model detail shows revisions, archives, hashes, license, evidence, archive health.** | Delivers the promised richer catalogue without becoming an HF mirror or implying unarchived models are safe. | High | M | Med | **v1 website** |
| 15 | **PC-aware website navigation: catalogue/collections work with PC disconnected; Transfers/Storage show device-scoped state or explain “connect a PC”; Settings separates workspace/account from local Telegram/connect controls.** | Avoids misleading states and keeps the static website useful on a phone without pretending it can move model bytes. | High | M | Low | **v1 website** |
| 16 | **Search/filter first pass: SQL filters and indexed pagination, no search service; add trigram/FTS only after measured need.** | Fast, simple browsing for hundreds of models; avoids adding infrastructure and query complexity that two users do not need. | Medium | S | Low | **v1 website**; FTS later |
| 17 | **Two-device convergence: shared channel manifests + catalogue outbox, natural-key idempotency, “adopt/import” flow, duplicate archive detection, explicit model merge; never sync local SQLite files or live jobs.** | Owner and friend can see and use each other’s archives without copying `.modelvault` or trusting stale job rows. | High | L | Med | **Later** (Phase 5); schema hooks in v1 |
| 18 | **Harden Connect-to-PC before adding Restore: device-bound paired keys or scoped tokens with expiry, exhaustive path allowlist, per-action local confirmation, destination chosen locally, no shell, no auto-exec.** | Restore is far more dangerous than archive/verify. Reusing today’s browser token/allowlist for restore would turn website compromise into arbitrary disk writes. | Critical for restore | L | High | **Later**; prerequisite gate |
| 19 | **Catalogue lifecycle and recovery UX: soft hide, merge redirects, append-only activity feed, JSON catalogue export, “last published to shared” status, duplicate-model review.** | Curation mistakes become recoverable; users understand when the shared copy is stale or a Supabase project was lost. | Medium | M | Med | **v1** soft delete/export; merge UI later |
| 20 | **Restore & Install UX: local app resolves Telegram manifests, verifies, reconstructs to a user-confirmed folder, and offers declarative runtime profiles/hints; never runs repo scripts, never auto-installs.** | Completes the future website promise without weakening the archive trust model or executing untrusted code. | High | L | High | **Later** (Phase 6) |

---

## 4. Critique of a phased implementation plan

### What not to do

A common but bad phasing for this request is:

1. Create 19 tables in a production Supabase project.
2. Build the website on top of them.
3. Add a Python “sync” client that writes local archive operations into Supabase during archive/verify.
4. Add PC-PC sync.
5. Add Restore through the existing Connect bridge.

That sequence freezes the schema before identity, manifest, and verification semantics are settled; couples archive reliability to a remote service; makes the website the product driver instead of the local archive; and reaches the highest-risk feature last with the weakest existing authorization model.

Also avoid dual-writing to SQLite and Supabase in the same operation. The local DB is authoritative; the shared side is a publishable projection.

### Preferred phasing and gates

These phases are sequential for design reasons, not because every phase needs a production deployment. No production Supabase project, production migration, `main` merge, release, or production Vercel deploy happens without explicit owner approval. Work remains on `feature/shared-catalogue-foundation` with test → diff review → secret scan → commit → push checkpoints.

| Phase | Scope | Exit gate |
|---|---|---|
| **0. Contracts, decisions, fixtures** (no remote services) | Write a short ADR/data dictionary: identity rules, canonical repo normalization, archive snapshot definition, status matrix, manifest v2 spec with canonical JSON fixture, RLS/tenancy model, threat model, privacy allowlist. Define `catalogue` eligibility and nav behavior. Use synthetic models/repos/files. | Owner approves the contract and explicit non-goals. Every later test can refer to fixture hashes and expected states. |
| **1. Local foundation** (branch; no Supabase code in archive path) | Add local migration runner/backup; local archive snapshot and verification run records; manifest v2 writer + deterministic hash; v1 manifest reader; compute SHA-256 for all archived files; local archive UUID; local outbox schema; path/case normalization tests; keep legacy numeric IDs. Update local web detail/history to read snapshots. | Full existing test suite passes (including baseline 416) plus upgrade fixture from v1.0 DB and v1 manifest import. Archive/verify/restore remain byte-for-byte identical; no network beyond existing fakes; no Supabase imports in core path; no regression in archive/restore memory or disk rules. Secret scan and diff review. |
| **2. Shared schema contract and RLS, against mock/local test DB** (no production project) | SQL migrations and a small fake/shared adapter interface. Tables/RPCs from Section 2, with constraints, indexes, composite FKs, helper functions, `security_invoker` view. Tests use synthetic IDs and a local/approved dev database only; if a hosted dev project is needed, obtain explicit owner approval first. | `anon` denied on every table/view; user A cannot read/write workspace B; cross-workspace FK attempts fail; RLS recursion test passes; archive/verification RPC state-machine tests pass; idempotent retries return same result; PostgREST row-limit/pagination tested. No production project or production migration. |
| **3. One-way publishing from one PC, feature-flagged/off by default** | Outbox publisher using existing outbox; `ensure_repository_revision`, `record_archive`, `record_verification` calls; retry/backoff, auth refresh, and “not published” status. No website reads required yet. | Simulated Supabase down/timeout/401/403/429/5xx never changes archive/verify/restore success. Re-publishing is idempotent. Payload is checked to contain no channel IDs, message IDs, paths, tokens, or card HTML. Publishing an archive after Telegram completion works; publishing after repair creates a new receipt without mutating archive identity. |
| **4. Website v1: authentication + read-only catalogue** | Self-hosted Supabase client or minimal REST/Auth integration under strict CSP; sign-in; workspace catalogue, collections, model detail, revision/archive history, archive health, variant/format filters, license/evidence display. Discover remains live HF search and does not insert rows. No restore and no model bytes. | Logged-out and non-member users see zero catalogue rows; publishable/anon key only; no service key in bundle; CSP tests; PC-disconnected browsing works; mobile/accessibility checks; pagination/query-plan checks; catalogue rows only from deliberate save/archive; no Supabase Storage buckets or Vercel proxy routes. Owner sign-off on UI. |
| **5. Curating together + two-device convergence** | Second PC registers as a device; publishes its archives/verifications; imports/adopts from shared channel manifests; duplicate-model/duplicate-archive review; merge RPC/UI; collection editing; device revoke. | Two simulated devices independently offline for the same repo converge to one repository/revision, two archive instances are detected as same inventory, and idempotent operations do not duplicate rows. Merge preserves references and archives. A revoked device cannot publish. Local restore still works with Supabase unreachable. |
| **6. Restore & Install via Connect-to-PC** | Only after Phase 5: device-bound/scoped pairing, per-action local confirmation, locally chosen destination, exhaustive bridge allowlist, declarative runtime profiles, no repo scripts/auto-exec. | Dedicated security review and threat model update. Website compromise cannot call restore silently. Restore from a second PC works using Telegram manifest retrieval + verification. Tests cover forged Origin/token, replay, wrong workspace user, cancelled confirmation, unsafe destination, missing copy, and fallback copy behavior. Explicit owner approval before release. |

**Production gate (applies before any production Supabase project/migration, `main` merge, or release):** logical export/restore of the shared catalogue into a fresh schema, migration rollback plan, backup of local `.modelvault` fixture not real credentials, secret scan, dependency/licence review, installer upgrade test, and owner’s explicit go-ahead. Default is no production Supabase project until then.

---

## 5. Subtle technical traps and contradictions in the current implementation

1. **Local numeric IDs are part of the public interface.** CLI commands, local web URLs (`#/model?id=1`), and README examples use integer IDs; manifest import assigns a new integer. Shared UUIDs must map to local IDs, not replace them. A model deep link on the website should use UUID; local UI can keep the number as an alias.

2. **`models` rows are channel-scoped revisions, not logical models.** `UNIQUE(repo, commit_id, channel)` means the same revision in another channel is another row, and `restore`/`verify` use `m["channel"]`. Shared archives must be channel-independent; channel belongs only in a storage binding.

3. **Incomplete resume can silently pick an older revision.** `cmd_archive` resumes the latest `status='incomplete'` row for `repo + channel` without comparing the current requested revision. Web archive passes an explicit commit; CLI plain repo links and `continue` do not. Any v2 resume must bind to `revision_id + inventory_sha256` and show the commit being resumed.

4. **File selection mutates an existing archive row.** Archiving a different selection for the same `(repo, commit, channel)` adds files to the same local model row. The manifest then represents the union. Treat new selections as a new archive snapshot; never infer archive identity from the local model row.

5. **Manifest v1 has no durable archive identity and embeds private infrastructure.** `channel` and `message_id` are Telegram-specific; message IDs are scoped to one channel. Copying or forwarding a manifest document to another channel makes it unusable. No local integer ID is in the manifest, so `import` must never assume ID preservation.

6. **Repair creates a new manifest with the same shape and local filename.** The old manifest remains in the channel, and neither document points to the other. Local `manifest_name()` uses repo + first 8 commit chars and can overwrite a prior local manifest; channel-side, “download the newest manifest” depends on message chronology. V2 needs `archive_id`, `inventory_sha256`, and a monotonic binding/supersedes pointer.

7. **`verified_at` is not cleared when verification marks an archive damaged.** `cmd_verify` updates only `status='damaged'`; a stale successful timestamp remains in the row. It is not currently displayed in the damaged UI branch, but it is available in `summaries()`/API responses and will leak into any naive shared publication. Use verification rows and RPC state transitions.

8. **Repository case and redirect handling is inconsistent.** `inspect_repo()` stores `info.id` (provider-canonical), while `find_model()` matches `repo` exactly and `marks`/`saved` sets compare exact strings. Typing different case or using an old alias can miss an existing archive/mark. HF redirects/renames are only logged as a check detail, not persisted. Normalize provider keys, store aliases, and compare through the canonical repository record.

9. **Python and JavaScript repo validation disagree on Unicode.** `parse_link()` uses Python `\w` (Unicode by default); `web/app.js`/`search.js` regexes use JavaScript `\w` and `[A-Za-z0-9_]`. The CLI can accept names the website rejects. Freeze one ASCII-compatible rule for provider repo IDs, or explicitly normalize both sides with shared fixtures.

10. **Windows path collisions and PostgreSQL text uniqueness are different.** `safe_targets()` checks `casefold()` collisions only among chosen files at archive time; `safe_targets` on restore and import are not equivalent. NTFS also treats trailing dots/spaces and reserved names specially, and Unicode normalization can create collisions. `path_key` uniqueness must apply to `archive_files` (selected/restorable subset), not all `revision_files`; otherwise a revision containing a single unsafe unused file could never be catalogued.

11. **`cmd_import` trusts its input too much.** Beyond the `modelvault == 1` check, it inserts whatever paths/hashes/part layouts are present, then relies on restore-time `safe_targets()` and verification to fail. It also does not validate that the manifest’s channel is accessible or that parts cover each file exactly once with consistent offsets/sizes. New readers must validate schema and treat manifests as untrusted files.

12. **Small-file SHA-256 is missing from v1 manifests even after archiving.** `inspect_repo()` only has SHA-256 for LFS files; `git_sha1` is stored for the rest. `FileHash` computes SHA-256 during upload but never writes it back. New archive snapshots should compute and store SHA-256 for every archived file (streaming); legacy v1 imports must preserve the “SHA-256 unknown, git SHA-1 only” distinction rather than inventing a value.

13. **The Connect allowlist is narrower in documentation than in routing.** `SiteHandler.act()` restricts `/api/jobs` actions, but `/api/setup` falls through to the base handler and can launch the local setup page; `/api/disconnect` and `/api/job/stop` are explicitly allowed. No secret is returned to the site, but this proves `ACTIONS` alone is not an exhaustive security boundary. Future restore must not be implemented by adding one tuple entry; use a single explicit route+action allowlist with per-action authorization.

14. **Website pairing is per browser, not per catalogue user.** `web/app.js` stores the Connect token in `localStorage` (`"code"`); `mv_connect` stores hashed fingerprints up to 10. Adding Supabase auth does not bind this token to the signed-in user or workspace. On a shared PC/browser, a second signed-in user inherits the pairing. For restore/PC-PC operations, bind pairing to a device key and workspace user, and allow revocation per device.

15. **Static-site CSP and no-build setup limit how Supabase is added.** Current `vercel.json` allows scripts only from self and connections only to `http://127.0.0.1:8391` and `https://huggingface.co`. A CDN copy of `supabase-js` will be blocked; adding the Supabase URL to `connect-src` is required. Self-hosting the library means updating `mv_web.FILES` (hard-coded five files), CSP tests, and the installer’s extension list (`app_files()` only copies `.html/.js/.css/.svg` from `web/`; new JSON/config files would not ship).

16. **Local DB has no migration framework.** `open_db()` runs `CREATE TABLE IF NOT EXISTS` every time. Adding columns/tables/backfills needs a real migration runner (`PRAGMA user_version`), a pre-migration backup, and tests against a v1.0 database. Relying on `IF NOT EXISTS` will silently leave old installs without new columns.

17. **Installer upgrades and packaging can silently drop new code.** `installer/modelvault.iss` deletes `{app}\app` and `{app}\python` on upgrade while keeping `%USERPROFILE%\.modelvault`; `build.py` copies `modelvault.py` plus every `mv_*.py` and selected web files. Any new top-level module not named `mv_*.py` or added package not mirrored in `installer/packages.txt` will not ship. `VERSION` is still `"1.0.0"` in `build.py`; release versioning/upgrade smoke test belongs in the production gate.

18. **Offline behavior differs by surface and must be deliberate.** Today `Find models` works with no PC and no login; the vault page requires the local helper; the public site is static. Shared catalogue reads will require both internet and Supabase auth, while archive/restore still require Telegram and a connected PC. Define which navigation items work signed-out, signed-in but PC-disconnected, and offline; do not let a Supabase session failure hide local “Connect to PC” recovery or turn Discover into a login wall accidentally.

19. **Per-user copies and Telegram identity are not interchangeable.** Both users share the private Telegram channel via separate logins, so Telegram message locations can work for both after a manifest is read from the channel. `mirror` copies are private Hugging Face repos under one user’s account and are not usable by the other user. The shared catalogue must not aggregate “mirror ready” as a workspace-wide guarantee.

20. **Free-tier availability and catalogue loss need an explicit recovery story.** Supabase may pause/rate-limit, and free backups are limited. Local SQLite plus Telegram manifests recover archives without Supabase, but curated metadata (collections, classifications, model merges) exists only in Supabase unless exported. Provide a logical catalogue JSON export and document that a lost Supabase project is rebuilt by republishing local archives and re-importing curation; canonical UUIDs from the lost project become historical aliases, not permanent guarantees.
