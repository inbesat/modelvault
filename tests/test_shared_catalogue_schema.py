"""Milestone D static contract tests for the shared-catalogue Supabase files.

These tests read the SQL files as text: they do not connect to any hosted
Supabase project and do not require a PostgreSQL server. The opt-in test at the
bottom runs the migrations and RLS script only when MODELVAULT_LOCAL_PG_URL is
set to a disposable local PostgreSQL database.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SUPABASE = ROOT / "supabase"
MIGRATION_1 = SUPABASE / "migrations" / "20261227000001_shared_catalogue_schema.sql"
MIGRATION_2 = SUPABASE / "migrations" / "20261227000002_workspace_rls_and_security.sql"
MIGRATION_3 = SUPABASE / "migrations" / "20261227000003_shared_catalogue_rpcs.sql"
MIGRATIONS = [MIGRATION_1, MIGRATION_2, MIGRATION_3]
QUERIES = SUPABASE / "queries" / "catalogue_queries.sql"
BOOTSTRAP = SUPABASE / "tests" / "local_bootstrap.sql"
RLS_TESTS = SUPABASE / "tests" / "rls_tests.sql"
DOC = ROOT / "docs" / "architecture" / "SHARED_CATALOGUE_FOUNDATION.md"
README = ROOT / "docs" / "architecture" / "README.md"

EXPECTED_COLUMNS = {
    "workspaces": ["id", "name", "created_at"],
    "profiles": ["user_id", "display_name", "created_at"],
    "workspace_members": ["workspace_id", "user_id", "role", "joined_at"],
    "devices": ["id", "workspace_id", "user_id", "label", "platform",
                "app_version", "last_seen_at", "revoked_at", "created_at"],
    "models": ["id", "workspace_id", "name", "developer", "summary",
               "model_type", "architecture", "parameter_count",
               "context_length", "state", "slug", "merged_into_model_id",
               "created_by", "created_at", "updated_at"],
    "repositories": ["id", "workspace_id", "model_id", "provider", "repo_id",
                     "repo_key", "first_seen_at", "last_seen_at", "created_at"],
    "repository_aliases": ["workspace_id", "provider", "alias", "alias_key",
                           "repository_id", "first_seen_at", "last_seen_at"],
    "revisions": ["id", "workspace_id", "repository_id", "commit_sha",
                  "license_raw", "license_spdx", "gated",
                  "source_published_at", "first_seen_at"],
    "revision_files": ["id", "workspace_id", "revision_id", "path",
                       "path_key", "size_bytes", "sha256", "git_sha1",
                       "created_at"],
    "model_variants": ["id", "workspace_id", "model_id", "label", "format",
                       "quantization", "parameter_count", "is_primary",
                       "evidence_kind", "evidence_note",
                       "derived_from_variant_id", "created_at", "updated_at"],
    "variant_files": ["workspace_id", "variant_id", "revision_file_id",
                      "role"],
    "model_relationships": ["id", "workspace_id", "model_id",
                            "related_model_id", "related_repo_id", "relation",
                            "evidence_url", "created_at"],
    "classifications": ["id", "workspace_id", "model_id", "scheme",
                        "method_version", "label", "assessed_revision_id",
                        "assessed_by", "assessed_at", "notes"],
    "classification_evidence": ["id", "workspace_id", "classification_id",
                                "kind", "quote", "source_url",
                                "source_revision_id", "captured_at",
                                "content_sha256"],
    "collections": ["id", "workspace_id", "name", "slug", "description",
                    "created_by", "created_at", "updated_at", "deleted_at"],
    "collection_items": ["workspace_id", "collection_id", "model_id",
                         "position", "note", "added_by", "added_at"],
    "archives": ["id", "workspace_id", "revision_id", "inventory_sha256",
                 "state", "file_count", "part_count", "total_bytes",
                 "manifest_version", "manifest_sha256", "created_by",
                 "created_by_device_id", "recorded_at", "stored_at",
                 "last_verified_at"],
    "archive_files": ["id", "workspace_id", "archive_id", "revision_file_id",
                      "path", "path_key", "size_bytes", "sha256", "git_sha1",
                      "part_size", "part_count", "parts_sha256"],
    "archive_verifications": ["id", "workspace_id", "archive_id", "device_id",
                              "client_run_id", "source_kind", "result",
                              "checked_files", "checked_parts",
                              "checked_bytes", "tool_version",
                              "failure_summary", "started_at", "finished_at",
                              "recorded_at"],
    "archive_repairs": ["id", "workspace_id", "archive_id", "device_id",
                        "client_repair_id", "parts_replaced", "tool_version",
                        "recorded_at"],
    "activity_events": ["id", "workspace_id", "actor_user_id", "device_id",
                        "kind", "model_id", "archive_id", "collection_id",
                        "payload", "created_at"],
}

RPC_TYPES = {
    "public.ensure_repository_revision": (
        "uuid", "text", "text", "text", "text", "boolean", "uuid", "text", "text"),
    "public.record_archive": (
        "uuid", "uuid", "uuid", "text", "integer", "jsonb", "uuid", "text"),
    "public.record_verification": (
        "uuid", "uuid", "uuid", "uuid", "text", "text", "integer",
        "integer", "bigint", "text", "text", "timestamptz", "timestamptz"),
    "public.record_repair": (
        "uuid", "uuid", "uuid", "uuid", "integer", "text"),
    "public.merge_models": ("uuid", "uuid"),
    "public.hide_model": ("uuid",),
    "public.restore_model": ("uuid",),
    "public.create_workspace": ("text",),
    "public.add_workspace_member": ("uuid", "uuid", "text"),
    "public.update_workspace_member_role": ("uuid", "uuid", "text"),
    "public.remove_workspace_member": ("uuid", "uuid"),
    "public.list_workspace_members": ("uuid",),
    "public.register_device": ("uuid", "text", "text", "text", "uuid"),
    "public.rename_device": ("uuid", "text"),
    "public.revoke_device": ("uuid",),
}

HELPER_TYPES = {
    "app.is_member": ("uuid",),
    "app.has_role": ("uuid", "text[]"),
    "app.repo_key": ("text",),
    "app.is_safe_source_path": ("text",),
    "app.is_safe_path_key": ("text",),
    "app.is_public_url": ("text",),
    "app.valid_sha256": ("text",),
    "app.valid_sha1": ("text",),
}

ALL_TABLES = set(EXPECTED_COLUMNS)
WORKSPACE_TABLES = ALL_TABLES - {"workspaces", "profiles"}

COMBINED_SQL = "\n".join(p.read_text(encoding="utf-8") for p in MIGRATIONS)
MIGRATION_2_SQL = MIGRATION_2.read_text(encoding="utf-8")
MIGRATION_3_SQL = MIGRATION_3.read_text(encoding="utf-8")


def norm(text):
    return re.sub(r"\s+", " ", text.lower())


def table_blocks():
    text = MIGRATION_1.read_text(encoding="utf-8")
    return {
        m.group(1): m.group(2)
        for m in re.finditer(
            r"create table public\.(\w+)\s*\((.*?)\n\);", text, re.S | re.I)
    }


def parse_columns(block):
    cols = []
    for line in block.splitlines():
        m = re.match(r"^  ([a-z][a-z0-9_]*)\s+\S", line)
        if not m:
            continue
        if m.group(1) in {"unique", "primary", "foreign", "check", "constraint"}:
            continue
        cols.append(m.group(1))
    return cols


def function_chunks(text):
    starts = [m.start() for m in re.finditer(
        r"create or replace function\s+", text, re.I)]
    return [
        text[s:(starts[i + 1] if i + 1 < len(starts) else len(text))]
        for i, s in enumerate(starts)
    ]


def split_args(args):
    parts, depth, cur = [], 0, ""
    for ch in args:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return parts


def arg_types(args):
    out = []
    for part in split_args(args):
        part = re.sub(r"\s+default\s+.*$", "", part.strip(), flags=re.I)
        if not part:
            continue
        out.append(part.split()[-1].lower())
    return tuple(out)


def parsed_functions(text):
    funcs = {}
    for chunk in function_chunks(text):
        m = re.match(
            r"create or replace function\s+([\w.]+)\s*\((.*?)\)\s*returns",
            chunk, re.S | re.I)
        if not m:
            continue
        funcs[m.group(1).lower()] = {
            "chunk": chunk,
            "args": arg_types(m.group(2)),
        }
    return funcs


def policy_blocks():
    return list(re.finditer(
        r"create policy\s+(\w+)\s+on\s+public\.(\w+)(.*?);",
        MIGRATION_2_SQL, re.S | re.I))


def test_schema_versioned_migrations_are_transactional_and_local_only():
    assert MIGRATIONS == sorted(MIGRATIONS)
    for path in MIGRATIONS:
        sql = path.read_text(encoding="utf-8")
        assert re.search(r"^\s*begin;\s*$", sql, re.M)
        assert re.search(r"^\s*commit;\s*$", sql, re.M)
        assert "hosted" not in sql.lower() or "does not connect" in sql.lower()
        # No destructive/hosted-only SQL.
        assert not re.search(r"\bdrop\s+(table|schema|function)\b", sql, re.I)
        assert "create extension" not in sql.lower()
        assert "supabase.co" not in sql.lower()


def test_all_logical_tables_and_columns_match_contract():
    blocks = table_blocks()
    assert set(blocks) == ALL_TABLES
    for table, expected in EXPECTED_COLUMNS.items():
        assert parse_columns(blocks[table]) == expected, table


def test_workspace_scoped_foreign_keys_and_uniqueness():
    sql = MIGRATION_1.read_text(encoding="utf-8")
    compact = norm(sql)
    # Every workspace-scoped table directly scopes workspace_id to workspaces.
    assert compact.count("workspace_id uuid not null references public.workspaces(id)") == 19
    for table in WORKSPACE_TABLES:
        assert re.search(
            rf"create table public\.{table} \([^;]*?workspace_id uuid not null references public\.workspaces\(id\)",
            sql, re.S | re.I), table
    composite_fks = [
        "foreign key (workspace_id, user_id) references public.workspace_members (workspace_id, user_id)",
        "foreign key (workspace_id, model_id) references public.models (workspace_id, id)",
        "foreign key (workspace_id, repository_id) references public.repositories (workspace_id, id)",
        "foreign key (workspace_id, revision_id) references public.revisions (workspace_id, id)",
        "foreign key (workspace_id, variant_id) references public.model_variants (workspace_id, id)",
        "foreign key (workspace_id, revision_file_id) references public.revision_files (workspace_id, id)",
        "foreign key (workspace_id, related_model_id) references public.models (workspace_id, id)",
        "foreign key (workspace_id, classification_id) references public.classifications (workspace_id, id)",
        "foreign key (workspace_id, collection_id) references public.collections (workspace_id, id)",
        "foreign key (workspace_id, archive_id) references public.archives (workspace_id, id)",
        "foreign key (workspace_id, created_by_device_id) references public.devices (workspace_id, id)",
        "foreign key (workspace_id, device_id) references public.devices (workspace_id, id)",
    ]
    for fk in composite_fks:
        assert fk in compact, fk
    # Aliases/renames/commit revisions never duplicate a logical model/repo.
    for unique_clause in [
        "unique (workspace_id, provider, repo_key)",
        "primary key (workspace_id, provider, alias_key)",
        "unique (workspace_id, repository_id, alias_key)",
        "unique (workspace_id, repository_id, commit_sha)",
        "unique (workspace_id, model_id, label)",
    ]:
        assert unique_clause in compact, unique_clause
    # Same-workspace/model derived variant FK is deferred for atomic merge.
    assert "constraint model_variants_derived_from_fkey" in compact
    assert ("foreign key (workspace_id, model_id, derived_from_variant_id) "
            "references public.model_variants (workspace_id, model_id, id) deferrable initially deferred") in compact


def test_variants_are_files_shards_and_mmproj_roles_no_duplicate_models():
    sql = norm(MIGRATION_1.read_text(encoding="utf-8"))
    assert "model_shards" not in sql
    assert "check (role in ('weights', 'config', 'tokenizer', 'mmproj', 'adapter', 'index', 'other'))" in sql
    assert "unique (archive_id, path)" in sql
    assert "unique (archive_id, path_key)" in sql
    assert "unique (archive_id, revision_file_id)" in sql
    assert "part_count = case when size_bytes = 0 then 0 else" in sql
    assert "evidence_kind in ('declared', 'inferred_filename', 'manual')" in sql
    assert "unique (workspace_id, model_id, label)" in sql
    assert "create unique index model_variants_one_primary_uidx" in sql


def test_classification_claims_and_evidence_are_separate_and_not_auto_labeled():
    sql = MIGRATION_1.read_text(encoding="utf-8")
    compact = norm(sql)
    assert "check ( scheme <> 'abliteration_evidence' or label in ('documented', 'claimed', 'unclear', 'contradicted', 'not_mentioned') )" in compact
    assert "abliterated" not in compact.replace("abliteration_evidence", "")
    assert "evidence_kind in ('declared', 'inferred_filename', 'manual')" in compact
    for kind in ("model_name", "tag", "card_quote", "denial_quote",
                 "file_inventory", "manual", "runtime_test"):
        assert f"'{kind}'" in compact
    for marker in ("classification_evidence_immutable",
                   "before update or delete on public.classification_evidence"):
        assert marker in norm(MIGRATION_2_SQL)
    assert "grant insert on public.classification_evidence to authenticated;" in norm(MIGRATION_2_SQL)


def test_immutable_snapshots_and_append_only_evidence_triggers():
    assert "unique (workspace_id, revision_id)" not in norm(MIGRATION_1.read_text(encoding="utf-8"))
    assert "unique (revision_id, inventory_sha256)" not in norm(MIGRATION_1.read_text(encoding="utf-8"))
    compact = norm(MIGRATION_2_SQL)
    for trigger in [
        "archives_guard_change", "archive_files_immutable",
        "archive_verifications_append_only", "archive_repairs_append_only",
        "classification_evidence_immutable", "activity_events_append_only",
        "revisions_immutable", "revision_files_immutable",
        "models_no_delete", "workspace_members_owner_guard",
    ]:
        assert trigger in compact, trigger
    for identity_col in [
        "new.revision_id is distinct from old.revision_id",
        "new.inventory_sha256 is distinct from old.inventory_sha256",
        "new.file_count is distinct from old.file_count",
        "new.part_count is distinct from old.part_count",
        "new.total_bytes is distinct from old.total_bytes",
        "new.manifest_version is distinct from old.manifest_version",
        "new.created_by_device_id is distinct from old.created_by_device_id",
        "new.stored_at is distinct from old.stored_at",
    ]:
        assert identity_col in compact, identity_col
    assert "archive_identity_is_immutable" in compact
    assert "archives cannot be deleted" in compact
    assert "models cannot be hard-deleted" in compact


def test_rls_enabled_on_every_table_and_policies_are_member_scoped():
    enabled = set(re.findall(
        r"alter table public\.(\w+) enable row level security;",
        MIGRATION_2_SQL, re.I))
    assert enabled == ALL_TABLES
    blocks = policy_blocks()
    assert blocks
    by_table = {}
    for m in blocks:
        block = m.group(0)
        assert "to authenticated" in norm(block), m.group(1)
        assert not re.search(r"\bto\s+(anon|public)\b", norm(block)), m.group(1)
        # Membership is resolved through SECURITY DEFINER helpers, never a
        # recursive direct policy subquery on workspace_members.
        body = re.split(r"\bon\s+public\.\w+\b", block, maxsplit=1, flags=re.I)[1]
        assert "workspace_members" not in body.lower(), m.group(1)
        cmd = re.search(r"\bfor\s+(select|insert|update|delete)\b", block, re.I)
        assert cmd, m.group(1)
        by_table.setdefault(m.group(2), set()).add(cmd.group(1).lower())
    assert set(by_table) == ALL_TABLES
    expected = {
        "workspaces": {"select"},
        "profiles": {"select", "update"},
        "workspace_members": {"select"},
        "devices": {"select"},
        "revisions": {"select"},
        "revision_files": {"select"},
        "archives": {"select"},
        "archive_files": {"select"},
        "archive_verifications": {"select"},
        "archive_repairs": {"select"},
        "activity_events": {"select"},
        "classification_evidence": {"select", "insert"},
        "models": {"select", "insert", "update"},
        "repositories": {"select", "insert", "update"},
        "repository_aliases": {"select", "insert", "update"},
    }
    for table, commands in expected.items():
        assert by_table[table] == commands, table
    for table in ("model_variants", "variant_files", "model_relationships",
                  "classifications", "collections", "collection_items"):
        assert by_table[table] == {"select", "insert", "update", "delete"}, table
    # Select policies use membership helpers (or self for profiles).
    for m in blocks:
        block = norm(m.group(0))
        if "for select" not in block:
            continue
        if m.group(2) == "profiles":
            assert "user_id = (select auth.uid())" in block
        else:
            assert "app.is_member" in block or "app.has_role" in block, m.group(2)


def test_privilege_baseline_and_column_limited_writes():
    compact = norm(MIGRATION_2_SQL)
    assert "revoke all on all tables in schema public from public, anon, authenticated;" in compact
    assert "revoke all on all sequences in schema public from public, anon, authenticated;" in compact
    assert "revoke all on all functions in schema public from public, anon, authenticated;" in compact
    assert "revoke all on all functions in schema app from public, anon, authenticated;" in compact
    assert "grant select on all tables in schema public to authenticated;" in compact
    assert "grant select on public.catalogue_summary to authenticated;" in compact
    assert "grant update (display_name) on public.profiles to authenticated;" in compact
    insert_cols = re.search(
        r"grant insert \(([^)]*)\) on public\.models to authenticated;",
        MIGRATION_2_SQL, re.I | re.S)
    update_cols = re.search(
        r"grant update \(([^)]*)\) on public\.models to authenticated;",
        MIGRATION_2_SQL, re.I | re.S)
    assert insert_cols and update_cols
    expected_insert = ["workspace_id", "name", "developer", "summary",
                       "model_type", "architecture", "parameter_count",
                       "context_length", "slug"]
    expected_update = ["name", "developer", "summary", "model_type",
                       "architecture", "parameter_count", "context_length",
                       "slug"]
    assert [c.strip() for c in insert_cols.group(1).split(",")] == expected_insert
    assert [c.strip() for c in update_cols.group(1).split(",")] == expected_update
    assert "state" not in insert_cols.group(1).lower()
    assert "state" not in update_cols.group(1).lower()
    # No grants to anon/public anywhere.
    assert not re.search(r"\bgrant\b[^;]*\bto\s+(anon|public)\b", norm(COMBINED_SQL))
    assert not re.search(r"\bgrant\b[^;]*\bcreate\b[^;]*\bon schema\b", norm(COMBINED_SQL))
    # Append-only/read-only tables have no direct write grants for authenticated.
    for table in ("workspaces", "workspace_members", "devices", "revisions",
                  "revision_files", "archives", "archive_files",
                  "archive_verifications", "archive_repairs", "activity_events"):
        assert not re.search(
            rf"grant\s+(?!select\b)[^;]*\bon public\.{table}\b[^;]*to authenticated",
            norm(MIGRATION_2_SQL), re.I), table
    ev = re.findall(r"grant[^;]*public\.classification_evidence[^;]*;", norm(MIGRATION_2_SQL))
    assert ev == ["grant insert on public.classification_evidence to authenticated;"]
    # schema grant hygiene and service_role admin grant.
    assert "revoke all on schema app from public, anon;" in norm(MIGRATION_1.read_text(encoding="utf-8"))
    assert "revoke create on schema public from public, anon, authenticated;" in norm(MIGRATION_3_SQL)
    assert "revoke create on schema app from public, anon, authenticated;" in norm(MIGRATION_3_SQL)
    assert "grant all privileges on all tables in schema public to service_role;" in norm(MIGRATION_3_SQL)
    assert "grant execute on all functions in schema public to service_role;" in norm(MIGRATION_3_SQL)


def test_security_definer_helpers_have_fixed_search_path_and_are_nonrecursive():
    funcs2 = parsed_functions(MIGRATION_2_SQL)
    funcs3 = parsed_functions(MIGRATION_3_SQL)
    helpers = ["app.is_member", "app.has_role", "app.require_role",
               "app.require_active_device", "app.log_activity"]
    for name in helpers:
        assert name in funcs2, name
        chunk = funcs2[name]["chunk"]
        assert "security definer" in norm(chunk)
        assert "set search_path = ''" in norm(chunk)
    member = norm(funcs2["app.is_member"]["chunk"])
    assert "from public.workspace_members" in member
    assert "auth.uid()" in member
    assert "security definer" in member
    # Every SECURITY DEFINER function across migrations has an empty fixed search_path.
    for name, meta in {**funcs2, **funcs3}.items():
        chunk = norm(meta["chunk"])
        if "security definer" in chunk:
            assert "set search_path = ''" in chunk, name
    # Public RPCs are all SECURITY DEFINER with empty search_path.
    for name in RPC_TYPES:
        assert name in funcs3, name
        chunk = norm(funcs3[name]["chunk"])
        assert "security definer" in chunk, name
        assert "set search_path = ''" in chunk, name
    # SECURITY DEFINER bodies reference public tables with explicit schema.
    table_pattern = "|".join(sorted(ALL_TABLES))
    for name, meta in {**funcs2, **funcs3}.items():
        chunk = meta["chunk"]
        if "security definer" not in norm(chunk):
            continue
        assert not re.search(
            rf"\b(?:from|join|update|into)\s+(?:{table_pattern})\b",
            chunk.split("as $$", 1)[-1], re.I), name


def test_rpc_signatures_match_execute_grants_exactly():
    funcs3 = parsed_functions(MIGRATION_3_SQL)
    funcs2 = parsed_functions(MIGRATION_2_SQL)
    funcs1 = parsed_functions(MIGRATION_1.read_text(encoding="utf-8"))
    funcs = {**funcs1, **funcs2, **funcs3}
    for name, types in {**RPC_TYPES, **HELPER_TYPES}.items():
        assert name in funcs, name
        assert funcs[name]["args"] == types, f"{name}: {funcs[name]['args']} != {types}"
    sweep = MIGRATION_3_SQL.split("-- Final privilege sweep", 1)[1]
    granted = {}
    for m in re.finditer(
            r"grant execute on function\s+([\w.]+)\s*\(([^)]*)\)\s+to authenticated\s*;",
            sweep, re.I):
        types = tuple(
            part.strip().lower() for part in m.group(2).split(",") if part.strip())
        granted[m.group(1).lower()] = types
    assert granted == {**RPC_TYPES, **HELPER_TYPES}
    assert "revoke all on all functions in schema public from public, anon, authenticated;" in norm(sweep)
    assert "revoke all on all functions in schema app from public, anon, authenticated;" in norm(sweep)


def test_catalogue_summary_view_is_security_invoker_with_safe_columns():
    m = re.search(
        r"create view public\.catalogue_summary(.*?);",
        MIGRATION_2_SQL, re.S | re.I)
    assert m
    view = norm(m.group(1))
    assert "with (security_invoker = true)" in view
    for col in ("workspace_id", "model_id", "name", "developer", "state",
                "slug", "updated_at", "repository_count", "revision_count",
                "latest_archive_state", "last_verified_at",
                "total_archived_bytes", "variant_count"):
        assert col in view, col
    for forbidden in ("channel", "message_id", "part_messages", "location",
                      "file_path", "drive", "mirror", "telegram", "session",
                      "token", "vault", "sqlite"):
        assert forbidden not in view, forbidden
    assert "where m.state = 'active'" in view


def test_activity_payload_allowlists_are_strict_and_exclude_private_fields():
    funcs2 = parsed_functions(MIGRATION_2_SQL)
    chunk = funcs2["app.validate_activity_event"]["chunk"]
    kinds = dict(re.findall(
        r"when\s+'([a-z.]+)'\s+then\s+array\[(.*?)\]\s*::text\[\]",
        chunk, re.S))
    expected_kinds = {
        "model.created", "model.updated", "model.hidden", "model.restored",
        "model.merged", "repository.linked", "repository.renamed",
        "archive.recorded", "archive.verification.recorded",
        "archive.repaired", "classification.recorded", "collection.created",
        "collection.updated", "collection.deleted",
        "collection.item.added", "collection.item.removed",
    }
    assert set(kinds) == expected_kinds
    for kind, keys in kinds.items():
        key_set = set(re.findall(r"'([a-z_]+)'", keys))
        for forbidden in ("channel", "channel_id", "message_id",
                          "part_messages", "access_hash", "failure_summary",
                          "file_path", "location", "local_path", "session",
                          "token", "secret", "mirror_url"):
            assert forbidden not in key_set, (kind, forbidden)
    assert set(re.findall(r"'([a-z_]+)'", kinds["model.merged"])) == {
        "source_model_id", "target_model_id"}
    assert "failure_summary" not in norm(chunk)
    assert "octet_length(new.payload::text) > 4096" in norm(chunk)
    assert "activity_payload_key_not_allowed" in chunk
    assert "activity_payload_value_not_allowed" in chunk
    assert "activity_changed_fields_invalid" in chunk
    assert "activity_kind_not_allowed" in chunk
    # record_verification logs no failure_summary.
    funcs3 = parsed_functions(MIGRATION_3_SQL)
    verify = funcs3["public.record_verification"]["chunk"]
    tail = verify[verify.index("perform app.log_activity"):]
    assert "failure_summary" not in tail.lower()
    for key in ("archive_id", "client_run_id", "source_kind", "result",
                "checked_files", "checked_parts", "checked_bytes", "tool_version"):
        assert f"'{key}'" in tail, key


def test_rpc_state_machine_idempotency_and_guards_are_implemented():
    funcs3 = parsed_functions(MIGRATION_3_SQL)
    text = MIGRATION_3_SQL
    for name in RPC_TYPES:
        assert name in funcs3
    ensure = funcs3["public.ensure_repository_revision"]["chunk"]
    assert "require_role" in ensure and "repository_aliases" in ensure
    for key in ("model_id", "repository_id", "revision_id", "model_created",
                "repository_created", "alias_recorded"):
        assert f"'{key}'" in ensure
    archive = funcs3["public.record_archive"]["chunk"]
    for marker in ("normalize_archive_inventory", "require_role",
                   "require_active_device", "archive_id_conflict",
                   "revision_file_conflict", "'duplicate'",
                   "revision_not_found"):
        assert marker in archive, marker
    verify = funcs3["public.record_verification"]["chunk"]
    for marker in ("require_role", "require_active_device",
                   "passed_verification_counts_mismatch",
                   "passed_verification_has_failure_summary",
                   "verification_id_conflict", "invalid_verification_counts",
                   "set state = 'verified'", "set state = 'damaged'"):
        assert marker in verify, marker
    repair = funcs3["public.record_repair"]["chunk"]
    for marker in ("require_role", "require_active_device",
                   "archive_not_damaged", "repair_id_conflict",
                   "set state = 'stored'"):
        assert marker in repair, marker
    merge = funcs3["public.merge_models"]["chunk"]
    for marker in ("require_role", "array['owner']", "merge_self",
                   "app.merge_in_progress", "model_already_merged",
                   "relationships_collapsed", "'model.merged'"):
        assert marker in merge, marker
    for name in ("public.hide_model", "public.restore_model"):
        chunk = funcs3[name]["chunk"]
        assert "require_role" in chunk and "model_merged" in chunk
    for name in ("public.add_workspace_member",
                 "public.update_workspace_member_role",
                 "public.remove_workspace_member"):
        chunk = funcs3[name]["chunk"]
        assert "array['owner']" in chunk, name
    for name in ("public.update_workspace_member_role",
                 "public.remove_workspace_member"):
        assert "workspace_requires_an_owner" in funcs3[name]["chunk"], name
    assert "member_has_immutable_evidence" in funcs3["public.remove_workspace_member"]["chunk"]
    assert "auth.users" in funcs3["public.add_workspace_member"]["chunk"]
    assert "auth.uid()" in funcs3["public.create_workspace"]["chunk"]
    assert "insert into public.workspace_members" in funcs3["public.create_workspace"]["chunk"].lower()
    members = funcs3["public.list_workspace_members"]["chunk"]
    assert "require_role" in members
    assert "join public.profiles" in members
    for name in ("public.rename_device", "public.revoke_device"):
        assert "v_device.user_id <> v_uid" in funcs3[name]["chunk"]
    register = funcs3["public.register_device"]["chunk"]
    assert "require_role" in register and "device_conflict" in register
    # Failure summaries are constrained to a small sanitized allowlist.
    summary_chunk = funcs3["app.is_valid_failure_summary"]["chunk"]
    for category in ("part missing", "part hash mismatch", "file hash mismatch",
                     "connection failed", "verification could not start"):
        assert category in summary_chunk, category
    assert "invalid_failure_summary" in verify
    assert "is_valid_failure_summary" in verify
    # Path/repo helpers and inventory normalization exist and cap input size.
    inv = funcs3["app.normalize_archive_inventory"]["chunk"]
    assert "inventory_too_large" in inv and "16777216" in inv
    assert "invalid_inventory_path" in inv and "invalid_inventory_duplicate_path" in inv
    assert "collate \"c\"" in inv.lower()
    assert "is_safe_source_path" in inv and "is_safe_path_key" in inv


def test_queries_cover_required_indexed_reads():
    q = QUERIES.read_text(encoding="utf-8")
    qlow = q.lower()
    for marker in (
        "list active models", "model name prefix search",
        "repository name prefix search including historical aliases",
        "revisions for a repository", "variants and their files",
        "active collections", "items in one collection",
        "archive status for a model/revision", "protected catalogue summary",
        "verification (and repair) history",
    ):
        assert marker in qlow, marker
    for table in ("public.models", "public.repositories",
                  "public.repository_aliases", "public.revisions",
                  "public.model_variants", "public.variant_files",
                  "public.revision_files", "public.collections",
                  "public.collection_items", "public.archives",
                  "public.archive_verifications", "public.archive_repairs",
                  "public.catalogue_summary"):
        assert table in q, table
    assert "nullif(:'cursor_updated_at', '')" in q
    assert "least(greatest(:'limit'::int, 1), 100)" in q
    index_names = [
        "models_workspace_updated_idx", "models_workspace_name_prefix_idx",
        "repositories_workspace_key_prefix_idx", "repository_aliases_prefix_idx",
        "revisions_repository_first_seen_idx", "model_variants_workspace_model_idx",
        "variant_files_workspace_variant_idx", "revision_files_revision_idx",
        "collections_workspace_active_idx", "collection_items_position_idx",
        "archives_workspace_revision_recorded_idx", "archives_workspace_state_idx",
        "archive_verifications_archive_recorded_idx",
        "archive_repairs_archive_recorded_idx",
    ]
    m1 = MIGRATION_1.read_text(encoding="utf-8")
    for idx in index_names:
        assert idx in q, idx
        assert idx in m1, idx
    for forbidden in ("channel", "message_id", "part_messages", "vault.db",
                      ".modelvault", "telegram.session"):
        assert forbidden not in qlow, forbidden


def test_privacy_boundary_no_prohibited_shared_fields_or_hosted_secrets():
    shared_sql = "\n".join(p.read_text(encoding="utf-8") for p in MIGRATIONS)
    shared_low = norm(shared_sql)
    for pattern in (
        r"\bchannel_id\b", r"\bmessage_id\b", r"\bmanifest_message\b",
        r"\bpart_messages\b", r"\bmessage_ids\b", r"\baccess_hash\b",
        r"\bapi_id\b", r"\bapi_hash\b", r"\bphone_number\b",
        r"\bsession_path\b", r"\btelegram_session\b", r"\bhf_token\b",
        r"\bmirror_url\b", r"\bmirror_repo\b", r"\blocal_path\b",
        r"\bdrive_path\b", r"\bvault_path\b", r"\bsqlite_path\b",
        r"\bhostname\b", r"\bmac_address\b", r"\bwindows_username\b",
    ):
        assert not re.search(pattern, shared_low), pattern
    # No raw outbox payload table exists; activity is event metadata only.
    assert "sync_outbox" not in shared_low
    assert "outbox_payload" not in shared_low
    assert "raw_payload" not in shared_low
    # Device columns are user-entered labels, never machine fingerprints.
    devices = norm(table_blocks()["devices"])
    for forbidden in ("hostname", "machine_id", "serial", "mac", "ip_address",
                      "username", "fingerprint"):
        assert forbidden not in devices
    # No hosted project credentials or URLs in anything under supabase/.
    for path in SUPABASE.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"https?://[a-z0-9-]+\.supabase\.co", text, re.I), path
            assert not re.search(r"\beyJ[A-Za-z0-9_-]{20,}", text), path
            assert not re.search(r"\bsb_(secret|publishable)_", text), path
            assert "service_role_key" not in text.lower(), path
            assert ".modelvault" not in text.lower(), path
    # Local test files are explicitly test-only.
    boot = BOOTSTRAP.read_text(encoding="utf-8")
    assert "LOCAL / TEST-ONLY" in boot.upper() or "LOCAL/TEST-ONLY" in boot.upper()
    assert "create role" in boot.lower() or "create role" in boot.lower()
    assert "auth.users" in boot and "auth.uid()" in boot
    tests = RLS_TESTS.read_text(encoding="utf-8")
    assert "LOCAL / TEST-ONLY" in tests.upper()
    assert re.search(r"^\s*begin;\s*$", tests, re.M)
    assert re.search(r"^\s*rollback;\s*$", tests, re.M)
    assert not re.search(r"^\s*commit;\s*$", tests, re.M)
    for marker in ("set role anon", "set role service_role",
                   "workspace A sees no workspace E rows",
                   "member_has_immutable_evidence", "archive_id_conflict",
                   "passed_verification_counts_mismatch",
                   "device_not_active_or_not_owned",
                   "row-level security"):
        assert marker in tests, marker


def test_local_rls_sql_uses_psql_substitution_correctly():
    text = RLS_TESTS.read_text(encoding="utf-8")
    # psql variables are not interpolated inside dollar-quoted strings; every
    # dollar-quoted SQL passed to the error helper must be built with format().
    for m in re.finditer(
            r"select public\.rls_test_expect_error\(\s*(.*?)\s*,\s*'[0-9A-Z]{5}'",
            text, re.S):
        arg = m.group(1)
        if arg.startswith("$f$"):
            assert not re.search(r"(?<!:):[A-Za-z_]\w*", arg), (
                "psql variable inside dollar-quoted SQL: " + arg[:120])
        if arg.startswith("format("):
            continue
        assert arg.startswith("$f$"), arg[:80]
    assert text.count("\\gset") >= 20
    assert "\\set ON_ERROR_STOP on" in text


def test_docs_cover_boundary_schema_rls_and_local_test_instructions():
    assert DOC.is_file()
    doc = DOC.read_text(encoding="utf-8")
    low = doc.lower()
    for phrase in (
        "shared/local boundary", "local sqlite", "telegram",
        "workspaces", "workspace_members", "classification_evidence",
        "archive_verifications", "catalogue_summary", "security_invoker",
        "security definer", "row level security", "rls",
        "prohibited", "never sync", "outbox", "create_workspace",
        "bootstrap", "local postgresql", "psql", "modelvault_local_pg_url",
        "not executed", "not verified", "runtime",
        "failure_summary", "abliteration_evidence", "abliterated",
    ):
        assert phrase in low, phrase
    for table in ALL_TABLES:
        assert table in doc, table
    readme = README.read_text(encoding="utf-8")
    assert "SHARED_CATALOGUE_FOUNDATION.md" in readme
    assert (ROOT / "docs" / "DEEPSEEK_CATALOGUE_REVIEW.md").is_file()


def test_path_and_repository_validation_notes_match_local_validators():
    m3 = MIGRATION_3_SQL
    assert "is_valid_repo_id" in m3
    assert "A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?" in m3
    assert "char_length(p_path) not between 1 and 1024" in norm(MIGRATION_1.read_text(encoding="utf-8"))
    assert "nfkc" not in norm(m3)
    doc = DOC.read_text(encoding="utf-8").lower()
    assert "nfkc" in doc and "ascii" in doc and "1024" in doc and "4096" in doc


def test_opt_in_local_postgres_migrations_and_rls():
    """Run only against a disposable local PostgreSQL database via psql."""
    url = os.environ.get("MODELVAULT_LOCAL_PG_URL")
    if not url:
        pytest.skip("set MODELVAULT_LOCAL_PG_URL to a disposable local PostgreSQL database to run RLS integration tests")
    psql = shutil.which("psql")
    if not psql:
        pytest.skip("psql not found on PATH; install PostgreSQL client tools to run RLS integration tests")
    for path in [BOOTSTRAP, *MIGRATIONS, RLS_TESTS]:
        result = subprocess.run(
            [psql, url, "-v", "ON_ERROR_STOP=1", "-f", str(path)],
            capture_output=True, text=True, timeout=180,
            cwd=str(ROOT),
        )
        assert result.returncode == 0, (
            f"{path.name} failed (exit {result.returncode}):\n"
            f"stdout:\n{result.stdout[-4000:]}\nstderr:\n{result.stderr[-4000:]}")
    assert "rls_tests.sql completed successfully" in result.stdout
