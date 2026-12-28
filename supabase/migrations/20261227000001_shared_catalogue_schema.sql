-- ModelVault shared catalogue schema foundation (Milestone D).
-- Local/test-only foundation: applying this does not connect to any hosted project.
-- Shared metadata projection only; local SQLite remains the archive system of record.

begin;

create schema if not exists app;
revoke all on schema app from public, anon;
grant usage on schema app to authenticated, service_role;

-- Pure validation/normalization helpers used in CHECK constraints.
create or replace function app.repo_key(p_repo text)
returns text
language sql
immutable
set search_path = ''
as $$
  select translate(btrim(p_repo),
    'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
    'abcdefghijklmnopqrstuvwxyz');
$$;

create or replace function app.is_safe_source_path(p_path text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select case
    when p_path is null then false
    when char_length(p_path) not between 1 and 1024 then false
    when left(p_path, 1) = '/' then false
    when strpos(p_path, chr(92)) > 0 then false
    when p_path ~ '[:*?"<>|]' then false
    when p_path ~ '[[:cntrl:]]' then false
    when exists (
      select 1
      from unnest(string_to_array(p_path, '/')) as segment
      where segment = '' or segment = '.' or segment = '..'
        or right(segment, 1) in ('.', ' ')
        or segment ~* '^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$'
    ) then false
    else true
  end;
$$;

create or replace function app.is_safe_path_key(p_key text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select case
    when p_key is null then false
    when char_length(p_key) not between 1 and 1024 then false
    when left(p_key, 1) = '/' or right(p_key, 1) = '/' then false
    when strpos(p_key, chr(92)) > 0 then false
    when p_key ~ '[[:cntrl:]]' then false
    when p_key ~ '[A-Z]' then false
    when exists (
      select 1
      from unnest(string_to_array(p_key, '/')) as segment
      where segment = '' or segment = '.' or segment = '..'
        or right(segment, 1) in ('.', ' ')
    ) then false
    else true
  end;
$$;

create or replace function app.is_public_url(p_url text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_url is null
    or (char_length(p_url) <= 1000
        and p_url ~ '^https?://[^[:space:]]+$');
$$;

create or replace function app.valid_sha256(p_value text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_value is null or p_value ~ '^[0-9a-f]{64}$';
$$;

create or replace function app.valid_sha1(p_value text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_value is null or p_value ~ '^[0-9a-f]{40}$';
$$;

-- ---------------------------------------------------------------------------
-- Tenancy and identity
-- ---------------------------------------------------------------------------

create table public.workspaces (
  id uuid primary key default gen_random_uuid(),
  name text not null check (char_length(name) between 1 and 120),
  created_at timestamptz not null default now()
);

create table public.profiles (
  user_id uuid primary key references auth.users(id) on delete cascade,
  display_name text check (display_name is null or char_length(display_name) <= 120),
  created_at timestamptz not null default now()
);

create table public.workspace_members (
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  user_id uuid not null references public.profiles(user_id) on delete cascade,
  role text not null check (role in ('owner', 'editor', 'viewer')),
  joined_at timestamptz not null default now(),
  primary key (workspace_id, user_id)
);
create index workspace_members_user_id_idx on public.workspace_members (user_id);

create table public.devices (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  user_id uuid not null,
  label text not null check (char_length(label) between 1 and 80),
  platform text check (platform is null or char_length(platform) <= 40),
  app_version text check (app_version is null or char_length(app_version) <= 40),
  last_seen_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz not null default now(),
  unique (workspace_id, id),
  foreign key (workspace_id, user_id)
    references public.workspace_members (workspace_id, user_id) on delete cascade
);
create index devices_workspace_revoked_idx on public.devices (workspace_id, revoked_at);
create index devices_user_id_idx on public.devices (user_id);

-- ---------------------------------------------------------------------------
-- Catalogue and identity
-- ---------------------------------------------------------------------------

create table public.models (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  name text not null check (char_length(name) between 1 and 200),
  developer text check (developer is null or char_length(developer) <= 120),
  summary text check (summary is null or char_length(summary) <= 4000),
  model_type text check (model_type is null or char_length(model_type) <= 80),
  architecture text check (architecture is null or char_length(architecture) <= 120),
  parameter_count bigint check (parameter_count is null or parameter_count >= 0),
  context_length integer check (context_length is null or context_length > 0),
  state text not null default 'active' check (state in ('active', 'hidden', 'merged')),
  slug text check (slug is null or char_length(slug) <= 120),
  merged_into_model_id uuid,
  created_by uuid references public.profiles(user_id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (workspace_id, id),
  check (state <> 'merged' or merged_into_model_id is not null),
  check (merged_into_model_id is null or merged_into_model_id <> id),
  foreign key (workspace_id, merged_into_model_id)
    references public.models (workspace_id, id)
);
create unique index models_workspace_slug_uidx
  on public.models (workspace_id, slug) where slug is not null;
create index models_workspace_state_idx on public.models (workspace_id, state);
create index models_workspace_updated_idx
  on public.models (workspace_id, updated_at desc, id);
create index models_workspace_name_prefix_idx
  on public.models (workspace_id, lower(name) text_pattern_ops);

create table public.repositories (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  model_id uuid not null,
  provider text not null default 'huggingface' check (provider = 'huggingface'),
  repo_id text not null check (char_length(repo_id) between 1 and 256),
  repo_key text not null check (char_length(repo_key) between 1 and 256),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  created_at timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, provider, repo_key),
  check (repo_key = app.repo_key(repo_id)),
  foreign key (workspace_id, model_id)
    references public.models (workspace_id, id)
);
create index repositories_workspace_model_idx
  on public.repositories (workspace_id, model_id);
create index repositories_workspace_key_prefix_idx
  on public.repositories (workspace_id, repo_key text_pattern_ops);

create table public.repository_aliases (
  workspace_id uuid not null references public.workspaces(id),
  provider text not null check (provider = 'huggingface'),
  alias text not null check (char_length(alias) between 1 and 256),
  alias_key text not null check (char_length(alias_key) between 1 and 256),
  repository_id uuid not null,
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  primary key (workspace_id, provider, alias_key),
  unique (workspace_id, repository_id, alias_key),
  check (alias_key = app.repo_key(alias)),
  foreign key (workspace_id, repository_id)
    references public.repositories (workspace_id, id)
);
create index repository_aliases_repository_idx
  on public.repository_aliases (repository_id);
create index repository_aliases_prefix_idx
  on public.repository_aliases (workspace_id, provider, alias_key text_pattern_ops);

create table public.revisions (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  repository_id uuid not null,
  commit_sha char(40) not null check (commit_sha ~ '^[0-9a-f]{40}$'),
  license_raw text check (license_raw is null or char_length(license_raw) <= 200),
  license_spdx text check (license_spdx is null or char_length(license_spdx) <= 80),
  gated boolean not null default false,
  source_published_at timestamptz,
  first_seen_at timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, repository_id, commit_sha),
  foreign key (workspace_id, repository_id)
    references public.repositories (workspace_id, id)
);
create index revisions_repository_first_seen_idx
  on public.revisions (repository_id, first_seen_at desc);

create table public.revision_files (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  revision_id uuid not null,
  path text not null check (app.is_safe_source_path(path)),
  path_key text not null check (app.is_safe_path_key(path_key)),
  size_bytes bigint not null check (size_bytes >= 0),
  sha256 char(64) check (app.valid_sha256(sha256::text)),
  git_sha1 char(40) check (app.valid_sha1(git_sha1::text)),
  created_at timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, revision_id, path),
  check (sha256 is not null or git_sha1 is not null),
  foreign key (workspace_id, revision_id)
    references public.revisions (workspace_id, id)
);
create index revision_files_revision_idx on public.revision_files (revision_id);
create index revision_files_workspace_sha256_idx
  on public.revision_files (workspace_id, sha256) where sha256 is not null;

create table public.model_variants (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  model_id uuid not null,
  label text not null check (char_length(label) between 1 and 160),
  format text not null
    check (format in ('safetensors', 'gguf', 'pytorch', 'onnx', 'mlx', 'other')),
  quantization text check (quantization is null or char_length(quantization) <= 80),
  parameter_count bigint check (parameter_count is null or parameter_count >= 0),
  is_primary boolean not null default false,
  evidence_kind text not null
    check (evidence_kind in ('declared', 'inferred_filename', 'manual')),
  evidence_note text check (evidence_note is null or char_length(evidence_note) <= 500),
  derived_from_variant_id uuid,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, model_id, id),
  unique (workspace_id, model_id, label),
  check (derived_from_variant_id is null or derived_from_variant_id <> id),
  foreign key (workspace_id, model_id)
    references public.models (workspace_id, id),
  constraint model_variants_derived_from_fkey
    foreign key (workspace_id, model_id, derived_from_variant_id)
    references public.model_variants (workspace_id, model_id, id)
    deferrable initially deferred
);
create unique index model_variants_one_primary_uidx
  on public.model_variants (workspace_id, model_id) where is_primary;
create index model_variants_workspace_model_idx
  on public.model_variants (workspace_id, model_id, label);

create table public.variant_files (
  workspace_id uuid not null references public.workspaces(id),
  variant_id uuid not null,
  revision_file_id uuid not null,
  role text not null default 'other'
    check (role in ('weights', 'config', 'tokenizer', 'mmproj', 'adapter', 'index', 'other')),
  primary key (workspace_id, variant_id, revision_file_id),
  foreign key (workspace_id, variant_id)
    references public.model_variants (workspace_id, id),
  foreign key (workspace_id, revision_file_id)
    references public.revision_files (workspace_id, id)
);
create index variant_files_revision_file_idx on public.variant_files (revision_file_id);
create index variant_files_workspace_variant_idx
  on public.variant_files (workspace_id, variant_id);

create table public.model_relationships (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  model_id uuid not null,
  related_model_id uuid,
  related_repo_id text,
  relation text not null
    check (relation in ('base_model', 'finetune', 'adapter', 'merge', 'same_as')),
  evidence_url text check (app.is_public_url(evidence_url)),
  created_at timestamptz not null default now(),
  check (num_nonnulls(related_model_id, related_repo_id) = 1),
  check (related_model_id is distinct from model_id),
  check (related_repo_id is null or char_length(related_repo_id) between 1 and 256),
  foreign key (workspace_id, model_id)
    references public.models (workspace_id, id),
  foreign key (workspace_id, related_model_id)
    references public.models (workspace_id, id)
);
create unique index model_relationships_unique_idx
  on public.model_relationships (
    workspace_id, model_id, relation,
    (coalesce(related_model_id::text, lower(related_repo_id)))
  );
create index model_relationships_related_idx
  on public.model_relationships (workspace_id, related_model_id)
  where related_model_id is not null;

create table public.classifications (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  model_id uuid not null,
  scheme text not null check (char_length(scheme) between 1 and 80),
  method_version integer not null check (method_version >= 1),
  label text not null check (char_length(label) between 1 and 80),
  assessed_revision_id uuid,
  assessed_by uuid references public.profiles(user_id),
  assessed_at timestamptz,
  notes text check (notes is null or char_length(notes) <= 1000),
  unique (workspace_id, id),
  unique (workspace_id, model_id, scheme, method_version),
  check (
    scheme <> 'abliteration_evidence'
    or label in ('documented', 'claimed', 'unclear', 'contradicted', 'not_mentioned')
  ),
  foreign key (workspace_id, model_id)
    references public.models (workspace_id, id),
  foreign key (workspace_id, assessed_revision_id)
    references public.revisions (workspace_id, id)
);
create index classifications_workspace_scheme_label_idx
  on public.classifications (workspace_id, scheme, label);
create index classifications_model_scheme_version_idx
  on public.classifications (model_id, scheme, method_version desc);

create table public.classification_evidence (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  classification_id uuid not null,
  kind text not null
    check (kind in ('model_name', 'tag', 'card_quote', 'denial_quote',
                    'file_inventory', 'manual', 'runtime_test')),
  quote text check (quote is null or char_length(quote) <= 1000),
  source_url text check (app.is_public_url(source_url)),
  source_revision_id uuid,
  captured_at timestamptz,
  content_sha256 char(64) check (app.valid_sha256(content_sha256::text)),
  unique (workspace_id, id),
  foreign key (workspace_id, classification_id)
    references public.classifications (workspace_id, id),
  foreign key (workspace_id, source_revision_id)
    references public.revisions (workspace_id, id)
);
create index classification_evidence_classification_idx
  on public.classification_evidence (classification_id);

create table public.collections (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  name text not null check (char_length(name) between 1 and 160),
  slug text check (slug is null or char_length(slug) between 1 and 160),
  description text check (description is null or char_length(description) <= 2000),
  created_by uuid references public.profiles(user_id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  deleted_at timestamptz,
  unique (workspace_id, id)
);
create unique index collections_workspace_slug_uidx
  on public.collections (workspace_id, slug)
  where slug is not null and deleted_at is null;
create index collections_workspace_active_idx
  on public.collections (workspace_id, updated_at desc, id)
  where deleted_at is null;

create table public.collection_items (
  workspace_id uuid not null references public.workspaces(id),
  collection_id uuid not null,
  model_id uuid not null,
  position integer not null default 0 check (position >= 0),
  note text check (note is null or char_length(note) <= 500),
  added_by uuid references public.profiles(user_id),
  added_at timestamptz not null default now(),
  primary key (workspace_id, collection_id, model_id),
  foreign key (workspace_id, collection_id)
    references public.collections (workspace_id, id),
  foreign key (workspace_id, model_id)
    references public.models (workspace_id, id)
);
create index collection_items_position_idx
  on public.collection_items (collection_id, position, added_at);
create index collection_items_workspace_model_idx
  on public.collection_items (workspace_id, model_id);

-- ---------------------------------------------------------------------------
-- Archive snapshots, inventories, verification evidence, activity
-- ---------------------------------------------------------------------------

create table public.archives (
  id uuid primary key,
  workspace_id uuid not null references public.workspaces(id),
  revision_id uuid not null,
  inventory_sha256 char(64) not null check (app.valid_sha256(inventory_sha256::text)),
  state text not null default 'stored'
    check (state in ('stored', 'verified', 'damaged')),
  file_count integer not null check (file_count > 0),
  part_count integer not null check (part_count >= 0),
  total_bytes bigint not null check (total_bytes >= 0),
  manifest_version smallint not null default 2 check (manifest_version >= 1),
  manifest_sha256 char(64) check (app.valid_sha256(manifest_sha256::text)),
  created_by uuid references public.profiles(user_id),
  created_by_device_id uuid,
  recorded_at timestamptz not null default now(),
  stored_at timestamptz,
  last_verified_at timestamptz,
  unique (workspace_id, id),
  check (
    (state = 'verified' and last_verified_at is not null)
    or (state in ('stored', 'damaged') and last_verified_at is null)
  ),
  foreign key (workspace_id, revision_id)
    references public.revisions (workspace_id, id),
  foreign key (workspace_id, created_by_device_id)
    references public.devices (workspace_id, id)
);
create index archives_workspace_revision_recorded_idx
  on public.archives (workspace_id, revision_id, recorded_at desc);
create index archives_workspace_state_idx on public.archives (workspace_id, state);
create index archives_revision_inventory_idx
  on public.archives (revision_id, inventory_sha256);

create table public.archive_files (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  archive_id uuid not null,
  revision_file_id uuid not null,
  path text not null check (app.is_safe_source_path(path)),
  path_key text not null check (app.is_safe_path_key(path_key)),
  size_bytes bigint not null check (size_bytes >= 0),
  sha256 char(64) check (app.valid_sha256(sha256::text)),
  git_sha1 char(40) check (app.valid_sha1(git_sha1::text)),
  part_size bigint not null check (part_size > 0),
  part_count integer not null check (part_count >= 0),
  parts_sha256 char(64) not null check (parts_sha256 ~ '^[0-9a-f]{64}$'),
  unique (archive_id, path),
  unique (archive_id, path_key),
  unique (archive_id, revision_file_id),
  check (sha256 is not null or git_sha1 is not null),
  check (
    part_count = case
      when size_bytes = 0 then 0
      else ((size_bytes + part_size - 1) / part_size)::integer
    end
  ),
  foreign key (workspace_id, archive_id)
    references public.archives (workspace_id, id),
  foreign key (workspace_id, revision_file_id)
    references public.revision_files (workspace_id, id)
);
create index archive_files_revision_file_idx on public.archive_files (revision_file_id);

create table public.archive_verifications (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  archive_id uuid not null,
  device_id uuid not null,
  client_run_id uuid not null,
  source_kind text not null default 'telegram' check (source_kind = 'telegram'),
  result text not null check (result in ('passed', 'failed', 'error')),
  checked_files integer not null check (checked_files >= 0),
  checked_parts integer not null check (checked_parts >= 0),
  checked_bytes bigint not null check (checked_bytes >= 0),
  tool_version text check (tool_version is null or char_length(tool_version) <= 80),
  failure_summary text check (failure_summary is null or char_length(failure_summary) <= 500),
  started_at timestamptz,
  finished_at timestamptz,
  recorded_at timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, client_run_id),
  check (result <> 'passed' or failure_summary is null),
  foreign key (workspace_id, archive_id)
    references public.archives (workspace_id, id),
  foreign key (workspace_id, device_id)
    references public.devices (workspace_id, id)
);
create index archive_verifications_archive_recorded_idx
  on public.archive_verifications (archive_id, recorded_at desc);
create index archive_verifications_workspace_result_recorded_idx
  on public.archive_verifications (workspace_id, result, recorded_at desc);

create table public.archive_repairs (
  id uuid primary key default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id),
  archive_id uuid not null,
  device_id uuid not null,
  client_repair_id uuid not null,
  parts_replaced integer not null check (parts_replaced >= 1),
  tool_version text check (tool_version is null or char_length(tool_version) <= 80),
  recorded_at timestamptz not null default now(),
  unique (workspace_id, id),
  unique (workspace_id, client_repair_id),
  foreign key (workspace_id, archive_id)
    references public.archives (workspace_id, id),
  foreign key (workspace_id, device_id)
    references public.devices (workspace_id, id)
);
create index archive_repairs_archive_recorded_idx
  on public.archive_repairs (archive_id, recorded_at desc);

create table public.activity_events (
  id bigint generated always as identity primary key,
  workspace_id uuid not null references public.workspaces(id),
  actor_user_id uuid references public.profiles(user_id),
  device_id uuid,
  kind text not null check (char_length(kind) between 1 and 80),
  model_id uuid,
  archive_id uuid,
  collection_id uuid,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  check (jsonb_typeof(payload) = 'object'),
  check (octet_length(payload::text) <= 4096),
  foreign key (workspace_id, device_id)
    references public.devices (workspace_id, id),
  foreign key (workspace_id, model_id)
    references public.models (workspace_id, id),
  foreign key (workspace_id, archive_id)
    references public.archives (workspace_id, id),
  foreign key (workspace_id, collection_id)
    references public.collections (workspace_id, id)
);
create index activity_events_workspace_id_idx
  on public.activity_events (workspace_id, id desc);

commit;
