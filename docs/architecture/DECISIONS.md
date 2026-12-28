# Architecture decisions

Status: accepted for Phase 0/1 and Milestone E0 (28 December 2026). These
decisions adopt the owner's 27 December 2026 approval, the independent DeepSeek
review, and the owner's 28 December 2026 Milestone E0 contract approval. Where
this document adds a detail (for example the local repair outbox operation or
the Milestone E0 lock-ins below), it is a contract clarification, not a change
of direction.

## Adopted decisions

### D1. Local SQLite + Telegram are the archive system of record

All archive, verify, copy, and restore operations use local SQLite and the
private Telegram channel (or a locally known drive/mirror copy). The shared
catalogue is an eventually consistent projection. Publication runs only from a
local outbox after local work commits; Supabase failure, pause, rate limiting,
or auth expiry must never block archiving, verification, or restoration.

### D2. Archives are immutable snapshots

Each completed archive has a locally generated UUID (`archive_id`), a fixed source
provider/repository/revision, a frozen selected file inventory, file sizes and
hashes, part plan, `inventory_sha256`, and a manifest binding revision. Adding or
changing files for the same repository revision creates a new archive snapshot
(and a new local numeric model row), never a silent mutation of the old one.
Incomplete drafts are local-only and may be completed/resumed; once stored, the
logical inventory is immutable. Starting an archive writes an `incomplete` draft
snapshot with its archive UUID; completion upgrades legacy drafts by computing
real missing file SHA-256 values honestly from uploaded/Telegram bytes (or the
empty-string hash for an empty file) and fails clearly rather than fabricating a
value. Repair re-uploads binding parts under the same logical archive and issues
a new manifest binding revision.

### D3. Preserve local integer IDs and v1 CLI behavior

The existing `models.id` integer remains the CLI/local-page handle and keeps its
meaning as one local archive instance. Archive UUIDs and shared UUIDs are separate
identities. Existing columns and column order in `models`, `files`, `parts`,
`events`, `copies`, and `marks` are preserved so existing tools and tests that
insert or select those rows keep working. Existing v1 manifest import remains
supported; v2 manifests add the durable identity.

### D4. Manifest v2 separates portable inventory from private storage bindings

The logical manifest content is portable, canonicalized, and covered by
`inventory_sha256`. Telegram channel and message IDs live only in a separate
`storage` binding and in local SQLite. A v2 manifest includes an archive UUID, a
per-file SHA-256 for every newly archived file, per-file part-plan digest, and a
monotonic `binding_revision` with `supersedes_manifest_sha256` for reissues.
Generated manifests keep a top-level `repo` compatibility alias equal to
`source.repo`; it is excluded from both `inventory_sha256` and `manifest_sha256`
and is never shared. Legacy v1 snapshots keep `inventory_sha256=NULL`. Details are
in [`MANIFEST_V2.md`](MANIFEST_V2.md).

### D5. Verification is append-only evidence

`verification_runs` (local) and `archive_verifications` (shared) record each
verification attempt with device/run IDs, tool version, result, checked file/part
counts, and checked bytes. Only a passed full Telegram read-back with exact archive
counts may set `verified`. A hash/length/missing-message failure records `failed`
and marks the archive `damaged`; a network/authentication/API error records
`error` and leaves archive state unchanged. `verified_at`/`last_verified_at` is a
cache of the latest passing full run, not the evidence. A successful repair sets
`stored` and clears the verification cache until a new full verification passes.

### D6. Three identity layers

Logical `models` have stable UUIDs independent of Hugging Face names.
`repositories` are provider source locations with canonical keys and rename
aliases. `revisions` are immutable commits. An archive belongs to one revision.
A local `local_model_shared_map` maps legacy numeric model rows to future shared
UUIDs; it never replaces the numeric IDs.

### D7. Explicit model/revision/variant/file/relationship schema

Files belong to revisions (`revision_files`), not directly to logical models.
Variants reference revision files with a role. Relationships (`base_model`,
`finetune`, `adapter`, `merge`, `same_as`) can point at a catalogued model or an
external repository string. A revision owns its own license and gated status.
Merges/soft hides preserve archives and redirect references instead of deleting
data.

### D8. Classification is a claim with evidence

Classification rows carry a scheme, algorithm/method version, assessed revision,
and a label valid for that scheme. Evidence rows store capped quotes and their
kind/source rather than full model cards or untrusted HTML. "Not mentioned",
"unclear", "claimed", "documented", and "contradicted" remain distinct. No
classification row may claim a model was runtime-tested until a real test exists.

### D9. Workspace-scoped shared schema with real RLS

Every workspace-owned table carries `workspace_id`; parent tables expose
`UNIQUE (workspace_id, id)` and children use composite foreign keys. RLS uses one
non-recursive `SECURITY DEFINER` membership helper with a fixed search path.
Views are created with `security_invoker = true`. `anon` receives no table or
view privileges; `service_role` secrets never enter the website, desktop bundle,
outbox, or shared catalogue. Writes that enforce cross-row/state rules go through
explicit RPCs.

### D10. Local migration framework with backups

`open_db()` applies numbered, transactional migrations tracked by
`PRAGMA user_version` and `schema_migrations`, after backing up an existing
pre-migration database. Migration 1 keeps existing table shapes, relaxes the
`models` uniqueness constraint to permit multiple snapshots for one revision, and
adds snapshots, storage bindings, verification runs, local identity mapping, and
the sync outbox. Existing v1 rows are backfilled as legacy v1 snapshots without
fabricating missing hashes. Details are in [`SQLITE_MIGRATIONS.md`](SQLITE_MIGRATIONS.md).

### D11. Local synchronization outbox

Local state changes that need sharing write a sanitized, idempotent outbox row in
the same local transaction. No network publisher runs in Phase 1. Future
publishers claim pending rows, retry with backoff, use server idempotency keys, and
surface "not yet published" without affecting the archive. Payloads follow the
privacy allowlist by construction. Details are in [`SYNC_OUTBOX.md`](SYNC_OUTBOX.md),
and the finalized publisher, authentication, workspace, retry and pause contract
is in [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md).

### D12. Separate health dimensions

Catalogue state (active/hidden/merged), archive health (stored/verified/damaged
plus local-only incomplete), source availability (live/changed/gone/unknown),
copy health (drive/mirror), transfer progress, and verification results are
separate facts. Source availability never changes archive health; private drive
or mirror copies are device-local in v1 and are not presented as usable by another
workspace member.

## Milestone E0 locked synchronization decisions (28 December 2026)

These owner-approved lock-ins are detailed and made normative in
[`SYNC_CONTRACT.md`](SYNC_CONTRACT.md); they preserve all earlier decisions above.

1. **One active workspace per local vault.** A `vault.db` binds to at most one
   `(workspace_id, user_id, device_id)` at a time; no concurrent multi-workspace
   sync, cursor, or cache exists.
2. **Supabase Auth with manually provisioned accounts; public signup disabled.**
   The owner/admin creates accounts out of band; no self-service registration or
   anonymous access exists.
3. **Credential protection.** Refresh tokens are protected with DPAPI
   `CurrentUser` on Windows and native secure credential stores on other
   supported platforms; access tokens remain memory-only.
4. **Legacy v1 archives are excluded from automatic publication.** Migration and
   v1 import never auto-publish legacy snapshots; existing legacy outbox rows are
   held as `legacy_v1_excluded`.
5. **Authentication, membership, and device-revocation failures pause
   synchronization at workspace level.** Push and pull both stop, pending rows
   stay bound and intact, and no row is marked dead or reassigned.
6. **Offline shared-catalogue editing is deferred.** The remote cache is
   read-only derived state; there is no offline shared-curation write queue.
7. **No change-feed pruning during private beta.** Cursor-expiry recovery is
   nevertheless designed and tested around `min_retained_seq`; cursor-expired or
   cursor-ahead states trigger a fresh bootstrap snapshot, never a silent skip or
   clamp.
8. **Change-feed payloads must be schema-versioned.** The feed envelope and each
   entity payload carry explicit integer schema versions stored at capture time;
   unsupported versions stop application and require an app update.
9. **Existing offline outbox records are never silently assigned to a newly
   selected workspace.** They remain unbound and require explicit review and
   approval before ownership is stamped.
10. **Account switching and workspace reconnection never silently reassign
    pending records.** Historical outbox rows keep their original
    workspace/user/device ownership and are only eligible again under that same
    binding triple.
11. **Remote catalogue data remains in a separate, replaceable local cache.**
    `remote_cache.db` (or documented equivalent) holds derived shared rows only;
    deleting or rebuilding it loses no local archive, outbox, or mapping facts.
12. **Synchronization remains disabled by default until explicitly enabled and
    approved.** Sign-in, workspace selection, migration, or import never enables
    push or pull by itself.
13. **Public website authentication and catalogue UI remain in Milestone F.**
    Existing Connect browser pairing is not workspace authentication and is not
    reused as such.

The six E0 documentation refinements (authority and ownership model;
authentication, device lifecycle, retry/conflict/recovery rules; complete
table-by-table E2 change-capture matrix; change-feed payload schema versioning;
cursor-expiry recovery via `min_retained_seq`; and no private-beta pruning) are
incorporated in [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md).

## Rejected alternatives

| Rejected alternative | Why rejected |
|---|---|
| Dual-write directly to Supabase during archive/verify, or require Supabase for restore | Makes a free hosted service part of the archive reliability path; a paused/rate-limited/unreachable project would block the core promise. Outbox projection preserves local-first behavior. |
| Replace local integer IDs with UUIDs | Breaks CLI examples, existing local-page URLs/bookmarks, scripts, manifests, and tests. Integer IDs are part of the local interface; UUIDs are added alongside. |
| Keep archives mutable or let a model row's file selection grow forever | Old manifests, restore behavior, and shared verification evidence would silently disagree about what was archived. Different selections become distinct snapshots. |
| Copy the v1 `parts` table into the shared database | Leaks Telegram message IDs/channel bindings and creates huge tables for no shared query benefit. Shared stores `part_count`/`parts_sha256`; portable manifest/local SQLite own the detailed part plan. |
| Share raw `storage_copies`, `transfer_jobs`, or `runtime_profiles` | Copy locations (drive paths/private mirror names), live job progress, and runtime settings are device/account-specific. Sharing them gives stale jobs, false copy guarantees, and privacy leakage. |
| Treat manifest upload or import as verification | Uploading a file or importing metadata proves neither stored bytes nor read-back integrity. Only a recorded full read-back with matching counts and hashes may mark verified. |
| Mark archives damaged on network/auth/API errors | A temporary outage is not corruption. Errors are recorded as `error`, state is unchanged, and retry/verify later. |
| Use a single mutable `status` field for everything | Source availability, archive health, copy readiness, and transfer state change independently; one field produces contradictory states and stale remarks. |
| Recursive or JWT-metadata-based RLS | Recursive membership policies can fail or loop, and JWT metadata can go stale. A fixed-search-path `SECURITY DEFINER` helper plus composite FKs is auditable and testable. |
| Plain views over RLS tables | PostgreSQL 15+ views may run with owner privileges unless `security_invoker = true`; views will be created explicitly with it and tested as real authenticated users. |
| Allow `anon` table privileges and rely only on RLS | The publishable/anon key is public by design. `anon` gets no table/view grants; RLS is still enabled and tested for authenticated users. |
| Put the Supabase service key or a CDN `supabase-js` in the static site | Service keys bypass RLS and must never ship to clients. Current CSP allows only self-hosted scripts; any future client must be self-hosted/updated deliberately. |
| Freeze detail tables, search services, or a `jsonb` metadata dump | Unneeded scale engineering for a two-user workspace. Use columns, CHECK constraints, a `security_invoker` summary view, cursor pagination, and only add FTS/triggers when measured. |
| Store driver scripts, command lines, or arbitrary runtime profiles | Model metadata is untrusted; executing repo scripts or arbitrary commands is outside ModelVault's safety model. Future install hints must be declarative enums only. |
| Store full model cards or raw exception dumps | Cards are untrusted and large; exceptions can leak paths/tokens. Store capped text evidence and sanitized summaries, rendered as text only. |
| Automatically create catalogue rows from Discover/HF search | Discover is a live HF search surface. Catalogue entries must come from deliberate archive/save/import actions. |
| Per-model ACLs, teams, invitations, public share links, realtime, queues | Premature for two users. A workspace with owner/editor/viewer roles and owner-managed membership is sufficient for the foundation. |
| Use Supabase Realtime or DB queues for publication | Makes the local archive depend on connectivity and adds moving parts; a local outbox with retries is simpler and offline-correct. |
| Add restore to the existing Connect action tuple | The current browser token/Origin pairing is not user/workspace/device-bound and would permit arbitrary local writes if granted restore. Restore requires the separate Phase 6 hardening; it is not part of this foundation. |
| Sync local SQLite files between computers | Telegram login sessions cannot be shared and live jobs/part offsets conflict. Devices exchange archives through Telegram manifests and the sanitized shared catalogue. |
| Publish v2 inventory hash over pretty-printed JSON or include storage bindings | Whitespace, locale, or private locators would change archive identity across clients and leak storage IDs into shared metadata. Hash only canonical logical content. |
| Treat a failed v1 manifest import as an idempotent no-op | Legacy v1 lacks a durable archive UUID; duplicate detection remains the legacy rejection path. V2 uses `archive_id` for conflict-aware idempotency. |

## Non-goals for Phase 0 and Phase 1

- No hosted Supabase project, credentials, migrations, RLS deployment, or network
  calls to Supabase.
- No production website change, public signup, auth UI, or CSP change.
- No installer publishing, release creation, merging to `main`, or production
  deployment.
- No restore through the Connect bridge and no change to the website action
  allowlist.
- No work on real `.modelvault` data, real Telegram accounts/channels, real model
  downloads/uploads, or archive #1 (which stays STORED, not VERIFIED, untouched).
