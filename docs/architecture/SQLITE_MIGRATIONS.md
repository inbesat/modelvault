# Local SQLite migration design

Status: contract for Phase 1. The existing v1.0.0 database is the starting point;
old installations must upgrade without losing or silently changing catalogue
rows. Existing table columns and column order are preserved because the CLI, local
web page, tests, and user scripts address them directly.

## 1. Versioning and runner

`open_db()` in `modelvault.py` delegates schema upgrades to a small migration
runner in the new `mv_catalogue.py` module (a new top-level module must use the
`mv_*.py` name so the installer includes it). The runner uses:

- `PRAGMA user_version` as the fast schema version read by SQLite.
- `schema_migrations(version INTEGER PRIMARY KEY, name TEXT NOT NULL,
  applied_at TEXT NOT NULL)` as the readable migration log.
- An ordered list of migrations. Migration 1 is the initial catalogue foundation;
  future migrations are append-only and never edited after release.

Procedure for every `open_db()`:

1. Create `$MODELVAULT_HOME`; detect whether `vault.db` already exists and has
   user tables.
2. Connect with `sqlite3`, set `row_factory`, enable `PRAGMA foreign_keys = ON`.
3. Read `PRAGMA user_version`.
   - If it is greater than the app's latest known migration, raise a clear
     `VaultError` rather than opening a newer catalogue with older code.
   - If it is already the latest, return the connection (only normal pragmas and
     the compatibility schema check run).
4. If an existing non-empty database needs upgrading, create a backup **before
   changing any schema**:
   `$MODELVAULT_HOME/backups/vault-v<old>-<YYYYMMDDTHHMMSSZ>.db`. Use SQLite's
   online backup API, close the backup, and
   verify the backup is a readable SQLite database with `PRAGMA quick_check`.
   If backup fails, abort the upgrade and leave the original database untouched.
   A brand-new empty database does not need a backup.
5. For each pending migration, in order:
   - Disable foreign-key enforcement for the DDL transaction where a table
     rebuild is required (`PRAGMA foreign_keys = OFF` must happen outside a
     transaction).
   - `BEGIN IMMEDIATE`; run the migration's DDL/backfill using the same
     connection; set `PRAGMA user_version = N`; insert into
     `schema_migrations`; `COMMIT`.
   - On any error, roll back the migration and return the error as
     `VaultError`/SQLite error; the old schema version remains current and the
     backup is still available.
   - After commit, enable `PRAGMA foreign_keys = ON` and run
     `PRAGMA foreign_key_check`; a non-empty result is a hard failure.
6. Return a working connection with foreign keys enabled and the latest schema.

The compatibility `SCHEMA` constant remains the v1 table definition used for
fresh database bootstrap; migration 1 then applies the v1-to-foundation changes
(or, equivalently, the runner creates the same final shape directly for a fresh
database). Migration tests assert both paths produce the same final schema.

## 2. Existing v1 baseline and one deliberate rebuild

V1.0.0 tables:

```sql
models(id INTEGER PRIMARY KEY, repo TEXT NOT NULL, commit_id TEXT NOT NULL,
       license TEXT, channel INTEGER NOT NULL, created TEXT NOT NULL,
       status TEXT NOT NULL, verified_at TEXT, manifest_message INTEGER,
       UNIQUE(repo, commit_id, channel));
files(id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES models(id),
      path TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT, git_sha1 TEXT,
      part_size INTEGER NOT NULL, UNIQUE(model_id, path));
parts(file_id INTEGER NOT NULL REFERENCES files(id), idx INTEGER NOT NULL,
      offset INTEGER NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
      message_id INTEGER NOT NULL, PRIMARY KEY(file_id, idx));
events(id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES models(id),
       at TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);
copies(id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES models(id),
       kind TEXT NOT NULL, location TEXT NOT NULL, commit_id TEXT NOT NULL,
       status TEXT NOT NULL, created TEXT NOT NULL,
       UNIQUE(model_id, kind, location));
marks(repo TEXT PRIMARY KEY, at TEXT NOT NULL);
```

Migration 1 rebuilds `models` **without** `UNIQUE(repo, commit_id, channel)`,
keeping exactly the same nine columns in the same order. This allows different
immutable archive snapshots of the same repository revision/channel to coexist as
separate local numeric rows (for example archiving a different file selection
later). It is the only rebuild of an existing table.

SQLite rebuild sequence used by migration 1 (inside foreign keys off/transaction):

1. `CREATE TABLE models_new (...)` with the identical nine columns but no unique
   constraint.
2. `INSERT INTO models_new SELECT id, repo, commit_id, license, channel, created,
   status, verified_at, manifest_message FROM models;`
3. `DROP TABLE models;`
4. `ALTER TABLE models_new RENAME TO models;`
5. Create lookup index `models_repo_channel_status` on
   `models(repo, channel, status)` and `models_repo` on `models(repo)`.
6. Run `PRAGMA foreign_key_check` after re-enabling foreign keys.

Rows keep their integer IDs (including gaps); `sqlite_sequence` is not needed
because `INTEGER PRIMARY KEY` is not `AUTOINCREMENT`. Destruction of any old
index/constraint does not touch `files`, `parts`, `events`, `copies`, or `marks`
rows: their foreign keys reference the table name `models`, which remains the same
after the rebuild. App-level duplicate checks (instead of the old unique index)
are added for archive/dedupe and v1 import behavior; see Sections 4 and
[`MANIFEST_V2.md`](MANIFEST_V2.md).

## 3. New local tables (migration 1)

All new tables are additive. `TEXT` timestamps use the app's UTC ISO format.
`archive_id`/run IDs are lowercase UUID strings.

### `schema_migrations`
`version INTEGER PRIMARY KEY`, `name TEXT NOT NULL`, `applied_at TEXT NOT NULL`.

### `local_identity`
`key TEXT PRIMARY KEY`, `value TEXT NOT NULL`, `created_at TEXT NOT NULL`.
Migration 1 inserts `('device_id', <uuid4>, now)` with `INSERT OR IGNORE`; later
settings can be stored under other keys. Used as `device_id` for local
verification runs and future publication payloads.

### `local_model_shared_map`
`model_id INTEGER PRIMARY KEY REFERENCES models(id) ON DELETE CASCADE`,
`shared_model_id TEXT`, `shared_repository_id TEXT`, `shared_revision_id TEXT`,
`synced_at TEXT`, `updated_at TEXT NOT NULL`.
No rows are required in Phase 1. Future publisher fills them from RPC receipts;
local numeric IDs are never replaced.

### `archive_snapshots`
`archive_id TEXT PRIMARY KEY`, `model_id INTEGER NOT NULL UNIQUE REFERENCES
models(id) ON DELETE CASCADE`, `repo TEXT NOT NULL`, `commit_id TEXT NOT NULL`,
`license TEXT`, `source_provider TEXT NOT NULL DEFAULT 'huggingface' CHECK
(source_provider='huggingface')`, `gated INTEGER CHECK(gated IN (0,1))`,
`created_at TEXT NOT NULL`, `manifest_version INTEGER NOT NULL DEFAULT 2 CHECK
(manifest_version IN (1,2))`, `manifest_sha256 TEXT`, `inventory_sha256 TEXT`,
`file_count INTEGER NOT NULL CHECK(file_count >= 0)`, `part_count INTEGER NOT
NULL CHECK(part_count >= 0)`, `total_bytes INTEGER NOT NULL CHECK(total_bytes >=
0)`, `state TEXT NOT NULL CHECK(state IN
('incomplete','stored','verified','damaged'))`, `last_verified_at TEXT`,
`recorded_at TEXT`, plus length CHECKs for UUID/SHA hex fields.
`archive_snapshots.model_id` is 1:1 with a local `models` row. `incomplete` is a
local-only draft state; only `stored`/`verified`/`damaged` are shared. Once a
snapshot leaves `incomplete`, its source/inventory fields are immutable.
`manifest_sha256` and `inventory_sha256` are nullable (incomplete drafts and
legacy v1 rows store `NULL`; they are never invented); when present they must be
64 lowercase hex characters. Local `models.status`/`verified_at` mirror the
snapshot state/cache for old code.

### `archive_snapshot_files`
`archive_id TEXT NOT NULL REFERENCES archive_snapshots(archive_id) ON DELETE
CASCADE`, `path TEXT NOT NULL`, `path_key TEXT NOT NULL`, `size INTEGER NOT NULL
CHECK(size >= 0)`, `sha256 TEXT`, `git_sha1 TEXT`, `part_size INTEGER NOT NULL
CHECK(part_size > 0)`, `part_count INTEGER NOT NULL CHECK(part_count >= 0)`,
`parts_sha256 TEXT`, `PRIMARY KEY(archive_id, path)`, `UNIQUE(archive_id,
path_key)`, `CHECK(sha256 IS NOT NULL OR git_sha1 IS NOT NULL)` plus SHA-1/SHA-256
length/hex CHECKs that allow `NULL`. `path_key` is exactly
`unicodedata.normalize("NFKC", path).casefold()` as the helper in
`mv_catalogue.py` (implementation tests enforce equality with the safe-target path
rules). `parts_sha256` is nullable for incomplete drafts and legacy rows without
complete parts; when non-null it is the 64-hex canonical parts digest computed
from the ordered `(idx, offset, size, sha256)` objects. Migration 1 computes it
for complete legacy files from stored parts and leaves it `NULL` for incomplete
drafts. Sealing a new completed v2 snapshot requires non-null file `sha256` and
non-null `parts_sha256`; legacy v1 snapshots may keep `sha256 NULL` with
`git_sha1`.

### `archive_storage_bindings`
`id INTEGER PRIMARY KEY`, `archive_id TEXT NOT NULL REFERENCES
archive_snapshots(archive_id) ON DELETE CASCADE`, `binding_revision INTEGER NOT
NULL CHECK(binding_revision >= 1)`, `storage_kind TEXT NOT NULL DEFAULT 'telegram'
CHECK(storage_kind='telegram')`, `channel INTEGER NOT NULL`,
`manifest_message_id INTEGER` (nullable), `manifest_sha256 TEXT NOT NULL`,
`supersedes_manifest_sha256 TEXT`, `created_at TEXT NOT NULL`,
`UNIQUE(archive_id, binding_revision)`, SHA length CHECKs.
One row per v2 manifest binding, whether posted locally or imported. A manifest
cannot contain its own Telegram message ID, so a local post records the message ID
after upload; an imported v2 manifest has no known local manifest message and
stores `manifest_message_id=NULL` until a later upload/reissue. The current part
message IDs remain in the legacy `parts` table; previous part bindings are
recoverable from the prior manifests in the Telegram channel. The local
`/manifests` cache file is named by archive UUID and overwritten with the newest
binding; old channel messages are never deleted or overwritten. Legacy v1 rows
have no binding row until reissued.

### `verification_runs`
`id TEXT PRIMARY KEY` (client_run_id UUID), `archive_id TEXT NOT NULL REFERENCES
archive_snapshots(archive_id) ON DELETE CASCADE`, `device_id TEXT NOT NULL`,
`source_kind TEXT NOT NULL DEFAULT 'telegram' CHECK(source_kind='telegram')`,
`result TEXT NOT NULL CHECK(result IN ('passed','failed','error'))`,
`checked_files INTEGER NOT NULL CHECK(checked_files >= 0)`, `checked_parts INTEGER
NOT NULL CHECK(checked_parts >= 0)`, `checked_bytes INTEGER NOT NULL CHECK(
checked_bytes >= 0)`, `tool_version TEXT NOT NULL`, `failure_summary TEXT`,
`started_at TEXT NOT NULL`, `finished_at TEXT`, `recorded_at TEXT NOT NULL`,
plus UUID length and summary length checks (`<= 500`).
Triggers `verification_runs_no_update` and `verification_runs_no_delete` abort
UPDATE/DELETE for all callers, making the table append-only at the database level.
Phase 1 writes it for every full `verify` attempt (passed, failed, error).
`repair` is not a verification run; it is a local event/outbox repair operation.

### `sync_outbox`
`id TEXT PRIMARY KEY` (UUID), `entity_kind TEXT NOT NULL`, `entity_id TEXT NOT
NULL`, `operation TEXT NOT NULL`, `idempotency_key TEXT NOT NULL UNIQUE`,
`payload TEXT NOT NULL`, `payload_sha256 TEXT NOT NULL`, `state TEXT NOT NULL
DEFAULT 'pending' CHECK(state IN ('pending','in_flight','done','dead'))`,
`attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0)`, `next_attempt_at
TEXT`, `last_error TEXT`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`,
`published_at TEXT`, length CHECKs. Indexes `sync_outbox_pending` on `(state,
next_attempt_at, created_at)` and `sync_outbox_entity` on `(entity_kind,
entity_id)`. Payload is already privacy-filtered canonical JSON; see
[`SYNC_OUTBOX.md`](SYNC_OUTBOX.md) and [`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md).

**Milestone E0 note (planned E1 additions; not implemented in E0):** migration
1 above remains unchanged as the Phase 1/Milestone D baseline. A future additive
migration (E1) will add the singleton `sync_workspace_binding` table, nullable
`workspace_id`/`user_id`/`device_id` ownership columns on `sync_outbox` (NULL for
unbound/legacy rows), the deliberate `held` state and sanitized
failure/blocked metadata, and the separate replaceable `remote_cache.db`
scaffold. Existing Phase 1 outbox rows stay unbound and are never silently
assigned. See [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §3 and §6.

### Indexes added
- `models(repo, channel, status)` and `models(repo)` for resume/dedupe/lookup.
- `events(model_id, id)` for timelines.
- `verification_runs(archive_id, recorded_at DESC)`.
- `archive_storage_bindings(archive_id, binding_revision)` via unique index.
- `sync_outbox` pending/worker and entity indexes as above.

## 4. Migration 1 backfill of existing v1 data

For every existing `models` row not yet in `archive_snapshots`, inside the same
migration transaction:

1. Generate a local `archive_id` UUID (v4).
2. Insert an `archive_snapshots` row with the model's repo/commit/license/created,
   `source_provider='huggingface'`, `gated=NULL`, `state` mapped from
   `models.status` (`incomplete`, `stored`, `verified`, `damaged`), `file_count`,
   known `part_count`/`total_bytes`, `manifest_version=1` for every existing
   row, `manifest_sha256=NULL`, `inventory_sha256=NULL` for legacy rows (never
   fabricate missing hashes), `last_verified_at=verified_at` only when the mapped
   state is `verified`, and `recorded_at=created` (or model creation time).
   Existing incomplete rows become legacy drafts; completion under new code
   upgrades them by computing real per-file SHA-256 for any file that lacks one
   before sealing a v2 manifest. (If any unknown hash cannot be obtained from the
   available uploaded parts/source, completion fails clearly rather than
   fabricating a value.)
3. For each `files` row, insert `archive_snapshot_files` with its exact path,
   normalized `path_key`, size, existing nullable sha256/git_sha1, part_size,
   part_count from stored parts, and `parts_sha256` computed from ordered
   `(idx, offset, size, sha256)` tuples when the file is complete; otherwise
   `parts_sha256=NULL` for the draft. Legacy `sha256=NULL` is preserved.
4. Existing `models`, `files`, `parts`, `events`, `copies`, and `marks` rows are
   not rewritten otherwise. No rows are deleted. Existing `parts.message_id`
   bindings stay in place.
5. No `archive_storage_bindings`, verification runs, or outbox rows are invented
   for historical rows. Future publication/backfill can enqueue legacy archives
   explicitly; migration itself never contacts a remote service.

The owner's actual `.modelvault` directory is never opened during this work. The
upgrade is tested with a synthetic v1 fixture database containing complete,
verified, damaged, and incomplete rows, legacy null `sha256`, and all tables. The
test verifies: backup exists, user_version becomes 1, all v1 rows/counts/IDs
survive, snapshot rows exist with legacy flags, direct nine-column `INSERT INTO
models VALUES(...)` still works, and `PRAGMA foreign_key_check` is clean.

## 5. Fresh database path and invariants

A fresh database gets the same tables and `user_version=1` through migration 1;
only the pre-upgrade backup is skipped. `local_identity.device_id` is created
once. All migrations are idempotent only by version tracking, not by silently
re-running; a migration already recorded in `schema_migrations` is skipped. A
failed migration must leave `PRAGMA user_version` and `schema_migrations` at the
previous version and must not leave a half-created table set (transaction rollback
covers DDL in SQLite).

Future migrations must be additive where possible, preserve existing columns and
local numeric IDs, and provide a new v1-fixture-style upgrade test from the
immediately previous schema version. There is no automatic downgrade; restoring
the pre-upgrade backup is the documented rollback.
