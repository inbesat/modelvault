-- ModelVault shared catalogue: documented, indexed read queries.
--
-- These queries run as the signed-in `authenticated` role; row level security
-- restricts every table and the security_invoker catalogue_summary view to the
-- caller's workspaces. Placeholders use psql/publisher variable syntax (:name);
-- every list query requires an explicit limit <= 100 and a stable cursor.
--
-- Index notes are next to each query so future changes can be checked with
-- EXPLAIN. No private locators (Telegram, paths, tokens, local SQLite) exist in
-- this schema.

-- 1. List active models for a workspace, newest first, stable cursor
--    (updated_at DESC, id). Uses models_workspace_updated_idx.
-- Parameters: :workspace_id uuid, :limit int (1..100),
--             :cursor_updated_at timestamptz, :cursor_id uuid.
select m.id, m.name, m.developer, m.model_type, m.architecture,
       m.parameter_count, m.context_length, m.slug, m.updated_at
from public.models m
where m.workspace_id = :'workspace_id'::uuid
  and m.state = 'active'
  and (
    nullif(:'cursor_updated_at', '') is null
    or nullif(:'cursor_id', '') is null
    or (m.updated_at, m.id) < (
      nullif(:'cursor_updated_at', '')::timestamptz,
      nullif(:'cursor_id', '')::uuid
    )
  )
order by m.updated_at desc, m.id
limit least(greatest(:'limit'::int, 1), 100);

-- 2a. Model name prefix search (case-insensitive prefix; gigabytes-safe cap).
--     Uses models_workspace_name_prefix_idx (workspace_id, lower(name)
--     text_pattern_ops).
-- Parameters: :workspace_id uuid, :prefix text, :limit int.
select m.id, m.name, m.developer, m.slug, m.updated_at
from public.models m
where m.workspace_id = :'workspace_id'::uuid
  and m.state = 'active'
  and lower(m.name) like lower(:'prefix') || '%'
order by lower(m.name), m.id
limit least(greatest(:'limit'::int, 1), 100);

-- 2b. Repository name prefix search including historical aliases.
--     Current repositories use repositories_workspace_key_prefix_idx
--     (workspace_id, repo_key text_pattern_ops); aliases use
--     repository_aliases_prefix_idx (workspace_id, provider, alias_key
--     text_pattern_ops). Join through repository/model stays workspace-scoped.
-- Parameters: :workspace_id uuid, :prefix text, :limit int.
with repo_matches as (
  select r.id as repository_id, r.model_id, r.provider, r.repo_id,
         false as is_alias
  from public.repositories r
  where r.workspace_id = :'workspace_id'::uuid
    and r.repo_key like lower(:'prefix') || '%'
  union all
  select r.id, r.model_id, r.provider, a.alias as repo_id, true as is_alias
  from public.repository_aliases a
  join public.repositories r
    on r.workspace_id = a.workspace_id and r.id = a.repository_id
  where a.workspace_id = :'workspace_id'::uuid
    and a.provider = 'huggingface'
    and a.alias_key like lower(:'prefix') || '%'
)
select rm.repository_id, rm.model_id, m.name as model_name, rm.provider,
       rm.repo_id, rm.is_alias
from repo_matches rm
join public.models m
  on m.workspace_id = :'workspace_id'::uuid and m.id = rm.model_id
order by rm.repo_id, rm.repository_id
limit least(greatest(:'limit'::int, 1), 100);

-- 3. Revisions for a repository (or all repositories of a model), newest first.
--    Uses revisions_repository_first_seen_idx, repositories_workspace_model_idx.
-- Parameters: :workspace_id uuid, :repository_id uuid, :limit int.
select rv.id, rv.repository_id, rv.commit_sha, rv.license_raw,
       rv.license_spdx, rv.gated, rv.source_published_at, rv.first_seen_at
from public.revisions rv
where rv.workspace_id = :'workspace_id'::uuid
  and rv.repository_id = :'repository_id'::uuid
order by rv.first_seen_at desc, rv.id
limit least(greatest(:'limit'::int, 1), 100);

-- 4. Variants and their files (shards and mmproj are roles inside one variant).
--    Uses model_variants_workspace_model_idx, variant_files_workspace_variant_idx,
--    revision_files_revision_idx, repositories_workspace_model_idx.
-- Parameters: :workspace_id uuid, :model_id uuid, :limit int.
select v.id as variant_id, v.label, v.format, v.quantization,
       v.parameter_count, v.is_primary, v.evidence_kind, v.evidence_note,
       v.derived_from_variant_id,
       vf.role, rf.id as revision_file_id, rf.path, rf.path_key,
       rf.size_bytes, rf.sha256, rf.git_sha1
from public.model_variants v
left join public.variant_files vf
  on vf.workspace_id = v.workspace_id and vf.variant_id = v.id
left join public.revision_files rf
  on rf.workspace_id = vf.workspace_id and rf.id = vf.revision_file_id
where v.workspace_id = :'workspace_id'::uuid
  and v.model_id = :'model_id'::uuid
order by v.label, vf.role, rf.path
limit least(greatest(:'limit'::int, 1), 100);

-- 5a. Active collections in a workspace, newest first.
--     Uses collections_workspace_active_idx.
-- Parameters: :workspace_id uuid, :limit int.
select c.id, c.name, c.slug, c.description, c.created_by, c.updated_at
from public.collections c
where c.workspace_id = :'workspace_id'::uuid
  and c.deleted_at is null
order by c.updated_at desc, c.id
limit least(greatest(:'limit'::int, 1), 100);

-- 5b. Items in one collection in display order.
--     Uses collection_items_position_idx, collection_items_workspace_model_idx.
-- Parameters: :workspace_id uuid, :collection_id uuid, :limit int.
select ci.collection_id, ci.model_id, m.name as model_name,
       ci.position, ci.note, ci.added_by, ci.added_at
from public.collection_items ci
join public.models m
  on m.workspace_id = ci.workspace_id and m.id = ci.model_id
where ci.workspace_id = :'workspace_id'::uuid
  and ci.collection_id = :'collection_id'::uuid
order by ci.position, ci.added_at, ci.model_id
limit least(greatest(:'limit'::int, 1), 100);

-- 6. Archive status for a model/revision: latest archive per revision plus
--    cumulative archived bytes. Uses archives_workspace_revision_recorded_idx
--    and archives_workspace_state_idx; catalogue_summary (security_invoker)
--    gives one-row-per-model counts for website/list pages without N+1 queries.
-- Parameters: :workspace_id uuid, :model_id uuid, :limit int.
with model_archives as (
  select a.id as archive_id, a.revision_id, a.inventory_sha256, a.state,
         a.file_count, a.part_count, a.total_bytes, a.manifest_version,
         a.recorded_at, a.last_verified_at,
         rv.repository_id, rv.commit_sha, repo.repo_id, repo.provider
  from public.archives a
  join public.revisions rv
    on rv.workspace_id = a.workspace_id and rv.id = a.revision_id
  join public.repositories repo
    on repo.workspace_id = rv.workspace_id and repo.id = rv.repository_id
  where a.workspace_id = :'workspace_id'::uuid
    and repo.model_id = :'model_id'::uuid
  order by a.recorded_at desc, a.id
  limit least(greatest(:'limit'::int, 1), 100)
)
select ma.*, ver.last_verified_run
from model_archives ma
left join lateral (
  select av.recorded_at as last_verified_run
  from public.archive_verifications av
  where av.workspace_id = :'workspace_id'::uuid
    and av.archive_id = ma.archive_id
    and av.result = 'passed'
  order by av.recorded_at desc, av.id
  limit 1
) ver on true
order by ma.recorded_at desc, ma.archive_id;

-- 6b. Protected catalogue summary (one row per active model).
--     security_invoker means RLS on base tables applies to the caller.
-- Parameters: :workspace_id uuid, :limit int.
select cs.workspace_id, cs.model_id, cs.name, cs.developer, cs.state, cs.slug,
       cs.repository_count, cs.revision_count, cs.latest_archive_state,
       cs.last_verified_at, cs.total_archived_bytes, cs.variant_count,
       cs.updated_at
from public.catalogue_summary cs
where cs.workspace_id = :'workspace_id'::uuid
order by cs.updated_at desc, cs.model_id
limit least(greatest(:'limit'::int, 1), 100);

-- 7. Verification (and repair) history for an archive, newest first.
--    Uses archive_verifications_archive_recorded_idx and
--    archive_repairs_archive_recorded_idx.
-- Parameters: :workspace_id uuid, :archive_id uuid, :limit int.
select av.id as verification_id, av.archive_id, av.device_id,
       av.client_run_id, av.source_kind, av.result, av.checked_files,
       av.checked_parts, av.checked_bytes, av.tool_version,
       av.failure_summary, av.started_at, av.finished_at, av.recorded_at
from public.archive_verifications av
where av.workspace_id = :'workspace_id'::uuid
  and av.archive_id = :'archive_id'::uuid
order by av.recorded_at desc, av.id
limit least(greatest(:'limit'::int, 1), 100);

-- 7b. Repair evidence for the same archive.
select ar.id as repair_id, ar.archive_id, ar.device_id,
       ar.client_repair_id, ar.parts_replaced, ar.tool_version, ar.recorded_at
from public.archive_repairs ar
where ar.workspace_id = :'workspace_id'::uuid
  and ar.archive_id = :'archive_id'::uuid
order by ar.recorded_at desc, ar.id
limit least(greatest(:'limit'::int, 1), 100);
