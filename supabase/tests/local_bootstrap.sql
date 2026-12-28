-- LOCAL / TEST-ONLY bootstrap for running migrations + RLS tests without
-- Supabase. Never run this against a hosted project. It creates only test
-- roles and a minimal auth.users/auth.uid() stub so the same migrations can be
-- applied to a disposable local PostgreSQL database.
--
-- Usage (as a local superuser/database owner):
--   psql "$env:LOCAL_PG_URL" -v ON_ERROR_STOP=1 -f supabase/tests/local_bootstrap.sql
--   psql "$env:LOCAL_PG_URL" -v ON_ERROR_STOP=1 -f supabase/migrations/20261227000001_shared_catalogue_schema.sql
--   psql "$env:LOCAL_PG_URL" -v ON_ERROR_STOP=1 -f supabase/migrations/20261227000002_workspace_rls_and_security.sql
--   psql "$env:LOCAL_PG_URL" -v ON_ERROR_STOP=1 -f supabase/migrations/20261227000003_shared_catalogue_rpcs.sql
--   psql "$env:LOCAL_PG_URL" -v ON_ERROR_STOP=1 -f supabase/tests/rls_tests.sql

do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'create role anon nologin noinherit';
  end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then
    execute 'create role authenticated nologin noinherit';
  end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then
    execute 'create role service_role nologin noinherit bypassrls';
  end if;
end
$$;

create schema if not exists auth;

create table if not exists auth.users (
  id uuid primary key,
  email text unique,
  created_at timestamptz not null default now()
);

-- Supabase's auth.uid() reads the JWT claims; this local stub reads a session
-- GUC set by tests: select set_config('request.jwt.claim.sub', '<uuid>', false);
create or replace function auth.uid()
returns uuid
language sql
stable
set search_path = ''
as $$
  select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid;
$$;

grant usage on schema auth to anon, authenticated, service_role;
grant execute on function auth.uid() to anon, authenticated, service_role;
