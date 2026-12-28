# Synchronization and outbox design

Status: Phase 1 creates the local outbox schema and enqueues sanitized events;
Phase 3 (later, and only with explicit owner approval) adds the publisher. No
hosted Supabase project, credentials, migrations, or publisher network calls exist
in Phase 1.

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

## 3. Phase 1 enqueue points

Phase 1 adds no publisher. Enqueue points are local and only add rows:

| Local event | Outbox row | When |
|---|---|---|
| Archive completes and its v2 manifest is posted (new snapshot or a completed legacy draft) | `entity_kind='archive'`, `operation='record'`, `entity_id=archive_id` | After all parts are present, the snapshot is sealed `stored`, and manifest v2 binding is recorded locally; one row for the archive identity (never rewritten on binding revisions). |
| Every recorded `verify` attempt on a complete archive ends (`passed`, `failed`, or `error`) | `entity_kind='verification'`, `operation='record'`, `entity_id=client_run_id` | In the same local transaction that inserts `verification_runs` and updates state/cache (or for an `error` that leaves state unchanged). An incomplete-archive refusal records no run and no outbox row. |
| Repair successfully replaces parts and reissues the binding | `entity_kind='repair'`, `operation='record'`, `entity_id=client_repair_id` | After local repair binding/state commit; one row per successful repair. No row on a healthy no-op or user decline. |
| Import v2 manifest into a lost catalogue | `entity_kind='archive'`, `operation='record'` | Import is a deliberate local catalogue change, so its sealed archive may be published; idempotency key prevents duplicates. A v1 manifest import creates no outbox row. |
| Migration/first run of old rows | (none automatically) | Migration 1 must not create network-style events or invent missing data. A later explicit backfill command can enqueue legacy archives/verifications after review. |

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

## 4. Publisher algorithm (Phase 3 contract, not implemented now)

1. **Claim:** in a short SQLite transaction select up to a small batch of
   `state='pending'` rows with `next_attempt_at IS NULL OR next_attempt_at <=
   now()`, ordered by `created_at, id`; update them to `state='in_flight'`,
   `attempts = attempts + 1`, `updated_at = now()`; commit before any network
   call. Never hold a DB lock across network I/O.
2. **Authenticate locally:** the future publisher uses the signed-in user's
   Supabase session (publishable key only; never a service-role key). It is a
   separate background process/hook, optional for core commands, and must not
   launch during a critical local transaction.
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
   `updated_at=now()`, clear `last_error`, optionally update the mapping table.
   Keep the row for status/receipt/troubleshooting (or compact completed rows
   later with an explicit policy; never delete pending rows).
5. **Retryable failure:** network/DNS/timeout, HTTP 408/425/429, 5xx, expired
   auth session that can be refreshed. Return row to `pending` with
   `attempts` preserved, `next_attempt_at = now + backoff(attempts)` (exponential
   with jitter, e.g. base 30 s doubling, capped at 1 h), and a sanitized
   `last_error` (status code/class only; no headers/tokens/response bodies).
6. **Permanent/conflict failure:** HTTP 400/401/403 after refresh failure, RLS
   rejection, schema validation failure, or 409 conflict (same UUID with
   different payload) sets `state='dead'`, preserves error for manual review. A
   dead row is not retried automatically; a later explicit retry may reset it
   after fixing the cause. Status UI shows "not published: needs attention"
   rather than silently pretending success.
7. **Crash recovery:** rows left `in_flight` are reclaimed after a lease timeout
   (for example 10 minutes): set back to `pending` with the same outbox UUID and
   payload; server idempotency makes the retry safe.
8. **Single-flight:** a publisher lock (for example a local lock row/file) ensures
   only one process publishes; multiple devices publish their own outboxes
   independently. Concurrent duplicate attempts are harmless due to server
   idempotency.

Exact HTTP client, retry limits, auth refresh mechanics, and hosted endpoint
configuration are Phase 3 work and require explicit owner approval. Phase 1 does
not import a Supabase client in `modelvault.py` or any core command module.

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
- **Shared project loss:** local snapshots, verification runs, manifests, and
  unsent/pending outbox rows remain. A logical catalogue export (Phase 4/5) and
  republishing from local archives rebuild the shared projection; old canonical
  UUIDs become historical aliases.
- **Idempotency conflicts:** same archive/run UUID with different payload is a
  data-integrity conflict and becomes `dead`; never overwrite a server receipt
  or mutate local immutable snapshots.

## 6. Testing requirements

Phase 1 tests the local side only:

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

Future Phase 3 tests must simulate Supabase down/timeout/401/403/429/5xx and crash
after claim before/after server commit, proving idempotent retries and unchanged
local archive/verify/restore results.
