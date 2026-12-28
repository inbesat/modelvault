-- LOCAL / TEST-ONLY RLS and RPC integration tests.
--
-- Run only against a disposable local PostgreSQL database after
-- local_bootstrap.sql and the three migrations. All synthetic UUIDs/hashes are
-- fixtures; no real vault, Telegram data, or hosted Supabase credentials are
-- used. The whole script runs inside one transaction and rolls back at the end.
--
--   psql "$env:LOCAL_PG_URL" -v ON_ERROR_STOP=1 -f supabase/tests/rls_tests.sql
--
-- psql meta-command ON_ERROR_STOP must be set before running; the first
-- failing assertion aborts the transaction and leaves the database unchanged.

\set ON_ERROR_STOP on
begin;

-- Test-only assertion helpers (created and rolled back inside this script).
create or replace function public.rls_test_assert(p_condition boolean, p_label text)
returns void
language plpgsql
as $$
begin
  if p_condition is distinct from true then
    raise exception 'ASSERTION FAILED: %', p_label;
  end if;
end;
$$;

create or replace function public.rls_test_expect_error(
  p_sql text,
  p_expected_state text,
  p_expected_message text
)
returns void
language plpgsql
as $$
declare
  v_state text;
  v_msg text;
begin
  begin
    execute p_sql;
  exception when others then
    get stacked diagnostics v_state = returned_sqlstate, v_msg = message_text;
    if v_state <> p_expected_state then
      raise exception 'ASSERTION FAILED: expected SQLSTATE % got % (wanted message "%"): %',
        p_expected_state, v_state, coalesce(p_expected_message, ''), v_msg;
    end if;
    if p_expected_message is not null and p_expected_message <> ''
       and position(p_expected_message in v_msg) = 0 then
      raise exception 'ASSERTION FAILED: expected message containing "%" got % (state %)',
        p_expected_message, v_msg, v_state;
    end if;
    return;
  end;
  raise exception 'ASSERTION FAILED: expected error % (%) but statement succeeded: %',
    p_expected_state, coalesce(p_expected_message, ''), p_sql;
end;
$$;

grant usage on schema public to anon, authenticated, service_role;
grant execute on function public.rls_test_assert(boolean, text)
  to anon, authenticated, service_role;
grant execute on function public.rls_test_expect_error(text, text, text)
  to anon, authenticated, service_role;

-- Synthetic auth users (local stub table; no real emails).
insert into auth.users(id, email) values
  ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'owner-a@example.invalid'),
  ('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', 'friend-b@example.invalid'),
  ('cccccccc-cccc-4ccc-8ccc-cccccccccccc', 'viewer-c@example.invalid'),
  ('dddddddd-dddd-4ddd-8ddd-dddddddddddd', 'member-e@example.invalid'),
  ('eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', 'owner-e@example.invalid');

-- ---------------------------------------------------------------------------
-- Seed workspace A (owner A, editor B, viewer C), devices, models, archives.
-- ---------------------------------------------------------------------------
set role authenticated;

select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select (public.create_workspace('Synthetic Alpha')->>'workspace_id') as ws_a \gset
select (public.register_device(
  :'ws_a'::uuid, 'Test PC A', 'windows', 'test 1.0',
  'a0000000-0000-4000-8000-000000000001'::uuid
)->>'device_id') as dev_a \gset

select public.add_workspace_member(:'ws_a'::uuid, 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid, 'editor');
select public.add_workspace_member(:'ws_a'::uuid, 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'::uuid, 'viewer');
select public.rls_test_assert(
  (select count(*) from public.workspace_members where workspace_id = :'ws_a'::uuid) = 3,
  'owner added editor and viewer'
);

-- Owner A creates the canonical model/repository/revision and tests idempotency,
-- case-insensitive key resolution, and explicit rename/alias recording.
select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'Owner/Model',
  '1111111111111111111111111111111111111111', 'apache-2.0', false, null, 'Model Alpha'
) as ens_a \gset
select (:'ens_a'::jsonb)->>'model_id' as model_a,
       (:'ens_a'::jsonb)->>'repository_id' as repo_a,
       (:'ens_a'::jsonb)->>'revision_id' as rev_a \gset

select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'Owner/Model',
  '1111111111111111111111111111111111111111', 'apache-2.0', false, null, 'Model Alpha'
) as ens_a_retry \gset
select public.rls_test_assert(
  (:'ens_a_retry'::jsonb)->>'model_id' = :'model_a'
  and (:'ens_a_retry'::jsonb)->>'repository_id' = :'repo_a'
  and (:'ens_a_retry'::jsonb)->>'revision_id' = :'rev_a'
  and ((:'ens_a_retry'::jsonb)->>'model_created')::boolean = false
  and ((:'ens_a_retry'::jsonb)->>'repository_created')::boolean = false,
  'ensure_repository_revision retry returns same IDs'
);
select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'OWNER/MODEL',
  '1111111111111111111111111111111111111111', 'apache-2.0', false, null, 'Model Alpha'
) as ens_case \gset
select public.rls_test_assert(
  (:'ens_case'::jsonb)->>'repository_id' = :'repo_a'
  and (:'ens_case'::jsonb)->>'revision_id' = :'rev_a',
  'case-insensitive repository key resolves to same repository/revision'
);
select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'Owner/Renamed',
  '1111111111111111111111111111111111111111', 'apache-2.0', false,
  :'model_a'::uuid, null, 'OWNER/MODEL'
) as ens_rename \gset
select public.rls_test_assert(
  (:'ens_rename'::jsonb)->>'repository_id' = :'repo_a'
  and (:'ens_rename'::jsonb)->>'revision_id' = :'rev_a'
  and ((:'ens_rename'::jsonb)->>'alias_recorded')::boolean = true,
  'rename keeps logical model/repository/revision and records alias'
);
select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'Owner/Renamed',
  '1111111111111111111111111111111111111111', 'apache-2.0', false,
  :'model_a'::uuid, null, 'OWNER/MODEL'
) as ens_rename_retry \gset
select public.rls_test_assert(
  (:'ens_rename_retry'::jsonb)->>'repository_id' = :'repo_a'
  and (:'ens_rename_retry'::jsonb)->>'revision_id' = :'rev_a',
  'rename retry returns same IDs'
);
select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'owner/model',
  '1111111111111111111111111111111111111111', 'apache-2.0', false, null, null
) as ens_old_alias \gset
select public.rls_test_assert(
  (:'ens_old_alias'::jsonb)->>'repository_id' = :'repo_a'
  and (:'ens_old_alias'::jsonb)->>'revision_id' = :'rev_a',
  'historical alias resolves to existing repository/revision'
);
select public.rls_test_assert(
  (select count(*) from public.repositories where workspace_id = :'ws_a'::uuid) = 1
  and (select count(*) from public.repository_aliases where workspace_id = :'ws_a'::uuid) = 1
  and (select count(*) from public.models where workspace_id = :'ws_a'::uuid) = 1,
  'rename/alias flow does not create duplicate model/repository'
);

-- Record archive snapshots (fixture hashes are synthetic, not real weights).
select public.record_archive(
  'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid,
  :'ws_a'::uuid,
  :'rev_a'::uuid,
  repeat('c', 64),
  2,
  jsonb_build_array(jsonb_build_object(
    'path', 'model.gguf', 'path_key', 'model.gguf', 'size_bytes', 5,
    'sha256', repeat('a', 64), 'git_sha1', null,
    'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('b', 64)
  )),
  :'dev_a'::uuid,
  'test 1.0'
) as rec1 \gset
select public.rls_test_assert(
  (:'rec1'::jsonb)->>'state' = 'stored'
  and ((:'rec1'::jsonb)->>'duplicate')::boolean = false,
  'record_archive stores a new snapshot'
);
select public.record_archive(
  'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid,
  :'ws_a'::uuid,
  :'rev_a'::uuid,
  repeat('c', 64),
  2,
  jsonb_build_array(jsonb_build_object(
    'path', 'model.gguf', 'path_key', 'model.gguf', 'size_bytes', 5,
    'sha256', repeat('a', 64), 'git_sha1', null,
    'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('b', 64)
  )),
  :'dev_a'::uuid,
  'test 1.0'
) as rec1_retry \gset
select public.rls_test_assert(
  ((:'rec1_retry'::jsonb)->>'duplicate')::boolean = true,
  'record_archive identical retry is idempotent'
);
select public.record_archive(
  'abcdefab-cdef-4abc-8def-abcdefabcde0'::uuid,
  :'ws_a'::uuid,
  :'rev_a'::uuid,
  repeat('c', 64),
  2,
  jsonb_build_array(jsonb_build_object(
    'path', 'model.gguf', 'path_key', 'model.gguf', 'size_bytes', 5,
    'sha256', repeat('a', 64), 'git_sha1', null,
    'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('b', 64)
  )),
  :'dev_a'::uuid,
  'test 1.0'
) as rec2 \gset
select public.rls_test_assert(
  ((:'rec2'::jsonb)->>'duplicate')::boolean = true,
  'different archive UUID with same revision+inventory reports possible duplicate'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_archive(
      'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid, %L::uuid,
      repeat('d', 64), 2,
      jsonb_build_array(jsonb_build_object(
        'path', 'model.gguf', 'path_key', 'model.gguf', 'size_bytes', 5,
        'sha256', repeat('a', 64), 'git_sha1', null,
        'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('b', 64)
      )),
      %L::uuid, 'test 1.0'
    )$f$, :'ws_a', :'rev_a', :'dev_a'
  ),
  '23505', 'archive_id_conflict'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_archive(
      'abcdefab-cdef-4abc-8def-abcdefabcde9'::uuid, %L::uuid, %L::uuid,
      repeat('d', 64), 2,
      jsonb_build_array(jsonb_build_object(
        'path', '../escape.gguf', 'path_key', '../escape.gguf', 'size_bytes', 5,
        'sha256', repeat('a', 64), 'git_sha1', null,
        'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('b', 64)
      )),
      %L::uuid, 'test 1.0'
    )$f$, :'ws_a', :'rev_a', :'dev_a'
  ),
  '22023', 'invalid_inventory_path'
);
select public.rls_test_assert(
  (select count(*) from public.archives where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.archive_files where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.revision_files where workspace_id = :'ws_a'::uuid) = 1,
  'archive snapshots immutable/lazy revision_files counts are correct'
);

-- Verification state machine and idempotency.
select public.rls_test_expect_error(
  format(
    $f$select public.record_verification(
      '10000000-0000-4000-8000-000000000001'::uuid, %L::uuid,
      'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid,
      'telegram', 'passed', 1, 1, 4, 'test 1.0', null,
      '2026-12-27 12:00:00+00', '2026-12-27 12:00:01+00'
    )$f$, :'ws_a', :'dev_a'
  ),
  '22023', 'passed_verification_counts_mismatch'
);
select public.record_verification(
  '10000000-0000-4000-8000-000000000001'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  'telegram', 'passed', 1, 1, 5, 'test 1.0', null,
  '2026-12-27 12:00:00+00', '2026-12-27 12:00:01+00'
) as ver1 \gset
select public.rls_test_assert(
  (:'ver1'::jsonb)->>'archive_state' = 'verified',
  'passed verification with exact counts marks archive verified'
);
select public.record_verification(
  '10000000-0000-4000-8000-000000000001'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  'telegram', 'passed', 1, 1, 5, 'test 1.0', null,
  '2026-12-27 12:00:00+00', '2026-12-27 12:00:01+00'
) as ver1_retry \gset
select public.rls_test_assert(
  (:'ver1_retry'::jsonb)->>'verification_id' = (:'ver1'::jsonb)->>'verification_id'
  and (:'ver1_retry'::jsonb)->>'archive_state' = 'verified',
  'verification retry returns original receipt'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_verification(
      '10000000-0000-4000-8000-000000000001'::uuid, %L::uuid,
      'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid,
      'telegram', 'passed', 1, 1, 5, 'test 1.0', null,
      '2026-12-27 12:00:02+00', '2026-12-27 12:00:03+00'
    )$f$, :'ws_a', :'dev_a'
  ),
  '23505', 'verification_id_conflict'
);
select public.record_verification(
  '10000000-0000-4000-8000-000000000002'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  'telegram', 'failed', 0, 0, 0, 'test 1.0', 'part missing',
  '2026-12-27 12:01:00+00', '2026-12-27 12:01:01+00'
) as ver2 \gset
select public.rls_test_assert(
  (:'ver2'::jsonb)->>'archive_state' = 'damaged'
  and (select state from public.archives where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid) = 'damaged'
  and (select last_verified_at from public.archives where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid) is null,
  'failed verification marks archive damaged and clears verification cache'
);
select public.record_verification(
  '10000000-0000-4000-8000-000000000003'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  'telegram', 'error', 0, 0, 0, 'test 1.0', 'connection failed',
  '2026-12-27 12:02:00+00', '2026-12-27 12:02:01+00'
) as ver3 \gset
select public.rls_test_assert(
  (:'ver3'::jsonb)->>'archive_state' = 'damaged',
  'error verification leaves damaged state unchanged'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_repair(
      '20000000-0000-4000-8000-000000000002'::uuid, %L::uuid,
      'abcdefab-cdef-4abc-8def-abcdefabcde0'::uuid, %L::uuid, 1, 'test 1.0'
    )$f$, :'ws_a', :'dev_a'
  ),
  '23514', 'archive_not_damaged'
);
select public.record_repair(
  '20000000-0000-4000-8000-000000000001'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  1, 'test 1.0'
) as rep1 \gset
select public.rls_test_assert(
  (:'rep1'::jsonb)->>'archive_state' = 'stored'
  and (select state from public.archives where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid) = 'stored'
  and (select last_verified_at from public.archives where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid) is null,
  'repair sets archive back to stored without verification cache'
);
select public.record_repair(
  '20000000-0000-4000-8000-000000000001'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  1, 'test 1.0'
) as rep1_retry \gset
select public.rls_test_assert(
  (:'rep1_retry'::jsonb)->>'repair_id' = (:'rep1'::jsonb)->>'repair_id',
  'repair retry is idempotent'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_repair(
      '20000000-0000-4000-8000-000000000001'::uuid, %L::uuid,
      'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid, 2, 'test 1.0'
    )$f$, :'ws_a', :'dev_a'
  ),
  '23505', 'repair_id_conflict'
);
select public.record_verification(
  '10000000-0000-4000-8000-000000000004'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  'telegram', 'error', 0, 0, 0, 'test 1.0', 'connection failed',
  '2026-12-27 12:03:00+00', '2026-12-27 12:03:01+00'
) as ver4 \gset
select public.rls_test_assert(
  (:'ver4'::jsonb)->>'archive_state' = 'stored',
  'error verification leaves stored state unchanged'
);
select public.record_verification(
  '10000000-0000-4000-8000-000000000005'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, :'dev_a'::uuid,
  'telegram', 'passed', 1, 1, 5, 'test 1.0', null,
  '2026-12-27 12:04:00+00', '2026-12-27 12:04:01+00'
) as ver5 \gset
select public.rls_test_assert(
  (:'ver5'::jsonb)->>'archive_state' = 'verified',
  'only a subsequent passed verification restores verified'
);

-- Revoked device cannot record new evidence.
select (public.register_device(
  :'ws_a'::uuid, 'Test PC A2', 'windows', 'test 1.0',
  'a0000000-0000-4000-8000-000000000002'::uuid
)->>'device_id') as dev_a2 \gset
select public.revoke_device(:'dev_a2'::uuid) as revoke_a2 \gset
select public.rls_test_assert(
  ((:'revoke_a2'::jsonb)->>'already_revoked')::boolean = false,
  'device revocation succeeds once'
);
select public.revoke_device(:'dev_a2'::uuid) as revoke_a2_retry \gset
select public.rls_test_assert(
  ((:'revoke_a2_retry'::jsonb)->>'already_revoked')::boolean = true,
  'device revocation retry is idempotent'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_verification(
      '10000000-0000-4000-8000-000000000006'::uuid, %L::uuid,
      'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid,
      'telegram', 'error', 0, 0, 0, 'test 1.0', 'connection failed',
      '2026-12-27 12:05:00+00', '2026-12-27 12:05:01+00'
    )$f$, :'ws_a', :'dev_a2'
  ),
  '42501', 'device_not_active_or_not_owned'
);

-- ---------------------------------------------------------------------------
-- Workspace E / model E: used for cross-workspace visibility and FK tests.
-- ---------------------------------------------------------------------------
select set_config('request.jwt.claim.sub', 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', false);
select (public.create_workspace('Synthetic Epsilon')->>'workspace_id') as ws_e \gset
select (public.register_device(
  :'ws_e'::uuid, 'Test PC E', 'linux', 'test 1.0',
  'e0000000-0000-4000-8000-000000000001'::uuid
)->>'device_id') as dev_e \gset
select public.add_workspace_member(:'ws_e'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid, 'editor');
select public.ensure_repository_revision(
  :'ws_e'::uuid, 'huggingface', 'Owner/Epsilon',
  '2222222222222222222222222222222222222222', 'mit', false, null, 'Model Epsilon'
) as ens_e \gset
select (:'ens_e'::jsonb)->>'model_id' as model_e,
       (:'ens_e'::jsonb)->>'revision_id' as rev_e \gset
select public.rls_test_assert(
  (select count(*) from public.models where workspace_id = :'ws_e'::uuid) = 1,
  'workspace E owner sees own model'
);

select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'Owner/Beta',
  '3333333333333333333333333333333333333333', 'mit', false, null, 'Model Beta'
) as ens_beta \gset
select (:'ens_beta'::jsonb)->>'model_id' as model_b,
       (:'ens_beta'::jsonb)->>'revision_id' as rev_b \gset

-- ---------------------------------------------------------------------------
-- Editor (B) and viewer (C) permissions, classification evidence, immutable
-- direct-write denials.
-- ---------------------------------------------------------------------------
select set_config('request.jwt.claim.sub', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', false);

select public.rls_test_assert(
  (select count(*) from public.models where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.repositories where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.archives where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.revision_files where workspace_id = :'ws_a'::uuid) = 1,
  'editor sees own workspace catalogue and evidence'
);

update public.models
   set developer = 'Synthetic Lab', summary = 'Synthetic summary'
 where id = :'model_a'::uuid;
select public.rls_test_assert(
  (select developer from public.models where id = :'model_a'::uuid) = 'Synthetic Lab',
  'editor can update allowed model metadata columns'
);

select public.rls_test_expect_error(
  format($f$update public.models set state = 'hidden' where id = %L::uuid$f$, :'model_a'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$update public.models set merged_into_model_id = %L::uuid where id = %L::uuid$f$,
         :'model_b', :'model_a'),
  '42501', 'permission denied'
);

select public.hide_model(:'model_b'::uuid) as hidden_b \gset
select public.rls_test_assert(
  ((:'hidden_b'::jsonb)->>'changed')::boolean = true
  and (:'hidden_b'::jsonb)->>'state' = 'hidden'
  and (select state from public.models where id = :'model_b'::uuid) = 'hidden'
  and (select count(*) from public.catalogue_summary where workspace_id = :'ws_a'::uuid) = 1,
  'editor hides a model and summary excludes hidden models'
);
select public.hide_model(:'model_b'::uuid) as hidden_b_retry \gset
select public.rls_test_assert(
  ((:'hidden_b_retry'::jsonb)->>'changed')::boolean = false
  and (:'hidden_b_retry'::jsonb)->>'state' = 'hidden',
  'hide_model retry is idempotent'
);
select public.restore_model(:'model_b'::uuid) as restored_b \gset
select public.rls_test_assert(
  ((:'restored_b'::jsonb)->>'changed')::boolean = true
  and (:'restored_b'::jsonb)->>'state' = 'active'
  and (select count(*) from public.catalogue_summary where workspace_id = :'ws_a'::uuid) = 2,
  'editor restores a model'
);
select public.restore_model(:'model_b'::uuid) as restored_b_retry \gset
select public.rls_test_assert(
  ((:'restored_b_retry'::jsonb)->>'changed')::boolean = false,
  'restore_model retry is idempotent'
);

select public.rls_test_expect_error(
  format($f$update public.workspace_members set role = 'owner' where workspace_id = %L::uuid and user_id = %L::uuid$f$,
         :'ws_a', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$insert into public.workspace_members(workspace_id, user_id, role) values (%L::uuid, %L::uuid, 'owner')$f$,
         :'ws_a', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$select public.update_workspace_member_role(%L::uuid, %L::uuid, 'viewer')$f$,
         :'ws_a', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.add_workspace_member(%L::uuid, %L::uuid, 'viewer')$f$,
         :'ws_a', 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.remove_workspace_member(%L::uuid, %L::uuid)$f$,
         :'ws_a', 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'),
  '42501', 'not_authorized'
);

-- Immutable/append-only tables have select-only grants for authenticated.
select public.rls_test_expect_error(
  format($f$update public.revisions set license_raw = 'mit' where id = %L::uuid$f$, :'rev_a'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$insert into public.revision_files(workspace_id, revision_id, path, path_key, size_bytes, sha256) values (%L::uuid, %L::uuid, 'x.bin', 'x.bin', 1, repeat('a', 64))$f$,
         :'ws_a', :'rev_a'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  $f$update public.archives set state = 'damaged' where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  $f$delete from public.archive_files where archive_id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  $f$delete from public.archive_verifications where archive_id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$insert into public.archive_repairs(workspace_id, archive_id, device_id, client_repair_id, parts_replaced) values (%L::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid, '20000000-0000-4000-8000-0000000000aa'::uuid, 1)$f$,
         :'ws_a', :'dev_a'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'model.hidden', '{}'::jsonb)$f$, :'ws_a'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$insert into public.devices(workspace_id, user_id, label) values (%L::uuid, %L::uuid, 'Direct Device')$f$,
         :'ws_a', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'),
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  format($f$delete from public.workspace_members where workspace_id = %L::uuid and user_id = %L::uuid$f$,
         :'ws_a', 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'),
  '42501', 'permission denied'
);

-- Profile self-service only.
update public.profiles set display_name = 'Friend B'
 where user_id = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid;
select public.rls_test_assert(
  (select display_name from public.profiles where user_id = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid) = 'Friend B',
  'member updates own display name'
);
update public.profiles set display_name = 'Hijacked A'
 where user_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid;
select public.rls_test_assert(
  (select count(*) from public.profiles where user_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid) = 0,
  'member cannot see or alter another profile'
);
select public.rls_test_expect_error(
  $f$insert into public.profiles(user_id) values ('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid)$f$,
  '42501', 'permission denied'
);

-- Classification claims/evidence.
insert into public.classifications(id, workspace_id, model_id, scheme, method_version, label, assessed_revision_id)
values ('50000000-0000-4000-8000-000000000001'::uuid, :'ws_a'::uuid, :'model_a'::uuid,
        'abliteration_evidence', 1, 'documented', :'rev_a'::uuid);
select public.rls_test_assert(
  (select count(*) from public.classifications where model_id = :'model_a'::uuid) = 1,
  'editor records a declared classification claim with its own label'
);
select public.rls_test_expect_error(
  format($f$insert into public.classifications(workspace_id, model_id, scheme, method_version, label) values (%L::uuid, %L::uuid, 'abliteration_evidence', 2, 'abliterated')$f$,
         :'ws_a', :'model_a'),
  '23514', ''
);
insert into public.classification_evidence(id, workspace_id, classification_id, kind, quote, source_url, source_revision_id, captured_at, content_sha256)
values ('50000000-0000-4000-8000-000000000011'::uuid, :'ws_a'::uuid,
        '50000000-0000-4000-8000-000000000001'::uuid, 'card_quote',
        'Synthetic card excerpt only.', 'https://example.invalid/model-card',
        :'rev_a'::uuid, '2026-12-27 12:00:00+00', repeat('e', 64));
select public.rls_test_assert(
  (select count(*) from public.classification_evidence where classification_id = '50000000-0000-4000-8000-000000000001'::uuid) = 1,
  'editor appends classification evidence'
);
select public.rls_test_expect_error(
  $f$update public.classification_evidence set quote = 'rewritten' where id = '50000000-0000-4000-8000-000000000011'::uuid$f$,
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  $f$delete from public.classification_evidence where id = '50000000-0000-4000-8000-000000000011'::uuid$f$,
  '42501', 'permission denied'
);
select public.rls_test_expect_error(
  $f$delete from public.classifications where id = '50000000-0000-4000-8000-000000000001'::uuid$f$,
  '23503', ''
);

-- Viewer C: read-only, cannot write through tables or RPCs.
select set_config('request.jwt.claim.sub', 'cccccccc-cccc-4ccc-8ccc-cccccccccccc', false);
select public.rls_test_assert(
  (select count(*) from public.models where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.archives where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.classification_evidence where workspace_id = :'ws_a'::uuid) = 1,
  'viewer can read workspace catalogue and evidence'
);
update public.models set developer = 'Viewer Edit' where id = :'model_a'::uuid;
select public.rls_test_assert(
  (select developer from public.models where id = :'model_a'::uuid) = 'Synthetic Lab',
  'viewer update is filtered by RLS (0 rows)'
);
select public.rls_test_expect_error(
  format($f$insert into public.models(workspace_id, name) values (%L::uuid, 'Viewer Insert')$f$, :'ws_a'),
  '42501', 'row-level security'
);
select public.rls_test_expect_error(
  format($f$insert into public.classifications(workspace_id, model_id, scheme, method_version, label) values (%L::uuid, %L::uuid, 'quality', 1, 'reviewed')$f$,
         :'ws_a', :'model_a'),
  '42501', 'row-level security'
);
select public.rls_test_expect_error(
  format($f$insert into public.classification_evidence(workspace_id, classification_id, kind, quote) values (%L::uuid, '50000000-0000-4000-8000-000000000001'::uuid, 'manual', 'viewer')$f$,
         :'ws_a'),
  '42501', 'row-level security'
);
select public.rls_test_expect_error(
  format($f$select public.hide_model(%L::uuid)$f$, :'model_a'), '42501', 'not_authorized');
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_b', :'model_a'), '42501', 'not_authorized');
select public.rls_test_expect_error(
  format($f$select public.ensure_repository_revision(%L::uuid, 'huggingface', 'Owner/New', repeat('4', 40), 'mit', false, null, 'New Model')$f$, :'ws_a'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.record_archive('abcdefab-cdef-4abc-8def-abcdefabcde9'::uuid, %L::uuid, %L::uuid, repeat('c', 64), 2, jsonb_build_array(jsonb_build_object('path','v.gguf','path_key','v.gguf','size_bytes',1,'sha256',repeat('a',64),'git_sha1',null,'part_size',10,'part_count',1,'parts_sha256',repeat('b',64))), %L::uuid, 'test 1.0')$f$,
         :'ws_a', :'rev_a', :'dev_a'),
  '42501', 'not_authorized'
);

-- ---------------------------------------------------------------------------
-- Membership and device RPC rules (as owner A).
-- ---------------------------------------------------------------------------
select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);

select public.add_workspace_member(:'ws_a'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid, 'viewer') as add_d \gset
select public.rls_test_assert(
  ((:'add_d'::jsonb)->>'created')::boolean = true
  and (:'add_d'::jsonb)->>'role' = 'viewer',
  'owner adds a member by user id'
);
select public.add_workspace_member(:'ws_a'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid, 'viewer') as add_d_retry \gset
select public.rls_test_assert(
  ((:'add_d_retry'::jsonb)->>'created')::boolean = false,
  'adding the same member with the same role is idempotent'
);
select public.rls_test_expect_error(
  format($f$select public.add_workspace_member(%L::uuid, %L::uuid, 'viewer')$f$, :'ws_a', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'),
  '23505', 'member_exists'
);
select public.rls_test_expect_error(
  format($f$select public.add_workspace_member(%L::uuid, '99999999-9999-4999-8999-999999999999'::uuid, 'viewer')$f$, :'ws_a'),
  'P0002', 'user_not_found'
);
select public.rls_test_expect_error(
  format($f$select public.add_workspace_member(%L::uuid, %L::uuid, 'admin')$f$, :'ws_a', 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'),
  '22023', 'invalid_role'
);
select public.update_workspace_member_role(:'ws_a'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid, 'editor') as role_d \gset
select public.rls_test_assert(
  ((:'role_d'::jsonb)->>'changed')::boolean = true and (:'role_d'::jsonb)->>'role' = 'editor',
  'owner changes a member role'
);
select public.update_workspace_member_role(:'ws_a'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid, 'editor') as role_d_retry \gset
select public.rls_test_assert(
  ((:'role_d_retry'::jsonb)->>'changed')::boolean = false,
  'same-role update is idempotent'
);
select public.remove_workspace_member(:'ws_a'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid) as remove_d \gset
select public.rls_test_assert(
  ((:'remove_d'::jsonb)->>'removed')::boolean = true,
  'owner removes a member'
);
select public.remove_workspace_member(:'ws_a'::uuid, 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'::uuid) as remove_d_retry \gset
select public.rls_test_assert(
  ((:'remove_d_retry'::jsonb)->>'removed')::boolean = false,
  'removing an absent member is idempotent'
);
select public.rls_test_expect_error(
  format($f$select public.update_workspace_member_role(%L::uuid, %L::uuid, 'viewer')$f$, :'ws_a', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'),
  '23514', 'workspace_requires_an_owner'
);
select public.rls_test_expect_error(
  format($f$select public.remove_workspace_member(%L::uuid, %L::uuid)$f$, :'ws_a', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'),
  '23514', 'workspace_requires_an_owner'
);

select public.update_workspace_member_role(:'ws_a'::uuid, 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid, 'owner') as promote_b \gset
select public.rls_test_assert(
  ((:'promote_b'::jsonb)->>'changed')::boolean = true and (:'promote_b'::jsonb)->>'role' = 'owner',
  'owner can promote a second owner'
);
select public.update_workspace_member_role(:'ws_a'::uuid, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid, 'editor') as demote_a \gset
select public.rls_test_assert(
  ((:'demote_a'::jsonb)->>'changed')::boolean = true and (:'demote_a'::jsonb)->>'role' = 'editor',
  'first owner can demote self while another owner exists'
);
select public.rls_test_expect_error(
  format($f$select public.update_workspace_member_role(%L::uuid, %L::uuid, 'editor')$f$, :'ws_a', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.add_workspace_member(%L::uuid, %L::uuid, 'viewer')$f$, :'ws_a', 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'),
  '42501', 'not_authorized'
);

select set_config('request.jwt.claim.sub', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', false);
select public.update_workspace_member_role(:'ws_a'::uuid, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid, 'owner') as restore_a \gset
select public.rls_test_assert(
  ((:'restore_a'::jsonb)->>'changed')::boolean = true and (:'restore_a'::jsonb)->>'role' = 'owner',
  'second owner restores first owner'
);
select public.update_workspace_member_role(:'ws_a'::uuid, 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid, 'editor') as demote_b \gset
select public.rls_test_assert(
  ((:'demote_b'::jsonb)->>'changed')::boolean = true and (:'demote_b'::jsonb)->>'role' = 'editor',
  'second owner steps back to editor'
);

select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select public.rename_device(:'dev_a'::uuid, 'Renamed PC A') as rename_a \gset
select public.rls_test_assert(
  ((:'rename_a'::jsonb)->>'renamed')::boolean = true and (:'rename_a'::jsonb)->>'label' = 'Renamed PC A',
  'owner renames own device'
);
select public.rename_device(:'dev_a'::uuid, 'Renamed PC A') as rename_a_retry \gset
select public.rls_test_assert(
  ((:'rename_a_retry'::jsonb)->>'renamed')::boolean = false,
  'device rename retry is idempotent'
);
select public.rls_test_expect_error(
  format($f$select public.rename_device(%L::uuid, 'Stolen')$f$, :'dev_e'), '42501', 'not_authorized');
select public.rls_test_expect_error(
  format($f$select public.revoke_device(%L::uuid)$f$, :'dev_e'), '42501', 'not_authorized');
select public.rls_test_expect_error(
  format($f$select public.register_device(%L::uuid, 'Cross Device', 'windows', 'test 1.0', null)$f$, :'ws_e'),
  '42501', 'not_authorized'
);

select set_config('request.jwt.claim.sub', 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', false);
select public.rls_test_expect_error(
  format($f$select public.rename_device(%L::uuid, 'Stolen')$f$, :'dev_a'), '42501', 'not_authorized');
select public.rls_test_expect_error(
  format($f$select public.revoke_device(%L::uuid)$f$, :'dev_a'), '42501', 'not_authorized');

select set_config('request.jwt.claim.sub', 'dddddddd-dddd-4ddd-8ddd-dddddddddddd', false);
select public.rls_test_assert(
  (select count(*) from public.models where workspace_id = :'ws_a'::uuid) = 0
  and (select count(*) from public.models where workspace_id = :'ws_e'::uuid) = 1
  and (select count(*) from public.workspaces) = 1,
  'removed member no longer sees workspace A but still sees workspace E'
);
select public.rls_test_expect_error(
  format($f$select public.register_device(%L::uuid, 'Should Fail', 'windows', 'test 1.0', null)$f$, :'ws_a'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.hide_model(%L::uuid)$f$, :'model_a'), '42501', 'not_authorized');

-- Member with immutable verification evidence cannot be removed; removal would
-- cascade-delete their device and orphan append-only evidence.
select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select public.update_workspace_member_role(:'ws_a'::uuid, 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'::uuid, 'editor');
select set_config('request.jwt.claim.sub', 'cccccccc-cccc-4ccc-8ccc-cccccccccccc', false);
select (public.register_device(
  :'ws_a'::uuid, 'Test PC C', 'windows', 'test 1.0',
  'c0000000-0000-4000-8000-000000000001'::uuid
)->>'device_id') as dev_c \gset
select public.record_verification(
  '10000000-0000-4000-8000-0000000000c1'::uuid,
  :'ws_a'::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcde0'::uuid, :'dev_c'::uuid,
  'telegram', 'error', 0, 0, 0, 'test 1.0', 'connection failed',
  '2026-12-27 12:06:00+00', '2026-12-27 12:06:01+00'
) as ver_c \gset
select public.rls_test_assert(
  (:'ver_c'::jsonb)->>'archive_state' = 'stored',
  'new editor records verification evidence with own device'
);
select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select public.rls_test_expect_error(
  format($f$select public.remove_workspace_member(%L::uuid, %L::uuid)$f$, :'ws_a', 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'),
  '23503', 'member_has_immutable_evidence'
);
select public.rls_test_assert(
  (select count(*) from public.list_workspace_members(:'ws_a'::uuid)) = 3
  and (select display_name from public.list_workspace_members(:'ws_a'::uuid)
       where user_id = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'::uuid) = 'Friend B'
  and (select role from public.list_workspace_members(:'ws_a'::uuid)
       where user_id = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'::uuid) = 'editor',
  'list_workspace_members returns co-member names and roles'
);

-- ---------------------------------------------------------------------------
-- Cross-workspace isolation and summary view.
-- ---------------------------------------------------------------------------
select public.rls_test_assert(
  (select count(*) from public.workspaces where id = :'ws_e'::uuid) = 0
  and (select count(*) from public.workspace_members where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.devices where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.models where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.repositories where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.revisions where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.archives where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.archive_files where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.archive_verifications where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.activity_events where workspace_id = :'ws_e'::uuid) = 0
  and (select count(*) from public.catalogue_summary where workspace_id = :'ws_e'::uuid) = 0,
  'workspace A sees no workspace E rows in any table or view'
);
select public.rls_test_expect_error(
  format($f$insert into public.models(workspace_id, name) values (%L::uuid, 'Cross Workspace Insert')$f$, :'ws_e'),
  '42501', 'row-level security'
);
select public.rls_test_expect_error(
  format($f$insert into public.repositories(workspace_id, model_id, provider, repo_id, repo_key) values (%L::uuid, %L::uuid, 'huggingface', 'Owner/Cross', 'owner/cross')$f$,
         :'ws_a', :'model_e'),
  '23503', 'foreign key'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_archive(
      'abcdefab-cdef-4abc-8def-abcdefabcdee'::uuid, %L::uuid, %L::uuid,
      repeat('c', 64), 2,
      jsonb_build_array(jsonb_build_object(
        'path', 'cross.gguf', 'path_key', 'cross.gguf', 'size_bytes', 1,
        'sha256', repeat('a', 64), 'git_sha1', null,
        'part_size', 10, 'part_count', 1, 'parts_sha256', repeat('b', 64)
      )),
      %L::uuid, 'test 1.0'
    )$f$, :'ws_a', :'rev_e', :'dev_a'
  ),
  'P0002', 'revision_not_found'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_verification(
      '10000000-0000-4000-8000-0000000000a1'::uuid, %L::uuid,
      'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid,
      'telegram', 'error', 0, 0, 0, 'test 1.0', 'connection failed',
      '2026-12-27 12:07:00+00', '2026-12-27 12:07:01+00'
    )$f$, :'ws_a', :'dev_e'
  ),
  '42501', 'device_not_active_or_not_owned'
);
select public.rls_test_expect_error(
  format($f$select public.ensure_repository_revision(%L::uuid, 'huggingface', 'Owner/Cross', repeat('5', 40), 'mit', false, null, 'Cross Model')$f$, :'ws_e'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.add_workspace_member(%L::uuid, %L::uuid, 'viewer')$f$, :'ws_e', 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.list_workspace_members(%L::uuid)$f$, :'ws_e'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.hide_model(%L::uuid)$f$, :'model_e'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_a', :'model_e'),
  'P0002', 'target_model_not_found'
);

select public.rls_test_assert(
  (select count(*) from public.catalogue_summary where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.catalogue_summary where workspace_id = :'ws_e'::uuid) = 0,
  'catalogue summary shows only own active models'
);
select public.rls_test_assert(
  (select repository_count = 1 and revision_count = 1 and total_archived_bytes = 10
          and last_verified_at is not null and state = 'active'
     from public.catalogue_summary
    where workspace_id = :'ws_a'::uuid and model_id = :'model_a'::uuid),
  'summary for Alpha reports repository, revision and archive aggregates'
);
select public.rls_test_assert(
  (select to_jsonb(cs) - array['channel','channel_id','message_id','part_messages','location','file_path','vault_db','session'] = to_jsonb(cs)
     from public.catalogue_summary cs where cs.model_id = :'model_a'::uuid),
  'summary view omits private locator keys'
);

select set_config('request.jwt.claim.sub', 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', false);
select public.rls_test_assert(
  (select count(*) from public.workspaces where id = :'ws_a'::uuid) = 0
  and (select count(*) from public.models where workspace_id = :'ws_a'::uuid) = 0
  and (select count(*) from public.catalogue_summary where workspace_id = :'ws_a'::uuid) = 0
  and (select count(*) from public.catalogue_summary where workspace_id = :'ws_e'::uuid) = 1
  and (select name from public.catalogue_summary where model_id = :'model_e'::uuid) = 'Model Epsilon',
  'workspace E sees only Epsilon in base tables and summary view'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_archive(
      'abcdefab-cdef-4abc-8def-abcdefabcded'::uuid, %L::uuid, %L::uuid,
      repeat('c', 64), 2,
      jsonb_build_array(jsonb_build_object(
        'path', 'cross.gguf', 'path_key', 'cross.gguf', 'size_bytes', 1,
        'sha256', repeat('a', 64), 'git_sha1', null,
        'part_size', 10, 'part_count', 1, 'parts_sha256', repeat('b', 64)
      )),
      %L::uuid, 'test 1.0'
    )$f$, :'ws_e', :'rev_a', :'dev_e'
  ),
  'P0002', 'revision_not_found'
);
select public.rls_test_expect_error(
  format($f$select public.ensure_repository_revision(%L::uuid, 'huggingface', 'Owner/Cross', repeat('6', 40), 'mit', false, null, 'Cross Model')$f$, :'ws_a'),
  '42501', 'not_authorized'
);
select public.rls_test_expect_error(
  format($f$select public.hide_model(%L::uuid)$f$, :'model_a'), '42501', 'not_authorized');

-- ---------------------------------------------------------------------------
-- Curation merge fixtures and merge behavior.
-- ---------------------------------------------------------------------------
select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select id as rfa from public.revision_files
 where workspace_id = :'ws_a'::uuid and revision_id = :'rev_a'::uuid and path = 'model.gguf' \gset

select public.record_archive(
  'abcdefab-cdef-4abc-8def-abcdefabcde1'::uuid,
  :'ws_a'::uuid, :'rev_b'::uuid,
  repeat('4', 64), 2,
  jsonb_build_object(
    'archive_id', 'abcdefab-cdef-4abc-8def-abcdefabcde1',
    'inventory_sha256', repeat('4', 64),
    'manifest_version', 2,
    'file_count', 1,
    'part_count', 1,
    'total_bytes', 3,
    'files', jsonb_build_array(jsonb_build_object(
      'path', 'beta.gguf', 'path_key', 'beta.gguf', 'size_bytes', 3,
      'sha256', repeat('3', 64), 'git_sha1', null,
      'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('2', 64)
    ))
  ),
  :'dev_a'::uuid,
  'test 1.0'
) as rec_beta \gset
select public.rls_test_assert(
  (:'rec_beta'::jsonb)->>'state' = 'stored'
  and ((:'rec_beta'::jsonb)->>'duplicate')::boolean = false,
  'record_archive accepts full wrapper inventory and creates Beta revision file'
);
select public.rls_test_expect_error(
  format(
    $f$select public.record_archive(
      'abcdefab-cdef-4abc-8def-abcdefabcde2'::uuid, %L::uuid, %L::uuid,
      repeat('4', 64), 2,
      jsonb_build_object(
        'archive_id', 'abcdefab-cdef-4abc-8def-abcdefabcde1',
        'files', jsonb_build_array(jsonb_build_object(
          'path', 'other.gguf', 'path_key', 'other.gguf', 'size_bytes', 1,
          'sha256', repeat('3', 64), 'git_sha1', null,
          'part_size', 100, 'part_count', 1, 'parts_sha256', repeat('2', 64)
        ))
      ),
      %L::uuid, 'test 1.0'
    )$f$, :'ws_a', :'rev_b', :'dev_a'
  ),
  '22023', 'inventory_archive_id_mismatch'
);
select id as rfb from public.revision_files
 where workspace_id = :'ws_a'::uuid and revision_id = :'rev_b'::uuid and path = 'beta.gguf' \gset

insert into public.model_variants(
  id, workspace_id, model_id, label, format, quantization, is_primary,
  evidence_kind, evidence_note, derived_from_variant_id
) values
  ('30000000-0000-4000-8000-000000000001'::uuid, :'ws_a'::uuid, :'model_a'::uuid,
   'GGUF Q4_K_M', 'gguf', 'Q4_K_M', true, 'declared', 'fixture', null),
  ('30000000-0000-4000-8000-000000000002'::uuid, :'ws_a'::uuid, :'model_b'::uuid,
   'GGUF Q4_K_M', 'gguf', 'Q4_K_M', true, 'declared', 'fixture', null),
  ('30000000-0000-4000-8000-000000000003'::uuid, :'ws_a'::uuid, :'model_b'::uuid,
   'Beta Only', 'gguf', 'Q5_K_M', false, 'manual', 'fixture',
   '30000000-0000-4000-8000-000000000002'::uuid);
insert into public.variant_files(workspace_id, variant_id, revision_file_id, role) values
  (:'ws_a'::uuid, '30000000-0000-4000-8000-000000000002'::uuid, :'rfb'::uuid, 'weights'),
  (:'ws_a'::uuid, '30000000-0000-4000-8000-000000000003'::uuid, :'rfb'::uuid, 'config');
insert into public.collections(id, workspace_id, name, slug, created_by) values
  ('40000000-0000-4000-8000-000000000001'::uuid, :'ws_a'::uuid, 'Synthetic Collection One', 'synthetic-one', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid),
  ('40000000-0000-4000-8000-000000000002'::uuid, :'ws_a'::uuid, 'Synthetic Collection Two', 'synthetic-two', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid);
insert into public.collection_items(workspace_id, collection_id, model_id, position, added_by) values
  (:'ws_a'::uuid, '40000000-0000-4000-8000-000000000001'::uuid, :'model_a'::uuid, 0, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid),
  (:'ws_a'::uuid, '40000000-0000-4000-8000-000000000001'::uuid, :'model_b'::uuid, 1, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid),
  (:'ws_a'::uuid, '40000000-0000-4000-8000-000000000002'::uuid, :'model_b'::uuid, 0, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'::uuid);
insert into public.model_relationships(workspace_id, model_id, related_repo_id, relation, evidence_url) values
  (:'ws_a'::uuid, :'model_a'::uuid, 'some/base', 'base_model', 'https://example.invalid/alpha-base'),
  (:'ws_a'::uuid, :'model_b'::uuid, 'some/base', 'base_model', 'https://example.invalid/beta-base'),
  (:'ws_a'::uuid, :'model_b'::uuid, 'other/only', 'finetune', null);
insert into public.model_relationships(workspace_id, model_id, related_model_id, relation) values
  (:'ws_a'::uuid, :'model_b'::uuid, :'model_a'::uuid, 'base_model');
insert into public.classifications(id, workspace_id, model_id, scheme, method_version, label, notes) values
  ('50000000-0000-4000-8000-000000000002'::uuid, :'ws_a'::uuid, :'model_b'::uuid, 'quality', 1, 'reviewed', 'fixture'),
  ('50000000-0000-4000-8000-000000000003'::uuid, :'ws_a'::uuid, :'model_b'::uuid, 'abliteration_evidence', 1, 'unclear', 'fixture');

select public.rls_test_assert(
  (select count(*) from public.model_variants where workspace_id = :'ws_a'::uuid) = 3
  and (select count(*) from public.variant_files where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.model_relationships where workspace_id = :'ws_a'::uuid) = 4
  and (select count(*) from public.collection_items where workspace_id = :'ws_a'::uuid) = 3
  and (select count(*) from public.classifications where workspace_id = :'ws_a'::uuid) = 3
  and (select total_archived_bytes from public.catalogue_summary where model_id = :'model_b'::uuid) = 3
  and (select variant_count from public.catalogue_summary where model_id = :'model_b'::uuid) = 2,
  'merge fixtures and pre-merge summary recorded'
);

select set_config('request.jwt.claim.sub', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', false);
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_b', :'model_a'),
  '42501', 'not_authorized'
);
select set_config('request.jwt.claim.sub', 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', false);
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_a', :'model_e'),
  '42501', 'not_authorized'
);
select set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', false);
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_b', :'model_b'),
  '22023', 'merge_self'
);

select public.merge_models(:'model_b'::uuid, :'model_a'::uuid) as merge_res \gset
select public.rls_test_assert(
  ((:'merge_res'::jsonb)->>'already_merged')::boolean = false
  and (:'merge_res'::jsonb)->>'state' = 'merged'
  and ((:'merge_res'::jsonb)->>'repositories_moved')::int = 1
  and ((:'merge_res'::jsonb)->>'variants_collapsed')::int = 1
  and ((:'merge_res'::jsonb)->>'variants_moved')::int = 1
  and ((:'merge_res'::jsonb)->>'relationships_moved')::int = 1
  and ((:'merge_res'::jsonb)->>'relationships_collapsed')::int = 2
  and ((:'merge_res'::jsonb)->>'collection_items_moved')::int = 1
  and ((:'merge_res'::jsonb)->>'collection_items_collapsed')::int = 1
  and ((:'merge_res'::jsonb)->>'classifications_moved')::int = 1,
  'merge_models reports moved and collapsed counts'
);
select public.rls_test_assert(
  (select state = 'merged' and merged_into_model_id = :'model_a'::uuid
     from public.models where id = :'model_b'::uuid)
  and (select state = 'active' from public.models where id = :'model_a'::uuid)
  and (select count(*) from public.repositories where model_id = :'model_a'::uuid and workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.repositories where model_id = :'model_b'::uuid and workspace_id = :'ws_a'::uuid) = 0,
  'merge marks source merged and moves repositories to target'
);
select public.rls_test_assert(
  (select count(*) from public.model_variants where model_id = :'model_a'::uuid and workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.model_variants where model_id = :'model_b'::uuid and workspace_id = :'ws_a'::uuid) = 0
  and (select model_id from public.model_variants where id = '30000000-0000-4000-8000-000000000003'::uuid) = :'model_a'::uuid
  and (select derived_from_variant_id from public.model_variants where id = '30000000-0000-4000-8000-000000000003'::uuid) = '30000000-0000-4000-8000-000000000001'::uuid
  and not exists (select 1 from public.model_variants where id = '30000000-0000-4000-8000-000000000002'::uuid)
  and (select count(*) from public.variant_files where variant_id = '30000000-0000-4000-8000-000000000001'::uuid and revision_file_id = :'rfb'::uuid and role = 'weights') = 1
  and (select count(*) from public.variant_files where variant_id = '30000000-0000-4000-8000-000000000003'::uuid and revision_file_id = :'rfb'::uuid and role = 'config') = 1
  and (select count(*) from public.variant_files where variant_id = '30000000-0000-4000-8000-000000000002'::uuid) = 0,
  'merge collapses duplicate variant, repoints derived link and moves remaining variant'
);
select public.rls_test_assert(
  (select count(*) from public.model_relationships where workspace_id = :'ws_a'::uuid) = 2
  and (select count(*) from public.model_relationships where model_id = :'model_b'::uuid) = 0
  and (select count(*) from public.model_relationships where model_id = :'model_a'::uuid and relation = 'base_model' and related_repo_id = 'some/base') = 1
  and (select count(*) from public.model_relationships where model_id = :'model_a'::uuid and relation = 'finetune' and related_repo_id = 'other/only') = 1
  and (select count(*) from public.model_relationships where related_model_id = :'model_b'::uuid) = 0,
  'merge removes self/duplicate relationships and moves remaining link'
);
select public.rls_test_assert(
  (select count(*) from public.collection_items where collection_id = '40000000-0000-4000-8000-000000000001'::uuid) = 1
  and (select model_id from public.collection_items where collection_id = '40000000-0000-4000-8000-000000000001'::uuid) = :'model_a'::uuid
  and (select count(*) from public.collection_items where collection_id = '40000000-0000-4000-8000-000000000002'::uuid and model_id = :'model_a'::uuid) = 1
  and (select count(*) from public.collection_items where model_id = :'model_b'::uuid) = 0,
  'merge collapses duplicate collection item and repoints remaining item'
);
select public.rls_test_assert(
  (select count(*) from public.classifications where model_id = :'model_a'::uuid) = 2
  and exists (select 1 from public.classifications where id = '50000000-0000-4000-8000-000000000002'::uuid and model_id = :'model_a'::uuid)
  and exists (select 1 from public.classifications where id = '50000000-0000-4000-8000-000000000003'::uuid and model_id = :'model_b'::uuid)
  and (select count(*) from public.classification_evidence where classification_id = '50000000-0000-4000-8000-000000000001'::uuid) = 1,
  'merge moves non-colliding classifications, keeps colliding claim/evidence on merged source'
);
select public.rls_test_assert(
  exists (
    select 1 from public.activity_events
    where workspace_id = :'ws_a'::uuid and kind = 'model.merged'
      and model_id = :'model_a'::uuid
      and payload ->> 'source_model_id' = :'model_b'
      and payload ->> 'target_model_id' = :'model_a'
  ),
  'merge logs model.merged activity with only model ids'
);
select public.merge_models(:'model_b'::uuid, :'model_a'::uuid) as merge_retry \gset
select public.rls_test_assert(
  ((:'merge_retry'::jsonb)->>'already_merged')::boolean = true
  and ((:'merge_retry'::jsonb)->>'repositories_moved')::int = 0
  and ((:'merge_retry'::jsonb)->>'relationships_collapsed')::int = 0,
  'merge retry for the same target is idempotent'
);
-- Cross-workspace targets are resolved within the source workspace, so a
-- target from another workspace is indistinguishable from a missing target.
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_b', :'model_e'),
  'P0002', 'target_model_not_found'
);
-- Exercise model_already_merged against a valid same-workspace target created
-- in a savepoint so downstream summary and model-count assertions are unchanged.
savepoint merge_alt_target;
select (public.ensure_repository_revision(
  :'ws_a'::uuid, 'huggingface', 'Owner/Merge-Alternative',
  repeat('7', 40), 'mit', false, null, 'Model Merge Alternative'
)->>'model_id') as merge_alt_target \gset
select public.rls_test_expect_error(
  format($f$select public.merge_models(%L::uuid, %L::uuid)$f$, :'model_b', :'merge_alt_target'),
  '23514', 'model_already_merged'
);
rollback to savepoint merge_alt_target;
select public.rls_test_expect_error(
  format($f$select public.hide_model(%L::uuid)$f$, :'model_b'), '23514', 'model_merged');
select public.rls_test_expect_error(
  format($f$select public.restore_model(%L::uuid)$f$, :'model_b'), '23514', 'model_merged');
-- All fixture archives share one transaction timestamp, so the summary view's
-- deterministic archive-id tie-break selects the stored duplicate archive.
select public.rls_test_assert(
  (select count(*) from public.catalogue_summary where workspace_id = :'ws_a'::uuid) = 1
  and (select repository_count = 2 and revision_count = 2 and variant_count = 2
          and total_archived_bytes = 13 and last_verified_at is not null
          and latest_archive_state = 'stored'
     from public.catalogue_summary
    where workspace_id = :'ws_a'::uuid and model_id = :'model_a'::uuid),
  'summary after merge reflects moved repositories, variants and archives'
);

-- ---------------------------------------------------------------------------
-- service_role: bypasses RLS but triggers and immutable evidence still apply.
-- ---------------------------------------------------------------------------
set role service_role;
select public.rls_test_assert(
  (select count(*) from public.models) = 3,
  'service_role can see all workspaces (bypass RLS)'
);
select public.rls_test_assert(
  exists (select 1 from public.activity_events)
  and not exists (
    select 1 from public.activity_events ae
    where ae.payload ?| array['channel','channel_id','message_id','part_messages','failure_summary']
  ),
  'activity rows exist and contain no prohibited keys'
);
select public.rls_test_expect_error(
  $f$update public.archives set total_bytes = 999 where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', 'archive_identity_is_immutable'
);
select public.rls_test_expect_error(
  $f$delete from public.archives where id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', 'cannot be deleted'
);
select public.rls_test_expect_error(
  $f$update public.archive_files set size_bytes = 99 where archive_id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', ''
);
select public.rls_test_expect_error(
  format(
    $f$insert into public.archive_files(workspace_id, archive_id, revision_file_id, path, path_key, size_bytes, sha256, git_sha1, part_size, part_count, parts_sha256) values (%L::uuid, 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid, %L::uuid, 'wrong.gguf', 'wrong.gguf', 5, repeat('a', 64), null, 100, 1, repeat('b', 64))$f$,
    :'ws_a', :'rfa'
  ),
  '23514', 'archive_file_path_mismatch'
);
select public.rls_test_expect_error(
  $f$delete from public.archive_verifications where archive_id = 'abcdefab-cdef-4abc-8def-abcdefabcdef'::uuid$f$,
  '42501', ''
);
select public.rls_test_expect_error(
  $f$update public.classification_evidence set quote = 'rewritten' where id = '50000000-0000-4000-8000-000000000011'::uuid$f$,
  '42501', ''
);
select public.rls_test_expect_error(
  $f$update public.activity_events set kind = 'model.hidden'$f$,
  '42501', ''
);
select public.rls_test_expect_error(
  format($f$update public.revisions set license_raw = 'mit' where id = %L::uuid$f$, :'rev_a'),
  '42501', ''
);
select public.rls_test_expect_error(
  format($f$delete from public.models where id = %L::uuid$f$, :'model_b'),
  '42501', 'cannot be hard-deleted'
);
select public.rls_test_expect_error(
  format($f$update public.models set state = 'merged' where id = %L::uuid$f$, :'model_a'),
  '42501', 'model_merge_requires_rpc'
);
select public.rls_test_expect_error(
  format($f$update public.models set state = 'active', merged_into_model_id = null where id = %L::uuid$f$, :'model_b'),
  '42501', 'merged_model_changes_require_rpc'
);
select public.rls_test_expect_error(
  format($f$insert into public.models(workspace_id, name, state, merged_into_model_id) values (%L::uuid, 'Forced Merge', 'merged', %L::uuid)$f$, :'ws_a', :'model_a'),
  '42501', 'model_merge_requires_rpc'
);
select public.rls_test_expect_error(
  format($f$update public.workspace_members set role = 'editor' where workspace_id = %L::uuid and user_id = %L::uuid$f$, :'ws_a', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'),
  '23514', 'workspace_requires_an_owner'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'archive.recorded', '{"channel":"x"}'::jsonb)$f$, :'ws_a'),
  '22023', 'activity_payload_key_not_allowed'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'archive.verification.recorded', '{"failure_summary":"x"}'::jsonb)$f$, :'ws_a'),
  '22023', 'activity_payload_key_not_allowed'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'model.created', '{"name":{"nested":1}}'::jsonb)$f$, :'ws_a'),
  '22023', 'activity_payload_value_not_allowed'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'model.created', jsonb_build_object('name', repeat('x', 513)))$f$, :'ws_a'),
  '22023', 'activity_payload_value_not_allowed'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'model.updated', '{"changed_fields":["secret_field"]}'::jsonb)$f$, :'ws_a'),
  '22023', 'activity_changed_fields_invalid'
);
select public.rls_test_expect_error(
  format($f$insert into public.activity_events(workspace_id, kind, payload) values (%L::uuid, 'secret.event', '{}'::jsonb)$f$, :'ws_a'),
  '22023', 'activity_kind_not_allowed'
);

-- Anon has no table, view, function or schema privileges.
set role anon;
select public.rls_test_expect_error(
  $f$select count(*) from public.models$f$, '42501', ''
);
select public.rls_test_expect_error(
  $f$select count(*) from public.catalogue_summary$f$, '42501', ''
);
select public.rls_test_expect_error(
  format($f$select public.hide_model(%L::uuid)$f$, :'model_a'), '42501', ''
);
select public.rls_test_expect_error(
  format($f$insert into public.models(workspace_id, name) values (%L::uuid, 'Anon')$f$, :'ws_a'), '42501', ''
);
select public.rls_test_expect_error(
  format($f$select app.is_member(%L::uuid)$f$, :'ws_a'), '42501', ''
);

reset role;
rollback;
\echo 'rls_tests.sql completed successfully (transaction rolled back)'
