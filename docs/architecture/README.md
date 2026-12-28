# ModelVault shared-catalogue foundation

This directory is the Phase 0 contract for extending ModelVault with a shared,
eventually consistent catalogue. It is written for the existing v1.0.0 application,
not for a rewrite. Local SQLite and the owner's private Telegram channel remain the
archive system of record. Supabase, when it is added later, is a replaceable
projection of sanitized catalogue metadata.

## Status and scope

- **Phase 0 (this contract):** design documents and the preserved independent
  DeepSeek review. No remote services are created or contacted.
- **Phase 1 (next):** local-first SQLite migration, immutable archive snapshots,
  manifest v2 writer and v1/v2 readers, file-level SHA-256, verification run
  records, and the local synchronization outbox. Archive, verify, and restore keep
  working against local SQLite + Telegram without any Supabase code in their path.
- **Milestone D (local/test-only checkpoint):** versioned shared-catalogue
  PostgreSQL/Supabase schema, workspace RLS and protected RPCs, read queries,
  static contract tests and a local PostgreSQL RLS harness. No hosted Supabase
  project has been contacted or configured. Runtime PostgreSQL/RLS integration
  tests were not executed in the implementation environment, so live runtime
  behavior remains unverified until run against a disposable local database (see
  [`SHARED_CATALOGUE_FOUNDATION.md`](SHARED_CATALOGUE_FOUNDATION.md)).
- **Not approved yet:** a hosted Supabase project or credentials, production
  migrations, website changes, installer publishing, release creation, restore
  through the Connect bridge, merging to `main`, or any work on the owner's real
  archive. Development trials use `MODELVAULT_HOME=%TEMP%\modelvault-catalogue-dev`.

The owner-approved architecture is recorded in
[`DECISIONS.md`](DECISIONS.md). The complete independent review, including its 20
prioritized recommendations and rejected alternatives, is preserved verbatim in
[`../DEEPSEEK_CATALOGUE_REVIEW.md`](../DEEPSEEK_CATALOGUE_REVIEW.md).

## Documents

| Document | Contract |
|---|---|
| [`SCHEMA.md`](SCHEMA.md) | Final shared PostgreSQL schema/data dictionary, ERD, constraints, RLS, and local-to-shared mapping |
| [`MANIFEST_V2.md`](MANIFEST_V2.md) | Portable manifest v2 format, canonical JSON and hashes, storage bindings, v1 reader compatibility |
| [`SQLITE_MIGRATIONS.md`](SQLITE_MIGRATIONS.md) | Versioned local migration runner, pre-migration backups, v1 fixture upgrade, additive schema |
| [`STATUS_AND_VERIFICATION.md`](STATUS_AND_VERIFICATION.md) | Separate health dimensions, archive states, and append-only verification evidence |
| [`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md) | What may and may never enter the shared database, outbox, or activity payloads |
| [`SYNC_OUTBOX.md`](SYNC_OUTBOX.md) | Local outbox, idempotent publication, retries, conflicts, and offline behavior |
| [`SHARED_CATALOGUE_FOUNDATION.md`](SHARED_CATALOGUE_FOUNDATION.md) | Milestone D local/test-only implementation: shared schema, RLS/RPCs, privacy boundary, and local PostgreSQL test instructions |
| [`DECISIONS.md`](DECISIONS.md) | Adopted decisions, non-goals, and rejected alternatives |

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
