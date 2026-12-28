# Synchronization contract (Milestone E)

**Status: final Milestone E0 contract, owner-approved 28 December 2026 and
reconciled with the owner-approved Antigravity frontend/backend integration
addendum direction.** This document is a documentation-only deliverable. It
defines the target for Milestones E1-E6; it does not implement synchronization,
authentication, change capture, a publisher, a puller, a local-only frontend,
or a hosted service. Synchronization remains **disabled by default** and no
Supabase project or credential has been configured. Where earlier E0 wording
used a `held` outbox state, `remote_cache.db`, or device-UUID rotation, this
reconciled contract supersedes it: use the separate durable outbox approval
states, `shared_entity_cache`, and the immutable-local-identity plus
binding-specific-server-device-registration lifecycle defined below.

Milestone E0 builds on the runtime-verified Milestone D foundation (disposable
PostgreSQL 17.12, corrected test commit
`ad8352f4b678a192306e46598476fd26918b4444`; see
[`SHARED_CATALOGUE_FOUNDATION.md`](SHARED_CATALOGUE_FOUNDATION.md)). It keeps the
existing architecture decisions in [`DECISIONS.md`](DECISIONS.md), the privacy
boundary in [`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md), the local outbox in
[`SYNC_OUTBOX.md`](SYNC_OUTBOX.md), and the shared data dictionary in
[`SCHEMA.md`](SCHEMA.md). Where the earlier Phase 3 sketch in `SYNC_OUTBOX.md`
conflicts with this contract, **this contract wins** (for example, auth,
membership, and device-revocation failures now pause synchronization at
workspace level rather than marking an outbox row permanently dead).

## 1. Scope, invariants, and non-goals

ModelVault synchronizes shared catalogue metadata between two (or more)
computers that each have their own independent local SQLite vault. It never
synchronizes local SQLite files, Telegram sessions, model weights, drive or
mirror copies, or local machine paths.

Load-bearing invariants:

1. **Local archive truth is independent.** Archive, verify, repair, restore,
   copy, check, and list commands read and write local SQLite, local manifests,
   and Telegram/drive/mirror copies without requiring Supabase, a signed-in
   session, a workspace binding, a valid cursor, or a reachable remote cache.
   No synchronization failure can block, corrupt, or reclassify a local archive
   operation.
2. **Supabase is a replaceable projection and shared-curation authority.** The
   shared PostgreSQL schema stores sanitized catalogue metadata, workspace
   membership, devices, curated catalogue state, and accepted archive evidence.
   It is never the source of local archive bytes, local archive state, or local
   verification history.
3. **One active workspace per local vault.** A local SQLite vault (`vault.db`)
   binds to at most one workspace at a time. Changing workspace or account is
   an explicit operation and never silently re-labels existing sync work.
4. **Explicit opt-in.** Synchronization is disabled by default. Signing in,
   selecting a workspace, migrating the local schema, importing a manifest, or
   archiving locally never enables the publisher or puller by itself.
5. **Push is outbox-driven; pull is change-feed-driven.** Local facts leave the
   machine only as pre-sanitized, idempotent outbox records. Shared changes
   arrive only through a versioned, ordered workspace change feed or a
   consistent bootstrap snapshot.
6. **Shared data lives in `shared_entity_cache`.** Pulled shared rows live in
   `shared_entity_cache`, a separate replaceable and disposable local cache
   database (`shared_entity_cache.db`), never in the local archive tables.
   Deleting the cache loses no local archive or outbox facts.
7. **Offline shared-catalogue editing is deferred.** `shared_entity_cache` is
   read-only derived state; local edits to cached models, collections,
   classifications, or other shared-curation rows are not queued or pushed back.
8. **Legacy v1 archives are excluded from automatic publication.** A local
   snapshot with `manifest_version = 1` (or without a valid v2 inventory) is
   never automatically published by Milestone E; its outbox rows carry the
   durable approval state `excluded_from_publication` with reason
   `legacy_v1_excluded`, never an extra `sync_outbox.state` value.
9. **No change-feed pruning during private beta.** The server never deletes
   workspace change rows in private beta. Cursor-expiry recovery is nevertheless
   designed and tested around `min_retained_seq`.
10. **Privacy boundary unchanged.** No Telegram identifiers, private paths,
    tokens, sessions, emails, passwords, model bytes, or raw exceptions enter
    outbox payloads, change-feed payloads, shared tables,
    `shared_entity_cache`, or frontend DTOs.
11. **Frontend storage agnosticism.** The dedicated local-only frontend talks
    only to Python HTTP DTOs over loopback. Python is the sole owner of
    `vault.db` and `shared_entity_cache` access; the UI never opens SQLite,
    reads cache files, parses SQL, calls Supabase directly, or receives raw
    exceptions, tokens, or Telegram locators (§13-§14).
12. **Local archive truth is separate from shared metadata.** Shared catalogue
    and shared archive evidence DTOs are read-only derived views of
    `shared_entity_cache`; they never replace, overwrite, or masquerade as
    local `archive_snapshots`, local `verification_runs`, or local archive
    state. No remote Telegram manifest retrieval or channel scanning is part of
    this contract.
13. **Outbox state and publication approval are separate.** `sync_outbox.state`
    remains exactly `pending`, `in_flight`, `done`, `dead`. Durable publication
    approval lives separately in `awaiting_review`, `approved_for_workspace`,
    and `excluded_from_publication`; UI states are derived separately by the
    backend and are never stored in `sync_outbox.state` (§3.3, §6.1, §7.1).

Non-goals for Milestone E:

- No model weights, tensors, part bytes, archives, or file contents are synced.
- No shared local SQLite database, no cross-computer SQLite file copy, and no
  peer-to-peer sync.
- No offline shared-catalogue editing or local curation write queue.
- No public website authentication or catalogue UI before Milestone F. The
  dedicated local-only frontend is separate from the public website; `web/` and
  `web/vercel.json` stay untouched until Milestone F. The existing Connect
  browser pairing is not workspace authentication, is not changed, and must
  not receive private sync endpoints in any route registry inherited by
  `mv_connect.SiteHandler`.
- No self-service account registration or workspace creation. Private-beta
  accounts and workspaces are manually provisioned by the owner/admin.
- No remote Telegram manifest retrieval, Telegram channel scanning, or
  restore-from-shared-cache feature.
- No change-feed pruning, retention job, or storage-quota feature in private
  beta.
- No hosted Supabase project, credentials, production migration deployment,
  installer publishing, or release creation in E0. Live enablement requires a
  later explicit owner approval.
- No restore through the Connect bridge and no change to the website action
  allowlist.
- No modification of Archive #1 or any real user `.modelvault`, Telegram, or
  Hugging Face data.

## 2. Authority and ownership model

### 2.1 Zones and authority

| Zone | Location | Authority and ownership |
|---|---|---|
| Local archive truth | `$MODELVAULT_HOME/vault.db` archive/snapshot/verification tables, local manifests, Telegram channel | **Authoritative** for local archive identity, immutable file/part inventory, local snapshot state, local verification runs, repair history, and storage bindings. Written only by local archive/verify/repair/import commands. Local archive #1 is untouched. |
| Shared workspace catalogue | Supabase PostgreSQL `public` tables behind RLS and RPCs | **Authoritative** for workspace membership, workspace-scoped devices, canonical shared UUIDs, catalogue metadata/curation, appended shared evidence, and shared archive state cache. Server-side RLS/RPC checks are the final authorization boundary. |
| Authentication identity | Supabase Auth (`auth.users`) with minimal `public.profiles` display name | **Authoritative** for account identity and sessions. Accounts are manually provisioned by the owner/admin; public signup is disabled. Emails, password hashes, provider tokens, and MFA secrets are never copied into shared tables. |
| Local sync control plane | `sync_workspace_binding`, `sync_outbox`, separate `sync_outbox_approval`, `local_model_shared_map` in `vault.db` (planned in E1) | **Authoritative** for local opt-in, active workspace/user binding, binding-specific server device registration UUID, queued local intentions, outbox ownership, durable publication approval, and publication receipts. Never stored server-side as an outbox. |
| Shared entity cache | `shared_entity_cache` (separate replaceable SQLite file, planned `$MODELVAULT_HOME/shared_entity_cache.db`) | **Derived, read-only for UI display through Python DTOs, disposable.** Mirrors shared rows and records the pull cursor/schema versions. Never authoritative, never read directly by the browser, and never read by archive, verify, repair, restore, copy, or check commands. |
| Credentials | In-memory access token; OS secure credential store refresh token | **Local-only secrets owned by Python.** Never written to `vault.db` tables, `shared_entity_cache`, outbox payloads, frontend DTOs, logs, or shared tables. |
| Local-only frontend (browser UI) | Dedicated local-only frontend served on loopback; Python HTTP DTOs only | **Storage-agnostic display/control client.** Never opens `vault.db` or `shared_entity_cache`, never holds Supabase tokens or credentials, and never talks to Supabase directly. Separate from the public website. |
| Device-local private data | Telegram session, `parts.message_id`, `copies.location`, `transfer_jobs`, runtime settings, filesystem paths, `local_identity.device_id` | **Device-local only.** Never shared, pulled into `shared_entity_cache`, or exposed in frontend DTOs. |

### 2.2 Field authority

| Fact / field | Authoritative writer | Synchronization direction and rule |
|---|---|---|
| Archive UUID, source revision, immutable file inventory, hashes, manifest version, binding revision | Local archive command + local snapshot tables | Local -> outbox -> shared `record_archive`/`record_repair` evidence only. Shared data never overwrites an immutable local snapshot. |
| Local archive state (`stored`/`verified`/`damaged`/`incomplete`) and local `verified_at`/`last_verified_at` | Local commands and append-only local `verification_runs` | Never changed by a pull or `shared_entity_cache`. Shared evidence is displayed separately as workspace-shared evidence through read-only catalogue DTOs. |
| Shared `archives.state` and `last_verified_at` | Server `record_archive`, `record_verification`, `record_repair` RPCs | Derived by the server from accepted evidence and transitions; pulled read-only into `shared_entity_cache`. |
| Local verification/repair runs | Append-only local `verification_runs` (referencing immutable `local_identity.device_id`) and local repair events | Originating vault pushes via outbox with its stable client UUID. At publish time the active binding's server device registration UUID supplies server attribution. Server state transition is authoritative for the shared projection. |
| Shared verification/repair evidence | Server append-only `archive_verifications`/`archive_repairs` via RPCs | Pulled read-only into `shared_entity_cache`; never deletes or rewrites local evidence. |
| Model metadata, repositories/aliases, revisions, variants, relationships, classifications/evidence, collections/items, hide/merge state | Shared catalogue RLS editors/RPCs | Shared -> `shared_entity_cache` only in Milestone E, then read-only to the local-only UI via Python DTOs. No offline shared-catalogue editing is allowed. |
| Workspace membership and roles | Shared `workspace_members` via owner-only RPCs; workspaces manually provisioned by owner/admin in private beta | Server -> cache; authorization is read live from server on every request. No self-service workspace creation. |
| Workspace devices | Shared `devices` via device RPCs; binding-specific server registration UUID originates locally, separate from immutable local installation identity | Local registers/renames/revokes explicit server device row; server owns row ownership/revocation; pulled into cache. `local_identity.device_id` never rotates and is never reused as a server `devices.id`. |
| Workspace name/header | Shared `workspaces` (manually provisioned); bootstrap/read | Supplied at bootstrap/connection; not pushed from local; no workspace-create UI or DTO. |
| Display names | Shared `profiles.display_name`, co-member list via `list_workspace_members` | Not in change feed; fetched by membership list/bootstrap. |
| Outbox records, ownership, and publication approval | Local explicit user actions, local enqueue transactions, and local review decisions | Local-only. Ownership `(workspace_id, user_id, local installation device_id)` and durable approval states are never reassigned by sign-in, workspace selection, reconnection, or migration. |
| Sync enabled/paused state | Local explicit user action plus auth/membership/device failure result | Local-only; pauses all push and pull at workspace level. |
| Shared access tokens / refresh tokens | Auth provider + OS secure credential store | Local-only. Refresh token secured with DPAPI `CurrentUser` on Windows or a native secure store elsewhere; access token memory only. |

### 2.3 Ownership rules

- Every shared workspace-owned row belongs to exactly one workspace. RLS and
  composite foreign keys enforce workspace isolation; local data can never be
  read across workspaces.
- A server device row (`devices.id`) is owned by the Supabase user who
  registered it in that workspace and is distinct from the immutable local
  installation identity (`local_identity.device_id`). Revocation is per server
  device row and never deletes shared evidence or mutates local verification
  references. Workspaces in private beta are manually provisioned by the
  owner/admin; there is no self-service workspace creation path.
- Shared UUIDs are generated by the server except archive/verification/repair
  client-supplied identities (`archive_id`, `client_run_id`,
  `client_repair_id`) that are stable across retries. Local integer model/file/
  part IDs are never shared.
- The local system of record remains the authority for what this computer
  archived and verified. The shared projection is the authority for what the
  workspace has accepted and curated.

## 3. Workspace binding and enablement

### 3.1 One active workspace per local vault

A `vault.db` has at most one active `(workspace_id, user_id, server_device_id)`
binding at a time. The binding is a local control-plane fact, stored in a
singleton local table (planned E1 migration; see Section 6), and is not derived
from `shared_entity_cache`. The vault's immutable local installation identity
(`local_identity.device_id`) is a separate local fact: it owns local outbox
records and is referenced by append-only `verification_runs`, and it is never
rotated, reused, or sent as a server `devices.id`.

Logical binding fields:

- `workspace_id` (shared workspace UUID),
- `user_id` (authenticated Supabase user UUID),
- `server_device_id` (binding-specific server-registered device UUID, shared
  `devices.id`, owned by that user/workspace; distinct from
  `local_identity.device_id`),
- `desired_enabled` (`0`/`1`, default `0`),
- `status` (`unbound`, `bound_disabled`, `enabled`, `paused_auth`,
  `paused_membership`, `paused_device_revoked`, `paused_error`, `disconnected`),
- sanitized `status_detail` code only (never tokens, headers, paths, or raw
  exceptions),
- `bound_at`, `updated_at`, `last_success_at`.

There is no multi-workspace concurrent sync in Milestone E. One vault does not
maintain two active outboxes, two pull cursors, or two `shared_entity_cache`
files for different bindings.

### 3.2 Explicit enablement; disabled by default

Enabling synchronization on a vault requires a deliberate user action that:

1. signs in to a manually provisioned Supabase Auth account (Section 4);
2. explicitly selects and confirms one existing workspace the vault will bind
   to (workspaces are manually provisioned; there is no workspace-create step
   or endpoint);
3. reviews any pre-existing `awaiting_review` outbox records (Section 3.3) and
   explicitly approves them for that exact active workspace or excludes them
   from publication;
4. registers a binding-specific server device row (Section 5) and confirms it;
5. explicitly enables synchronization and confirms the local-first and privacy
   notice.

Until all steps complete, the vault is `unbound` or `bound_disabled` with
`desired_enabled = 0`; no publisher or puller may run. Schema migrations, first
run, manifest import, sign-in alone, or workspace selection alone never toggle
enablement on.

### 3.3 Pre-existing and unbound outbox records and publication approval

Phase 1 outbox rows were created before workspace binding existed. E1 therefore
adds nullable ownership columns to `sync_outbox` (`workspace_id`, `user_id`,
`device_id`, where `device_id` is the immutable local installation
`local_identity.device_id`) and adds a separate durable approval table,
`sync_outbox_approval`. **Persisted outbox state and publication approval are
separate facts**, and UI states are derived separately by the backend. No
`held` state is added to `sync_outbox`; persisted `sync_outbox.state` remains
exactly `pending`, `in_flight`, `done`, and `dead` (Section 6.1).

The durable approval states in `sync_outbox_approval.approval_state` are
exactly:

- `awaiting_review` - no ownership and not publishable. All pre-existing Phase 1
  rows and any row created while the vault was unbound start here with NULL
  ownership.
- `approved_for_workspace` - ownership is stamped for exactly one binding triple
  `(workspace_id, user_id, local_identity.device_id)`. Publishable only while
  that binding is active and enabled, its server device registration is active,
  and the other eligibility rules in Section 7.1 hold.
- `excluded_from_publication` - never published automatically; a sanitized
  reason is recorded (`excluded_by_user` or `legacy_v1_excluded`).

Rules:

- Rows created while the vault has an active binding are stamped with that
  exact triple and `approved_for_workspace` in the same local transaction as
  the outbox insert. They do not trigger a review prompt.
- Pre-existing rows and rows created while unbound are never claimable or
  publishable. They are visible through local DTOs as `awaiting_review` with
  entity kind, entity ID/idempotency key, payload hash, created time, and a
  display-safe summary; raw private payload content is not shown.
- Binding a workspace does **not** auto-assign `awaiting_review` rows. The user
  must run an explicit review and either approve selected rows for the **exact
  active workspace** or exclude them. Approval atomically sets the ownership
  columns and `approved_for_workspace`, recording the deciding user, time, and
  exact binding triple (`workspace_id`, `user_id`,
  `local_identity.device_id`). It changes ownership/approval only, never
  payload, idempotency key, or creation order.
- Excluding sets `excluded_from_publication` with reason `excluded_by_user`.
  Declining to approve is recorded as exclusion; rows are never silently
  deleted or reassigned to another workspace, account, or device.
- Legacy v1 evidence rows are pre-excluded with
  `excluded_from_publication` and reason `legacy_v1_excluded`; they never become
  approvable for publication through this flow (Section 6.4).

### 3.4 Switching workspace, switching account, and reconnecting

All of the following are explicit actions and share one rule: **pending
records are never reassigned automatically.**

- **Disconnect / switch workspace:** clears the active binding and auth
  session, stops sync, and removes `shared_entity_cache` for the old binding.
  Existing outbox rows keep their original `(workspace_id, user_id,
  local_identity.device_id)` ownership and approval states and remain dormant;
  `awaiting_review` rows still require explicit review and
  `excluded_from_publication` rows stay excluded. Selecting a new workspace
  creates a new binding only for new local work; old bound rows are never moved
  to the new workspace.
- **Account switching on the same vault:** signing out clears the in-memory
  token and deletes the stored refresh token. Rows bound to the previous
  account are never publishable under the new account. The new account/binding
  requires fresh explicit setup, a new binding-specific server device
  registration, and its own `shared_entity_cache`; the old cache is removed
  because row visibility differs by account role/membership. Historical rows
  keep their original ownership and approval states and can only resume if
  their original binding is explicitly restored and its server device is
  still active.
- **Workspace reconnection (same workspace, user, and local installation):**
  explicit re-authentication and confirmation restores the binding using the
  binding's existing active `server_device_id` (or a new explicit server device
  registration if the prior registration was revoked); rows owned by that
  workspace/user and the immutable `local_identity.device_id` with
  `approved_for_workspace` become eligible again subject to enablement.
  `awaiting_review` rows still require explicit review; they are never swept up
  by reconnection. `shared_entity_cache` may resume from a valid stored cursor
  only if its metadata matches the same workspace/account and cache/feed/
  payload versions; otherwise it is rebuilt by bootstrap.
- **Switching to a different workspace or account** requires a fresh
  binding-specific server device registration UUID because `devices.id` is
  globally unique and owned by one user/workspace. A vault must not reuse or
  steal another binding's device row, and `local_identity.device_id` is never
  rotated or reused as a server device UUID. Historical local
  `verification_runs.device_id` rows keep the immutable local identity recorded
  at the time; shared device evidence stays attached to its original server
  device row; historical outbox ownership stays with the old triple.
- **Replacing a revoked server device registration** is an explicit device
  action: it creates a new server `devices` row/UUID for the same workspace and
  user and updates `sync_workspace_binding.server_device_id`; it does not
  rotate `local_identity.device_id`, does not change outbox ownership or
  approval states keyed by the immutable local identity, and does not rewrite
  old shared evidence.
- Reconnection never refreshes or reorders rows, never resets a `dead` row, an
  `awaiting_review` row, or an `excluded_from_publication` row, and never
  changes an outbox row's idempotency key. Manual retry of a `dead` row
  preserves its approval state and idempotency key.

## 4. Authentication, credentials, and sessions

### 4.1 Account model

- Authentication uses **Supabase Auth** with **manually provisioned accounts**.
  Public signup is disabled. The owner/admin creates the small two-user set of
  accounts out of band before hosted use; no self-service registration or
  anonymous access exists. Each computer (vault) signs in independently and
  accesses shared data only through authenticated workspace membership enforced
  by server-side RLS/RPCs; local archive/verify/restore never requires that
  session or membership to be available.
- Private-beta accounts and workspaces are **manually provisioned** by the
  owner/admin; there is no self-service workspace creation, no workspace-create
  local DTO endpoint, and no create-workspace UI. Workspace membership remains
  owner-managed through the existing RPCs. `create_workspace` remains a
  local/test-only bootstrap; its current `authenticated` grant must be
  revoked/guarded from hosted authenticated clients before any hosted launch,
  with the exact mechanism unresolved (Section 15 item 2).
- Clients use only the publishable/anon key plus a signed-in user session. The
  local-only frontend never receives that key or token; Python owns the session
  and network calls (Section 13). `service_role`, database URLs/passwords, JWT
  signing secrets, and admin keys never enter the desktop app, outbox,
  `shared_entity_cache`, logs, or repository.
- RLS and RPC authorization are authoritative. Client-side roles or cached
  roles are display hints only.
- No account email, password, MFA secret, provider token, or auth identity
  record is copied into shared catalogue tables; `profiles` carries only a
  capped `display_name` keyed by `auth.users.id`.

### 4.2 Token and credential protection

| Credential | Storage / handling | Prohibited |
|---|---|---|
| Access token (JWT) | Python process memory only during the session. Never persisted. Passed only in the in-memory auth header for HTTPS requests. | Never in SQLite (`vault.db` or `shared_entity_cache`), config files, outbox, logs, error text, frontend DTOs, analytics, or backups. |
| Refresh token on Windows | Protected with **DPAPI `CurrentUser`** scope (Windows Data Protection API, per-user key). Only the protected blob may be stored in the OS user's credential location. | No `LocalMachine` scope, no plaintext, no shared-machine scope, no copying between Windows users/computers. |
| Refresh token on other supported platforms | Platform-native secure credential store (for example macOS Keychain or a Linux Secret Service-compatible keyring). | No plaintext/config fallback. If no native secure store is available, do not persist the refresh token; require sign-in per session and let sync pause when the in-memory session expires. |
| Publishable/anon key | Non-secret public client configuration; still not a hard-coded hosted credential in the repository. | Never use it as an authorization secret; RLS remains the barrier. |
| Telegram / HF / Connect secrets | Existing local-only protections. | Never read by sync code, exposed to the local-only frontend, or placed in shared tables/`shared_entity_cache`/outbox. |

Credential blobs are bound to the local OS user's secure profile. A database
copy, backup, or second computer cannot decrypt or reuse another user's DPAPI
`CurrentUser` blob; such restore starts signed out and paused for auth until
explicit sign-in.

### 4.3 Session lifecycle

- **Sign-in:** authenticate through the approved Supabase Auth flow, keep the
  access token in memory, and store the refresh token only in the secure store.
  Sign-in alone does not enable sync or select a workspace.
- **Refresh:** refresh proactively before expiry. If Supabase rotates the
  refresh token, update the secure store atomically with the new token before
  relying on it. Never log tokens, auth headers, or response bodies containing
  them.
- **Refresh failure:** a transient network failure while refreshing is a
  retryable condition (Section 9). A definitive auth failure (`invalid_grant`,
  401 after refresh failure, revoked/disabled account/session) clears the
  in-memory access token and invalid stored refresh token, sets the binding to
  `paused_auth`, and stops **all** synchronization (push and pull) at workspace
  level. It does not mark outbox rows dead and does not reassign them; an
  explicit sign-in resumes.
- **Sign-out / disconnect:** clear the in-memory access token, delete the
  stored refresh token, stop sync, and update binding status. Pending outbox
  rows and local archive data are untouched.
- **Membership/role failure:** if the account is no longer a workspace member,
  or a role/authorization check rejects sync work (for example a viewer trying
  to publish editor-only evidence), the binding enters `paused_membership` and
  pauses both push and pull at workspace level. No row is marked dead; the user
  must resolve membership/role explicitly and re-enable.
- **Device revocation failure:** any `device_revoked` or
  `device_not_active_or_not_owned` rejection pauses at workspace level in
  `paused_device_revoked` (Section 5). No automatic new-device bypass.

## 5. Device lifecycle

- **Identity:** a device is a local vault installation identified by a
  locally generated UUID, not hardware. `devices` stores only the UUID,
  workspace/user ownership, a user-chosen non-sensitive `label` (1-80 chars),
  `platform`, `app_version`, timestamps, and revocation state. No hostname,
  serial, MAC/IP, Windows username, machine fingerprint, or installer token is
  sent.
- **Registration:** occurs only during explicit binding/enable setup (or an
  explicit later device step) through `register_device` with the local device
  UUID as `p_device_id`. `register_device` is idempotent for the same
  workspace/user/device: it updates label/platform/app_version/last_seen_at and
  returns the existing row. A UUID owned by another user or workspace is a
  `device_conflict`; a revoked device is `device_revoked` and cannot be
  reactivated. `platform` values are generic OS names (for example `windows`).
- **Active device requirement:** `record_archive`, `record_verification`, and
  `record_repair` require an active device owned by the caller in that
  workspace. Reads are governed by workspace membership RLS.
- **Rename / revoke:** rename changes only the label. Revocation sets
  `revoked_at` irreversibly and makes future writes attributed to that device
  fail; shared archive/verification/repair evidence is retained. The current
  RPC permits only the device owner to rename or revoke their own device.
- **Replacement / lost device:** after a revocation is observed, the vault
  pauses sync and must not auto-register a fresh UUID to bypass revocation.
  The user must explicitly complete a new device registration/binding action
  after resolving why the prior device was revoked. A replacement device is a
  distinct server device row; old evidence keeps its original device link.
- **`last_seen_at`:** refreshed by explicit registration/connection or a
  low-frequency status heartbeat, not on every published outbox row, so device
  changes do not flood the change feed.
- **Change capture:** device inserts/updates/deletes are captured in the E2
  change feed for cache display (Section 10); revocation does not delete rows
  or evidence.

## 6. Local schema and remote cache (planned E1)

Milestone E0 changes no schema. E1 implements the local additions additively
through the existing numbered migration runner (with pre-migration backup and
v1-fixture upgrade tests), preserving every existing table/column/ID.

### 6.1 Local control plane in `vault.db`

Planned additive changes:

- `sync_workspace_binding` singleton table with the fields in Section 3.1
  (`id INTEGER PRIMARY KEY CHECK (id = 1)`), default `unbound` and
  `desired_enabled = 0`.
- `sync_outbox` additive nullable ownership columns `workspace_id`, `user_id`,
  `device_id` (all NULL for unbound/legacy rows), a sanitized
  `blocked_reason`/`last_error` discipline, and a deliberate `held` state (for
  example `legacy_v1_excluded`) in addition to existing
  `pending`/`in_flight`/`done`/`dead`. Existing Phase 1 rows are not rewritten
  with ownership and not enqueued/deleted by the migration.
- `local_model_shared_map` remains the only local mapping from numeric models to
  shared UUIDs, updated only from RPC receipts. Local numeric IDs remain the
  CLI/local-page handles.
- Sync-related local state contains no access token, refresh token, or
  credential blob. Secrets stay in the OS secure store/memory (Section 4).

### 6.2 Separate replaceable remote cache

- Remote catalogue data lives in a separate SQLite database file outside the
  local archive tables, named `remote_cache.db` under the ModelVault home (or
  an equivalent clearly separated, documented disposable path). It is not
  `vault.db`; there are no cross-database foreign keys to local archive rows.
- `remote_cache.db` holds derived copies of shared catalogue entities captured
  by the change feed/snapshot, plus `cache_meta` containing the active
  `workspace_id`, `cache_schema_version`, `feed_schema_version`,
  `payload_schema_version`s applied, `cursor_seq` (last applied shared `seq`,
  0 initially), `baseline_complete`, and `last_success_at`.
- Minimum logical cache shape: `(entity_kind, entity_id)` keyed rows storing the
  versioned shared row payload and applied sequence. Implementations may add
  derived query projections, but they must be rebuildable from the change feed
  or bootstrap snapshot and are never authority.
- The cache is opened read-only for catalogue display; sync code is its only
  writer. No local archive/verify/repair/restore/import command imports it, and
  no cache row is ever copied into local archive tables as truth.
- Deleting or corrupting the cache causes no local data loss: the next
  successful sync clears and rebuilds it by bootstrap. The cache is excluded
  from archive backups/migrations as non-authoritative.

### 6.3 Cache transactions and reset rules

- Each change-feed page is validated and applied in **one local transaction**
  that replaces/removes cache rows in `seq` order and updates `cursor_seq` to
  the last applied `seq`. A crash either applies the whole page and cursor or
  neither; replay is idempotent.
- Inserts and updates from the feed are applied as full-row replacements
  (upsert by `entity_kind`/`entity_id`). Deletes remove the cache row by key.
  Shared deletion/tombstone always wins in `seq` order; local merge heuristics
  are not allowed.
- On a feed/schema/payload version the client does not understand, the client
  does not apply the page, leaves the cursor unchanged, marks the cache stale
  (readable with an upgrade-needed status or hidden), and stops sync until
  upgraded. It never skips unsupported rows or guesses fields.
- Cache reset (clear `remote_cache.db` and rebuild by bootstrap) is mandatory
  on: first bind/missing cache, workspace/account change, cache corruption or
  `cache_schema_version` mismatch, unsupported or changed `feed_schema_version`,
  cursor expiry/ahead (Section 8.4), explicit "resync", or server restore.
  Clearing the cache never touches `vault.db` archive data, outbox rows, or
  mapping history.

### 6.4 Legacy v1 archives

Local legacy snapshots (`manifest_version = 1`, `inventory_sha256 = NULL`,
possibly missing file SHA-256) remain readable, verifiable, repairable, and
restorable locally exactly as before. They are **excluded from automatic
publication**:

- Migration 1 and manifest v1 import never create archive outbox rows.
- Any local verification/repair rows for a v1 archive that exist in the outbox
  are not automatically published; Milestone E holds them with
  `legacy_v1_excluded`, never invents hashes, and never fabricates a v2
  payload.
- E provides no automatic vintage backfill. Any future explicit legacy
  conversion/publication requires separate owner approval and a valid,
  reviewed payload path outside the normal publisher.

## 7. Push: outbox publication protocol

### 7.1 Claim and eligibility

A publisher (implemented later in E3/E5, feature-flagged off until explicitly
enabled) claims only rows that are:

- `state = 'pending'`,
- ownership matches the active binding triple exactly (unbound/other-workspace/
  other-user/other-device rows are never claimed),
- sync is explicitly enabled and binding is not paused,
- not held or dead,
- `next_attempt_at IS NULL OR next_attempt_at <= now`,
- all earlier rows for the same archive UUID (local dependency order) are
  `done` or otherwise explicitly resolved.

Claiming updates a small batch to `in_flight`, increments `attempts`, and
commits before any network call. No database lock is held across I/O. A local
single-flight lock ensures one publisher per vault.

### 7.2 Per-archive ordering and dependency

Outbox rows are grouped by their payload's `archive_id` (archive records,
verification runs, and repairs). Within one archive UUID, publish in strict
local creation order (`created_at, id`):

1. `archive.record` first (`ensure_repository_revision` then `record_archive`,
   saving returned shared model/repository/revision IDs to the local mapping),
2. then each `verification.record` and `repair.record` in local order.

This preserves evidence state transitions (for example a failed verify before
its repair) and avoids `archive_not_found` races. A dependent row waits while
an earlier row for the same archive is pending/in-flight/held/dead or waiting
for manual review; it is not sent early and does not mark the server error as a
new conflict. Independent archives may be published in one batch or parallel
per local policy, but bounded by batch/rate limits. Two devices publish their
own outboxes independently; server idempotency and constraints handle
concurrency.

### 7.3 Publish and success

- `archive.record`: call existing `ensure_repository_revision` then
  `record_archive` with the allowlisted payload + active workspace/device/user
  context. The server computes totals/idempotency; returned shared IDs update
  `local_model_shared_map`; immutable local snapshot/file rows never change.
- `verification.record`: call `record_verification` with client run UUID,
  archive UUID, active device UUID, exact payload counts/result/summary. Server
  state transition is authoritative.
- `repair.record`: call `record_repair` with client repair UUID, archive UUID,
  active device UUID, parts replaced, tool version. Server sets `stored` and
  clears verification cache; it never becomes `verified`.
- Success marks the row `done`, sets `published_at`, clears sanitized error,
  stores any mapping receipt atomically, and retains the row for status/history
  (no automatic purge of pending rows; completed-row compaction needs a later
  explicit policy).
- Same client UUID + identical payload replay returns the server's existing
  receipt (idempotent). Same UUID + different payload is a conflict: mark the
  row `dead`, never overwrite the server receipt or mutate a local immutable
  snapshot. A different archive UUID with the same revision+inventory is
  allowed by the server as a possible duplicate; no automatic local merge or
  deletion occurs.

### 7.4 Failure handling (see Section 9 for consolidated rules)

- Transient -> back to `pending` with preserved attempts and exponential backoff
  with jitter (base 30 s, cap 1 h; honor a sane `Retry-After` capped at 1 h).
- Auth/membership/device revocation -> pause workspace synchronization; keep
  rows pending; no dead marking, no reassignment.
- Row-specific permanent/conflict failure -> `dead` with sanitized reason for
  explicit manual review/retry after fixing the cause.
- Legacy v1 exclusion -> `held` (`legacy_v1_excluded`), not retried, not
  reported as a failed archive.
- Crash recovery: rows left `in_flight` are reclaimed after a lease timeout
  (for example 10 minutes) to `pending` with the same outbox UUID/payload;
  idempotent server RPCs make the retry safe. Never invent a new idempotency
  key.

## 8. Pull, change feed, cursor, and versioning

### 8.1 E2 server-side change capture

Milestone E2 adds the following additive server design (not implemented in
E0; see the complete matrix in Section 10):

- `public.workspace_change_state(workspace_id PK, head_seq, min_retained_seq,
  updated_at)` — one row per workspace, seeded for existing workspaces and
  ensured for new ones. `head_seq` starts at 0; `min_retained_seq` starts at 1
  and obeys `1 <= min_retained_seq <= head_seq + 1`.
- `public.workspace_changes(workspace_id, seq, entity_kind, entity_id,
  change_kind, payload_schema_version, payload jsonb, changed_at)` — primary
  key `(workspace_id, seq)`. `change_kind` is `insert`, `update`, or `delete`.
  Inserts/updates store the full safe shared row after-image in `payload`;
  deletes store a **tombstone** payload containing only the primary key fields
  needed to remove the cached row (see matrix).
- All shared mutations are captured by `AFTER INSERT/UPDATE/DELETE` row
  triggers on captured tables, regardless of whether the write came from an
  RPC, a direct editor grant, or an administrative `service_role` statement.
  Trigger functions run `SECURITY DEFINER` with empty fixed `search_path`; a
  shared helper allocates the next per-workspace sequence.
- **Commit-order correctness:** allocating a sequence performs
  `UPDATE workspace_change_state SET head_seq = head_seq + 1 ... RETURNING
  head_seq` (creating the row if needed) and inserts the change row in the same
  transaction. The counter row lock serializes writers in one workspace until
  commit, so a later transaction cannot receive a lower-visible gap and
  readers cannot advance past an uncommitted earlier sequence. A global
  identity sequence is deliberately not used because commit order would not
  match sequence order. Two-user write volume makes per-workspace serialization
  acceptable for private beta.
- Change capture is atomic: if the change-row insert fails, the source write
  transaction fails and rolls back. Triggers never include local SQLite,
  outbox, auth secrets, Telegram, paths, or fields not already allowed in the
  shared table.
- **RLS/privileges:** enable RLS on both new tables; revoke all from `public`,
  `anon`, and `authenticated`; grant no direct table or sequence privileges to
  clients (including `select`). Reads/writes happen only through the trigger
  helpers and the membership-checked pull/bootstrap RPCs (`SECURITY DEFINER`,
  fixed empty `search_path`) or `service_role` administration. `anon` has no
  access.
- **No pruning in private beta:** no code path deletes from `workspace_changes`
  or advances `min_retained_seq` in private beta. `min_retained_seq` remains 1
  for every workspace. The recovery path is still defined and tested using
  simulated pruning/administrative fixtures (Section 8.4).

### 8.2 Pull RPC and feed envelope

A membership-checked `SECURITY DEFINER` pull RPC (E2) accepts
`(p_workspace_id, p_after_seq, p_limit)` with `p_after_seq >= 0` and
`1 <= p_limit <= 100`, verifies `auth.uid()` and workspace membership (any
role, including viewer, may read), reads feed state and rows from a consistent
snapshot/lock, and returns:

```json
{
  "feed_schema_version": 1,
  "workspace_id": "uuid",
  "head_seq": 124,
  "min_retained_seq": 1,
  "after_seq": 100,
  "next_seq": 124,
  "has_more": false,
  "changes": [
    {
      "seq": 101,
      "entity_kind": "model",
      "entity_id": "uuid",
      "change_kind": "update",
      "payload_schema_version": 1,
      "payload": {"...": "full shared row or tombstone keys"},
      "changed_at": "RFC3339 UTC"
    }
  ]
}
```

- `changes` are ordered strictly ascending by `seq`; at most `p_limit` rows and
  never beyond the reported `head_seq`. `next_seq` is the last returned `seq`
  (or `p_after_seq` if empty); `has_more` is true only if more retained rows
  with `seq > next_seq` exist up to `head_seq`.
- The RPC rejects invalid/expired cursors with explicit error codes (for
  example `cursor_expired`, `cursor_ahead`) and includes safe metadata
  (`min_retained_seq`, `head_seq`); it never silently clamps or returns a
  partial delta. It also rejects malformed/unauthenticated calls.
- No active device is required for the server read authorization (matching
  member RLS), but the local client only pulls while its binding is active and
  not paused; a revoked device therefore still pauses local synchronization at
  workspace level per decision 5.

### 8.3 Pull algorithm and cache application

1. Verify the local binding is enabled/active and its cache is a completed
   baseline for the same `workspace_id`; otherwise bootstrap (Section 8.3).
2. Call pull with the stored `cursor_seq` and limit <= 100.
3. Validate `feed_schema_version`, `workspace_id`, envelope invariants, and
   every row's `entity_kind`/`payload_schema_version` support before changing
   the cache. If any is unsupported, abort without applying or advancing.
4. In one local transaction, apply all rows in ascending `seq`: `insert`/
   `update` upsert the full row payload; `delete` removes the row using the
   tombstone keys. Persist the last applied `seq` as the new `cursor_seq`.
5. Repeat while `has_more` is true; stop on empty/disabled/error.

Replayed pages are safe (upserts/tombstones idempotent by key and sequence).
The cursor never points past applied data. Local archive commands never wait
for this loop.

### 8.4 Cursor semantics and expiry recovery using `min_retained_seq`

Let `C` be the local cursor: the last successfully applied shared `seq`, with
initial value `0` for a fresh bootstrap/empty cache. Let `head_seq` be the
greatest assigned sequence and `min_retained_seq` be the smallest sequence
still retrievable from the workspace feed. The retained interval is
`[min_retained_seq, head_seq]` (empty when `min_retained_seq > head_seq`), and
the following invariants hold:

- `1 <= min_retained_seq <= head_seq + 1` (initially `min_retained_seq = 1`,
  `head_seq = 0`).
- Every change with `seq >= min_retained_seq` is retained and retrievable;
  changes with `seq < min_retained_seq` have been retired. In private beta,
  `min_retained_seq` is always `1`, so every cursor `C >= 0` is valid.
- A cursor `C` is **resumable** iff `min_retained_seq - 1 <= C <= head_seq`.
  Equivalently `C + 1 >= min_retained_seq` and `C <= head_seq`. `C = 0` is
  valid when `min_retained_seq = 1`.
- If `C + 1 < min_retained_seq`, the cursor is **expired** (one or more
  changes after `C` were retired). If `C > head_seq`, the cursor is **ahead**
  (for example server restore or mismatched workspace state) and is also
  invalid. Neither condition may be silently skipped, clamped, or treated as
  empty.

Server enforcement: the pull RPC compares `p_after_seq` against the current
`min_retained_seq`/`head_seq` from the same snapshot and raises
`cursor_expired`/`cursor_ahead` instead of returning a partial delta.

Client recovery on expiry or ahead cursor (the same path used for any stale
cache baseline):

1. Stop incremental pull immediately; do not apply partial pages and do not
   advance the cursor.
2. Mark the cache stale/read-only or clear it transactionally. Local archive,
   outbox, and mapping tables are untouched.
3. Run a full bootstrap snapshot for the active workspace (Section 8.5); on
   success replace the cache and set `cursor_seq = snapshot_seq` (the
   `head_seq` captured with the snapshot), then resume incremental pull.
4. If offline/bootstrap fails, keep the cache stale/cleared and retry bootstrap
   later with backoff; local commands continue normally.

Future pruning (not implemented in private beta) would be allowed only with a
later explicit owner approval and must delete change rows and advance
`min_retained_seq` in one transaction, keeping the invariants above. The E2/E4
tests simulate pruning to prove expiry detection and recovery.

### 8.5 Bootstrap snapshot

Bootstrap is required on first bind, missing/corrupt/old-schema cache, account
or workspace change, explicit resync, cursor expiry, cursor-ahead, or server
restore. An E2/E4 membership-checked `SECURITY DEFINER` bootstrap RPC returns a
consistent snapshot in one transaction (for example a single read-only
`REPEATABLE READ` transaction or an equivalent workspace lock) at a chosen
`snapshot_seq` equal to the feed `head_seq` read inside that same snapshot:

- workspace header (`workspaces` row),
- member list with display names from `list_workspace_members` (and roles),
- current rows for every captured shared entity in Section 10, each labeled
  with its `payload_schema_version`,
- `feed_schema_version`, `workspace_id`, `snapshot_seq`, `min_retained_seq`.

The client replaces the entire remote cache in one local transaction and sets
`cursor_seq = snapshot_seq`, `baseline_complete = 1`. Because every change
after `snapshot_seq` is retained (private beta no pruning; future retained
window enforced), incremental pull from `snapshot_seq` converges even if new
writes occur during/after the snapshot. Two-user private-beta data volume fits
one snapshot; any future pagination must preserve this single-snapshot/cursor
guarantee.

### 8.6 Change-feed and payload schema versioning

- `feed_schema_version` (integer, initial `1`) versions the envelope/RPC
  contract (`head_seq`, `min_retained_seq`, change fields, bootstrap shape).
  Clients must validate it before applying any response; an unsupported
  version stops sync and requires an app update, leaving cursor/cache intact
  or stale.
- `payload_schema_version` (integer, initial `1` per `entity_kind`) is stored
  on every change row at capture time and never rewritten. `payload` is the
  full safe shared row (or tombstone keys) for that version.
- Compatibility rules: within one `payload_schema_version`, the server may add
  new optional fields only; clients must ignore unknown fields at a version
  they support. Removing/renaming a field, changing a type/nullability, or
  changing meaning requires incrementing `payload_schema_version`. Envelope
  shape changes require incrementing `feed_schema_version`.
- Clients must declare supported versions per entity kind and must stop on any
  unknown version instead of skipping the row. Because private beta does not
  prune/rewrite history, a breaking payload version change requires clients to
  retain support for older stored rows or an explicit, owner-approved feed
  migration (outside private-beta E scope) that safely advances
  `min_retained_seq`. Historical change rows keep their original payload
  version; tombstones use the same versioning rule for their key payload.
- Cache schema versioning (`cache_schema_version`) is local and disposable:
  mismatch discards/rebuilds the remote cache; it never alters shared or local
  archive data.

## 9. Retry, conflict, and recovery rules

### 9.1 Failure classification

| Class | Examples | Push behavior | Pull/cache behavior |
|---|---|---|---|
| Transient | DNS/network timeout/TLS reset, HTTP 408/425/429, 5xx/503 paused project, temporary auth service/network error | Return row to `pending`, preserve attempts, backoff (30 s base doubling with jitter, cap 1 h; bounded `Retry-After`). Keep `last_error` as sanitized class/status code only. Never alters archive state. | Retry same cursor with backoff; cache remains last consistent state; mark last-success/stale indicator. |
| Auth pause (`paused_auth`) | Refresh token invalid/revoked, account disabled, 401 after refresh failure | Pause all workspace sync (push and pull); keep rows as-is (not dead); clear in-memory access token and invalid stored refresh token; explicit sign-in required. | Stop pull; explicit sign-in required; cursor preserved. |
| Membership/role pause (`paused_membership`) | Removed from workspace, membership/role authorization failure/RLS denial for sync work | Pause all workspace sync; rows stay pending/bound; explicit membership/role resolution and re-enable. | Stop pull; explicit resolution. |
| Device pause (`paused_device_revoked`) | `device_revoked`, `device_not_active_or_not_owned`, revoked device write rejection | Pause all workspace sync; rows stay bound/pending; explicit device resolution/re-registration action; no auto new UUID. | Stop pull even though server read RLS may allow; explicit resolution. |
| Row-specific permanent/conflict | Invalid payload/schema validation, same client UUID with different content (`*_conflict`), invalid state transition (`archive_not_damaged`, verification count mismatch), local-schema incompatibility | Mark only that outbox row `dead` with sanitized reason; dependent same-archive rows wait; other archives continue. Manual review/explicit retry may reset after cause fixed. Never overwrite server receipt/local immutable snapshot. | N/A |
| Legacy v1 exclusion | Local snapshot `manifest_version = 1` / no v2 inventory | Mark `held` with `legacy_v1_excluded`; never sent automatically; not counted as transient failure. | N/A |
| Feed/payload version unsupported | Unknown `feed_schema_version` or `payload_schema_version` | N/A | Do not apply page/advance cursor; mark cache stale/upgrade needed; stop sync until app supports the version. |
| Cursor expired/ahead | `cursor_expired` (`C + 1 < min_retained_seq`) or `cursor_ahead` (`C > head_seq`) | N/A | Never skip/clamp; clear/mark stale cache and run bootstrap snapshot; reset cursor to snapshot_seq. |

### 9.2 Conflicts

- **Same outbox client UUID, different payload:** permanent integrity conflict
  -> row `dead`; preserve evidence for manual review; never mutate local
  immutable snapshots or server receipts.
- **Same archive revision/inventory with different archive UUIDs:** allowed;
  server reports possible duplicate; local snapshots/mappings stay distinct; no
  automatic deletion/merge.
- **Shared archive state vs local state:** server state cache is authoritative
  for the shared projection; local snapshot state is authoritative locally.
  Differences are shown side by side as local vs workspace evidence; a pull
  never silently flips local `verified`/`damaged`/`stored`.
- **Shared curation edits:** shared RLS/RPC writes are authoritative; E has no
  offline shared-curation edits/queue, so there is no local-vs-remote curation
  conflict to merge. Milestone F/G write paths are out of scope here.
- **Pull sequence ordering:** server `seq` order is definitive; full-row
  upsert/tombstone replacement; no last-write-wins guessing based on client
  clocks (client timestamps are informational only).
- **Mapping conflicts:** `local_model_shared_map` is updated only from accepted
  receipts; a conflicting stored mapping requires explicit review, never
  silent overwrite of numeric IDs or reassignment of outbox rows.

### 9.3 Recovery scenarios

- **App crash/network loss during publish:** committed claim is reclaimed
  after lease timeout (10 min example) with same outbox UUID/payload; server
  idempotency returns prior receipt if the server committed before the crash.
- **App crash during pull:** page + cursor update is one local transaction;
  restart replays uncommitted page safely from same cursor.
- **Cache deleted/corrupted/old schema:** clear and bootstrap; local data
  unaffected.
- **Cursor expired/ahead/server restore:** clear/mark stale and bootstrap using
  `min_retained_seq` rules; never apply partial delta.
- **Auth/membership/device pause:** explicit user resolution and re-enable;
  pending rows remain bound and unchanged. No automatic re-registration, no
  reassignment.
- **Workspace switch/account switch/disconnect/reconnect:** explicit binding
  flow; old rows stay with old triple; new binding has its own cache; unbound
  rows still require review/approval.
- **Shared project loss/recreation:** local archives, snapshots, verification
  runs, manifests, outbox rows, and mappings remain. Republishing from local
  snapshots/outbox (where valid and workspace-bound) or a reviewed logical
  export can rebuild the projection; old canonical UUIDs remain historical
  aliases. Remote cache is discarded/rebuilt.
- **Restore of an old local `vault.db` backup:** binding/outbox state restores
  with the vault; credentials do not (DPAPI/secure store is not in the DB), so
  sync starts paused for auth and requires explicit sign-in/enablement. Remote
  cache can be rebuilt; pending rows keep their recorded ownership and are not
  silently reassigned.

## 10. E2 table-by-table change-capture matrix

Milestone E2 implements the capture design in Section 8 with two additive
shared tables (`workspace_change_state`, `workspace_changes`), trigger helpers,
and membership-checked pull/bootstrap RPCs. It does not alter the 21 existing
Milestone D tables' columns/RLS/RPC behavior and does not add private fields.
Every captured row uses `payload_schema_version = 1` with the full shared row
columns from [`SCHEMA.md`](SCHEMA.md) §2 (and the migration D definitions) as
the payload. `insert`/`update` are full-row upserts; `delete` is a key-only
tombstone. `entity_id` is the stable text cache key shown below. Cascaded
deletes fire row triggers for each removed row; multi-row RPC operations
(merge, verification state changes, etc.) emit one change per affected row in
commit order.

| Shared table | `entity_kind` | `entity_id` (cache key) | Captured change kinds | Payload / tombstone behavior | Capture path and notes |
|---|---|---|---|---|---|
| `workspaces` | - | - | none (excluded) | Workspace header (`id,name,created_at`) comes from bootstrap/connection; no update/delete RPC/grant exists. If a future rename RPC is added, add explicit capture then. | Excluded from change feed. |
| `profiles` | - | - | none (excluded) | Auth-global, self-select only; co-member display names come from `list_workspace_members` during bootstrap/membership refresh. Never contains email/password/auth secrets; no workspace sequence fan-out. | Excluded from change feed. |
| `workspace_members` | `workspace_member` | `user_id` | insert, update, delete | v1 full row (4 columns: `workspace_id,user_id,role,joined_at`); delete tombstone `{user_id}`. Changes client membership/role view; removal may be rejected if immutable evidence exists. | AFTER trigger; written by owner-only membership RPCs (and admin paths). |
| `devices` | `device` | `id` | insert, update, delete | v1 full row (all 9 columns); delete tombstone `{id}`. Captures register/rename/revoke/last_seen updates and cascade deletes (member removal). No hardware identifiers exist. | AFTER trigger; device RPCs/cascade. Refresh `last_seen_at` sparsely, not per publish. |
| `models` | `model` | `id` | insert, update | v1 full row (15 columns); includes metadata edits, `updated_at`, `state` (`active`/`hidden`/`merged`) and `merged_into_model_id`. Hard delete blocked (`models_no_delete`), so no tombstone. | AFTER INSERT/UPDATE trigger; editor grants, hide/restore/merge RPCs. |
| `repositories` | `repository` | `id` | insert, update, delete | v1 full row (9 columns); tombstone `{id}` (normal authenticated API has no delete; admin/service delete captured defensively). Rename updates row and adds alias. | AFTER trigger; `ensure_repository_revision`, editor grants, merge repoints `model_id`. |
| `repository_aliases` | `repository_alias` | `provider || ':' || alias_key` | insert, update, delete | v1 full row (7 columns: `workspace_id,provider,alias,alias_key,repository_id,first_seen_at,last_seen_at`); tombstone `{provider,alias_key}`. | AFTER trigger; `ensure_repository_revision`/editor grants; composite PK key. |
| `revisions` | `revision` | `id` | insert only | v1 full row (9 columns); immutable (`revisions_immutable` blocks update/delete), no tombstone. | AFTER INSERT trigger; `ensure_repository_revision`. |
| `revision_files` | `revision_file` | `id` | insert only | v1 full row (9 columns); immutable, no update/delete tombstone. Never includes bytes/paths outside safe public repo-relative `path`. | AFTER INSERT trigger; lazy `record_archive` alignment. |
| `model_variants` | `model_variant` | `id` | insert, update, delete | v1 full row (13 columns); delete tombstone `{id}` (editor delete or merge collapse). | AFTER trigger; editor grants and merge RPC. |
| `variant_files` | `variant_file` | `variant_id || ':' || revision_file_id` | insert, update, delete | v1 full row (4 columns: `workspace_id,variant_id,revision_file_id,role`); tombstone `{variant_id,revision_file_id}`; captures role updates and merge delete/move rows. | AFTER trigger; editor grants and merge RPC; composite PK key. |
| `model_relationships` | `model_relationship` | `id` | insert, update, delete | v1 full row (8 columns); tombstone `{id}`; captures merge repoints/collapses/deletes; only public repo IDs/URLs. | AFTER trigger; editor grants and merge RPC. |
| `classifications` | `classification` | `id` | insert, update, delete | v1 full row (10 columns); tombstone `{id}`; new method version is a new row; captures merge moves. | AFTER trigger; editor grants and merge RPC. |
| `classification_evidence` | `classification_evidence` | `id` | insert only | v1 full row (9 columns); append-only (`classification_evidence_immutable` + insert-only grant), no update/delete tombstone; capped quotes only. | AFTER INSERT trigger; editor insert. |
| `collections` | `collection` | `id` | insert, update, delete | v1 full row (9 columns); soft delete is an `update` with `deleted_at` set in payload; hard delete (currently editor grants allow) emits tombstone `{id}`. | AFTER trigger; editor grants; cache filters active by `deleted_at IS NULL`. |
| `collection_items` | `collection_item` | `collection_id || ':' || model_id` | insert, update, delete | v1 full row (7 columns: `workspace_id,collection_id,model_id,position,note,added_by,added_at`); tombstone `{collection_id,model_id}`; captures reorder/note updates and merge collapse/repoint. | AFTER trigger; editor grants and merge RPC; composite PK key. |
| `archives` | `archive` | `id` | insert, update | v1 full row (15 columns); insert `state='stored'`; updates capture state/last_verified_at transitions from verification/repair RPCs. Identity columns immutable; delete blocked (`archives_guard_change`), no tombstone. | AFTER INSERT/UPDATE trigger; `record_archive`/`record_verification`/`record_repair`. |
| `archive_files` | `archive_file` | `id` | insert only | v1 full row (12 columns); immutable (update/delete blocked), no tombstone; counts/part digests only, no message locators. | AFTER INSERT trigger; `record_archive` only. |
| `archive_verifications` | `archive_verification` | `id` | insert only | v1 full row (15 columns); append-only (update/delete blocked), no tombstone; `failure_summary` already fixed-category/capped; no locators. | AFTER INSERT trigger; `record_verification` only. |
| `archive_repairs` | `archive_repair` | `id` | insert only | v1 full row (8 columns); append-only, no tombstone; no locators. | AFTER INSERT trigger; `record_repair` only. |
| `activity_events` | `activity_event` | `id::text` | insert only | v1 full row (10 columns including allowlisted `payload` <= 4096 bytes); append-only, no update/delete tombstone; never includes `failure_summary`, raw quotes, secrets, or private paths. | AFTER INSERT trigger; `app.log_activity` via RPCs. |

Matrix summary: 21 existing shared tables; 19 captured, 2 deliberately excluded
with documented bootstrap/read paths (`workspaces`, `profiles`). The E2
additive migration must test every table's trigger capture, tombstone (where a
delete path exists), payload schema version, workspace isolation, sequence
commit ordering under concurrency, no direct client grants, and simulated
pruning with `min_retained_seq` recovery. Any future shared table/entity must
update this matrix and its payload version before being relied on by pull.

## 11. Milestone E phase map (E0-E6)

| Phase | Scope (for later approval; E0 starts none of these) |
|---|---|
| **E0** | Finalize this synchronization contract and align documentation (documentation-only, no code/SQL/auth/network). |
| **E1** | Additive local-only migration: workspace binding singleton, outbox ownership/held state, unbound review workflow, separate replaceable cache file scaffold, and sync-disabled status surfaces. No remote calls and no publisher. |
| **E2** | Additive shared migration for `workspace_change_state`/`workspace_changes`, triggers per Section 10, pull/bootstrap RPCs with cursor/version checks, privilege sweep, and disposable PostgreSQL runtime/static/doc-contract tests. Change-feed pruning remains absent. |
| **E3** | Auth session + OS secure credential store + manual account/device registration flow; feature-flagged-off outbox publisher implementing ordering, idempotency, retries, workspace pauses, held legacy v1, and conflict/dead handling. |
| **E4** | Incremental pull + bootstrap client, replaceable `remote_cache.db`, versioned payload apply, atomic cursor/cache transactions, and cursor-expiry/ahead recovery using `min_retained_seq`. |
| **E5** | Multi-device/account/workspace lifecycle hardening: switch/reconnect safeguards, device revoke/replacement, cache resync, unbound review UI/CLI, and end-to-end local-first/offline behavior. |
| **E6** | End-to-end verification, privacy/security review, two-computer synthetic integration evidence, and a separate explicit owner approval before any hosted project or sync enablement. Synchronization stays off by default until that approval. |

Every phase requires its tests and owner review before the next; none may
weaken local-first, one-workspace-per-vault, privacy, or disabled-by-default
guarantees.

## 12. Verification and test requirements (future phases)

- **E1/local:** migration backup/rollback/upgrade preserves v1 rows and all
  existing outbox IDs; unbound rows stay unbound; no auto-assignment on bind,
  account switch, reconnection, or enable; no credentials in `vault.db`; cache
  is a separate disposable file; archive/verify/restore work with sync disabled,
  offline, cache missing/corrupt, or outbox pending/dead.
- **E2/server:** run the complete static suite and disposable PostgreSQL 17.12
  runtime suite; verify every matrix table capture, full-row upsert payload,
  tombstones for every permitted delete, payload/feed version fields, trigger
  atomicity, per-workspace serialization/commit-order correctness under
  concurrent transactions, cross-workspace denial, no direct table grants,
  append-only immutability, no private fields in payloads, and simulated
  pruning/`min_retained_seq` cursor expiry rejection.
- **E3/publisher:** feature flag defaults off; token never in SQLite/logs/errors;
  DPAPI `CurrentUser`/native store tests with synthetic secrets; transient
  outages/429/5xx backoff; auth/membership/device pauses stop workspace sync and
  preserve rows; row-specific conflict -> dead; legacy v1 -> held; per-archive
  ordering; idempotent crash/retry after server commit; no local archive effect.
- **E4/pull:** bootstrap snapshot at `snapshot_seq` + incremental convergence;
  atomic page+cursor crash safety; expired/ahead cursor never applies partial
  delta and rebuilds via bootstrap; unknown feed/payload version stops without
  skipping; tombstones delete; cache schema reset; local commands never depend
  on cache.
- **E5/E6/integration:** synthetic two-account/two-device flows across all
  bind/switch/reconnect/revoke/resync cases; privacy scans; offline archive,
  verify, repair, restore unchanged; no hosted credentials or project touched
  before explicit owner approval.

## 13. Unresolved architectural questions (not blocking E0)

These are recorded for owner review; the contract above defines safe behavior
where a decision is still needed:

1. **Non-Windows platform support and credential store dependency.** Which
   platforms are "supported" for native secure credential stores (macOS
   Keychain, Linux Secret Service/libsecret, others), and is a keyring
   dependency acceptable in packaging? Fallback until decided: session-only
   refresh (no persistence) and sync pauses on expiry.
2. **Hosted provisioning and `create_workspace` guard.** The manual admin runbook
   for provisioning Supabase accounts, workspace membership, and hosted
   environment approval is still owner-led. Before any hosted launch, decide
   whether `create_workspace` is revoked/guarded in production or wrapped in a
   controlled onboarding path (S9).
3. **Auth client packaging.** Decide whether the desktop client uses a vendored
   minimal Supabase GoTrue/REST helper or a vetted SDK, and its installer/CSP/
   dependency impact (U9/S10); no choice is made by E0.
4. **Workspace-owner device revocation.** Current server RPCs let only the
   device owner revoke their own device; a workspace owner cannot revoke a lost
   partner device, and removing that member is blocked when immutable evidence
   exists. Decide before hosted E/F whether to add owner/admin device revocation
   or another recovery workflow.
5. **Member display-name freshness.** `profiles` is deliberately excluded from
   the workspace change feed (self-select privacy and no cross-workspace
   fan-out). Decide whether a future additive capture or periodic member-list
   refresh is sufficient when a display name changes without membership change.
6. **Repository rename propagation from local archives.** The existing
   `ensure_repository_revision` supports rename aliases via
   `p_previous_repo_id`, but the local archive outbox payload carries only the
   current source repo. Before E3 live publication, decide how (or whether) a
   local rename observation supplies previous repo identity without breaking
   idempotency or creating a duplicate model.
7. **Collection hard-delete/activity semantics (S7).** E2 captures both
   `deleted_at` soft-delete updates and hard-delete tombstones, preserving
   correctness either way; the owner still needs to decide whether hard delete
   should be revoked and whether collection/classification activity events
   must be emitted, which affects Milestone F/G UI expectations.
8. **Future pruning retention policy.** Private beta forbids pruning; a future
   retention window, tombstone lifetime, `min_retained_seq` advancement job,
   and monitoring/quota policy need separate owner approval and tests.

## Appendix A. Owner-approved decision traceability

### A.1 Locked decisions (28 December 2026)

| # | Locked decision | Contract sections |
|---|---|---|
| 1 | One active workspace per local vault | §1 (3), §2.1, §3.1, §3.4 |
| 2 | Supabase Auth with manually provisioned accounts; public signup disabled | §2.1, §4.1 |
| 3 | DPAPI `CurrentUser` refresh-token protection on Windows; native secure stores elsewhere; access token memory-only | §2.1, §2.2, §4.2, §4.3 |
| 4 | Legacy v1 archives excluded from automatic publication | §1 (8), §3.3, §6.4, §9.1 |
| 5 | Auth, membership, and device-revocation failures pause sync at workspace level | §4.3, §5, §7.4, §9.1, §9.3 |
| 6 | Offline shared-catalogue editing deferred | §1 (7), §2.2, §6.2, §9.2 |
| 7 | No change-feed pruning during private beta; cursor-expiry recovery via `min_retained_seq` | §1 (9), §8.1, §8.4, §8.6, §9.1, §13 (8) |
| 8 | Change-feed payloads schema-versioned | §8.1, §8.2, §8.6, §10 |
| 9 | Existing/offline outbox records never silently assigned to a newly selected workspace; explicit review/approval required | §3.2, §3.3, §3.4, §7.1, §9.3 |
| 10 | Account switching/workspace reconnection never silently reassigns pending records | §3.4, §6.2, §9.3 |
| 11 | Remote catalogue data in a separate, replaceable local cache | §1 (6), §2.2, §6.2, §6.3, §8.4 |
| 12 | Synchronization disabled by default until explicitly enabled and approved | §1 (4), §3.2, §7.1, §11 |
| 13 | Public website auth and catalogue UI remain in Milestone F | §1 non-goals, §2.2, §9.2, §11 |

### A.2 E0 documentation refinements

| # | Refinement | Contract sections |
|---|---|---|
| 1 | Authority and ownership model | §2 (zones, field authority, ownership rules) |
| 2 | Authentication and device lifecycle | §4, §5 |
| 3 | Retry, conflict, and recovery rules | §7.4, §9 |
| 4 | Complete table-by-table E2 change-capture matrix | §8.1, §10 (all 21 shared tables) |
| 5 | Change-feed payload schema versioning | §8.1, §8.2, §8.6 |
| 6 | Cursor-expiry recovery using `min_retained_seq`; no private-beta pruning | §1 (9), §8.4, §9.1, §13 (8) |
