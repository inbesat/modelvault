# Synchronization and outbox design

Status: Phase 1 created the local outbox schema and enqueued sanitized events;
the publisher, puller, auth and change-feed implementation remain unimplemented.
Milestone E0 (28 December 2026) finalized the later synchronization contract in
[`SYNC_CONTRACT.md`](SYNC_CONTRACT.md); where this Phase 1 document's earlier
Phase 3 sketch conflicts with that contract (for example auth, membership or
device-revocation handling), **`SYNC_CONTRACT.md` is authoritative** and this
document is aligned to it. No hosted Supabase project, credentials, migrations,
publisher network calls, or synchronization enablement exist.

## 1. Guarantees and boundary

1. **Local SQLite is authoritative.** Archive, verify, repair, restore, copy, and
   check commands commit to local SQLite and Telegram/drive/mirror without
   requiring any remote catalogue service.
2. **Outbox writes are local.** A state change that must be shared inserts an
   outbox row in the same local SQLite transaction (or immediately after the
   local state commit for post-manifest metadata) so an event is never lost
   because publication is unavailable. No network call occurs in that
   transaction.
3. **Publication is asynchronous and best effort.** A future publisher runs
   outside the archive/verify/restore commands. Failure is shown as "not yet
   published" and retried; it never changes archive state, blocks a command, or
   turns a successful archive into an error.
4. **Projection is replaceable.** Supabase can be paused, unreachable, or
   recreated. Restore and verification use local SQLite + Telegram/manifests.
   Shared data is a sanitized projection of local facts and a later publication
   can rebuild it from local snapshots/outbox.
5. **Payloads are publishable by construction.** Outbox payloads follow the
   allowlist in [`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md): no channel IDs,
   message IDs, paths, private mirror names, tokens, sessions, model bytes, or
   raw exceptions. The `storage` block of a manifest never enters an outbox row.
6. **Workspace-bound and explicitly enabled (E0).** A vault has one active
   workspace binding; sync is disabled by default until explicitly enabled and
   approved. Outbox rows are stamped with the active
   `(workspace_id, user_id, device_id)` at creation or remain unbound for
   explicit review; sign-in, binding, account switching, workspace reconnection,
   or migration never silently assign or reassign pending rows. Legacy v1
   archive rows are excluded from automatic publication. Auth, membership and
   device-revocation failures pause sync at workspace level. See
   [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §§3-7 and §9.

## 2. Local outbox table

```sql
CREATE TABLE sync_outbox (
  id TEXT PRIMARY KEY,                 -- UUID of this outbox entry
  entity_kind TEXT NOT NULL,           -- archive | verification | repair (future kinds added explicitly)
  entity_id TEXT NOT NULL,             -- archive_id or client_run_id/client_repair_id
  operation TEXT NOT NULL,             -- record
  idempotency_key TEXT NOT NULL UNIQUE,
  payload TEXT NOT NULL,               -- canonical allowlisted JSON
  payload_sha256 TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending'
    CHECK(state IN ('pending','in_flight','done','dead')),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
  next_attempt_at TEXT,                -- UTC; null means now/ready
  last_error TEXT,                     -- sanitized, capped, never secrets/paths
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  published_at TEXT
);
```

Indexes: `(state, next_attempt_at, created_at)` for claiming work;
`(entity_kind, entity_id)` for status display.

`payload_sha256` is SHA-256 over canonical JSON of `payload` (same canonical
serializer as manifest v2). `idempotency_key` is deterministic locally:

- archive: `archive.record:<archive_id>` (the archive logical inventory is
  immutable, so one publication record per archive identity; a republished
  retry uses the same key and UUID),
- verification: `verification.record:<client_run_id>`,
- repair: `repair.record:<client_repair_id>`.

A unique conflict on `idempotency_key` means the local event was already queued;
the enqueue is a no-op. The server RPCs remain independently idempotent because
the same client UUIDs are sent in payloads; network retries never create
duplicate shared rows.

**Milestone E1 additive fields (planned; not implemented in E0):** the existing
Phase 1 schema above remains unchanged. E1 adds nullable `workspace_id`, `user_id`
and `device_id` ownership columns (NULL for unbound/legacy rows), a deliberate
`held` state in addition to `pending`/`in_flight`/`done`/`dead`, and sanitized
failure/blocked metadata, all through a new numbered local migration with backup
and v1-fixture upgrade tests. A singleton local workspace-binding table records
the active binding and explicit enablement. See
[`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §3 and §6 and
[`SQLITE_MIGRATIONS.md`](SQLITE_MIGRATIONS.md) §3.

## 3. Phase 1 enqueue points

Phase 1 adds no publisher. Enqueue points are local and only add rows:

| Local event | Outbox row | When |
|---|---|---|
| Archive completes and its v2 manifest is posted (new snapshot or a completed legacy draft) | `entity_kind='archive'`, `operation='record'`, `entity_id=archive_id` | After all parts are present, the snapshot is sealed `stored`, and manifest v2 binding is recorded locally; one row for the archive identity (never rewritten on binding revisions). |
| Every recorded `verify` attempt on a complete archive ends (`passed`, `failed`, or `error`) | `entity_kind='verification'`, `operation='record'`, `entity_id=client_run_id` | In the same local transaction that inserts `verification_runs` and updates state/cache (or for an `error` that leaves state unchanged). An incomplete-archive refusal records no run and no outbox row. |
| Repair successfully replaces parts and reissues the binding | `entity_kind='repair'`, `operation='record'`, `entity_id=client_repair_id` | After local repair binding/state commit; one row per successful repair. No row on a healthy no-op or user decline. |
| Import v2 manifest into a lost catalogue | `entity_kind='archive'`, `operation='record'` | Import is a deliberate local catalogue change, so its sealed archive may be published; idempotency key prevents duplicates. A v1 manifest import creates no outbox row. |
| Migration/first run of old rows | (none automatically) | Migration 1 must not create network-style events or invent missing data. A later explicit backfill command can enqueue legacy archives/verifications after review, subject to the legacy v1 exclusion below. |

**Milestone E0 legacy and ownership clarifications:** legacy v1 archives
(`manifest_version = 1`) are excluded from automatic publication. Any existing
or subsequently created verification/repair outbox row for a v1 archive is held
with `legacy_v1_excluded` and never sent automatically; no file hashes are
invented. Any row created while the vault is unbound (including all migrated
Phase 1 rows) has NULL ownership, is never publishable, and requires explicit
review and approval before binding to a selected workspace. Binding, reconnecting,
or switching account/workspace never assigns or reassigns pending rows.

Payload shapes and key validation are exactly as in
[`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md). If validation fails, the local
archive/verify operation still succeeds; the outbox write records no unsafe
payload and the failure is visible locally (no partial network publishing).

`archive_storage_bindings` changes are local-only and do not produce shared
archive rows: the shared catalogue never stores channel/message bindings. A
repair updates shared archive state only through the repair RPC/event. Verification
`failure_summary` payloads use only the local app's small category strings (never
raw exception text, IDs, paths, tokens, or tracebacks) and are capped at 500
characters.

## 4. Publisher algorithm (aligned E3 contract, not implemented now)

The final publisher rules, including claim eligibility, per-archive ordering,
pause behavior and recovery, are in [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §7
and §9. Summary:

1. **Eligibility and claim:** only run while sync is explicitly enabled and the
   active binding is not paused. In a short SQLite transaction select up to a
   small batch of `state='pending'` rows whose ownership matches the active
   `(workspace_id, user_id, device_id)`, with `next_attempt_at IS NULL OR
   next_attempt_at <= now()`, respecting per-archive dependency order, ordered by
   `created_at, id`; update them (or the claimed subset) to `state='in_flight'`,
   `attempts = attempts + 1`, `updated_at = now()`; commit before any network
   call. Never hold a DB lock across network I/O. Unbound, held (`legacy_v1_excluded`),
   other-workspace or dead rows are never claimed.
2. **Authenticate locally:** the future publisher uses the signed-in user's
   Supabase session (publishable key only; never a service-role key). Access
   tokens stay in memory; refresh tokens use DPAPI `CurrentUser` on Windows or a
   native secure store elsewhere (see `SYNC_CONTRACT.md` §4.2). It is a separate
   background process/hook, optional for core commands, and must not launch
   during a critical local transaction.
3. **Publish idempotently:**
   - `archive.record` → `ensure_repository_revision` (idempotent by provider key +
     commit) then `record_archive` with the client archive UUID/inventory. Save
     returned shared IDs into `local_model_shared_map`; archive/file rows stay
     immutable.
   - `verification.record` → `record_verification` with the client run UUID and
     exact counts/result; server state transition is authoritative.
   - `repair.record` → `record_repair` with client repair UUID; server sets
     `stored`, clears verification cache.
4. **Success:** in a local transaction mark `state='done'`, `published_at=now()`,
   `updated_at=now()`, clear `last_error`, and atomically store mapping receipts.
   Keep the row for status/receipt/troubleshooting (or compact completed rows
   later with an explicit policy; never delete pending rows).
5. **Transient failure:** network/DNS/timeout, HTTP 408/425/429, 5xx, or a
   temporary auth-service/network error while refreshing. Return row to
   `pending` with `attempts` preserved, `next_attempt_at = now +
   backoff(attempts)` (exponential with jitter, e.g. base 30 s doubling, capped
   at 1 h; honor bounded `Retry-After`), and a sanitized `last_error` (status
   code/class only; no headers/tokens/response bodies).
6. **Workspace-level pause failures:** definitive auth failure after refresh
   (`paused_auth`), membership/role authorization failure (`paused_membership`),
   or device-revoked/not-active-or-not-owned (`paused_device_revoked`) pauses
   **all** push and pull at workspace level. Rows remain bound and intact (not
   marked dead, not reassigned); an explicit user sign-in, membership fix, or
   device resolution/re-registration is required. See `SYNC_CONTRACT.md` §4.3,
   §5 and §9.1.
7. **Row-specific permanent/conflict failure:** schema validation failure,
   invalid state transition, or 409 conflict (same client UUID with different
   payload) marks only that row `state='dead'` with a sanitized reason for
   manual review. Dependent rows for the same archive wait; other archives
   continue. A dead row is not retried automatically; a later explicit retry may
   reset it after fixing the cause. Status UI shows "not published: needs
   attention" rather than silently pretending success. Never overwrite a server
   receipt or local immutable snapshot.
8. **Crash recovery:** rows left `in_flight` are reclaimed after a lease timeout
   (for example 10 minutes): set back to `pending` with the same outbox UUID and
   payload; server idempotency makes the retry safe. Never invent a new
   idempotency key.
9. **Single-flight:** a publisher lock (for example a local lock row/file) ensures
   only one process publishes; multiple devices publish their own outboxes
   independently. Concurrent duplicate attempts are harmless due to server
   idempotency.

Exact HTTP client, retry limits, auth refresh mechanics, and hosted endpoint
configuration are E3 work and require explicit owner approval. No Supabase client
is imported in `modelvault.py` or any core command module; synchronization stays
disabled by default until explicitly enabled and approved.

## 5. Offline, conflicts, and visibility

- **Offline archive/verify/restore:** all local commands work exactly as before.
  Outbox rows accumulate as `pending`; local status is unaffected. If the local
  page later shows publication state, it reads outbox counts/status and says
  "not yet published" without blocking Verify/Restore.
- **Same archive from two devices:** each device has its own locally generated
  archive UUID. Two archive instances for the same revision/inventory are allowed
  in the shared schema; the non-unique `(revision_id, inventory_sha256)` index
  lets the UI/RPC detect and offer "same inventory already archived as X". No
  local SQLite sync and no automatic duplicate deletion occurs.
- **Retry storms:** backoff + batch limits + local lock. A shared project pause or
  rate limit produces delayed `pending` rows, never failed archives.
- **Workspace/account lifecycle:** switching workspace or account, disconnect,
  and reconnection never silently reassign pending rows. Existing rows retain
  their original ownership triple; unbound rows require explicit review and
  approval. A new binding gets its own device UUID and remote cache; the old
  remote cache is discarded. See [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §3.
- **Remote cache and pull:** pulled shared catalogue rows live only in a
  separate, replaceable local cache (`remote_cache.db`), never in local archive
  tables, and offline shared-catalogue editing is deferred. Pull cursors,
  cursor expiry (`min_retained_seq`) and bootstrap recovery are defined in
  [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §8.
- **Legacy v1 archives:** excluded from automatic publication. Any legacy
  verification/repair outbox rows are held with `legacy_v1_excluded`; local
  legacy commands continue to operate exactly as before. Any future conversion
  or publication path requires separate owner approval.
- **Shared project loss:** local snapshots, verification runs, manifests, and
  unsent/pending outbox rows remain. A logical catalogue export (Phase 4/5) and
  republishing from local archives rebuild the shared projection; old canonical
  UUIDs become historical aliases. The replaceable remote cache is cleared and
  rebuilt by bootstrap.
- **Idempotency conflicts:** same archive/run UUID with different payload is a
  data-integrity conflict and becomes `dead`; never overwrite a server receipt
  or mutate local immutable snapshots. Auth/membership/device failures are
  workspace-level pauses, not dead rows.

## 6. Testing requirements

Phase 1 tests the local side only and remains the compatibility baseline:

- schema migration creates the outbox with constraints/indexes; duplicate
  `idempotency_key` is rejected/no-op as appropriate;
- archive completion enqueues exactly one sanitized `archive.record` payload with
  expected canonical hash; resumed completion and binding revision do not enqueue
  duplicates;
- pass/fail/error verify runs enqueue distinct `verification.record` rows with
  exact error/result semantics and no state leak;
- repair enqueues a sanitized `repair.record` only after successful repair;
- payload recursive scan finds no forbidden keys/patterns (channel, message ID,
  drive path, token, session, private mirror, full card HTML);
- no Supabase/network publisher is imported or called by archive/verify/restore;
- restoring/verifying with pending or dead outbox rows still succeeds.

Milestone E0 future-phase requirements (E1-E6; see
[`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §12) include upgrade tests preserving
existing outbox rows as unbound without auto-assignment; opt-in-by-default
disabled behavior; no credentials in SQLite; workspace-level pause for
auth/membership/device revocation with rows left intact; legacy v1 held
behavior; transient backoff and bounded `Retry-After`; row-specific conflict
`dead` handling; crash after claim before/after server commit with same
idempotency key; per-archive ordering; and unchanged local archive/verify/restore
results with sync off, offline, paused, or cache missing/corrupt.
