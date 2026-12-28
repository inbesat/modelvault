# Privacy allowlist

This is a hard boundary, not a best-effort redaction guide. Local SQLite,
Telegram, local manifests/exports, and the sync outbox may contain private
locators needed for recovery. The shared catalogue (future Supabase) may contain
only the allowlisted metadata below, and outbox payloads are already filtered to
that metadata so a publisher does not have to decide what is safe.

## 1. Data zones

| Zone | Examples | Privacy |
|---|---|---|
| Local SQLite `$MODELVAULT_HOME/vault.db` | numeric model IDs, channel, manifest message ID, part message IDs, drive paths, mirror repo names, events, outbox, verification runs, workspace binding | Device-local/private. Never sync this file. |
| Telegram channel | part messages, manifest messages (with `storage.channel` + `part_messages`), captions | Private channel only. Messages/IDs never copied to shared catalogue. |
| Local manifest cache / drive export manifest | manifest v2 document including `storage` binding and part message IDs | Private recovery file. Treat like `.modelvault`; do not share or publish. |
| Sync outbox rows (local) | sanitized shared payloads + retry metadata + workspace/user/device ownership | Already publishable shape (no locators/secrets). Still local until published; unbound rows require explicit review. |
| Remote catalogue cache (local, separate replaceable file) | derived copies of shared catalogue rows, feed schemas, pull cursor, workspace id | Derived/disposable, read-only for display. Same allowlist as shared rows; never contains local archive truth, Telegram/drive locators, outbox secrets or credentials. Deleting it loses no local data. |
| OS secure credential store / memory | DPAPI `CurrentUser`-protected refresh token on Windows or native secure store elsewhere; access token in memory only | Local-only secrets. Never written into `vault.db`, `remote_cache.db`, outbox payloads, logs, or shared tables. |
| Shared Supabase catalogue | workspace/catalogue metadata, archives, files, verifications, sanitized activity | Visible to workspace members; treat as public-to-workspace only; no private locators, no model bytes. |

## 2. Never allowed in shared database, shared activity, or outbox payloads

The following keys and values are forbidden in every shared table column,
activity payload, outbox payload, error summary, and future website JSON:

**Telegram and session secrets**
- `channel`, `channel_id`, Telegram peer IDs, `message_id`, `manifest_message`,
  `manifest_message_id`, `part_messages`, `message_ids`, `access_hash`.
- Telegram `api_id`, `api_hash`, bot tokens, phone numbers, login codes, session
  strings/files, `telegram.session`, DPAPI blobs/`dpapi:*`, `TELEGRAM_*` config
  values, account usernames or display names not deliberately entered as
  non-sensitive device labels.

**Storage and machine locators**
- Drive/local filesystem path fields: `location`, `folder`, local `path`/`file_path`
  (destination/folder paths), `root`, `drive`, `mount`, `destination`, Windows
  paths (`C:\...`, `\\server\...`), UNC paths, username/home directory,
  `%USERPROFILE%`, temp paths. A repo-relative public source `files[].path` is
  explicitly allowed by Sections 3 and 4; it is not a local filesystem path.
- Private Hugging Face mirror repo names/URLs or mirror tokens; HF write tokens
  (`hf_...`), cookies, authorization headers. A public source repository/model
  card URL is allowed where specified; private mirror identifiers are not.
- Pairing tokens/codes, Connect-to-PC fingerprints/tokens, `site.json` contents,
  local helper session tokens, installer paths, device hardware serials, MAC
  addresses, IP addresses.

**Content and bytes**
- Model weights, tensors, part bytes, archives, downloaded files, base64 model
  data, full model card HTML/markdown blobs, repository code, tokenizer files, or
  arbitrary file contents. Only capped metadata/quotes are allowed.
- Raw exception tracebacks, stack traces, local log tails, debug dumps, process
  command lines, environment variables, HTTP request/response headers that may
  carry auth, or filesystem listings.

**Credentials generally**
- Supabase `service_role` keys, secret keys, database URLs/passwords, JWT signing
  secrets, OAuth refresh/access tokens, SMTP/email credentials, any API key or
  bearer token. Only the Supabase publishable/anon key may ever be used by a
  future web client, and it is not an authorization secret; RLS is the barrier.
- Auth user emails/passwords/MFA/provider tokens are never copied into public
  tables; `profiles` stores only `display_name` keyed by `auth.users.id`.

**Local identifiers not needed in shared data**
- Local integer `models.id`/`files.id`/`parts.id` numbers. Shared uses UUIDs.
  `archive_id` (a client-generated UUID) and `client_run_id`/`client_repair_id`
  are allowed because they are stable shared identities, not local addresses.

## 3. Shared table field allowlist

Only these shared fields may be populated; every table also has `workspace_id`,
server IDs, and timestamps as defined in [`SCHEMA.md`](SCHEMA.md):

| Table | Allowed non-key content summary |
|---|---|
| `workspaces` | `name` (length-capped, no sensitive identifiers) |
| `profiles` | `display_name` |
| `workspace_members` | `role`, `joined_at` |
| `devices` | `id` UUID, `label` (user-chosen non-sensitive, capped), `platform`, `app_version`, `last_seen_at`, `revoked_at`, `created_at` |
| `models` | `id`, `name`, `developer`, `summary`, `model_type`, `architecture`, `parameter_count`, `context_length`, `state`, `slug`, `merged_into_model_id`, audit ids/timestamps |
| `repositories` | `id`, `model_id`, `provider`, public `repo_id`/`repo_key`, timestamps |
| `repository_aliases` | `provider`, public `alias`/`alias_key`, `repository_id`, timestamps |
| `revisions` | `id`, `repository_id`, `commit_sha`, `license_raw`, `license_spdx`, `gated`, `source_published_at`, `first_seen_at` |
| `revision_files` | `id`, `revision_id`, public repo-relative `path`/`path_key`, `size_bytes`, nullable `sha256`/`git_sha1`, `created_at` |
| `model_variants` | `id`, `model_id`, capped `label`, `format`, `quantization`, `parameter_count`, `is_primary`, `evidence_kind`, capped `evidence_note`, `derived_from_variant_id`, timestamps |
| `variant_files` | `variant_id`, `revision_file_id`, `role` |
| `model_relationships` | `id`, `model_id`, `related_model_id` or public `related_repo_id`, `relation`, public `evidence_url`, `created_at` |
| `classifications` | `id`, `model_id`, `scheme`, `method_version`, `label`, `assessed_revision_id`, `assessed_by`, `assessed_at`, capped `notes` |
| `classification_evidence` | `id`, `classification_id`, `kind`, capped `quote`, public `source_url`, `source_revision_id`, `captured_at`, `content_sha256` |
| `collections` | `id`, `name`, `slug`, capped `description`, `created_by`, timestamps, `deleted_at` |
| `collection_items` | `collection_id`, `model_id`, `position`, capped `note`, `added_by`, `added_at` |
| `archives` | `id` (archive UUID), `revision_id`, `inventory_sha256`, `state`, `file_count`, `part_count`, `total_bytes`, `manifest_version`, `manifest_sha256`, `created_by`, `created_by_device_id`, timestamps |
| `archive_files` | `id`, `archive_id`, `revision_file_id`, public repo-relative `path`/`path_key`, `size_bytes`, nullable `sha256`/`git_sha1`, `part_size`, `part_count`, `parts_sha256` |
| `archive_verifications` | `id`, `archive_id`, `device_id`, `client_run_id`, `source_kind` (`telegram`), `result`, counts/bytes, capped `tool_version`, sanitized capped `failure_summary`, timestamp fields |
| `archive_repairs` | `id`, `archive_id`, `device_id`, `client_repair_id`, `parts_replaced`, capped `tool_version`, `recorded_at` |
| `activity_events` | `id`, `actor_user_id`, `device_id`, `kind`, entity UUIDs, allowlisted `payload` JSON, `created_at` |

Notes:

- Public repo-relative source paths are catalogue metadata (they describe the
  public HF repository and are needed to identify files). They must still pass
  safe-path validation and are rendered as text. First-run/local destination
  paths are never shared.
- `license_raw`/`license_spdx` are capped source metadata, not legal advice.
- `quote`/classification evidence and model summaries/card quotes are untrusted,
  length-capped, and rendered as text only (never HTML, never executed).

## 4. Outbox payload allowlist by operation

Every outbox payload is a JSON object whose exact keys are checked at enqueue
time. `payload_sha256` is the canonical JSON hash. No nested `storage` object, no
top-level manifest compatibility `repo` alias, no manifest bytes, no local
filesystem paths, no Telegram message IDs/channel, no tokens, no exception
tracebacks. `files[].path` is copied only from validated repo-relative snapshot
paths, never from drive/cache/destination paths.

### `archive` / `record` (`entity_id = archive UUID`)

```json
{
  "archive_id": "uuid",
  "source": {
    "provider": "huggingface",
    "repo": "owner/model",
    "repo_key": "owner/model",
    "revision": "40-lower-hex",
    "license": "raw license or null",
    "gated": false
  },
  "manifest_version": 2,
  "created_at": "RFC3339 UTC",
  "inventory_sha256": "64-lower-hex",
  "file_count": 4,
  "part_count": 7,
  "total_bytes": 12345,
  "files": [
    {
      "path": "repo-relative/path",
      "path_key": "normalized-key",
      "size_bytes": 100,
      "sha256": "64-lower-hex",
      "git_sha1": null,
      "part_size": 1887436800,
      "part_count": 1,
      "parts_sha256": "64-lower-hex"
    }
  ]
}
```

For legacy v1 snapshots, `manifest_version` is 1 and nullable `sha256` may be
present only if genuinely known, but **legacy v1 archives are excluded from
automatic publication** in Milestone E: the publisher never auto-publishes them,
any existing legacy outbox rows are held with `legacy_v1_excluded`, and no
missing file hashes are ever invented. Any future explicit legacy conversion or
publication path requires separate owner approval. `files` are sorted by path.

### `verification` / `record` (`entity_id = client_run_id`)

```json
{
  "client_run_id": "uuid",
  "archive_id": "uuid",
  "source_kind": "telegram",
  "result": "passed | failed | error",
  "checked_files": 4,
  "checked_parts": 7,
  "checked_bytes": 12345,
  "tool_version": "modelvault 1.0.0",
  "failure_summary": "capped sanitized text or null",
  "started_at": "RFC3339 UTC",
  "finished_at": "RFC3339 UTC or null"
}
```

`failure_summary` is built by the local app from a small set of category strings
(for example "file hash mismatch", "part missing", "connection failed"), never
from raw exception text; it contains no Telegram message/channel IDs, local paths,
tokens, session data, or tracebacks and is capped at 500 characters. If outbox
payload validation fails, the local archive/verify/repair operation still succeeds
and no unsafe payload is written.

### `repair` / `record` (`entity_id = client_repair_id`)

```json
{
  "client_repair_id": "uuid",
  "archive_id": "uuid",
  "parts_replaced": 2,
  "tool_version": "modelvault 1.0.0",
  "recorded_at": "RFC3339 UTC"
}
```

No part message IDs, channel, source URL, or replacement locations.

## 5. Activity payload allowlist

Activity payloads are small (server cap 4096 bytes) and use an explicit per-kind
allowlist; reject unknown keys or oversized values.

| Event kind | Allowed payload keys |
|---|---|
| `model.created`, `model.updated`, `model.hidden`, `model.restored` | `name`, `developer`, `changed_fields` (array of known field names), `merged_into_model_id` (for merge) |
| `model.merged` | `source_model_id`, `target_model_id` |
| `repository.linked`, `repository.renamed` | `repository_id`, `provider`, `repo_id`, `old_repo_id` (public names only) |
| `archive.recorded` | `archive_id`, `revision_id`, `inventory_sha256`, `file_count`, `part_count`, `total_bytes`, `manifest_version`, `state` |
| `archive.verification.recorded` | `archive_id`, `client_run_id`, `source_kind`, `result`, `checked_files`, `checked_parts`, `checked_bytes`, `tool_version` |
| `archive.repaired` | `archive_id`, `client_repair_id`, `parts_replaced`, `tool_version` |
| `classification.recorded` | `model_id`, `scheme`, `method_version`, `label` |
| `collection.created`, `collection.updated`, `collection.deleted` | `collection_id`, `name` (capped) |
| `collection.item.added`, `collection.item.removed` | `collection_id`, `model_id`, `position` |

These are product activity entries, not a tamper-proof audit log. They never
include failure summaries, raw quotes, private paths, or message IDs.

## 6. Enforcement in Phase 1 and beyond

- Phase 1's outbox writer constructs payloads from an explicit field whitelist
  (not by deleting keys from a larger dict) and validates key sets, types, hash
  shapes, and canonical JSON before insert. Tests scan outbox rows and recursive
  payload keys/values against forbidden patterns (`channel`, `message_id`,
  `location`, `folder`, `password`, `token`, `api_hash`, `drive`, `C:\`, private
  mirror names, etc.).
- Portable manifest `storage` blocks and the top-level `repo` compatibility alias
  are local manifest-only. `make_manifest` builds them for local/Telegram/export;
  outbox builders never accept or copy those fields (only allowlisted
  `source.repo`/`repo_key` are copied).
- Shared RPCs validate payload/activity key allowlists server-side too; clients
  are not trusted to be the only guard.
- `.modelvault` contents, config files, session files, and real user credentials
  are never read during tests or development; all trials use
  `MODELVAULT_HOME=%TEMP%\modelvault-catalogue-dev` and synthetic fixtures.
- Secret scanning before every commit checks for tokens/keys and accidental files
  (`.modelvault`, `vault.db`, `remote_cache.db`, `config.json`, session files,
  `.env`, private keys).
- The remote catalogue cache and change-feed payloads use the same allowlisted
  shared row data only; credentials never enter either SQLite database, and
  local archive tables are never populated from the remote cache.
- If a field is not explicitly allowed in this document, it is not shared.
