# Status and verification model

ModelVault separates independent health dimensions. A single mutable status column
cannot truthfully describe archive integrity, source availability, second-copy
readiness, and transfer progress at the same time. Phase 1 keeps the legacy
`models.status`/`verified_at` fields as compatibility caches while making
`archive_snapshots` + `verification_runs` authoritative locally and defining the
shared projection in `archives` + `archive_verifications`.

## 1. Dimensions

| Dimension | Where stored | Values | Rules |
|---|---|---|---|
| Catalogue entry | Shared `models.state` | `active`, `hidden`, `merged` | Hidden = soft delete; merged points to `merged_into_model_id`. Deletion never removes archives/files. |
| Repository name | Shared `repositories` + `repository_aliases` | current `repo_id`/`repo_key`, historical aliases | A rename updates the current key and adds the old key as an alias; never creates a new logical model/revision. |
| Archive | Local `archive_snapshots.state`; shared `archives.state` | Local also has `incomplete`; shared has `stored`, `verified`, `damaged` | Incomplete drafts are local-only and never published. Once stored, logical inventory is immutable. |
| Source availability | Local `events` (`live`, `changed`, `gone`, `unknown`); optional future shared activity projection | `live`, `changed`, `gone`, `unknown` | Derived from `mv_watch` observations; never changes archive state. |
| Copy health | Local `copies.status` only in v1 | `pending`, `ready`, `partial`, `damaged`, `missing`/unplugged reflected as error while status stays, `unknown` | Drive and private HF mirror paths are device/account-specific; not presented as another member's usable copy. |
| Transfer job | Local process/parts only | local job state | Progress, retries, stop flags, partial offsets, channel/message IDs are local. Never shared. |
| Verification run | Local `verification_runs`; shared `archive_verifications` | `passed`, `failed`, `error` | Append-only. Only full Telegram read-back can produce `passed`. `error` is not damage. |
| Repair run | Local event + snapshot state; shared `archive_repairs` | successful repair | Sets archive state `stored`, clears verification cache; requires another full verify to become `verified`. |

`models.status` in local SQLite is a legacy cache mapped to
`archive_snapshots.state`; `models.verified_at` is a legacy cache of
`archive_snapshots.last_verified_at`. Shared `archives.last_verified_at` is a
cache of the latest `passed` `archive_verifications.recorded_at`. The
append-only evidence tables are authoritative.

## 2. Archive state machine

### Local states

- `incomplete`: local draft. Some selected file parts are missing; no completed
  manifest v2 exists yet. May be resumed, and its planned inventory/file hashes
  may be filled while completing. Never published to the shared catalogue.
- `stored`: all selected files have complete part coverage, a manifest v2 (or
  legacy v1 for imported/upgraded rows) exists, and the snapshot is sealed. No
  current passing full read-back is cached. `verified_at`/`last_verified_at` is
  `NULL`.
- `verified`: the latest full Telegram read-back passed with exact counts and
  checksums. `last_verified_at` is the end/record time of that passed run.
- `damaged`: a verification read-back or repair scan found a missing message,
  wrong size, or checksum mismatch. `last_verified_at`/`verified_at` is cleared.

### Transitions

| Event | From | To | Evidence / side effects |
|---|---|---|---|
| Start new archive / complete selection choice | (none) or new selection | `incomplete` draft | New local `models` row and `archive_snapshots` draft with archive UUID and planned counts; completion seals it. |
| Same completed inventory requested again | existing complete snapshot | unchanged | Identical selected inventory (same repo/commit/channel and same path+size+hash file set): prints "Already in the vault as number N"; uploads nothing; no new row. |
| Different file selection for same repo/revision/channel | existing complete snapshot | new `incomplete` row | New immutable snapshot instance; old snapshot/files/parts untouched. |
| Resume unfinished archive | `incomplete` | `incomplete` -> `stored` on completion | With no explicit selection, resumes the existing incomplete row; parts kept; compute missing file SHA-256 honestly (or fail clearly); seal inventory and post manifest v2. |
| Manifest v2 posted and part messages checked present | `incomplete`/`stored` | `stored` | `manifest_sha256`, storage binding row, local cache file; `verified_at=NULL`. Posting is not verification. |
| Import v1 manifest | (none) | `stored` | New local numeric row, legacy `manifest_version=1` snapshot/files/parts, `inventory_sha256=NULL`; rejects any existing `(repo,commit,channel)` as duplicate. |
| Import v2 manifest | (none) | `stored` | New local numeric row, snapshot/files/parts/binding (`manifest_message_id=NULL`), imported event and `archive.record` outbox row; no verification run; `verified_at=NULL`. Exact duplicate or conflicting binding/logical payload is rejected. |
| Verify full read-back succeeds | `stored`, `damaged`, or `verified` | `verified` | Append `verification_runs(result='passed')`; set cache timestamp; outbox enqueue. |
| Verify read-back finds hash/length/missing-message mismatch | any complete state | `damaged` | Append `failed` run; clear verification cache; local `damaged` event; outbox enqueue; return error. |
| Verify attempt hits network/auth/API/unexpected transport error before a mismatch is proven | any complete state | unchanged | Append `error` run with progress/sanitized summary; do not mark damaged; outbox enqueue; re-raise/return error. |
| Repair scan finds bad parts | any complete state | `damaged` | Snapshot and model `damaged`, verification cache cleared; local event; user is asked before upload. (Repair is not a verification run.) |
| Repair uploads replacement parts and posts a new binding | `damaged` | `stored` | Logical archive unchanged; new `binding_revision`, supersedes previous manifest hash; clear verification cache; log `repaired`; outbox enqueue repair. |
| Repair user declines or repair fails | `damaged` | unchanged | No manifest reissue; no state improvement; no outbox repair row. |
| Repair scan finds nothing bad | any complete state | unchanged | Prints "Nothing needs repairing"; no new manifest/binding, run, or outbox row. |
| `post_manifest` on a legacy v1 snapshot | legacy state | legacy behavior | Legacy v1 snapshot may reissue a v1 manifest; new v2 archives never post v1. |

A record showing `stored` is still not proof that the archive was verified. A
record showing `damaged` must not display a stale `verified_at`; Phase 1 clears
the cache on the failure path. A network error never changes `stored` to
`damaged`, and a manifest upload/import never changes anything to `verified`.

### Shared projection state machine (`archives.state`)

- `record_archive` always inserts `stored`; only a separate accepted
  `record_verification` call with `result='passed'` may set `verified`.
- `record_verification`:
  - `result='passed'`: requires `source_kind='telegram'`,
    `checked_files=archives.file_count`, `checked_parts=archives.part_count`,
    `checked_bytes=archives.total_bytes`; sets `state='verified'`,
    `last_verified_at=recorded_at`. Otherwise reject the RPC (invalid evidence).
  - `result='failed'`: sets `state='damaged'` and clears
    `last_verified_at`; records counts as supplied (bounded by archive totals).
  - `result='error'`: records the attempt and leaves `state`/`last_verified_at`
    unchanged.
  - Idempotent by `(workspace_id, client_run_id)`: identical retry returns the
    original receipt; same ID with different content is a conflict.
- `record_repair`: requires archive currently `damaged` and
  `parts_replaced >= 1`; sets `state='stored'` and clears `last_verified_at`;
  idempotent by `(workspace_id, client_repair_id)`.
- Only `record_verification` may set `verified`; only a `passed` full Telegram
  read-back can do it. A local manifest post, HF mirror check, or drive export is
  never an archive verification.

## 3. Verification run fields and counting

`verification_runs` (local) mirrors the shared `archive_verifications`:

- `id` / `client_run_id`: UUID generated at run start; stable for retries of the
  same run/publication.
- `archive_id`: local snapshot UUID / shared archive UUID.
- `device_id`: local `local_identity.device_id` UUID; shared resolves/registers
  the device row.
- `source_kind`: always `telegram` in v1. Drive/mirror checks are copy health.
- `result`: `passed`, `failed`, `error`.
- `checked_files`, `checked_parts`, `checked_bytes`: progress counts:
  - A file counts as checked when all its parts were read, each part hash
    matched, and the whole-file hash matched (`FileHash.matches`).
  - A part counts as checked when its entire declared size was streamed and its
    SHA-256 matched; a missing/wrong-size Telegram message marks the part failed
    before bytes are read.
  - Bytes count verified bytes streamed (for `passed`, exact archive total).
  - For `passed`, counts must equal archive `file_count`, `part_count`, and
    `total_bytes`; the shared RPC rejects a passed claim with any mismatch. For
    `failed`/`error`, counts are best-effort progress at the failure point, never
    greater than archive totals, and do not grant any state upgrade.
- `tool_version`: application version string (for example `modelvault 1.0.0`).
- `failure_summary`: capped (<= 500 chars), sanitized human summary. Never raw
  exception dumps, session/config contents, tokens, Telegram IDs, or local paths
  in the shared copy. Local may retain the user-facing safe text.
- `started_at`/`finished_at`: UTC ISO timestamps (client clocks, informational).
- `recorded_at`: local DB write time / server `now()`; authoritative ordering.

Phase 1 records a run for every `verify` attempt on a complete archive:

- `passed`: the full Telegram read-back matched every file/part and byte total;
  sets snapshot and `models.status='verified'`, sets `verified_at`/`last_verified_at`
  to the recorded time, and stores `failure_summary=NULL`.
- `failed`: a `DamagedError` (hash, size, or missing-message mismatch); counts
  verified progress before the failure; marks snapshot and `models.status='damaged'`
  and clears `models.verified_at`/snapshot `last_verified_at`; sanitized summary.
- `error`: connect/auth/RPC/network or unexpected error before a mismatch is
  proven; counts progress so far; leaves snapshot and `models.status`/`verified_at`
  unchanged; sanitized summary.

Counts (`checked_files`, `checked_parts`, `checked_bytes`) advance only after the
corresponding part/file checks succeed; a `passed` run must equal the exact
archive file/part/byte totals. An incomplete archive is refused before
verification and records no run. The command re-raises so existing `verify` CLI
behavior remains unchanged: `main` prints the clean `VaultError`/connection
message and returns 1; successful output still says the archive is verified.
Every recorded run enqueues a sanitized `verification.record` outbox row (see
[`SYNC_OUTBOX.md`](SYNC_OUTBOX.md)); if the run belongs to a legacy v1 snapshot,
any such outbox row is held with `legacy_v1_excluded` and never published
automatically (Section 5 and [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §6.4). The
legacy test suite's observable state expectations remain:
- corrupted/missing part => `models.status='damaged'`;
- network cut during verify => `models.status` stays `stored` (and now an `error`
  run is recorded);
- passed verify => `models.status='verified'` and `verified_at` set.

## 4. Repair and verification cache

- Repair scans existing Telegram messages with `bad_parts`; if none are bad, it
  does nothing, writes no verification run or outbox row, and does not create a
  manifest/binding.
- If bad parts exist, it sets snapshot and `models.status='damaged'` and clears
  `verified_at`/`last_verified_at` even before asking; declining leaves the archive
  damaged. On successful replacement and manifest post, it reissues the manifest
  binding, sets snapshot/model state `stored`, clears the verification cache, logs
  a `repaired` event, and enqueues a sanitized `repair.record` outbox row (held
  `legacy_v1_excluded` if the snapshot is legacy v1). It never deletes old channel
  messages or mutates the logical archive inventory. Repair is never a
  verification run and never sets `verified`.
- Repair of a legacy v1 snapshot may reissue a v1 manifest and the legacy cache
  filename so unknown hashes are not fabricated; new archives always write v2.
- A passing verify after repair is a new `verification_runs` row and is the only
  thing that restores `verified`.

## 5. Legacy v1 rows and the owner's archive #1

- Migration 1 preserves existing v1 `models`, `files`, `parts`, `events`,
  `copies`, and `marks` values. Legacy completed/verified/damaged rows get a
  local archive UUID and `archive_snapshots.manifest_version=1`,
  `inventory_sha256=NULL` (unknown/missing small-file SHA-256 is never invented).
  Existing status/verified_at values remain as the cache; only `verified` rows
  carry `last_verified_at` in the snapshot. No verification runs or manifests are
  fabricated.
- Existing incomplete rows become local drafts; completing them later computes
  real file SHA-256 values for all files (from uploaded parts/source) and writes
  a v2 manifest, or fails clearly if a hash cannot be established.
- A new `verify` of a legacy v1 row performs the same real full Telegram
  read-back and records a verification run; it does not retroactively change the
  legacy manifest version or fabricate missing file SHA-256 values. If a legacy
  row is repaired and needs a manifest reissue, Phase 1 preserves legacy
  compatibility (a legacy v1 binding may be reissued only for a snapshot still
  marked v1 with unknown hashes) rather than falsely claiming a v2 inventory hash;
  new archives always post v2. The owner's real archive #1 is not touched or
  tested during development; its status stays STORED, not VERIFIED, until a real
  full read-back is run by the owner.
- Shared publication of legacy v1 rows is **excluded from automatic publication**
  in Milestone E: local legacy snapshots remain marked `manifest_version=1`,
  migration/v1 import create no archive outbox row, and any pre-existing or later
  verification/repair outbox row for a v1 archive is held with
  `legacy_v1_excluded` and never sent automatically. No hashes are invented. Any
  future explicit legacy conversion/publication requires a valid v2 inventory and
  separate owner approval (see [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §6.4).

## 6. Copy health and source availability (unchanged, made explicit)

- `mv_watch.look_up` appends local `live`/`changed`/`gone`/`unknown` events;
  `unknown` from network failure never counts as gone and never changes archive
  status.
- `mv_copies.check_copy` updates local `copies.status` only. A missing drive
  ("not connected") does not mark a copy damaged. Drive exports verify files
  after writing; mirror checks verify HF repo privacy and listed hashes. These are
  copy health facts, not archive verification runs.
- No copy/file locator is included in shared archive or verification payloads.
