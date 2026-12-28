# Schema and data dictionary

This is the final contract for the shared catalogue schema and its mapping to the
local SQLite foundation. The shared schema is PostgreSQL (Supabase later); the
Milestone D migrations in `supabase/migrations/` implement these 21 tables and
were runtime-verified on disposable PostgreSQL 17.12 (see
[`SHARED_CATALOGUE_FOUNDATION.md`](SHARED_CATALOGUE_FOUNDATION.md)); no hosted
Supabase project is configured or migrated. Milestone E2's planned additive
change-capture tables (`workspace_change_state`, `workspace_changes`), triggers
and pull/bootstrap RPCs are **not** part of this Milestone D schema; they are
specified in [`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §8 and §10 and are not yet
implemented. Milestone E0 is documentation-only.

## 1. Conventions

- **Shared schema:** `public` for catalogue tables; helpers in `app`.
- **Workspace scope:** every workspace-owned table has `workspace_id uuid not
  null references public.workspaces(id)`. Parent tables have a
  `UNIQUE (workspace_id, id)` key; children use composite foreign keys
  `(workspace_id, parent_id) REFERENCES parent(workspace_id, id)` so cross-workspace
  links are impossible even if an RLS policy is misconfigured.
- **Identifiers:** UUID primary keys. Shared rows keep server UUIDs; locally
  created archives use a client-generated UUID written into manifest v2. UUIDs are
  opaque; display ordering never depends on UUID ordering.
- **Time:** `timestamptz` on the server, defaulted to `now()`. Client clocks are
  informational fields named `client_*_at` or `started_at`/`finished_at`;
  ordering uses server `recorded_at`/`created_at`.
- **Enums:** `text NOT NULL CHECK (...)` rather than PostgreSQL enum types, so
  values can evolve without migrations that rewrite types.
- **Untrusted text:** model/card/repo/collection text is untrusted. Length caps
  are enforced; it is rendered as text (never HTML) and never executed. Quotes in
  evidence are capped; full cards are not stored.
- **Hashes:** lowercase hex with CHECK regexes (`^[0-9a-f]{64}$` for SHA-256,
  `^[0-9a-f]{40}$` for commit/git SHA-1). Missing values are `NULL`, never
  fabricated.
- **Pagination:** every list API uses an explicit limit (at most 100) and a stable
  cursor such as `(updated_at, id)`; never rely on PostgREST's row cap.
- **`path_key`:** exact shared normalization
  `unicodedata.normalize("NFKC", path).casefold()` (no other case folding or
  separator rewriting). Clients compute it with the same helper as SQLite; the
  server/RPC validates shape and uniqueness against identical fixtures.

## 2. Shared PostgreSQL tables and data dictionary

Every table below also has `workspace_id`, except `workspaces` itself, `profiles`
(global auth profile), and `activity_events.id` is a `bigint generated always as
identity primary key`. Tables list the non-workspace columns; constraints and
indexes are part of the contract.

### Tenancy and identity

#### `workspaces`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK, default `gen_random_uuid()` |
| `name` | `text` | NOT NULL, `1 <= length(name) <= 120` |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

No Telegram IDs, channel names/IDs, emails, or HF tokens. One shared workspace for
the owner and friend initially; the table allows a future personal workspace
without a rewrite. No open signup; creation is controlled bootstrap/admin.

#### `profiles`
| Column | Type | Rules |
|---|---|---|
| `user_id` | `uuid` | PK, `REFERENCES auth.users(id) ON DELETE CASCADE` |
| `display_name` | `text` | NULL or `length <= 120` |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

Supabase Auth owns identity. Emails, password hashes, provider tokens, and MFA
secrets are never copied here. Self-select/update; co-member display names come
from a narrow view/RPC. No anonymous access.

#### `workspace_members`
| Column | Type | Rules |
|---|---|---|
| `workspace_id` | `uuid` | PK part, FK `workspaces(id)` |
| `user_id` | `uuid` | PK part, FK `profiles(user_id)` (or `auth.users`) |
| `role` | `text` | NOT NULL, CHECK in `('owner','editor','viewer')` |
| `joined_at` | `timestamptz` | NOT NULL default `now()` |

`PRIMARY KEY (workspace_id, user_id)`, index `(user_id)`. RLS select: own row or
co-members in a workspace where caller is a member. All writes via owner-only RPC;
at least one owner must remain. No invitations/teams/per-model ACLs in v1.

#### `devices`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK, generated when a device is first registered |
| `user_id` | `uuid` | NOT NULL, part of FK to `workspace_members(workspace_id, user_id)` |
| `label` | `text` | NOT NULL, `1 <= length <= 80`, user-chosen non-sensitive |
| `platform` | `text` | NULL or `length <= 40` (for example `windows`) |
| `app_version` | `text` | NULL or `length <= 40` |
| `last_seen_at` | `timestamptz` | NULL |
| `revoked_at` | `timestamptz` | NULL |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

No secret token, pairing code, or hardware serial. Indexes `(workspace_id,
revoked_at)` and `(user_id)`. Workspace members select; device owner renames/revokes
through RPC. `UNIQUE (workspace_id, id)` for composite FKs.

### Catalogue and identity

#### `models` (logical catalogue entry)
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK, default `gen_random_uuid()` |
| `name` | `text` | NOT NULL, `1 <= length <= 200` |
| `developer` | `text` | NULL or `length <= 120` |
| `summary` | `text` | NULL or `length <= 4000` |
| `model_type` | `text` | NULL or `length <= 80` |
| `architecture` | `text` | NULL or `length <= 120` |
| `parameter_count` | `bigint` | NULL or `>= 0` |
| `context_length` | `integer` | NULL or `> 0` |
| `state` | `text` | NOT NULL default `'active'`, CHECK in `('active','hidden','merged')` |
| `slug` | `text` | NULL or `length <= 120`; URL convenience, not identity |
| `merged_into_model_id` | `uuid` | NULL, composite FK to another model in same workspace |
| `created_by` | `uuid` | NULL, FK `profiles(user_id)` |
| `created_at` | `timestamptz` | NOT NULL default `now()` |
| `updated_at` | `timestamptz` | NOT NULL default `now()` |

Constraints: `CHECK (state <> 'merged' OR merged_into_model_id IS NOT NULL)`;
`CHECK (merged_into_model_id IS NULL OR merged_into_model_id <> id)`; composite FK
`(workspace_id, merged_into_model_id) REFERENCES models(workspace_id, id)`;
partial unique `(workspace_id, slug) WHERE slug IS NOT NULL`. Do not hard-unique
`name`. No `archive_status`, `verified`, license, repo, or channel columns here.
Indexes: `(workspace_id, state)`, `(workspace_id, updated_at DESC, id)`.
Hard delete is denied; hidden/merged require guarded RPC/update. Archives/files are
never deleted by hiding or merging.

#### `repositories`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `model_id` | `uuid` | NOT NULL, composite FK with workspace to `models` |
| `provider` | `text` | NOT NULL default `'huggingface'`, CHECK `= 'huggingface'` |
| `repo_id` | `text` | NOT NULL, provider-canonical case, `1 <= length <= 256` |
| `repo_key` | `text` | NOT NULL, normalized key, `1 <= length <= 256` |
| `first_seen_at` | `timestamptz` | NOT NULL default `now()` |
| `last_seen_at` | `timestamptz` | NOT NULL default `now()` |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

`UNIQUE (workspace_id, id)`, `UNIQUE (workspace_id, provider, repo_key)`, index
`(workspace_id, model_id)`. One repository belongs to one logical model in v1; one
model may have several repositories. `repo_key` is the frozen canonicalization of
the provider name (ASCII case-fold/trim; resolve case via HF's returned `info.id`
when known). Repository create/rename goes through `ensure_repository_revision`
and atomically records old keys as aliases. A rename never creates a second
logical model/revision.

#### `repository_aliases`
| Column | Type | Rules |
|---|---|---|
| `provider` | `text` | NOT NULL, CHECK `= 'huggingface'`; PK part |
| `alias` | `text` | NOT NULL, `1 <= length <= 256` |
| `alias_key` | `text` | NOT NULL, `1 <= length <= 256`; PK part |
| `repository_id` | `uuid` | NOT NULL, composite FK with workspace to `repositories` |
| `first_seen_at` | `timestamptz` | NOT NULL default `now()` |
| `last_seen_at` | `timestamptz` | NOT NULL default `now()` |

`PRIMARY KEY (workspace_id, provider, alias_key)`, `UNIQUE (workspace_id,
repository_id, alias_key)`, index `(repository_id)`. RPC rejects an alias whose key
equals another repository's current `repo_key` (uniqueness spanning two tables is
enforced by the RPC/RPC code, tested with two repos).

#### `revisions`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `repository_id` | `uuid` | NOT NULL, composite FK with workspace |
| `commit_sha` | `char(40)` | NOT NULL, lowercase hex 40, CHECK regex |
| `license_raw` | `text` | NULL or `length <= 200` |
| `license_spdx` | `text` | NULL or `length <= 80`, normalized candidate not legal advice |
| `gated` | `boolean` | NOT NULL default `false` |
| `source_published_at` | `timestamptz` | NULL |
| `first_seen_at` | `timestamptz` | NOT NULL default `now()` |

`UNIQUE (workspace_id, id)`, `UNIQUE (workspace_id, repository_id, commit_sha)`,
index `(repository_id, first_seen_at DESC)`. Immutable after registration: if a
re-inspection returns a different file list for the same commit, flag a conflict
instead of updating files. No separate license lookup table in v1.

#### `revision_files` (source inventory)
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `revision_id` | `uuid` | NOT NULL, composite FK with workspace |
| `path` | `text` | NOT NULL, `1 <= length <= 1024`, no NUL/control/backslash/`..` segment |
| `path_key` | `text` | NOT NULL, Windows-safe normalized key, `1 <= length <= 1024` |
| `size_bytes` | `bigint` | NOT NULL, `>= 0` |
| `sha256` | `char(64)` | NULL or lowercase hex 64 |
| `git_sha1` | `char(40)` | NULL or lowercase hex 40 |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

`CHECK (sha256 IS NOT NULL OR git_sha1 IS NOT NULL)`. `UNIQUE (workspace_id,
revision_id, path)`; intentionally **no** unique on `(revision_id, path_key)` because
a raw source revision may contain two files colliding only on Windows while the
user archives a safe subset. Indexes `(revision_id)`, `(workspace_id, sha256) WHERE
sha256 IS NOT NULL`. No bytes, download URLs, or local cache paths.

#### `model_variants`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `model_id` | `uuid` | NOT NULL, composite FK with workspace |
| `label` | `text` | NOT NULL, `1 <= length <= 160` |
| `format` | `text` | NOT NULL, CHECK in `('safetensors','gguf','pytorch','onnx','mlx','other')` |
| `quantization` | `text` | NULL or `length <= 80` |
| `parameter_count` | `bigint` | NULL or `>= 0` |
| `is_primary` | `boolean` | NOT NULL default `false` |
| `evidence_kind` | `text` | NOT NULL, CHECK in `('declared','inferred_filename','manual')` |
| `evidence_note` | `text` | NULL or `length <= 500` |
| `derived_from_variant_id` | `uuid` | NULL, same workspace/model, not self |
| `created_at`/`updated_at` | `timestamptz` | NOT NULL default `now()` |

`UNIQUE (workspace_id, id)`, `UNIQUE (workspace_id, model_id, label)`, partial
unique `(workspace_id, model_id) WHERE is_primary`. Composite self-FK
`(workspace_id, derived_from_variant_id) REFERENCES model_variants(workspace_id,id)`;
CHECK self-reference disallowed. A null derivation means unknown; do not invent
lineage. Variant labels are curated/inferred metadata, never archive identity.

#### `variant_files`
| Column | Type | Rules |
|---|---|---|
| `variant_id` | `uuid` | PK part, composite FK with workspace to `model_variants` |
| `revision_file_id` | `uuid` | PK part, composite FK with workspace to `revision_files` |
| `role` | `text` | NOT NULL default `'other'`, CHECK in `('weights','config','tokenizer','mmproj','adapter','index','other')` |

`PRIMARY KEY (workspace_id, variant_id, revision_file_id)`; indexes
`(revision_file_id)`, `(workspace_id, variant_id)`. A variant may span revisions;
all files in one variant must belong to the same logical model (enforced by
RPC/trigger through revision → repository → model). Shards and `mmproj` are roles
within a variant, not separate variants.

#### `model_relationships`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `model_id` | `uuid` | NOT NULL, composite FK with workspace |
| `related_model_id` | `uuid` | NULL, composite FK with workspace |
| `related_repo_id` | `text` | NULL, `1 <= length <= 256` |
| `relation` | `text` | NOT NULL, CHECK in `('base_model','finetune','adapter','merge','same_as')` |
| `evidence_url` | `text` | NULL or `length <= 1000`, public URL only |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

`CHECK (num_nonnulls(related_model_id, related_repo_id) = 1)` and
`related_model_id IS DISTINCT FROM model_id`. Unique expression index on
`(workspace_id, model_id, relation, coalesce(related_model_id::text,
lower(related_repo_id)))`. This can reference an unarchived public base repo
without creating a hidden catalogue row.

### Classification and curation

#### `classifications`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `model_id` | `uuid` | NOT NULL, composite FK with workspace |
| `scheme` | `text` | NOT NULL, `1 <= length <= 80` (e.g. `abliteration_evidence`) |
| `method_version` | `integer` | NOT NULL, `>= 1` |
| `label` | `text` | NOT NULL, `1 <= length <= 80` |
| `assessed_revision_id` | `uuid` | NULL, composite FK with workspace to `revisions` |
| `assessed_by` | `uuid` | NULL, FK `profiles(user_id)` or `'system'` label in notes |
| `assessed_at` | `timestamptz` | NULL |
| `notes` | `text` | NULL or `length <= 1000` |

`UNIQUE (workspace_id, model_id, scheme, method_version)`; a new method version
creates a new row, preserving history. Label validity is per scheme (RPC/app
check); for the initial scheme labels are `documented`, `claimed`, `unclear`,
`contradicted`, `not_mentioned`. Indexes `(workspace_id, scheme, label)`,
`(model_id, scheme, method_version DESC)`. No numeric confidence unless a real
calibration method exists.

#### `classification_evidence`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `classification_id` | `uuid` | NOT NULL, composite FK with workspace |
| `kind` | `text` | NOT NULL, CHECK in `('model_name','tag','card_quote','denial_quote','file_inventory','manual','runtime_test')` |
| `quote` | `text` | NULL or `length <= 1000` |
| `source_url` | `text` | NULL or `length <= 1000`, public URL |
| `source_revision_id` | `uuid` | NULL, composite FK with workspace |
| `captured_at` | `timestamptz` | NULL |
| `content_sha256` | `char(64)` | NULL or lowercase hex 64 |

Index `(classification_id)`. Stores capped quotes/patterns/method version, not full
cards or HTML. `runtime_test` is reserved for genuine future testing; filename/tag
claims never become "tested".

#### `collections`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `name` | `text` | NOT NULL, `1 <= length <= 160` |
| `slug` | `text` | NULL or `length <= 160` |
| `description` | `text` | NULL or `length <= 2000` |
| `created_by` | `uuid` | NULL, FK `profiles(user_id)` |
| `created_at`/`updated_at` | `timestamptz` | NOT NULL default `now()` |
| `deleted_at` | `timestamptz` | NULL (soft delete) |

`UNIQUE (workspace_id, id)`, partial unique `(workspace_id, slug) WHERE slug IS
NOT NULL AND deleted_at IS NULL`. No public share links in v1.

#### `collection_items`
| Column | Type | Rules |
|---|---|---|
| `collection_id` | `uuid` | composite FK with workspace and PK part |
| `model_id` | `uuid` | composite FK with workspace and PK part |
| `position` | `integer` | NOT NULL default `0`, `>= 0` |
| `note` | `text` | NULL or `length <= 500` |
| `added_by` | `uuid` | NULL, FK `profiles(user_id)` |
| `added_at` | `timestamptz` | NOT NULL default `now()` |

`PRIMARY KEY (workspace_id, collection_id, model_id)`; indexes `(collection_id,
position, added_at)`, `(workspace_id, model_id)`. Position is not unique; reorder
is easy without deferrable constraints. Merge repoints/deduplicates items and logs
activity.

### Archive, files, and verification

#### `archives`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK, generated locally when an archive is completed/registered |
| `revision_id` | `uuid` | NOT NULL, composite FK with workspace |
| `inventory_sha256` | `char(64)` | NOT NULL, lowercase hex 64 |
| `state` | `text` | NOT NULL default `'stored'`, CHECK in `('stored','verified','damaged')` |
| `file_count` | `integer` | NOT NULL, `> 0` |
| `part_count` | `integer` | NOT NULL, `>= 0` |
| `total_bytes` | `bigint` | NOT NULL, `>= 0` |
| `manifest_version` | `smallint` | NOT NULL default `2`, CHECK `>= 1` |
| `manifest_sha256` | `char(64)` | NULL or lowercase hex 64 |
| `created_by` | `uuid` | NULL, FK `profiles(user_id)` |
| `created_by_device_id` | `uuid` | NULL, composite FK with workspace to `devices` |
| `recorded_at` | `timestamptz` | NOT NULL default `now()` |
| `stored_at` | `timestamptz` | NULL |
| `last_verified_at` | `timestamptz` | NULL; cache of latest passed full verification |

`UNIQUE (workspace_id, id)`, indexes `(workspace_id, revision_id, recorded_at
DESC)`, `(workspace_id, state)`, and non-unique `(revision_id, inventory_sha256)`.
Do **not** hard-unique `(revision_id, inventory_sha256)`: two offline devices can
legitimately register the same inventory separately; the index supports duplicate
detection in UI/RPC. No channel, message IDs, drive path, or mirror repo. Inserts
and state updates occur only through RPCs; file snapshots and logical archive
identity are immutable after creation. `manifest_version = 1` is only for legacy
v1 imports; new archives use 2.

#### `archive_files` (exact immutable snapshot)
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK |
| `archive_id` | `uuid` | NOT NULL, composite FK with workspace to `archives` |
| `revision_file_id` | `uuid` | NOT NULL, composite FK with workspace to `revision_files` |
| `path` | `text` | NOT NULL, snapshot of revision path, safe archive path rules |
| `path_key` | `text` | NOT NULL, Windows-safe normalized key |
| `size_bytes` | `bigint` | NOT NULL, `>= 0` |
| `sha256` | `char(64)` | NULL or lowercase hex 64 |
| `git_sha1` | `char(40)` | NULL or lowercase hex 40 |
| `part_size` | `bigint` | NOT NULL, `> 0` |
| `part_count` | `integer` | NOT NULL, `>= 0` |
| `parts_sha256` | `char(64)` | NOT NULL, lowercase hex 64 |

`UNIQUE (archive_id, path)`, `UNIQUE (archive_id, path_key)`, `UNIQUE (archive_id,
revision_file_id)`; index `(revision_file_id)`. `CHECK (sha256 IS NOT NULL OR
git_sha1 IS NOT NULL)`. New v2 snapshots require `sha256` for every file; legacy
v1 rows may have only `git_sha1` and never fabricate a missing SHA-256. Path
validation rejects empty/absolute/backslash/`.`/`..`/control characters/Windows
reserved device names/trailing dot or space per segment; `path_key` uses the exact
`unicodedata.normalize("NFKC", path).casefold()` helper from Section 1 (client
computes; server/RPC validates shape and uniqueness against identical fixtures).

#### `archive_verifications`
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK, default `gen_random_uuid()` |
| `archive_id` | `uuid` | NOT NULL, composite FK with workspace |
| `device_id` | `uuid` | NOT NULL, composite FK with workspace to `devices` |
| `client_run_id` | `uuid` | NOT NULL |
| `source_kind` | `text` | NOT NULL default `'telegram'`, CHECK `= 'telegram'` |
| `result` | `text` | NOT NULL, CHECK in `('passed','failed','error')` |
| `checked_files` | `integer` | NOT NULL, `>= 0` |
| `checked_parts` | `integer` | NOT NULL, `>= 0` |
| `checked_bytes` | `bigint` | NOT NULL, `>= 0` |
| `tool_version` | `text` | NULL or `length <= 80` |
| `failure_summary` | `text` | NULL or `length <= 500`, sanitized, no secrets/locators |
| `started_at` | `timestamptz` | NULL, client clock, informational |
| `finished_at` | `timestamptz` | NULL, client clock, informational |
| `recorded_at` | `timestamptz` | NOT NULL default `now()`, authoritative ordering |

`UNIQUE (workspace_id, client_run_id)` for retry idempotency; indexes
`(archive_id, recorded_at DESC)`, `(workspace_id, result, recorded_at DESC)`.
Insert via `record_verification` only; no UPDATE/DELETE grants. The RPC validates
counts and transitions as described in
[`STATUS_AND_VERIFICATION.md`](STATUS_AND_VERIFICATION.md).

#### `archive_repairs` (minimal state-transition evidence for repair)
| Column | Type | Rules |
|---|---|---|
| `id` | `uuid` | PK, default `gen_random_uuid()` |
| `archive_id` | `uuid` | NOT NULL, composite FK with workspace |
| `device_id` | `uuid` | NOT NULL, composite FK with workspace to `devices` |
| `client_repair_id` | `uuid` | NOT NULL |
| `parts_replaced` | `integer` | NOT NULL, `>= 1` |
| `tool_version` | `text` | NULL or `length <= 80` |
| `recorded_at` | `timestamptz` | NOT NULL default `now()` |

`UNIQUE (workspace_id, client_repair_id)`; index `(archive_id, recorded_at DESC)`.
Needed because a successful repair sets `archives.state='stored'` and clears
`last_verified_at` without counting as verification. Insert and state change only
through `record_repair`; no UPDATE/DELETE. It carries no part or message locators.

#### `activity_events`
| Column | Type | Rules |
|---|---|---|
| `id` | `bigint` | PK, generated always as identity |
| `actor_user_id` | `uuid` | NULL, FK `profiles(user_id)` |
| `device_id` | `uuid` | NULL, composite FK with workspace to `devices` |
| `kind` | `text` | NOT NULL, `1 <= length <= 80` |
| `model_id` | `uuid` | NULL, composite FK with workspace to `models` |
| `archive_id` | `uuid` | NULL, composite FK with workspace to `archives` |
| `collection_id` | `uuid` | NULL, composite FK with workspace to `collections` |
| `payload` | `jsonb` | NOT NULL default `'{}'`, server-capped 4096 bytes and allowlisted keys |
| `created_at` | `timestamptz` | NOT NULL default `now()` |

`PRIMARY KEY (id)`, index `(workspace_id, id DESC)`. Append-only: select for
workspace members; insert only through an allowlisted RPC or insert policy with
`actor_user_id = auth.uid()`; no update/delete API. It is a product activity feed,
not a tamper-proof security audit log. Payload must follow
[`PRIVACY_ALLOWLIST.md`](PRIVACY_ALLOWLIST.md).

### Deliberately not shared tables

| Concept | Home | Reason |
|---|---|---|
| `archive_parts` with message IDs | Local SQLite `parts` + portable manifest | Message IDs/channel are private locators. Shared `archives` stores counts and `archive_files.parts_sha256`. If ever needed later, a separate part-hash-only table may be added without locators. |
| `storage_copies` (drive paths, mirror repo) | Local SQLite `copies` | Paths and private HF repos are account/device-specific and unusable by the other member. Copy health is local-only in v1; a sanitized future projection needs no raw locations. |
| `transfer_jobs` | Local SQLite only | Progress/stop flags/message IDs/folders are live device state and would become stale phantom jobs if shared. |
| `runtime_profiles` | Local only; not in v1 | Product does not run models or execute scripts. Any future profile is declarative enums only; never command lines, scripts, URLs to executables, or `trust_remote_code`. |

## 3. Shared functions, RPCs, and views

### Membership helpers

```sql
create schema if not exists app;
create function app.is_member(w uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (
    select 1 from public.workspace_members m
    where m.workspace_id = w and m.user_id = (select auth.uid())
  );
$$;
create function app.has_role(w uuid, roles text[]) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (
    select 1 from public.workspace_members m
    where m.workspace_id = w and m.user_id = (select auth.uid()) and m.role = any(roles)
  );
$$;
revoke all on function app.is_member(uuid) from public, anon;
revoke all on function app.has_role(uuid, text[]) from public, anon;
grant execute on function app.is_member(uuid) to authenticated;
grant execute on function app.has_role(uuid, text[]) to authenticated;
```
The helper is owned by a role that bypasses RLS on `workspace_members`, avoiding
recursive policy evaluation. Roles come from table rows, not JWT metadata.

### RPC contracts (all idempotent where an ID is client-supplied)

- **`ensure_repository_revision(p_workspace_id, p_provider, p_repo_id, p_commit_sha,
  p_license_raw, p_gated, p_model_id default null, p_model_name default null,
  p_previous_repo_id default null)`**
  → JSON `{model_id, repository_id, revision_id, model_created, repository_created,
  alias_recorded}`. Resolves alias keys first; upserts repository by `(workspace,
  provider, repo_key)` and revision by `(workspace, repository, commit_sha)`;
  creates a logical model only for a deliberate archive/save when no model link is
  supplied. A rename updates current `repo_id`/`repo_key` and inserts the old key
  into `repository_aliases` atomically; rejects alias collisions. Retry returns
  the same IDs.
- **`record_archive(p_archive_id, p_workspace_id, p_revision_id, p_inventory_sha256,
  p_manifest_version, p_inventory, p_created_by_device_id, p_tool_version)`**
  → receipt `{archive_id, state, recorded_at, duplicate}`. Inserts `archives` and
  `archive_files` in one transaction. Validates file count, total bytes, unique
  path/path_key, hashes, part counts, and that totals match `archive_files`.
  Repeating the same `p_archive_id` + identical payload is a no-op returning the
  existing receipt; same ID with different payload is a conflict. Different
  archive UUID with the same revision+inventory is allowed and reported as a
  possible duplicate. Server stores logical inventory only; no storage binding.
- **`record_verification(p_client_run_id, p_workspace_id, p_archive_id, p_device_id,
  p_source_kind, p_result, p_checked_files, p_checked_parts, p_checked_bytes,
  p_tool_version, p_failure_summary, p_started_at, p_finished_at)`** → `{verification_id,
  archive_state, recorded_at}`. Idempotent by `(workspace_id, client_run_id)`;
  enforces count/state rules in [`STATUS_AND_VERIFICATION.md`](STATUS_AND_VERIFICATION.md).
- **`record_repair(p_client_repair_id, p_workspace_id, p_archive_id, p_device_id,
  p_parts_replaced, p_tool_version)`** → `{repair_id, archive_state, recorded_at}`.
  Idempotent by `(workspace_id, client_repair_id)`; requires the archive to be
  `damaged` (a repair after a manifest reissue without damage is not valid),
  `parts_replaced >= 1`; sets state `stored`, clears `last_verified_at`, logs
  activity. No locators accepted.
- **`merge_models(p_source_model_id, p_target_model_id)`** owner-only; repoints
  repositories, variants, relationships, collection items, classifications, and
  summaries as appropriate; sets source `state='merged'` and `merged_into_model_id`;
  logs activity; never deletes archives/files. Duplicate collection entries are
  collapsed.
- **Membership/device RPCs** owner-only for invite/add member, role change, remove
  member (must retain one owner), device register/rename/revoke. Device revoke makes
  future writes through that device fail; it never deletes archives or verification
  history.

### Summary view

`public.catalogue_summary` is created with `WITH (security_invoker = true)` and
joins each `active` model to repository count, revision count, latest archive
state, last full verification timestamp, total archived bytes, and variant count.
It must not expose locators. The website uses this view/one embedded query rather
than N+1 archive queries. Views are covered by RLS as the invoking user.

## 4. RLS and privilege baseline

- `alter table ... enable row level security` on every public table.
- Policies:
  - Workspace-owned select: `USING (app.is_member(workspace_id))`.
  - Writes for editor-owned tables: `USING (app.has_role(workspace_id,
    array['owner','editor'])) WITH CHECK (same)`. Archive/file/verification/repair
    tables deny direct insert/update/delete and allow only RPC/security-definer
    operations with relationship checks.
  - `workspace_members` select: own row or co-members in a workspace where caller
    is a member. Writes via owner RPC only.
  - `profiles`: self select/update; co-member display names via narrow view/RPC.
  - `devices`: workspace member select; owner-of-device RPC rename/revoke.
  - `models`: select workspace; owner/editor insert/update; hard delete denied;
    hide/merge via guarded RPC.
  - `activity_events`: select workspace; insert via RPC/policy with
    `actor_user_id = auth.uid()`; no update/delete.
- Grants: `revoke all on all tables in schema public from anon;` and revoke
  default privileges from anon/public. Grant only needed `select`/RPC execute to
  `authenticated`. `service_role` is for migrations/admin only and must never be
  shipped in website/desktop/outbox configs.
- All RLS tests must run as real `authenticated` JWTs for user A and user B plus
  `anon`, including cross-workspace FK attempts and view access.

## 5. ER diagram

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
    timestamptz revoked_at
  }
  MODELS {
    uuid id PK
    uuid workspace_id
    text name
    text state
    uuid merged_into_model_id
    text slug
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
    text result
    int checked_files
    int checked_parts
    bigint checked_bytes
    timestamptz recorded_at
  }
  ARCHIVE_REPAIRS {
    uuid id PK
    uuid workspace_id
    uuid archive_id FK
    uuid device_id FK
    uuid client_repair_id
    int parts_replaced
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
  ARCHIVES ||--o{ ARCHIVE_REPAIRS : "repaired by"
  DEVICES ||--o{ ARCHIVE_REPAIRS : performs
  WORKSPACES ||--o{ ACTIVITY_EVENTS : records
  PROFILES |o--o{ ACTIVITY_EVENTS : actor
  DEVICES |o--o{ ACTIVITY_EVENTS : originates
```

`workspace_id` exists on every workspace-owned table; only top-level workspace
edges are drawn. Local-only tables (`sync_outbox`, `transfer_jobs`,
`runtime_profiles`, location-bearing `copies`, and detailed `parts` with message
IDs) are intentionally absent.

## 6. Local SQLite mapping and additive schema

Existing tables keep their exact column shape and column order:

| Table | Local role | Shared projection |
|---|---|---|
| `models(id, repo, commit_id, license, channel, created, status, verified_at, manifest_message)` | Legacy numeric archive handle; one row per local archive instance; `channel`/`manifest_message` remain local binding cache | `models`/`repositories`/`revisions`/`archives` after mapping; never publish local integer ID, `channel`, or `manifest_message` |
| `files(id, model_id, path, size, sha256, git_sha1, part_size)` | Current file inventory / legacy CLI view | `revision_files` + `archive_files` (sanitized fields only) |
| `parts(file_id, idx, offset, size, sha256, message_id)` | Detailed portable part plan + current Telegram message binding | `part_count`/`parts_sha256` only, never `message_id` |
| `events(id, model_id, at, kind, detail)` | Local free-text history including source checks | Sanitized activity events only; no raw exception dumps |
| `copies(id, model_id, kind, location, commit_id, status, created)` | Local drive/mirror copies with private locations | Not shared in v1 |
| `marks(repo, at)` | Local curation bookmarks | Future shared curation migration; repo names are public |

New local tables created by migration 1 are specified exactly in
[`SQLITE_MIGRATIONS.md`](SQLITE_MIGRATIONS.md):

- `schema_migrations` — applied version/name/time.
- `local_identity` — local `device_id` and future local settings.
- `local_model_shared_map` — optional mapping from local numeric `model_id` to
  shared model/repository/revision UUIDs after publication.
- `archive_snapshots` — local UUID, legacy `model_id`, frozen source/inventory
  summary, state, manifest version/hash.
- `archive_snapshot_files` — exact immutable per-file snapshot (`path_key`,
  sizes, hashes, part count, `parts_sha256`).
- `archive_storage_bindings` — local revisioned Telegram bindings
  (`binding_revision`, channel, manifest message ID, manifest hash, supersedes).
- `verification_runs` — append-only local verification evidence.
- `sync_outbox` — sanitized, idempotent publication queue.

Milestone E0 plans further additive local-only schema for E1 (not implemented in
E0): `sync_workspace_binding` (one active workspace per vault), outbox ownership
columns and `held` state, and a separate replaceable `remote_cache.db` file. Pulled
shared rows never enter local archive tables; see
[`SYNC_CONTRACT.md`](SYNC_CONTRACT.md) §3 and §6.

`archive_snapshots.model_id` is a unique 1:1 link to a local `models` row;
multiple snapshots for the same `(repo, commit)` are different local rows after
migration 1 relaxes the legacy unique constraint. The local `models.status` and
`verified_at` remain a compatibility cache of `archive_snapshots.state` and
`archive_snapshots.last_verified_at`; the snapshot row and `verification_runs`
are authoritative for new code.

The v2 manifest's private `storage` block and optional top-level `repo`
compatibility alias are local/manifest-only fields; neither is copied into shared
`archives`, `archive_files`, outbox payloads, or shared activity. Shared rows use
`source.repo`/`repo_key` and `inventory_sha256` only.
