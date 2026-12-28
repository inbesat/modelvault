-- Shared catalogue RPCs, inventory validation and membership/device controls.
-- All functions are SECURITY DEFINER with an empty fixed search_path and
-- schema-qualified references. Callers still need authenticated EXECUTE grants
-- plus explicit role/device checks inside each RPC.

begin;

-- ---------------------------------------------------------------------------
-- Pure validation helpers
-- ---------------------------------------------------------------------------

create or replace function app.is_valid_repo_id(p_repo text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_repo is not null
    and char_length(p_repo) between 1 and 256
    and p_repo ~ '^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?$'
    and split_part(p_repo, '/', 1) not in
      ('datasets', 'spaces', 'collections', 'papers', 'docs', 'blog', 'models')
    and split_part(p_repo, '/', 1) not in ('.', '..')
    and (strpos(p_repo, '/') = 0 or split_part(p_repo, '/', 2) not in ('.', '..'));
$$;

create or replace function app.is_valid_tool_version(p_value text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_value is null
    or (char_length(p_value) between 1 and 80
        and p_value !~ '[[:cntrl:]]');
$$;

create or replace function app.is_valid_failure_summary(p_value text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_value is null
    or p_value in (
      'part missing',
      'part hash mismatch',
      'file hash mismatch',
      'archive totals mismatch',
      'connection failed',
      'Telegram request failed',
      'verification could not start',
      'unexpected verification error'
    );
$$;

-- Validate and canonicalize a v1/v2 archive inventory. Accepts either a JSON
-- array of file objects or an object with a "files" array (for example the
-- published archive.record payload or its inventory wrapper). Returns the file
-- objects with exactly the eight archive_files fields, sorted by path under the
-- C collation (codepoint order, matching the local sorted(path) check).
create or replace function app.normalize_archive_inventory(
  p_inventory jsonb,
  p_manifest_version integer
)
returns jsonb
language plpgsql
immutable
set search_path = ''
as $$
declare
  v_files jsonb;
  v_input jsonb;
  v_obj jsonb;
  v_path text;
  v_path_key text;
  v_sha256 text;
  v_git_sha1 text;
  v_parts_sha256 text;
  v_num text;
  v_size bigint;
  v_part_size bigint;
  v_part_count bigint;
  v_expected_parts bigint;
  v_paths text[] := array[]::text[];
  v_keys text[] := array[]::text[];
  v_collected jsonb := '[]'::jsonb;
  v_sorted jsonb;
begin
  if p_manifest_version is null or p_manifest_version < 1 then
    raise exception 'invalid_manifest_version' using errcode = '22023';
  end if;

  if p_inventory is null then
    raise exception 'invalid_inventory' using errcode = '22023';
  end if;
  if octet_length(p_inventory::text) > 16777216 then
    raise exception 'inventory_too_large' using errcode = '22023';
  end if;
  if jsonb_typeof(p_inventory) = 'array' then
    v_files := p_inventory;
  elsif jsonb_typeof(p_inventory) = 'object' then
    if exists (
      select 1
      from jsonb_object_keys(p_inventory) as k
      where k not in (
        'files', 'file_count', 'part_count', 'total_bytes',
        'archive_id', 'manifest_version', 'inventory_sha256',
        'created_at', 'source'
      )
    ) then
      raise exception 'invalid_inventory_keys' using errcode = '22023';
    end if;
    if not (p_inventory ? 'files') then
      raise exception 'invalid_inventory_files' using errcode = '22023';
    end if;
    v_files := p_inventory -> 'files';
  else
    raise exception 'invalid_inventory' using errcode = '22023';
  end if;

  if jsonb_typeof(v_files) <> 'array' or jsonb_array_length(v_files) = 0 then
    raise exception 'invalid_inventory_files' using errcode = '22023';
  end if;

  for v_input in select value from jsonb_array_elements(v_files) loop
    if jsonb_typeof(v_input) <> 'object' then
      raise exception 'invalid_inventory_file' using errcode = '22023';
    end if;
    if not (v_input ?& array[
      'path', 'path_key', 'size_bytes', 'sha256', 'git_sha1',
      'part_size', 'part_count', 'parts_sha256'
    ]::text[]) or (
      select count(*) from jsonb_object_keys(v_input)
    ) <> 8 then
      raise exception 'invalid_inventory_file_keys' using errcode = '22023';
    end if;

    if jsonb_typeof(v_input -> 'path') <> 'string'
       or jsonb_typeof(v_input -> 'path_key') <> 'string'
       or jsonb_typeof(v_input -> 'sha256') not in ('string', 'null')
       or jsonb_typeof(v_input -> 'git_sha1') not in ('string', 'null')
       or jsonb_typeof(v_input -> 'parts_sha256') <> 'string'
       or jsonb_typeof(v_input -> 'size_bytes') <> 'number'
       or jsonb_typeof(v_input -> 'part_size') <> 'number'
       or jsonb_typeof(v_input -> 'part_count') <> 'number' then
      raise exception 'invalid_inventory_file_field' using errcode = '22023';
    end if;

    v_path := v_input ->> 'path';
    if char_length(v_path) > 1024 or not app.is_safe_source_path(v_path) then
      raise exception 'invalid_inventory_path' using errcode = '22023';
    end if;
    v_path_key := v_input ->> 'path_key';
    if not app.is_safe_path_key(v_path_key) then
      raise exception 'invalid_inventory_path_key' using errcode = '22023';
    end if;

    v_num := v_input ->> 'size_bytes';
    if v_num !~ '^[0-9]+$' or char_length(v_num) > 19
       or v_num::numeric > 9223372036854775807 then
      raise exception 'invalid_inventory_size' using errcode = '22023';
    end if;
    v_size := v_num::bigint;

    v_num := v_input ->> 'part_size';
    if v_num !~ '^[0-9]+$' or char_length(v_num) > 19
       or v_num::numeric > 9223372036854775807 or v_num::numeric < 1 then
      raise exception 'invalid_inventory_part_size' using errcode = '22023';
    end if;
    v_part_size := v_num::bigint;

    v_num := v_input ->> 'part_count';
    if v_num !~ '^[0-9]+$' or char_length(v_num) > 19
       or v_num::numeric > 2147483647 then
      raise exception 'invalid_inventory_part_count' using errcode = '22023';
    end if;
    v_part_count := v_num::bigint;

    v_expected_parts := case
      when v_size = 0 then 0
      else ceil(v_size::numeric / v_part_size::numeric)::bigint
    end;
    if v_part_count <> v_expected_parts then
      raise exception 'invalid_inventory_part_count' using errcode = '22023';
    end if;

    v_sha256 := v_input ->> 'sha256';
    if v_sha256 is not null and v_sha256 !~ '^[0-9a-f]{64}$' then
      raise exception 'invalid_inventory_sha256' using errcode = '22023';
    end if;
    v_git_sha1 := v_input ->> 'git_sha1';
    if v_git_sha1 is not null and v_git_sha1 !~ '^[0-9a-f]{40}$' then
      raise exception 'invalid_inventory_git_sha1' using errcode = '22023';
    end if;
    if v_sha256 is null and v_git_sha1 is null then
      raise exception 'invalid_inventory_hashes' using errcode = '22023';
    end if;
    if p_manifest_version >= 2 and v_sha256 is null then
      raise exception 'invalid_inventory_v2_requires_sha256' using errcode = '22023';
    end if;

    v_parts_sha256 := v_input ->> 'parts_sha256';
    if v_parts_sha256 !~ '^[0-9a-f]{64}$' then
      raise exception 'invalid_inventory_parts_sha256' using errcode = '22023';
    end if;

    if v_path = any(v_paths) or v_path_key = any(v_keys) then
      raise exception 'invalid_inventory_duplicate_path' using errcode = '22023';
    end if;
    v_paths := array_append(v_paths, v_path);
    v_keys := array_append(v_keys, v_path_key);

    v_obj := jsonb_build_object(
      'path', v_path,
      'path_key', v_path_key,
      'size_bytes', v_size,
      'sha256', v_sha256,
      'git_sha1', v_git_sha1,
      'part_size', v_part_size,
      'part_count', v_part_count,
      'parts_sha256', v_parts_sha256
    );
    v_collected := v_collected || jsonb_build_array(v_obj);
  end loop;

  select coalesce(
    jsonb_agg(elem order by (elem ->> 'path') collate "C"),
    '[]'::jsonb
  )
    into v_sorted
  from jsonb_array_elements(v_collected) as elem;

  return v_sorted;
end;
$$;

-- ---------------------------------------------------------------------------
-- Repository / revision identity RPC
-- ---------------------------------------------------------------------------

create or replace function public.ensure_repository_revision(
  p_workspace_id uuid,
  p_provider text,
  p_repo_id text,
  p_commit_sha text,
  p_license_raw text,
  p_gated boolean,
  p_model_id uuid default null,
  p_model_name text default null,
  p_previous_repo_id text default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_repo_key text;
  v_prev_key text;
  v_repo public.repositories%rowtype;
  v_prev public.repositories%rowtype;
  v_model public.models%rowtype;
  v_revision public.revisions%rowtype;
  v_alias_repo_id uuid;
  v_alias_recorded boolean := false;
  v_model_created boolean := false;
  v_repository_created boolean := false;
  v_renamed boolean := false;
  v_old_repo_id text;
  v_model_name text;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner', 'editor']::text[]);

  if p_provider is distinct from 'huggingface' then
    raise exception 'invalid_provider' using errcode = '22023';
  end if;
  if not app.is_valid_repo_id(p_repo_id) then
    raise exception 'invalid_repo_id' using errcode = '22023';
  end if;
  if p_commit_sha is null or p_commit_sha !~ '^[0-9a-f]{40}$' then
    raise exception 'invalid_commit_sha' using errcode = '22023';
  end if;
  if p_license_raw is not null and char_length(p_license_raw) > 200 then
    raise exception 'invalid_license' using errcode = '22023';
  end if;
  if p_gated is null then
    raise exception 'invalid_gated' using errcode = '22023';
  end if;
  if p_model_name is not null then
    v_model_name := btrim(p_model_name);
    if char_length(v_model_name) not between 1 and 200 then
      raise exception 'invalid_model_name' using errcode = '22023';
    end if;
  end if;
  if p_previous_repo_id is not null and not app.is_valid_repo_id(p_previous_repo_id) then
    raise exception 'invalid_previous_repo_id' using errcode = '22023';
  end if;

  v_repo_key := app.repo_key(p_repo_id);
  if p_previous_repo_id is not null then
    v_prev_key := app.repo_key(p_previous_repo_id);
  end if;

  -- Resolve by current repository key first, then historical alias.
  select r.* into v_repo
  from public.repositories r
  where r.workspace_id = p_workspace_id
    and r.provider = p_provider
    and r.repo_key = v_repo_key;

  if not found then
    select a.repository_id into v_alias_repo_id
    from public.repository_aliases a
    where a.workspace_id = p_workspace_id
      and a.provider = p_provider
      and a.alias_key = v_repo_key;
    if v_alias_repo_id is not null then
      select r.* into v_repo
      from public.repositories r
      where r.workspace_id = p_workspace_id
        and r.id = v_alias_repo_id;
      if not found then
        raise exception 'repository_alias_broken' using errcode = '23503';
      end if;
    end if;
  else
    -- A key must never simultaneously be another repository's alias.
    select a.repository_id into v_alias_repo_id
    from public.repository_aliases a
    where a.workspace_id = p_workspace_id
      and a.provider = p_provider
      and a.alias_key = v_repo_key;
    if v_alias_repo_id is not null and v_alias_repo_id <> v_repo.id then
      raise exception 'repository_key_conflict' using errcode = '23505';
    end if;
  end if;

  -- Explicit rename: previous name is the current key of an existing repository
  -- and the requested name is not claimed by a repository or alias.
  if p_previous_repo_id is not null and v_prev_key <> v_repo_key and v_repo.id is null then
    select r.* into v_prev
    from public.repositories r
    where r.workspace_id = p_workspace_id
      and r.provider = p_provider
      and r.repo_key = v_prev_key;
    if not found then
      raise exception 'previous_repository_not_found' using errcode = 'P0002';
    end if;
    if v_prev.provider <> p_provider then
      raise exception 'provider_mismatch' using errcode = '22023';
    end if;
    if p_model_id is not null and p_model_id <> v_prev.model_id then
      raise exception 'repository_model_conflict' using errcode = '23505';
    end if;
    v_old_repo_id := v_prev.repo_id;
    update public.repositories
       set repo_id = p_repo_id,
           repo_key = v_repo_key,
           last_seen_at = now()
     where workspace_id = p_workspace_id and id = v_prev.id
    returning * into v_repo;
    insert into public.repository_aliases(
      workspace_id, provider, alias, alias_key, repository_id,
      first_seen_at, last_seen_at
    ) values (
      p_workspace_id, p_provider, p_previous_repo_id, v_prev_key, v_repo.id,
      now(), now()
    );
    v_alias_recorded := true;
    v_renamed := true;
  elsif v_repo.id is not null then
    -- Existing repository resolved by either current key or alias. If this is a
    -- retry of a rename (new key is current, previous key is an alias), ensure
    -- the alias is present and report it; never duplicate the repository.
    if p_previous_repo_id is not null and v_prev_key <> v_repo_key then
      if exists (
        select 1 from public.repositories r
        where r.workspace_id = p_workspace_id
          and r.provider = p_provider
          and r.repo_key = v_prev_key
          and r.id <> v_repo.id
      ) then
        raise exception 'previous_repository_conflict' using errcode = '23505';
      end if;
      if exists (
        select 1 from public.repository_aliases a
        where a.workspace_id = p_workspace_id
          and a.provider = p_provider
          and a.alias_key = v_prev_key
          and a.repository_id <> v_repo.id
      ) then
        raise exception 'alias_conflict' using errcode = '23505';
      end if;
      if exists (
        select 1 from public.repository_aliases a
        where a.workspace_id = p_workspace_id
          and a.provider = p_provider
          and a.alias_key = v_prev_key
          and a.repository_id = v_repo.id
      ) then
        update public.repository_aliases
           set last_seen_at = now()
         where workspace_id = p_workspace_id
           and provider = p_provider
           and alias_key = v_prev_key;
        v_alias_recorded := true;
      elsif v_repo.repo_key = v_repo_key then
        -- Only record an old alias when the requested key is the current key;
        -- requesting a historical alias does not rewrite the current repository.
        insert into public.repository_aliases(
          workspace_id, provider, alias, alias_key, repository_id,
          first_seen_at, last_seen_at
        ) values (
          p_workspace_id, p_provider, p_previous_repo_id, v_prev_key, v_repo.id,
          now(), now()
        );
        v_alias_recorded := true;
      end if;
    end if;
    if p_model_id is not null and p_model_id <> v_repo.model_id then
      raise exception 'repository_model_conflict' using errcode = '23505';
    end if;
    if v_repo.repo_key = v_repo_key and v_repo.repo_id <> p_repo_id then
      update public.repositories
         set repo_id = p_repo_id, last_seen_at = now()
       where workspace_id = p_workspace_id and id = v_repo.id
      returning * into v_repo;
    else
      update public.repositories
         set last_seen_at = now()
       where workspace_id = p_workspace_id and id = v_repo.id
      returning * into v_repo;
    end if;
  end if;

  if v_repo.id is null and p_previous_repo_id is not null then
    raise exception 'previous_repository_not_found' using errcode = 'P0002';
  end if;

  -- A new repository when no repository was resolved by key, alias or rename.
  if v_repo.id is null then
    if p_model_id is not null then
      select m.* into v_model
      from public.models m
      where m.workspace_id = p_workspace_id and m.id = p_model_id;
      if not found then
        raise exception 'model_not_found' using errcode = 'P0002';
      end if;
      if v_model.state <> 'active' then
        raise exception 'model_not_active' using errcode = '23514';
      end if;
    else
      if v_model_name is null then
        raise exception 'model_name_required' using errcode = '22023';
      end if;
      insert into public.models(workspace_id, name, created_by)
      values (p_workspace_id, v_model_name, v_uid)
      returning * into v_model;
      v_model_created := true;
      perform app.log_activity(
        p_workspace_id, v_uid, null, 'model.created',
        v_model.id, null, null,
        jsonb_build_object('name', v_model.name)
      );
    end if;
    insert into public.repositories(
      workspace_id, model_id, provider, repo_id, repo_key,
      first_seen_at, last_seen_at
    ) values (
      p_workspace_id, v_model.id, p_provider, p_repo_id, v_repo_key,
      now(), now()
    ) returning * into v_repo;
    v_repository_created := true;
    perform app.log_activity(
      p_workspace_id, v_uid, null, 'repository.linked',
      v_model.id, null, null,
      jsonb_build_object(
        'repository_id', v_repo.id::text,
        'provider', p_provider,
        'repo_id', p_repo_id
      )
    );
  else
    select m.* into v_model
    from public.models m
    where m.workspace_id = p_workspace_id and m.id = v_repo.model_id;
    if not found then
      raise exception 'model_not_found' using errcode = 'P0002';
    end if;
    if v_model.state = 'merged' then
      raise exception 'model_merged' using errcode = '23514';
    end if;
    if v_renamed then
      perform app.log_activity(
        p_workspace_id, v_uid, null, 'repository.renamed',
        v_model.id, null, null,
        jsonb_build_object(
          'repository_id', v_repo.id::text,
          'provider', p_provider,
          'repo_id', v_repo.repo_id,
          'old_repo_id', v_old_repo_id
        )
      );
    end if;
  end if;

  select rv.* into v_revision
  from public.revisions rv
  where rv.workspace_id = p_workspace_id
    and rv.repository_id = v_repo.id
    and rv.commit_sha = p_commit_sha;
  if not found then
    insert into public.revisions(
      workspace_id, repository_id, commit_sha, license_raw, gated
    ) values (
      p_workspace_id, v_repo.id, p_commit_sha, p_license_raw, p_gated
    ) returning * into v_revision;
  end if;

  return jsonb_build_object(
    'model_id', v_model.id,
    'repository_id', v_repo.id,
    'revision_id', v_revision.id,
    'model_created', v_model_created,
    'repository_created', v_repository_created,
    'alias_recorded', v_alias_recorded
  );
end;
$$;

-- ---------------------------------------------------------------------------
-- Archive registration (immutable snapshot + lazy revision_files)
-- ---------------------------------------------------------------------------

create or replace function public.record_archive(
  p_archive_id uuid,
  p_workspace_id uuid,
  p_revision_id uuid,
  p_inventory_sha256 text,
  p_manifest_version integer,
  p_inventory jsonb,
  p_created_by_device_id uuid,
  p_tool_version text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_files jsonb;
  v_file_count integer;
  v_part_count_numeric numeric;
  v_part_count integer;
  v_total_numeric numeric;
  v_total_bytes bigint;
  v_existing public.archives%rowtype;
  v_revision public.revisions%rowtype;
  v_model_id uuid;
  v_now timestamptz := now();
  v_duplicate boolean := false;
  v_inserted integer;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner', 'editor']::text[]);
  perform app.require_active_device(p_workspace_id, p_created_by_device_id);

  if p_archive_id is null or p_revision_id is null then
    raise exception 'invalid_archive_reference' using errcode = '22023';
  end if;
  if p_inventory_sha256 is null
     or p_inventory_sha256 !~ '^[0-9a-f]{64}$' then
    raise exception 'invalid_inventory_sha256' using errcode = '22023';
  end if;
  if p_manifest_version is null
     or p_manifest_version < 1
     or p_manifest_version > 32767 then
    raise exception 'invalid_manifest_version' using errcode = '22023';
  end if;
  if not app.is_valid_tool_version(p_tool_version) then
    raise exception 'invalid_tool_version' using errcode = '22023';
  end if;

  v_files := app.normalize_archive_inventory(p_inventory, p_manifest_version);

  select count(*)::integer,
         coalesce(sum((f.value ->> 'part_count')::bigint), 0),
         coalesce(sum((f.value ->> 'size_bytes')::numeric), 0)
    into v_file_count, v_part_count_numeric, v_total_numeric
  from jsonb_array_elements(v_files) as f(value);

  if v_part_count_numeric > 2147483647 then
    raise exception 'invalid_inventory_part_count' using errcode = '22023';
  end if;
  if v_total_numeric > 9223372036854775807 then
    raise exception 'invalid_inventory_total_bytes' using errcode = '22023';
  end if;
  v_part_count := v_part_count_numeric::integer;
  v_total_bytes := v_total_numeric::bigint;

  -- If the full archive.record payload or an inventory wrapper was supplied,
  -- every echoed summary field must match the files actually being stored.
  if jsonb_typeof(p_inventory) = 'object' then
    if p_inventory ? 'archive_id' then
      if jsonb_typeof(p_inventory -> 'archive_id') <> 'string'
         or (p_inventory ->> 'archive_id') <> p_archive_id::text then
        raise exception 'inventory_archive_id_mismatch' using errcode = '22023';
      end if;
    end if;
    if p_inventory ? 'inventory_sha256' then
      if jsonb_typeof(p_inventory -> 'inventory_sha256') <> 'string'
         or (p_inventory ->> 'inventory_sha256') <> p_inventory_sha256 then
        raise exception 'inventory_sha256_mismatch' using errcode = '22023';
      end if;
    end if;
    if p_inventory ? 'manifest_version' then
      if jsonb_typeof(p_inventory -> 'manifest_version') <> 'number'
         or (p_inventory -> 'manifest_version') <> to_jsonb(p_manifest_version) then
        raise exception 'inventory_manifest_version_mismatch' using errcode = '22023';
      end if;
    end if;
    if p_inventory ? 'file_count' then
      if jsonb_typeof(p_inventory -> 'file_count') <> 'number'
         or (p_inventory -> 'file_count') <> to_jsonb(v_file_count) then
        raise exception 'inventory_file_count_mismatch' using errcode = '22023';
      end if;
    end if;
    if p_inventory ? 'part_count' then
      if jsonb_typeof(p_inventory -> 'part_count') <> 'number'
         or (p_inventory -> 'part_count') <> to_jsonb(v_part_count) then
        raise exception 'inventory_part_count_mismatch' using errcode = '22023';
      end if;
    end if;
    if p_inventory ? 'total_bytes' then
      if jsonb_typeof(p_inventory -> 'total_bytes') <> 'number'
         or (p_inventory -> 'total_bytes') <> to_jsonb(v_total_bytes) then
        raise exception 'inventory_total_bytes_mismatch' using errcode = '22023';
      end if;
    end if;
    if p_inventory ? 'source'
       and jsonb_typeof(p_inventory -> 'source') <> 'object' then
      raise exception 'invalid_inventory_source' using errcode = '22023';
    end if;
  end if;

  -- Idempotency: same archive UUID and identical logical payload is a no-op.
  select a.* into v_existing
  from public.archives a
  where a.id = p_archive_id;
  if found then
    if v_existing.workspace_id <> p_workspace_id then
      raise exception 'archive_id_conflict' using errcode = '23505';
    end if;
    if v_existing.revision_id <> p_revision_id
       or v_existing.inventory_sha256::text <> p_inventory_sha256
       or v_existing.manifest_version <> p_manifest_version
       or v_existing.file_count <> v_file_count
       or v_existing.part_count <> v_part_count
       or v_existing.total_bytes <> v_total_bytes
       or v_existing.created_by_device_id is distinct from p_created_by_device_id then
      raise exception 'archive_id_conflict' using errcode = '23505';
    end if;
    if (
      select count(*)
      from public.archive_files af
      where af.workspace_id = p_workspace_id
        and af.archive_id = p_archive_id
    ) <> v_file_count then
      raise exception 'archive_id_conflict' using errcode = '23505';
    end if;
    if exists (
      select 1
      from jsonb_array_elements(v_files) as f(value)
      left join public.archive_files af
        on af.workspace_id = p_workspace_id
       and af.archive_id = p_archive_id
       and af.path = (f.value ->> 'path')
       and af.path_key = (f.value ->> 'path_key')
       and af.size_bytes = ((f.value ->> 'size_bytes')::bigint)
       and af.sha256::text is not distinct from (f.value ->> 'sha256')
       and af.git_sha1::text is not distinct from (f.value ->> 'git_sha1')
       and af.part_size = ((f.value ->> 'part_size')::bigint)
       and af.part_count = ((f.value ->> 'part_count')::integer)
       and af.parts_sha256::text = (f.value ->> 'parts_sha256')
      where af.id is null
    ) then
      raise exception 'archive_id_conflict' using errcode = '23505';
    end if;
    return jsonb_build_object(
      'archive_id', p_archive_id,
      'state', v_existing.state,
      'recorded_at', v_existing.recorded_at,
      'duplicate', true
    );
  end if;

  select rv.* into v_revision
  from public.revisions rv
  where rv.workspace_id = p_workspace_id
    and rv.id = p_revision_id;
  if not found then
    raise exception 'revision_not_found' using errcode = 'P0002';
  end if;
  select repo.model_id into v_model_id
  from public.repositories repo
  where repo.workspace_id = p_workspace_id
    and repo.id = v_revision.repository_id;
  if v_model_id is null then
    raise exception 'model_not_found' using errcode = 'P0002';
  end if;

  -- Another archive UUID for the same revision+inventory is allowed but
  -- reported as a possible duplicate.
  v_duplicate := exists (
    select 1
    from public.archives a
    where a.workspace_id = p_workspace_id
      and a.revision_id = p_revision_id
      and a.inventory_sha256::text = p_inventory_sha256
      and a.id <> p_archive_id
  );

  -- The revision's source inventory is immutable once a path is recorded.
  if exists (
    select 1
    from jsonb_array_elements(v_files) as f(value)
    join public.revision_files rf
      on rf.workspace_id = p_workspace_id
     and rf.revision_id = p_revision_id
     and rf.path = (f.value ->> 'path')
    where rf.path_key <> (f.value ->> 'path_key')
       or rf.size_bytes <> ((f.value ->> 'size_bytes')::bigint)
       or rf.sha256::text is distinct from (f.value ->> 'sha256')
       or rf.git_sha1::text is distinct from (f.value ->> 'git_sha1')
  ) then
    raise exception 'revision_file_conflict' using errcode = '23505';
  end if;

  insert into public.revision_files(
    workspace_id, revision_id, path, path_key, size_bytes, sha256, git_sha1
  )
  select
    p_workspace_id,
    p_revision_id,
    f.value ->> 'path',
    f.value ->> 'path_key',
    (f.value ->> 'size_bytes')::bigint,
    (f.value ->> 'sha256')::char(64),
    (f.value ->> 'git_sha1')::char(40)
  from jsonb_array_elements(v_files) as f(value)
  where not exists (
    select 1
    from public.revision_files rf
    where rf.workspace_id = p_workspace_id
      and rf.revision_id = p_revision_id
      and rf.path = (f.value ->> 'path')
  );

  insert into public.archives(
    id, workspace_id, revision_id, inventory_sha256, state,
    file_count, part_count, total_bytes, manifest_version, manifest_sha256,
    created_by, created_by_device_id, recorded_at, stored_at, last_verified_at
  ) values (
    p_archive_id, p_workspace_id, p_revision_id, p_inventory_sha256::char(64),
    'stored', v_file_count, v_part_count, v_total_bytes,
    p_manifest_version::smallint, null, v_uid, p_created_by_device_id,
    v_now, v_now, null
  );

  insert into public.archive_files(
    workspace_id, archive_id, revision_file_id, path, path_key, size_bytes,
    sha256, git_sha1, part_size, part_count, parts_sha256
  )
  select
    p_workspace_id,
    p_archive_id,
    rf.id,
    f.value ->> 'path',
    f.value ->> 'path_key',
    (f.value ->> 'size_bytes')::bigint,
    (f.value ->> 'sha256')::char(64),
    (f.value ->> 'git_sha1')::char(40),
    (f.value ->> 'part_size')::bigint,
    (f.value ->> 'part_count')::integer,
    (f.value ->> 'parts_sha256')::char(64)
  from jsonb_array_elements(v_files) as f(value)
  join public.revision_files rf
    on rf.workspace_id = p_workspace_id
   and rf.revision_id = p_revision_id
   and rf.path = (f.value ->> 'path');
  get diagnostics v_inserted = row_count;
  if v_inserted <> v_file_count then
    raise exception 'archive_files_count_mismatch' using errcode = '23514';
  end if;

  perform app.log_activity(
    p_workspace_id, v_uid, p_created_by_device_id, 'archive.recorded',
    v_model_id, p_archive_id, null,
    jsonb_build_object(
      'archive_id', p_archive_id::text,
      'revision_id', p_revision_id::text,
      'inventory_sha256', p_inventory_sha256,
      'file_count', v_file_count,
      'part_count', v_part_count,
      'total_bytes', v_total_bytes,
      'manifest_version', p_manifest_version,
      'state', 'stored'
    )
  );

  return jsonb_build_object(
    'archive_id', p_archive_id,
    'state', 'stored',
    'recorded_at', v_now,
    'duplicate', v_duplicate
  );
end;
$$;

-- ---------------------------------------------------------------------------
-- Verification and repair evidence RPCs
-- ---------------------------------------------------------------------------

create or replace function public.record_verification(
  p_client_run_id uuid,
  p_workspace_id uuid,
  p_archive_id uuid,
  p_device_id uuid,
  p_source_kind text,
  p_result text,
  p_checked_files integer,
  p_checked_parts integer,
  p_checked_bytes bigint,
  p_tool_version text,
  p_failure_summary text,
  p_started_at timestamptz,
  p_finished_at timestamptz
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_existing public.archive_verifications%rowtype;
  v_archive public.archives%rowtype;
  v_verification_id uuid;
  v_now timestamptz := now();
  v_new_state text;
  v_retry_state text;
  v_model_id uuid;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner', 'editor']::text[]);
  perform app.require_active_device(p_workspace_id, p_device_id);

  if p_client_run_id is null or p_archive_id is null then
    raise exception 'invalid_verification_reference' using errcode = '22023';
  end if;
  if p_source_kind is distinct from 'telegram' then
    raise exception 'invalid_source_kind' using errcode = '22023';
  end if;
  if p_result is null or p_result not in ('passed', 'failed', 'error') then
    raise exception 'invalid_verification_result' using errcode = '22023';
  end if;
  if p_checked_files is null or p_checked_parts is null or p_checked_bytes is null
     or p_checked_files < 0 or p_checked_parts < 0 or p_checked_bytes < 0 then
    raise exception 'invalid_verification_counts' using errcode = '22023';
  end if;
  if not app.is_valid_tool_version(p_tool_version) then
    raise exception 'invalid_tool_version' using errcode = '22023';
  end if;
  if not app.is_valid_failure_summary(p_failure_summary) then
    raise exception 'invalid_failure_summary' using errcode = '22023';
  end if;
  if p_result = 'passed' and p_failure_summary is not null then
    raise exception 'passed_verification_has_failure_summary' using errcode = '22023';
  end if;

  -- Idempotency by (workspace_id, client_run_id); identical retry returns the
  -- original receipt, differing content is a conflict.
  select v.* into v_existing
  from public.archive_verifications v
  where v.workspace_id = p_workspace_id
    and v.client_run_id = p_client_run_id;
  if found then
    if v_existing.archive_id <> p_archive_id
       or v_existing.device_id <> p_device_id
       or v_existing.source_kind <> p_source_kind
       or v_existing.result <> p_result
       or v_existing.checked_files <> p_checked_files
       or v_existing.checked_parts <> p_checked_parts
       or v_existing.checked_bytes <> p_checked_bytes
       or v_existing.tool_version is distinct from p_tool_version
       or v_existing.failure_summary is distinct from p_failure_summary
       or v_existing.started_at is distinct from p_started_at
       or v_existing.finished_at is distinct from p_finished_at then
      raise exception 'verification_id_conflict' using errcode = '23505';
    end if;
    if p_result = 'passed' then
      v_retry_state := 'verified';
    elsif p_result = 'failed' then
      v_retry_state := 'damaged';
    else
      select a.state into v_retry_state
      from public.archives a
      where a.workspace_id = p_workspace_id and a.id = p_archive_id;
    end if;
    return jsonb_build_object(
      'verification_id', v_existing.id,
      'archive_state', v_retry_state,
      'recorded_at', v_existing.recorded_at
    );
  end if;

  select a.* into v_archive
  from public.archives a
  where a.workspace_id = p_workspace_id
    and a.id = p_archive_id
  for update;
  if not found then
    raise exception 'archive_not_found' using errcode = 'P0002';
  end if;

  if p_result = 'passed' then
    if p_checked_files <> v_archive.file_count
       or p_checked_parts <> v_archive.part_count
       or p_checked_bytes <> v_archive.total_bytes then
      raise exception 'passed_verification_counts_mismatch' using errcode = '22023';
    end if;
  else
    if p_checked_files > v_archive.file_count
       or p_checked_parts > v_archive.part_count
       or p_checked_bytes > v_archive.total_bytes then
      raise exception 'invalid_verification_counts' using errcode = '22023';
    end if;
  end if;

  insert into public.archive_verifications(
    workspace_id, archive_id, device_id, client_run_id, source_kind, result,
    checked_files, checked_parts, checked_bytes, tool_version, failure_summary,
    started_at, finished_at, recorded_at
  ) values (
    p_workspace_id, p_archive_id, p_device_id, p_client_run_id, p_source_kind,
    p_result, p_checked_files, p_checked_parts, p_checked_bytes, p_tool_version,
    p_failure_summary, p_started_at, p_finished_at, v_now
  ) returning id into v_verification_id;

  if p_result = 'passed' then
    update public.archives
       set state = 'verified', last_verified_at = v_now
     where workspace_id = p_workspace_id and id = p_archive_id;
    v_new_state := 'verified';
  elsif p_result = 'failed' then
    update public.archives
       set state = 'damaged', last_verified_at = null
     where workspace_id = p_workspace_id and id = p_archive_id;
    v_new_state := 'damaged';
  else
    v_new_state := v_archive.state;
  end if;

  select repo.model_id into v_model_id
  from public.revisions rv
  join public.repositories repo
    on repo.workspace_id = rv.workspace_id and repo.id = rv.repository_id
  where rv.workspace_id = p_workspace_id and rv.id = v_archive.revision_id;

  perform app.log_activity(
    p_workspace_id, v_uid, p_device_id, 'archive.verification.recorded',
    v_model_id, p_archive_id, null,
    jsonb_build_object(
      'archive_id', p_archive_id::text,
      'client_run_id', p_client_run_id::text,
      'source_kind', p_source_kind,
      'result', p_result,
      'checked_files', p_checked_files,
      'checked_parts', p_checked_parts,
      'checked_bytes', p_checked_bytes,
      'tool_version', p_tool_version
    )
  );

  return jsonb_build_object(
    'verification_id', v_verification_id,
    'archive_state', v_new_state,
    'recorded_at', v_now
  );
end;
$$;

create or replace function public.record_repair(
  p_client_repair_id uuid,
  p_workspace_id uuid,
  p_archive_id uuid,
  p_device_id uuid,
  p_parts_replaced integer,
  p_tool_version text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_existing public.archive_repairs%rowtype;
  v_archive public.archives%rowtype;
  v_repair_id uuid;
  v_now timestamptz := now();
  v_model_id uuid;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner', 'editor']::text[]);
  perform app.require_active_device(p_workspace_id, p_device_id);

  if p_client_repair_id is null or p_archive_id is null then
    raise exception 'invalid_repair_reference' using errcode = '22023';
  end if;
  if p_parts_replaced is null or p_parts_replaced < 1 then
    raise exception 'invalid_parts_replaced' using errcode = '22023';
  end if;
  if not app.is_valid_tool_version(p_tool_version) then
    raise exception 'invalid_tool_version' using errcode = '22023';
  end if;

  select r.* into v_existing
  from public.archive_repairs r
  where r.workspace_id = p_workspace_id
    and r.client_repair_id = p_client_repair_id;
  if found then
    if v_existing.archive_id <> p_archive_id
       or v_existing.device_id <> p_device_id
       or v_existing.parts_replaced <> p_parts_replaced
       or v_existing.tool_version is distinct from p_tool_version then
      raise exception 'repair_id_conflict' using errcode = '23505';
    end if;
    return jsonb_build_object(
      'repair_id', v_existing.id,
      'archive_state', 'stored',
      'recorded_at', v_existing.recorded_at
    );
  end if;

  select a.* into v_archive
  from public.archives a
  where a.workspace_id = p_workspace_id
    and a.id = p_archive_id
  for update;
  if not found then
    raise exception 'archive_not_found' using errcode = 'P0002';
  end if;
  if v_archive.state <> 'damaged' then
    raise exception 'archive_not_damaged' using errcode = '23514';
  end if;

  insert into public.archive_repairs(
    workspace_id, archive_id, device_id, client_repair_id,
    parts_replaced, tool_version, recorded_at
  ) values (
    p_workspace_id, p_archive_id, p_device_id, p_client_repair_id,
    p_parts_replaced, p_tool_version, v_now
  ) returning id into v_repair_id;

  update public.archives
     set state = 'stored', last_verified_at = null
   where workspace_id = p_workspace_id and id = p_archive_id;

  select repo.model_id into v_model_id
  from public.revisions rv
  join public.repositories repo
    on repo.workspace_id = rv.workspace_id and repo.id = rv.repository_id
  where rv.workspace_id = p_workspace_id and rv.id = v_archive.revision_id;

  perform app.log_activity(
    p_workspace_id, v_uid, p_device_id, 'archive.repaired',
    v_model_id, p_archive_id, null,
    jsonb_build_object(
      'archive_id', p_archive_id::text,
      'client_repair_id', p_client_repair_id::text,
      'parts_replaced', p_parts_replaced,
      'tool_version', p_tool_version
    )
  );

  return jsonb_build_object(
    'repair_id', v_repair_id,
    'archive_state', 'stored',
    'recorded_at', v_now
  );
end;
$$;

-- ---------------------------------------------------------------------------
-- Curation RPCs: merge, hide, restore
-- ---------------------------------------------------------------------------

create or replace function public.merge_models(
  p_source_model_id uuid,
  p_target_model_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_source public.models%rowtype;
  v_target public.models%rowtype;
  v_ws uuid;
  v_repo_count integer := 0;
  v_variant_count integer := 0;
  v_variant_collapsed integer := 0;
  v_rel_count integer := 0;
  v_rel_removed integer := 0;
  v_coll_count integer := 0;
  v_coll_collapsed integer := 0;
  v_cls_count integer := 0;
  v_sv public.model_variants%rowtype;
  v_tv_id uuid;
  v_target_has_primary boolean;
  v_row_count integer;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  if p_source_model_id is null or p_target_model_id is null then
    raise exception 'invalid_merge_reference' using errcode = '22023';
  end if;
  if p_source_model_id = p_target_model_id then
    raise exception 'merge_self' using errcode = '22023';
  end if;

  select m.* into v_source
  from public.models m
  where m.id = p_source_model_id
  for update;
  if not found then
    raise exception 'model_not_found' using errcode = 'P0002';
  end if;
  v_ws := v_source.workspace_id;
  perform app.require_role(v_ws, array['owner']::text[]);

  select m.* into v_target
  from public.models m
  where m.workspace_id = v_ws and m.id = p_target_model_id
  for update;
  if not found then
    raise exception 'target_model_not_found' using errcode = 'P0002';
  end if;

  if v_source.state = 'merged' then
    if v_source.merged_into_model_id = p_target_model_id then
      return jsonb_build_object(
        'source_model_id', p_source_model_id,
        'target_model_id', p_target_model_id,
        'state', 'merged',
        'already_merged', true,
        'repositories_moved', 0,
        'variants_moved', 0,
        'variants_collapsed', 0,
        'relationships_moved', 0,
        'relationships_collapsed', 0,
        'collection_items_moved', 0,
        'collection_items_collapsed', 0,
        'classifications_moved', 0
      );
    end if;
    raise exception 'model_already_merged' using errcode = '23514';
  end if;
  if v_target.state = 'merged' then
    raise exception 'target_model_merged' using errcode = '23514';
  end if;
  if v_target.state <> 'active' then
    raise exception 'target_model_not_active' using errcode = '23514';
  end if;

  perform set_config('app.merge_in_progress', 'on', true);

  -- Repositories move to the target; revisions/archives/files stay untouched.
  update public.repositories
     set model_id = p_target_model_id
   where workspace_id = v_ws and model_id = p_source_model_id;
  get diagnostics v_repo_count = row_count;

  -- Variants: collapse same-label variants into the target's variant (moving
  -- their variant_files and any derived_from links), then move the rest.
  select exists (
    select 1 from public.model_variants
    where workspace_id = v_ws and model_id = p_target_model_id and is_primary
  ) into v_target_has_primary;
  if v_target_has_primary then
    update public.model_variants
       set is_primary = false
     where workspace_id = v_ws and model_id = p_source_model_id and is_primary;
  end if;

  for v_sv in
    select * from public.model_variants
    where workspace_id = v_ws and model_id = p_source_model_id
    order by label
  loop
    select v.id into v_tv_id
    from public.model_variants v
    where v.workspace_id = v_ws
      and v.model_id = p_target_model_id
      and v.label = v_sv.label;
    if v_tv_id is not null then
      insert into public.variant_files(workspace_id, variant_id, revision_file_id, role)
      select v_sv.workspace_id, v_tv_id, vf.revision_file_id, vf.role
      from public.variant_files vf
      where vf.workspace_id = v_sv.workspace_id and vf.variant_id = v_sv.id
      on conflict (workspace_id, variant_id, revision_file_id) do nothing;
      delete from public.variant_files
       where workspace_id = v_sv.workspace_id and variant_id = v_sv.id;
      update public.model_variants
         set derived_from_variant_id = v_tv_id
       where workspace_id = v_sv.workspace_id
         and derived_from_variant_id = v_sv.id
         and id <> v_sv.id;
      if v_sv.is_primary
         and not exists (
           select 1 from public.model_variants
           where workspace_id = v_ws and model_id = p_target_model_id and is_primary
         ) then
        update public.model_variants set is_primary = true where id = v_tv_id;
      end if;
      delete from public.model_variants where id = v_sv.id;
      v_variant_collapsed := v_variant_collapsed + 1;
    end if;
  end loop;

  if exists (
    select 1 from public.model_variants
    where workspace_id = v_ws and model_id = p_target_model_id and is_primary
  ) then
    update public.model_variants
       set is_primary = false
     where workspace_id = v_ws and model_id = p_source_model_id and is_primary;
  end if;
  update public.model_variants
     set model_id = p_target_model_id
   where workspace_id = v_ws and model_id = p_source_model_id;
  get diagnostics v_variant_count = row_count;

  -- Relationships: avoid self-links, collapse duplicates, repoint both ends.
  delete from public.model_relationships
   where workspace_id = v_ws
     and ((model_id = p_source_model_id and related_model_id = p_target_model_id)
       or (model_id = p_target_model_id and related_model_id = p_source_model_id));
  get diagnostics v_row_count = row_count;
  v_rel_removed := v_rel_removed + v_row_count;

  delete from public.model_relationships s
   where s.workspace_id = v_ws
     and s.related_model_id = p_source_model_id
     and exists (
       select 1 from public.model_relationships t
       where t.workspace_id = s.workspace_id
         and t.model_id = s.model_id
         and t.relation = s.relation
         and t.related_model_id = p_target_model_id
     );
  get diagnostics v_row_count = row_count;
  v_rel_removed := v_rel_removed + v_row_count;

  update public.model_relationships
     set related_model_id = p_target_model_id
   where workspace_id = v_ws and related_model_id = p_source_model_id;

  delete from public.model_relationships s
   where s.workspace_id = v_ws
     and s.model_id = p_source_model_id
     and exists (
       select 1 from public.model_relationships t
       where t.workspace_id = s.workspace_id
         and t.model_id = p_target_model_id
         and t.relation = s.relation
         and coalesce(t.related_model_id::text, lower(t.related_repo_id))
           = coalesce(s.related_model_id::text, lower(s.related_repo_id))
     );
  get diagnostics v_row_count = row_count;
  v_rel_removed := v_rel_removed + v_row_count;

  update public.model_relationships
     set model_id = p_target_model_id
   where workspace_id = v_ws and model_id = p_source_model_id;
  get diagnostics v_rel_count = row_count;

  -- Collections: collapse duplicate membership, then repoint remaining items.
  delete from public.collection_items ci
   where ci.workspace_id = v_ws
     and ci.model_id = p_source_model_id
     and exists (
       select 1 from public.collection_items t
       where t.workspace_id = ci.workspace_id
         and t.collection_id = ci.collection_id
         and t.model_id = p_target_model_id
     );
  get diagnostics v_coll_collapsed = row_count;

  update public.collection_items
     set model_id = p_target_model_id
   where workspace_id = v_ws and model_id = p_source_model_id;
  get diagnostics v_coll_count = row_count;

  -- Classifications: unique by (model, scheme, method_version). Move claims
  -- that do not collide; colliding claims stay on the merged source row so no
  -- append-only classification_evidence is rewritten or deleted.
  update public.classifications c
     set model_id = p_target_model_id
   where c.workspace_id = v_ws
     and c.model_id = p_source_model_id
     and not exists (
       select 1 from public.classifications t
       where t.workspace_id = c.workspace_id
         and t.model_id = p_target_model_id
         and t.scheme = c.scheme
         and t.method_version = c.method_version
     );
  get diagnostics v_cls_count = row_count;

  update public.models
     set state = 'merged', merged_into_model_id = p_target_model_id
   where workspace_id = v_ws and id = p_source_model_id;

  perform set_config('app.merge_in_progress', '', true);

  perform app.log_activity(
    v_ws, v_uid, null, 'model.merged',
    p_target_model_id, null, null,
    jsonb_build_object(
      'source_model_id', p_source_model_id::text,
      'target_model_id', p_target_model_id::text
    )
  );

  return jsonb_build_object(
    'source_model_id', p_source_model_id,
    'target_model_id', p_target_model_id,
    'state', 'merged',
    'already_merged', false,
    'repositories_moved', v_repo_count,
    'variants_moved', v_variant_count,
    'variants_collapsed', v_variant_collapsed,
    'relationships_moved', v_rel_count,
    'relationships_collapsed', v_rel_removed,
    'collection_items_moved', v_coll_count,
    'collection_items_collapsed', v_coll_collapsed,
    'classifications_moved', v_cls_count
  );
end;
$$;

create or replace function public.hide_model(p_model_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_model public.models%rowtype;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  select m.* into v_model
  from public.models m
  where m.id = p_model_id
  for update;
  if not found then
    raise exception 'model_not_found' using errcode = 'P0002';
  end if;
  perform app.require_role(v_model.workspace_id, array['owner', 'editor']::text[]);
  if v_model.state = 'merged' then
    raise exception 'model_merged' using errcode = '23514';
  end if;
  if v_model.state = 'hidden' then
    return jsonb_build_object('model_id', v_model.id, 'state', 'hidden', 'changed', false);
  end if;
  update public.models
     set state = 'hidden'
   where workspace_id = v_model.workspace_id and id = v_model.id;
  perform app.log_activity(
    v_model.workspace_id, v_uid, null, 'model.hidden',
    v_model.id, null, null,
    jsonb_build_object('name', v_model.name, 'changed_fields', jsonb_build_array('state'))
  );
  return jsonb_build_object('model_id', v_model.id, 'state', 'hidden', 'changed', true);
end;
$$;

create or replace function public.restore_model(p_model_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_model public.models%rowtype;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  select m.* into v_model
  from public.models m
  where m.id = p_model_id
  for update;
  if not found then
    raise exception 'model_not_found' using errcode = 'P0002';
  end if;
  perform app.require_role(v_model.workspace_id, array['owner', 'editor']::text[]);
  if v_model.state = 'merged' then
    raise exception 'model_merged' using errcode = '23514';
  end if;
  if v_model.state = 'active' then
    return jsonb_build_object('model_id', v_model.id, 'state', 'active', 'changed', false);
  end if;
  update public.models
     set state = 'active'
   where workspace_id = v_model.workspace_id and id = v_model.id;
  perform app.log_activity(
    v_model.workspace_id, v_uid, null, 'model.restored',
    v_model.id, null, null,
    jsonb_build_object('name', v_model.name, 'changed_fields', jsonb_build_array('state'))
  );
  return jsonb_build_object('model_id', v_model.id, 'state', 'active', 'changed', true);
end;
$$;

-- ---------------------------------------------------------------------------
-- Workspace bootstrap and owner-only membership RPCs
-- ---------------------------------------------------------------------------

create or replace function public.create_workspace(p_name text)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_name text;
  v_workspace_id uuid;
  v_created_at timestamptz;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  v_name := btrim(coalesce(p_name, ''));
  if char_length(v_name) not between 1 and 120 then
    raise exception 'invalid_workspace_name' using errcode = '22023';
  end if;
  insert into public.profiles(user_id) values (v_uid)
  on conflict (user_id) do nothing;
  insert into public.workspaces(name)
  values (v_name)
  returning id, created_at into v_workspace_id, v_created_at;
  insert into public.workspace_members(workspace_id, user_id, role)
  values (v_workspace_id, v_uid, 'owner');
  return jsonb_build_object(
    'workspace_id', v_workspace_id,
    'name', v_name,
    'role', 'owner',
    'created_at', v_created_at
  );
end;
$$;

create or replace function public.add_workspace_member(
  p_workspace_id uuid,
  p_user_id uuid,
  p_role text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_existing_role text;
  v_joined_at timestamptz;
begin
  if (select auth.uid()) is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner']::text[]);
  if p_user_id is null then
    raise exception 'invalid_user' using errcode = '22023';
  end if;
  if p_role is null or p_role not in ('owner', 'editor', 'viewer') then
    raise exception 'invalid_role' using errcode = '22023';
  end if;
  if not exists (select 1 from auth.users u where u.id = p_user_id) then
    raise exception 'user_not_found' using errcode = 'P0002';
  end if;
  insert into public.profiles(user_id) values (p_user_id)
  on conflict (user_id) do nothing;

  select m.role into v_existing_role
  from public.workspace_members m
  where m.workspace_id = p_workspace_id and m.user_id = p_user_id;
  if found then
    if v_existing_role = p_role then
      return jsonb_build_object(
        'workspace_id', p_workspace_id,
        'user_id', p_user_id,
        'role', p_role,
        'created', false
      );
    end if;
    raise exception 'member_exists' using errcode = '23505';
  end if;
  insert into public.workspace_members(workspace_id, user_id, role)
  values (p_workspace_id, p_user_id, p_role)
  returning joined_at into v_joined_at;
  return jsonb_build_object(
    'workspace_id', p_workspace_id,
    'user_id', p_user_id,
    'role', p_role,
    'created', true,
    'joined_at', v_joined_at
  );
end;
$$;

create or replace function public.update_workspace_member_role(
  p_workspace_id uuid,
  p_user_id uuid,
  p_role text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_old_role text;
begin
  if (select auth.uid()) is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner']::text[]);
  if p_user_id is null then
    raise exception 'invalid_user' using errcode = '22023';
  end if;
  if p_role is null or p_role not in ('owner', 'editor', 'viewer') then
    raise exception 'invalid_role' using errcode = '22023';
  end if;
  select m.role into v_old_role
  from public.workspace_members m
  where m.workspace_id = p_workspace_id and m.user_id = p_user_id
  for update;
  if not found then
    raise exception 'member_not_found' using errcode = 'P0002';
  end if;
  if v_old_role = p_role then
    return jsonb_build_object(
      'workspace_id', p_workspace_id, 'user_id', p_user_id,
      'role', p_role, 'changed', false
    );
  end if;
  if v_old_role = 'owner' and p_role <> 'owner'
     and not exists (
       select 1 from public.workspace_members m
       where m.workspace_id = p_workspace_id
         and m.role = 'owner'
         and m.user_id <> p_user_id
     ) then
    raise exception 'workspace_requires_an_owner' using errcode = '23514';
  end if;
  update public.workspace_members
     set role = p_role
   where workspace_id = p_workspace_id and user_id = p_user_id;
  return jsonb_build_object(
    'workspace_id', p_workspace_id, 'user_id', p_user_id,
    'role', p_role, 'changed', true
  );
end;
$$;

create or replace function public.remove_workspace_member(
  p_workspace_id uuid,
  p_user_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_old_role text;
begin
  if (select auth.uid()) is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(p_workspace_id, array['owner']::text[]);
  if p_user_id is null then
    raise exception 'invalid_user' using errcode = '22023';
  end if;
  select m.role into v_old_role
  from public.workspace_members m
  where m.workspace_id = p_workspace_id and m.user_id = p_user_id
  for update;
  if not found then
    return jsonb_build_object(
      'workspace_id', p_workspace_id, 'user_id', p_user_id, 'removed', false
    );
  end if;
  if v_old_role = 'owner'
     and not exists (
       select 1 from public.workspace_members m
       where m.workspace_id = p_workspace_id
         and m.role = 'owner'
         and m.user_id <> p_user_id
     ) then
    raise exception 'workspace_requires_an_owner' using errcode = '23514';
  end if;
  begin
    delete from public.workspace_members
     where workspace_id = p_workspace_id and user_id = p_user_id;
  exception when foreign_key_violation then
    raise exception 'member_has_immutable_evidence' using errcode = '23503';
  end;
  return jsonb_build_object(
    'workspace_id', p_workspace_id, 'user_id', p_user_id, 'removed', true
  );
end;
$$;

create or replace function public.list_workspace_members(p_workspace_id uuid)
returns table (
  user_id uuid,
  display_name text,
  role text,
  joined_at timestamptz
)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  perform app.require_role(
    p_workspace_id, array['owner', 'editor', 'viewer']::text[]
  );
  return query
    select m.user_id, p.display_name, m.role, m.joined_at
    from public.workspace_members m
    join public.profiles p on p.user_id = m.user_id
    where m.workspace_id = p_workspace_id
    order by m.joined_at, m.user_id;
end;
$$;

-- ---------------------------------------------------------------------------
-- Device RPCs (caller-owned devices; revoke never deletes archive evidence)
-- ---------------------------------------------------------------------------

create or replace function public.register_device(
  p_workspace_id uuid,
  p_label text,
  p_platform text default null,
  p_app_version text default null,
  p_device_id uuid default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_label text;
  v_platform text;
  v_app_version text;
  v_device public.devices%rowtype;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  perform app.require_role(
    p_workspace_id, array['owner', 'editor', 'viewer']::text[]
  );
  v_label := btrim(coalesce(p_label, ''));
  if char_length(v_label) not between 1 and 80
     or v_label ~ '[[:cntrl:]]' then
    raise exception 'invalid_device_label' using errcode = '22023';
  end if;
  if p_platform is not null then
    if char_length(p_platform) > 40 or p_platform ~ '[[:cntrl:]]' then
      raise exception 'invalid_device_platform' using errcode = '22023';
    end if;
    v_platform := nullif(btrim(p_platform), '');
  end if;
  if p_app_version is not null then
    if char_length(p_app_version) > 40 or p_app_version ~ '[[:cntrl:]]' then
      raise exception 'invalid_device_version' using errcode = '22023';
    end if;
    v_app_version := nullif(btrim(p_app_version), '');
  end if;

  if p_device_id is not null then
    select d.* into v_device
    from public.devices d
    where d.id = p_device_id
    for update;
    if found then
      if v_device.workspace_id <> p_workspace_id or v_device.user_id <> v_uid then
        raise exception 'device_conflict' using errcode = '23505';
      end if;
      if v_device.revoked_at is not null then
        raise exception 'device_revoked' using errcode = '42501';
      end if;
      update public.devices
         set label = v_label,
             platform = v_platform,
             app_version = v_app_version,
             last_seen_at = now()
       where id = p_device_id
      returning * into v_device;
      return jsonb_build_object(
        'device_id', v_device.id,
        'workspace_id', v_device.workspace_id,
        'label', v_device.label,
        'platform', v_device.platform,
        'app_version', v_device.app_version,
        'revoked_at', v_device.revoked_at,
        'created_at', v_device.created_at,
        'created', false
      );
    end if;
  end if;

  insert into public.devices(
    id, workspace_id, user_id, label, platform, app_version, last_seen_at
  ) values (
    coalesce(p_device_id, gen_random_uuid()),
    p_workspace_id, v_uid, v_label, v_platform, v_app_version, now()
  ) returning * into v_device;
  return jsonb_build_object(
    'device_id', v_device.id,
    'workspace_id', v_device.workspace_id,
    'label', v_device.label,
    'platform', v_device.platform,
    'app_version', v_device.app_version,
    'revoked_at', v_device.revoked_at,
    'created_at', v_device.created_at,
    'created', true
  );
end;
$$;

create or replace function public.rename_device(
  p_device_id uuid,
  p_label text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_device public.devices%rowtype;
  v_label text;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  select d.* into v_device from public.devices d where d.id = p_device_id for update;
  if not found then
    raise exception 'device_not_found' using errcode = 'P0002';
  end if;
  if v_device.user_id <> v_uid then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  v_label := btrim(coalesce(p_label, ''));
  if char_length(v_label) not between 1 and 80
     or v_label ~ '[[:cntrl:]]' then
    raise exception 'invalid_device_label' using errcode = '22023';
  end if;
  if v_device.label = v_label then
    return jsonb_build_object(
      'device_id', v_device.id, 'label', v_label, 'renamed', false
    );
  end if;
  update public.devices
     set label = v_label
   where id = p_device_id
  returning * into v_device;
  return jsonb_build_object(
    'device_id', v_device.id, 'label', v_device.label, 'renamed', true
  );
end;
$$;

create or replace function public.revoke_device(p_device_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_uid uuid := (select auth.uid());
  v_device public.devices%rowtype;
begin
  if v_uid is null then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  select d.* into v_device from public.devices d where d.id = p_device_id for update;
  if not found then
    raise exception 'device_not_found' using errcode = 'P0002';
  end if;
  if v_device.user_id <> v_uid then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
  if v_device.revoked_at is not null then
    return jsonb_build_object(
      'device_id', v_device.id,
      'revoked_at', v_device.revoked_at,
      'already_revoked', true
    );
  end if;
  update public.devices
     set revoked_at = now()
   where id = p_device_id
  returning * into v_device;
  return jsonb_build_object(
    'device_id', v_device.id,
    'revoked_at', v_device.revoked_at,
    'already_revoked', false
  );
end;
$$;

-- ---------------------------------------------------------------------------
-- Final privilege sweep for this migration
-- ---------------------------------------------------------------------------

revoke all on all functions in schema public from public, anon, authenticated;
revoke all on all functions in schema app from public, anon, authenticated;
revoke create on schema public from public, anon, authenticated;
revoke create on schema app from public, anon, authenticated;

grant execute on function public.ensure_repository_revision(
  uuid, text, text, text, text, boolean, uuid, text, text
) to authenticated;
grant execute on function public.record_archive(
  uuid, uuid, uuid, text, integer, jsonb, uuid, text
) to authenticated;
grant execute on function public.record_verification(
  uuid, uuid, uuid, uuid, text, text, integer, integer, bigint, text, text,
  timestamptz, timestamptz
) to authenticated;
grant execute on function public.record_repair(
  uuid, uuid, uuid, uuid, integer, text
) to authenticated;
grant execute on function public.merge_models(uuid, uuid) to authenticated;
grant execute on function public.hide_model(uuid) to authenticated;
grant execute on function public.restore_model(uuid) to authenticated;
grant execute on function public.create_workspace(text) to authenticated;
grant execute on function public.add_workspace_member(uuid, uuid, text) to authenticated;
grant execute on function public.update_workspace_member_role(uuid, uuid, text) to authenticated;
grant execute on function public.remove_workspace_member(uuid, uuid) to authenticated;
grant execute on function public.list_workspace_members(uuid) to authenticated;
grant execute on function public.register_device(uuid, text, text, text, uuid) to authenticated;
grant execute on function public.rename_device(uuid, text) to authenticated;
grant execute on function public.revoke_device(uuid) to authenticated;

grant execute on function app.is_member(uuid) to authenticated;
grant execute on function app.has_role(uuid, text[]) to authenticated;
grant execute on function app.repo_key(text) to authenticated;
grant execute on function app.is_safe_source_path(text) to authenticated;
grant execute on function app.is_safe_path_key(text) to authenticated;
grant execute on function app.is_public_url(text) to authenticated;
grant execute on function app.valid_sha256(text) to authenticated;
grant execute on function app.valid_sha1(text) to authenticated;

grant usage on schema public, app to service_role;
grant all privileges on all tables in schema public to service_role;
grant all privileges on all sequences in schema public to service_role;
grant execute on all functions in schema public to service_role;
grant execute on all functions in schema app to service_role;

commit;
