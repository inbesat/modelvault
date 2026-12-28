# ModelVault shared-catalogue foundation

This directory is the Phase 0 contract for extending ModelVault with a shared,
eventually consistent catalogue. It is written for the existing v1.0.0 application,
not for a rewrite. Local SQLite and the owner's private Telegram channel remain the
archive system of record. Supabase, when it is added later, is a replaceable
projection of sanitized catalogue metadata.

## Status and scope

- **Phase 0 (historical contract):** design documents and the preserved
  independent DeepSeek review. No remote services are created or contacted.
- **Phase 1 (implemented local foundation):** local-first SQLite migration,
  immutable archive snapshots, manifest v2 writer and v1/v2 readers, file-level
  SHA-256, verification run records, and the local synchronization outbox.
  Archive, verify, and restore keep working against local SQLite + Telegram
  without any Supabase code in their path.
- **Milestone D (local/test-only checkpoint, runtime-verified):** versioned
  shared-catalogue PostgreSQL/Supabase schema, workspace RLS and protected RPCs,
  read queries, static contract tests and a local PostgreSQL RLS harness. No
  hosted Supabase project has been contacted or configured. The runtime
  PostgreSQL/RLS suite passed on a disposable PostgreSQL 17.12 database at test
  commit `ad8352f4b678a192306e46598476fd26918b4444`: `rls_tests.sql` exited 0 and
  reached `rls_tests.sql completed successfully (transaction rolled back)`, the
  opt-in PostgreSQL pytest reported `1 passed, 18 deselected`, static schema
  tests reported `18 passed, 1 skipped`, and the complete Python suite reported
  `627 passed, 1 skipped` (see
  [`SHARED_CATALOGUE_FOUNDATION.md`](SHARED_CATALOGUE_FOUNDATION.md) and
  [`ANTIGRAVITY_REVIEW.md`](../ANTIGRAVITY_REVIEW.md)).
- **Milestone E0 (current, documentation-only, owner-approved):** final
  synchronization contract covering authority/ownership, one active workspace
  per local vault, Supabase Auth with manually provisioned accounts, credential
  protection, device lifecycle, workspace-level pause behavior, retry/conflict/
  recovery, the E2 table-by-table change-capture matrix, schema versioning, and
  cursor-expiry recovery using `min_retained_seq` with no private-beta pruning.
  No synchronization code, auth flow, change capture, publisher, or hosted
  configuration is implemented in E0; synchronization remains disabled by
  default.
- **Not approved yet:** a hosted Supabase project or credentials, production
  migrations, synchronization enablement, website authentication/catalogue UI
  (reserved for Milestone F), installer publishing, release creation, restore
  through the Connect bridge, merging to `main`, or any work on the owner's real
  archive. Development trials use
  `MODELVAULT_HOME=%TEMP%\modelvault-catalogue-dev`.

The owner-approved architecture is recorded in
[`DECISIONS.md`](DECISIONS.md) and finalized for synchronization in
[`SYNC_CONTRACT.md`](SYNC_CONTRACT.md). The complete independent review,
including its 20 prioritized recommendations and rejected alternatives, is
preserved verbatim in
[`../DEEPSEEK_CATALOGUE_REVIEW.md`](../DEEPSEEK_CATALOGUE_REVIEW.md).

## Documents

| Document | Contract |
|---|---|
| [`SCHEMA.md`](SCHEMA.md) | Final shared PostgreSQL schema/data dictionary, ERD, constraints, RLS, and local-to-shared mapping |
| [`MANIFEST_V2.md`](MANIFEST_V2.md) | Portable manifest v2 format, canonical JSON and hashes, storage bindings, v1 reader compatibility |
| [`SQLITE_MIGRATIONS.md`](SQLITE_MIGRATIONS.md) | Versioned local migration runner, pre-migration backups, v1 fixture upgrade, additive schema |
| [`STATUS_AND_VERIFICATION.md`](STATUS_AND_VERIFICATION.md) | Separate health dimensions, archive states, and append-only verification evidence |
| [`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md) | What may and may never enter the shared database, outbox, remote cache, or activity payloads |
| [`SYNC_OUTBOX.md`](SYNC_OUTBOX.md) | Local outbox, idempotent publication, retries, conflicts, and offline behavior |
| [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) | Final Milestone E0 synchronization contract: authority, auth/device lifecycle, retries/conflicts/recovery, change feed, and E2 capture matrix |
| [`SHARED_CATALOGUE_FOUNDATION.md`](SHARED_CATALOGUE_FOUNDATION.md) | Milestone D local/test-only implementation: shared schema, RLS/RPCs, privacy boundary, and local PostgreSQL test instructions |
| [`DECISIONS.md`](DECISIONS.md) | Adopted decisions (including Milestone E0 lock-ins), non-goals, and rejected alternatives |

## Load-bearing principles

1. **Local truth first.** Archive, verify, and restore read and write local SQLite
   and Telegram (or another locally known copy). A shared-catalogue outage can delay
   publication, never an archive operation.
2. **Archive means immutable snapshot.** An archive is a fixed source revision plus
   an exact selected file/part inventory. Selecting different files creates a new
   archive snapshot; it never mutates an old one.
3. **Local numbers stay, UUIDs are added.** Existing integer model numbers remain
   the CLI and local-page interface. New archive UUIDs, shared UUIDs, and
   verification run UUIDs are separate identifiers embedded in v2 manifests.
4. **Evidence, not labels.** "Verified" requires a recorded full Telegram read-back
   whose file, part, and byte counts and checksums all match the inventory.
   Network errors are recorded as errors and never turn an archive into "damaged".
5. **Private locators stay private.** Telegram channel/message IDs, drive paths,
   private mirror names, local folders, tokens, sessions, and model bytes never
   enter the shared database.
6. **Small additive changes.** Existing tables keep their column shapes and
   existing commands keep their current behavior unless a documented immutable
   snapshot rule requires a new record. New features live in small `mv_*.py`
   modules beside `modelvault.py`.
