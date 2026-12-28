-- Workspace security, immutable evidence guards, RLS policies and grants.
-- Every function is schema-qualified and uses a fixed empty search_path.

begin;

-- ---------------------------------------------------------------------------
-- Non-recursive membership helpers (SECURITY DEFINER owned by migration role)
-- ---------------------------------------------------------------------------

create or replace function app.is_member(w uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
    from public.workspace_members m
    where m.workspace_id = w
      and m.user_id = (select auth.uid())
  );
$$;

create or replace function app.has_role(w uuid, roles text[])
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
    from public.workspace_members m
    where m.workspace_id = w
      and m.user_id = (select auth.uid())
      and m.role = any(roles)
  );
$$;

create or replace function app.require_role(p_workspace_id uuid, p_roles text[])
returns void
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if auth.uid() is null or not app.has_role(p_workspace_id, p_roles) then
    raise exception 'not_authorized' using errcode = '42501';
  end if;
end;
$$;

create or replace function app.require_active_device(p_workspace_id uuid, p_device_id uuid)
returns void
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if p_device_id is null or auth.uid() is null then
    raise exception 'device_required' using errcode = '42501';
  end if;
  if not exists (
    select 1
    from public.devices d
    where d.workspace_id = p_workspace_id
      and d.id = p_device_id
      and d.user_id = (select auth.uid())
      and d.revoked_at is null
  ) then
    raise exception 'device_not_active_or_not_owned' using errcode = '42501';
  end if;
end;
$$;

create or replace function app.log_activity(
  p_workspace_id uuid,
  p_actor_user_id uuid,
  p_device_id uuid,
  p_kind text,
  p_model_id uuid,
  p_archive_id uuid,
  p_collection_id uuid,
  p_payload jsonb
)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  insert into public.activity_events (
    workspace_id, actor_user_id, device_id, kind,
    model_id, archive_id, collection_id, payload
  ) values (
    p_workspace_id, p_actor_user_id, p_device_id, p_kind,
    p_model_id, p_archive_id, p_collection_id,
    coalesce(p_payload, '{}'::jsonb)
  );
end;
$$;

-- ---------------------------------------------------------------------------
-- Updated-at and immutability/validation triggers
-- ---------------------------------------------------------------------------

create or replace function app.set_updated_at()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

create or replace function app.guard_model_write()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    if new.state = 'merged'
       and coalesce(current_setting('app.merge_in_progress', true), '') <> 'on' then
      raise exception 'model_merge_requires_rpc' using errcode = '42501';
    end if;
    return new;
  end if;
  if new.state = 'merged' and old.state <> 'merged'
     and coalesce(current_setting('app.merge_in_progress', true), '') <> 'on' then
    raise exception 'model_merge_requires_rpc' using errcode = '42501';
  end if;
  if old.state = 'merged'
     and (new.state <> 'merged'
          or new.merged_into_model_id is distinct from old.merged_into_model_id)
     and coalesce(current_setting('app.merge_in_progress', true), '') <> 'on' then
    raise exception 'merged_model_changes_require_rpc' using errcode = '42501';
  end if;
  return new;
end;
$$;

create or replace function app.prevent_row_change()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  raise exception '% is immutable/append-only', tg_table_name using errcode = '42501';
end;
$$;

create or replace function app.prevent_model_delete()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  raise exception 'models cannot be hard-deleted' using errcode = '42501';
end;
$$;

create or replace function app.guard_archive_change()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'DELETE' then
    raise exception 'archives cannot be deleted' using errcode = '42501';
  end if;
  if new.workspace_id is distinct from old.workspace_id
     or new.revision_id is distinct from old.revision_id
     or new.inventory_sha256 is distinct from old.inventory_sha256
     or new.file_count is distinct from old.file_count
     or new.part_count is distinct from old.part_count
     or new.total_bytes is distinct from old.total_bytes
     or new.manifest_version is distinct from old.manifest_version
     or new.manifest_sha256 is distinct from old.manifest_sha256
     or new.created_by is distinct from old.created_by
     or new.created_by_device_id is distinct from old.created_by_device_id
     or new.recorded_at is distinct from old.recorded_at
     or new.stored_at is distinct from old.stored_at then
    raise exception 'archive_identity_is_immutable' using errcode = '42501';
  end if;
  return new;
end;
$$;

create or replace function app.validate_repository_write()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if exists (
    select 1
    from public.repository_aliases a
    where a.workspace_id = new.workspace_id
      and a.provider = new.provider
      and a.alias_key = new.repo_key
  ) then
    raise exception 'repository_key_conflicts_with_alias' using errcode = '23505';
  end if;
  return new;
end;
$$;

create or replace function app.validate_repository_alias()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if exists (
    select 1
    from public.repositories r
    where r.workspace_id = new.workspace_id
      and r.provider = new.provider
      and r.repo_key = new.alias_key
  ) then
    raise exception 'alias_conflicts_with_repository' using errcode = '23505';
  end if;
  return new;
end;
$$;

create or replace function app.validate_variant_file()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_variant_model uuid;
  v_file_model uuid;
begin
  select v.model_id into v_variant_model
  from public.model_variants v
  where v.workspace_id = new.workspace_id and v.id = new.variant_id;

  select r.model_id into v_file_model
  from public.revision_files rf
  join public.revisions rev
    on rev.workspace_id = rf.workspace_id and rev.id = rf.revision_id
  join public.repositories r
    on r.workspace_id = rev.workspace_id and r.id = rev.repository_id
  where rf.workspace_id = new.workspace_id and rf.id = new.revision_file_id;

  if v_variant_model is null or v_file_model is null
     or v_variant_model <> v_file_model then
    raise exception 'variant_file_model_mismatch' using errcode = '23514';
  end if;
  return new;
end;
$$;

create or replace function app.validate_archive_file()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_revision_id uuid;
  v_manifest_version smallint;
  v_file_revision_id uuid;
  v_file_path text;
begin
  select a.revision_id, a.manifest_version
    into v_revision_id, v_manifest_version
  from public.archives a
  where a.workspace_id = new.workspace_id and a.id = new.archive_id;

  select rf.revision_id, rf.path
    into v_file_revision_id, v_file_path
  from public.revision_files rf
  where rf.workspace_id = new.workspace_id and rf.id = new.revision_file_id;

  if v_revision_id is null or v_file_revision_id is null then
    raise exception 'archive_file_reference_missing' using errcode = '23503';
  end if;
  if v_file_revision_id <> v_revision_id then
    raise exception 'archive_file_revision_mismatch' using errcode = '23514';
  end if;
  if v_file_path <> new.path then
    raise exception 'archive_file_path_mismatch' using errcode = '23514';
  end if;
  if v_manifest_version >= 2 and new.sha256 is null then
    raise exception 'v2_archive_file_requires_sha256' using errcode = '23514';
  end if;
  return new;
end;
$$;

create or replace function app.validate_activity_event()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_allowed text[];
begin
  if new.payload is null or jsonb_typeof(new.payload) <> 'object' then
    raise exception 'invalid_activity_payload' using errcode = '22023';
  end if;
  if octet_length(new.payload::text) > 4096 then
    raise exception 'activity_payload_too_large' using errcode = '22023';
  end if;
  v_allowed := case new.kind
    when 'model.created' then
      array['name', 'developer', 'changed_fields', 'merged_into_model_id']::text[]
    when 'model.updated' then
      array['name', 'developer', 'changed_fields', 'merged_into_model_id']::text[]
    when 'model.hidden' then
      array['name', 'developer', 'changed_fields', 'merged_into_model_id']::text[]
    when 'model.restored' then
      array['name', 'developer', 'changed_fields', 'merged_into_model_id']::text[]
    when 'model.merged' then
      array['source_model_id', 'target_model_id']::text[]
    when 'repository.linked' then
      array['repository_id', 'provider', 'repo_id', 'old_repo_id']::text[]
    when 'repository.renamed' then
      array['repository_id', 'provider', 'repo_id', 'old_repo_id']::text[]
    when 'archive.recorded' then
      array['archive_id', 'revision_id', 'inventory_sha256', 'file_count',
            'part_count', 'total_bytes', 'manifest_version', 'state']::text[]
    when 'archive.verification.recorded' then
      array['archive_id', 'client_run_id', 'source_kind', 'result',
            'checked_files', 'checked_parts', 'checked_bytes', 'tool_version']::text[]
    when 'archive.repaired' then
      array['archive_id', 'client_repair_id', 'parts_replaced', 'tool_version']::text[]
    when 'classification.recorded' then
      array['model_id', 'scheme', 'method_version', 'label']::text[]
    when 'collection.created' then
      array['collection_id', 'name']::text[]
    when 'collection.updated' then
      array['collection_id', 'name']::text[]
    when 'collection.deleted' then
      array['collection_id', 'name']::text[]
    when 'collection.item.added' then
      array['collection_id', 'model_id', 'position']::text[]
    when 'collection.item.removed' then
      array['collection_id', 'model_id', 'position']::text[]
    else null
  end;
  if v_allowed is null then
    raise exception 'activity_kind_not_allowed' using errcode = '22023';
  end if;
  if exists (
    select 1
    from jsonb_object_keys(new.payload) as k
    where not (k = any(v_allowed))
  ) then
    raise exception 'activity_payload_key_not_allowed' using errcode = '22023';
  end if;
  if exists (
    select 1
    from jsonb_each(new.payload) as e(k, v)
    where jsonb_typeof(e.v) = 'object'
       or (jsonb_typeof(e.v) = 'array' and (
             jsonb_array_length(e.v) > 32
             or exists (
               select 1
               from jsonb_array_elements(e.v) as elem
               where jsonb_typeof(elem) not in ('string', 'number', 'boolean', 'null')
             )
           ))
       or (jsonb_typeof(e.v) = 'string'
           and char_length(e.v #>> '{}') > 512)
  ) then
    raise exception 'activity_payload_value_not_allowed' using errcode = '22023';
  end if;
  if new.payload ? 'changed_fields' then
    if jsonb_typeof(new.payload -> 'changed_fields') <> 'array'
       or exists (
         select 1
         from jsonb_array_elements(new.payload -> 'changed_fields') as elem
         where jsonb_typeof(elem) <> 'string'
            or (elem #>> '{}') not in (
              'name', 'developer', 'summary', 'model_type', 'architecture',
              'parameter_count', 'context_length', 'slug', 'state',
              'merged_into_model_id'
            )
       ) then
      raise exception 'activity_changed_fields_invalid' using errcode = '22023';
    end if;
  end if;
  return new;
end;
$$;

create or replace function app.enforce_workspace_member_owner()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'UPDATE' then
    if new.workspace_id is distinct from old.workspace_id
       or new.user_id is distinct from old.user_id then
      raise exception 'membership_identity_is_immutable' using errcode = '42501';
    end if;
    if old.role = 'owner' and new.role <> 'owner'
       and exists (select 1 from public.workspaces w where w.id = old.workspace_id)
       and not exists (
         select 1 from public.workspace_members m
         where m.workspace_id = old.workspace_id
           and m.role = 'owner'
           and m.user_id <> old.user_id
       ) then
      raise exception 'workspace_requires_an_owner' using errcode = '23514';
    end if;
  elsif tg_op = 'DELETE' then
    if old.role = 'owner'
       and exists (select 1 from public.workspaces w where w.id = old.workspace_id)
       and not exists (
         select 1 from public.workspace_members m
         where m.workspace_id = old.workspace_id
           and m.role = 'owner'
           and m.user_id <> old.user_id
       ) then
      raise exception 'workspace_requires_an_owner' using errcode = '23514';
    end if;
    return old;
  end if;
  return new;
end;
$$;

-- Attach row-level guard and timestamp triggers.
create trigger workspace_members_owner_guard
  before update or delete on public.workspace_members
  for each row execute function app.enforce_workspace_member_owner();

create trigger models_set_updated_at
  before update on public.models
  for each row execute function app.set_updated_at();
create trigger models_guard_write
  before insert or update on public.models
  for each row execute function app.guard_model_write();
create trigger models_no_delete
  before delete on public.models
  for each row execute function app.prevent_model_delete();

create trigger repositories_validate
  before insert or update on public.repositories
  for each row execute function app.validate_repository_write();
create trigger repository_aliases_validate
  before insert or update on public.repository_aliases
  for each row execute function app.validate_repository_alias();

create trigger revisions_immutable
  before update or delete on public.revisions
  for each row execute function app.prevent_row_change();
create trigger revision_files_immutable
  before update or delete on public.revision_files
  for each row execute function app.prevent_row_change();

create trigger model_variants_set_updated_at
  before update on public.model_variants
  for each row execute function app.set_updated_at();
create trigger variant_files_validate
  before insert or update on public.variant_files
  for each row execute function app.validate_variant_file();

create trigger collections_set_updated_at
  before update on public.collections
  for each row execute function app.set_updated_at();

create trigger classification_evidence_immutable
  before update or delete on public.classification_evidence
  for each row execute function app.prevent_row_change();

create trigger archives_guard_change
  before update or delete on public.archives
  for each row execute function app.guard_archive_change();
create trigger archive_files_validate
  before insert on public.archive_files
  for each row execute function app.validate_archive_file();
create trigger archive_files_immutable
  before update or delete on public.archive_files
  for each row execute function app.prevent_row_change();
create trigger archive_verifications_append_only
  before update or delete on public.archive_verifications
  for each row execute function app.prevent_row_change();
create trigger archive_repairs_append_only
  before update or delete on public.archive_repairs
  for each row execute function app.prevent_row_change();
create trigger activity_events_validate
  before insert on public.activity_events
  for each row execute function app.validate_activity_event();
create trigger activity_events_append_only
  before update or delete on public.activity_events
  for each row execute function app.prevent_row_change();

-- ---------------------------------------------------------------------------
-- Row level security: enabled on every public table
-- ---------------------------------------------------------------------------

alter table public.workspaces enable row level security;
alter table public.profiles enable row level security;
alter table public.workspace_members enable row level security;
alter table public.devices enable row level security;
alter table public.models enable row level security;
alter table public.repositories enable row level security;
alter table public.repository_aliases enable row level security;
alter table public.revisions enable row level security;
alter table public.revision_files enable row level security;
alter table public.model_variants enable row level security;
alter table public.variant_files enable row level security;
alter table public.model_relationships enable row level security;
alter table public.classifications enable row level security;
alter table public.classification_evidence enable row level security;
alter table public.collections enable row level security;
alter table public.collection_items enable row level security;
alter table public.archives enable row level security;
alter table public.archive_files enable row level security;
alter table public.archive_verifications enable row level security;
alter table public.archive_repairs enable row level security;
alter table public.activity_events enable row level security;

-- Profiles: self-service only. Workspace creation/membership RPCs create rows
-- for users acting on their own behalf; no open membership writes exist.
create policy profiles_select_self on public.profiles
  for select to authenticated
  using (user_id = (select auth.uid()));
create policy profiles_update_self on public.profiles
  for update to authenticated
  using (user_id = (select auth.uid()))
  with check (user_id = (select auth.uid()));

-- Workspace and membership visibility.
create policy workspaces_select_member on public.workspaces
  for select to authenticated
  using (app.is_member(id));

create policy workspace_members_select_member on public.workspace_members
  for select to authenticated
  using (user_id = (select auth.uid()) or app.is_member(workspace_id));

create policy devices_select_member on public.devices
  for select to authenticated
  using (app.is_member(workspace_id));

-- Read-only tables for ordinary members; writes go through RPCs only.
create policy revisions_select_member on public.revisions
  for select to authenticated using (app.is_member(workspace_id));
create policy revision_files_select_member on public.revision_files
  for select to authenticated using (app.is_member(workspace_id));
create policy archives_select_member on public.archives
  for select to authenticated using (app.is_member(workspace_id));
create policy archive_files_select_member on public.archive_files
  for select to authenticated using (app.is_member(workspace_id));
create policy archive_verifications_select_member on public.archive_verifications
  for select to authenticated using (app.is_member(workspace_id));
create policy archive_repairs_select_member on public.archive_repairs
  for select to authenticated using (app.is_member(workspace_id));
create policy activity_events_select_member on public.activity_events
  for select to authenticated using (app.is_member(workspace_id));

-- Editor-owned catalogue tables: read for members, write for owner/editor.
create policy models_select_member on public.models
  for select to authenticated using (app.is_member(workspace_id));
create policy models_insert_editor on public.models
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy models_update_editor on public.models
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy repositories_select_member on public.repositories
  for select to authenticated using (app.is_member(workspace_id));
create policy repositories_insert_editor on public.repositories
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy repositories_update_editor on public.repositories
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy repository_aliases_select_member on public.repository_aliases
  for select to authenticated using (app.is_member(workspace_id));
create policy repository_aliases_insert_editor on public.repository_aliases
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy repository_aliases_update_editor on public.repository_aliases
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy model_variants_select_member on public.model_variants
  for select to authenticated using (app.is_member(workspace_id));
create policy model_variants_insert_editor on public.model_variants
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy model_variants_update_editor on public.model_variants
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy model_variants_delete_editor on public.model_variants
  for delete to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy variant_files_select_member on public.variant_files
  for select to authenticated using (app.is_member(workspace_id));
create policy variant_files_insert_editor on public.variant_files
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy variant_files_update_editor on public.variant_files
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy variant_files_delete_editor on public.variant_files
  for delete to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy model_relationships_select_member on public.model_relationships
  for select to authenticated using (app.is_member(workspace_id));
create policy model_relationships_insert_editor on public.model_relationships
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy model_relationships_update_editor on public.model_relationships
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy model_relationships_delete_editor on public.model_relationships
  for delete to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy classifications_select_member on public.classifications
  for select to authenticated using (app.is_member(workspace_id));
create policy classifications_insert_editor on public.classifications
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy classifications_update_editor on public.classifications
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy classifications_delete_editor on public.classifications
  for delete to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy classification_evidence_select_member on public.classification_evidence
  for select to authenticated using (app.is_member(workspace_id));
create policy classification_evidence_insert_editor on public.classification_evidence
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy collections_select_member on public.collections
  for select to authenticated using (app.is_member(workspace_id));
create policy collections_insert_editor on public.collections
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy collections_update_editor on public.collections
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy collections_delete_editor on public.collections
  for delete to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]));

create policy collection_items_select_member on public.collection_items
  for select to authenticated using (app.is_member(workspace_id));
create policy collection_items_insert_editor on public.collection_items
  for insert to authenticated
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy collection_items_update_editor on public.collection_items
  for update to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]))
  with check (app.has_role(workspace_id, array['owner', 'editor']::text[]));
create policy collection_items_delete_editor on public.collection_items
  for delete to authenticated
  using (app.has_role(workspace_id, array['owner', 'editor']::text[]));

-- ---------------------------------------------------------------------------
-- Protected catalogue summary view
-- ---------------------------------------------------------------------------

create view public.catalogue_summary
with (security_invoker = true) as
select
  m.workspace_id,
  m.id as model_id,
  m.name,
  m.developer,
  m.state,
  m.slug,
  m.updated_at,
  coalesce(repo.repository_count, 0)::integer as repository_count,
  coalesce(rev.revision_count, 0)::integer as revision_count,
  latest.latest_archive_state,
  coalesce(verified.last_verified_at, null) as last_verified_at,
  coalesce(arch.total_archived_bytes, 0)::bigint as total_archived_bytes,
  coalesce(var.variant_count, 0)::integer as variant_count
from public.models m
left join lateral (
  select count(*)::integer as repository_count
  from public.repositories r
  where r.workspace_id = m.workspace_id
    and r.model_id = m.id
) repo on true
left join lateral (
  select count(*)::integer as revision_count
  from public.repositories r
  join public.revisions rv
    on rv.workspace_id = r.workspace_id
   and rv.repository_id = r.id
  where r.workspace_id = m.workspace_id
    and r.model_id = m.id
) rev on true
left join lateral (
  select count(*)::integer as variant_count
  from public.model_variants v
  where v.workspace_id = m.workspace_id
    and v.model_id = m.id
) var on true
left join lateral (
  select sum(a.total_bytes)::bigint as total_archived_bytes
  from public.archives a
  join public.revisions rv
    on rv.workspace_id = a.workspace_id
   and rv.id = a.revision_id
  join public.repositories r
    on r.workspace_id = rv.workspace_id
   and r.id = rv.repository_id
  where r.workspace_id = m.workspace_id
    and r.model_id = m.id
) arch on true
left join lateral (
  select a.state as latest_archive_state
  from public.archives a
  join public.revisions rv
    on rv.workspace_id = a.workspace_id
   and rv.id = a.revision_id
  join public.repositories r
    on r.workspace_id = rv.workspace_id
   and r.id = rv.repository_id
  where r.workspace_id = m.workspace_id
    and r.model_id = m.id
  order by a.recorded_at desc, a.id
  limit 1
) latest on true
left join lateral (
  select max(a.last_verified_at) as last_verified_at
  from public.archives a
  join public.revisions rv
    on rv.workspace_id = a.workspace_id
   and rv.id = a.revision_id
  join public.repositories r
    on r.workspace_id = rv.workspace_id
   and r.id = rv.repository_id
  where r.workspace_id = m.workspace_id
    and r.model_id = m.id
    and a.state = 'verified'
) verified on true
where m.state = 'active';

-- ---------------------------------------------------------------------------
-- Privilege baseline: deny by default, grant only what authenticated needs.
-- SECURITY DEFINER RPCs (migration 3) are the only write path for immutable
-- evidence, membership and devices.
-- ---------------------------------------------------------------------------

revoke all on all tables in schema public from public, anon, authenticated;
revoke all on all sequences in schema public from public, anon, authenticated;
revoke all on all functions in schema public from public, anon, authenticated;
revoke all on all functions in schema app from public, anon, authenticated;
revoke all on all routines in schema app from public, anon, authenticated;

grant usage on schema public to authenticated;
grant usage on schema app to authenticated;

grant select on all tables in schema public to authenticated;
grant select on public.catalogue_summary to authenticated;

-- Self profile name update only; no profile insert/delete.
grant update (display_name) on public.profiles to authenticated;

-- Mutable catalogue tables (RLS policies further restrict rows/roles).
-- models: state/merged_into_model_id and identity/timestamps are not directly
-- writable; merge/hide/restore go through guarded RPCs.
grant insert (workspace_id, name, developer, summary, model_type, architecture,
  parameter_count, context_length, slug) on public.models to authenticated;
grant update (name, developer, summary, model_type, architecture,
  parameter_count, context_length, slug) on public.models to authenticated;
grant insert, update on public.repositories to authenticated;
grant insert, update on public.repository_aliases to authenticated;
grant insert, update, delete on public.model_variants to authenticated;
grant insert, update, delete on public.variant_files to authenticated;
grant insert, update, delete on public.model_relationships to authenticated;
grant insert, update, delete on public.classifications to authenticated;
grant insert on public.classification_evidence to authenticated;
grant insert, update, delete on public.collections to authenticated;
grant insert, update, delete on public.collection_items to authenticated;

-- Helper functions required by RLS policies, CHECK constraints and RPCs.
grant execute on function app.is_member(uuid) to authenticated;
grant execute on function app.has_role(uuid, text[]) to authenticated;
grant execute on function app.repo_key(text) to authenticated;
grant execute on function app.is_safe_source_path(text) to authenticated;
grant execute on function app.is_safe_path_key(text) to authenticated;
grant execute on function app.is_public_url(text) to authenticated;
grant execute on function app.valid_sha256(text) to authenticated;
grant execute on function app.valid_sha1(text) to authenticated;

commit;
