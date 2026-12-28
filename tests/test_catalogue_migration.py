"""Phase 1 local SQLite migration runner and catalogue foundation schema."""
import re
import sqlite3
import uuid

import pytest

import modelvault as mv
import mv_catalogue as mc

EMPTY_PARTS = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
TS1 = "2026-12-01T00:00:00+00:00"
TS2 = "2026-12-02T00:00:00+00:00"
TS3 = "2026-12-03T00:00:00+00:00"
TS4 = "2026-12-04T00:00:00+00:00"


def dump_baseline(db):
    queries = {
        "models": "SELECT * FROM models ORDER BY id",
        "files": "SELECT * FROM files ORDER BY id",
        "parts": "SELECT * FROM parts ORDER BY file_id, idx",
        "events": "SELECT * FROM events ORDER BY id",
        "copies": "SELECT * FROM copies ORDER BY id",
        "marks": "SELECT * FROM marks ORDER BY repo",
    }
    return {name: [dict(r) for r in db.execute(sql)] for name, sql in queries.items()}


def build_v1(path):
    """A synthetic v1 database with all tables and every legacy archive state."""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(mv.SCHEMA)

    db.execute("INSERT INTO models VALUES(?,?,?,?,?,?,?,?,?)",
               (1, "owner/complete", "a" * 40, "mit", -1001, TS1, "stored", None, 900))
    # complete LFS file + complete non-LFS file without sha256 + empty file
    db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)",
               (10, 1, "weights.gguf", 10, "1" * 64, None, 4))
    for idx, offset, size, sha, mid in [
            (0, 0, 4, "2" * 64, 101), (1, 4, 4, "3" * 64, 102), (2, 8, 2, "4" * 64, 103)]:
        db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (10, idx, offset, size, sha, mid))
    db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)",
               (11, 1, "Caf\u00e9.TXT", 5, None, "d" * 40, 4))
    db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (11, 0, 0, 4, "5" * 64, 104))
    db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (11, 1, 4, 1, "6" * 64, 105))
    db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)",
               (12, 1, "empty.txt", 0, None, "e" * 40, 4))

    db.execute("INSERT INTO models VALUES(?,?,?,?,?,?,?,?,?)",
               (4, "owner/verified", "b" * 40, None, -1001, TS2, "verified", TS2, 901))
    db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)",
               (20, 4, "tiny.bin", 3, "7" * 64, None, 3))
    db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (20, 0, 0, 3, "8" * 64, 106))
    db.execute("INSERT INTO events VALUES(?,?,?,?,?)", (1, 4, TS2, "archived", ""))
    db.execute("INSERT INTO events VALUES(?,?,?,?,?)", (2, 4, TS2, "verified", ""))

    db.execute("INSERT INTO models VALUES(?,?,?,?,?,?,?,?,?)",
               (7, "owner/damaged", "c" * 40, "apache-2.0", -1001, TS3, "damaged", TS3, 902))
    db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)",
               (30, 7, "x.bin", 2, None, "f" * 40, 2))
    db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (30, 0, 0, 2, "9" * 64, 107))
    db.execute("INSERT INTO events VALUES(?,?,?,?,?)", (3, 7, TS3, "archived", ""))
    db.execute("INSERT INTO events VALUES(?,?,?,?,?)", (4, 7, TS3, "damaged", "found while verifying"))

    db.execute("INSERT INTO models VALUES(?,?,?,?,?,?,?,?,?)",
               (9, "owner/draft", "d" * 40, None, -1001, TS4, "incomplete", None, None))
    db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)",
               (40, 9, "part.bin", 10, None, "a" * 40, 4))
    db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (40, 0, 0, 4, "b" * 64, 108))

    db.execute("INSERT INTO events VALUES(?,?,?,?,?)", (5, 1, TS1, "archived", ""))
    db.execute("INSERT INTO copies VALUES(?,?,?,?,?,?,?)",
               (1, 1, "drive", "D:\\Models\\backup", "a" * 40, "ready", TS1))
    db.execute("INSERT INTO marks VALUES(?,?)", ("owner/complete", TS1))
    db.commit()
    before = dump_baseline(db)
    db.close()
    return before


def schema_signature(db):
    rows = db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    return [(r["type"], r["name"], r["tbl_name"], r["sql"]) for r in rows]


def test_path_key_and_canonical_helpers():
    assert mc.path_key("Caf\u00e9.TXT") == "caf\u00e9.txt"
    assert mc.path_key("\uff21/File.GGUF") == "a/file.gguf"      # NFKC + casefold
    assert mc.canonical_sha256([]) == EMPTY_PARTS
    assert mc.parts_digest([]) == EMPTY_PARTS
    parts = [{"idx": 1, "offset": 4, "size": 1, "sha256": "b" * 64},
             {"idx": 0, "offset": 0, "size": 4, "sha256": "a" * 64}]
    expected = [{"idx": 0, "offset": 0, "size": 4, "sha256": "a" * 64},
                {"idx": 1, "offset": 4, "size": 1, "sha256": "b" * 64}]
    assert mc.parts_digest(parts) == mc.canonical_sha256(expected)


def test_fresh_database_gets_foundation_without_backup(vault):
    db = mv.open_db()
    assert db.execute("PRAGMA user_version").fetchone()[0] == mc.SCHEMA_VERSION
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert not (vault.home / "backups").exists()

    tables = {r["name"] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert tables == {
        "models", "files", "parts", "events", "copies", "marks",
        "schema_migrations", "local_identity", "local_model_shared_map",
        "archive_snapshots", "archive_snapshot_files", "archive_storage_bindings",
        "verification_runs", "sync_outbox",
        "metadata_snapshots", "upstream_checks", "part_problems", "part_scans", "jobs",
        "categories", "cards", "model_topics",
    }
    assert "models_new" not in tables
    assert [(r["name"], r["type"], r["notnull"], r["pk"]) for r in db.execute(
        "PRAGMA table_info(models)")] == [
        ("id", "INTEGER", 0, 1), ("repo", "TEXT", 1, 0), ("commit_id", "TEXT", 1, 0),
        ("license", "TEXT", 0, 0), ("channel", "INTEGER", 1, 0), ("created", "TEXT", 1, 0),
        ("status", "TEXT", 1, 0), ("verified_at", "TEXT", 0, 0),
        ("manifest_message", "INTEGER", 0, 0)]
    assert [r["name"] for r in db.execute("PRAGMA table_info(files)")] == [
        "id", "model_id", "path", "size", "sha256", "git_sha1", "part_size"]
    assert [r["name"] for r in db.execute("PRAGMA table_info(parts)")] == [
        "file_id", "idx", "offset", "size", "sha256", "message_id"]

    migration, *_later = db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
    assert (migration["version"], migration["name"]) == (1, "catalogue_foundation")
    assert migration["applied_at"].endswith("+00:00")
    [identity] = db.execute("SELECT * FROM local_identity").fetchall()
    assert identity["key"] == "device_id"
    assert uuid.UUID(identity["value"]).version == 4
    assert identity["created_at"].endswith("+00:00")

    triggers = {r["name"] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"verification_runs_no_update", "verification_runs_no_delete"} <= triggers
    indexes = {r["name"] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
    assert {"models_repo_channel_status", "models_repo", "events_model_id_id",
            "verification_runs_archive_recorded", "sync_outbox_pending",
            "sync_outbox_entity"} <= indexes
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    db.close()


def test_v1_database_upgrade_preserves_rows_and_backfills_snapshots(tmp_path):
    home = tmp_path / "vault-home"
    home.mkdir()
    path = home / "vault.db"
    before = build_v1(path)

    db = mc.ensure_schema(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == mc.SCHEMA_VERSION
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    # Every legacy row survives byte-for-byte, including IDs and gaps.
    assert dump_baseline(db) == before

    backups = list((home / "backups").glob("vault-v0-*.db"))
    assert len(backups) == 1
    assert re.fullmatch(r"vault-v0-\d{8}T\d{6}Z\.db", backups[0].name)
    old = sqlite3.connect(backups[0])
    old.row_factory = sqlite3.Row
    assert old.execute("PRAGMA user_version").fetchone()[0] == 0
    assert old.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    sql = old.execute("SELECT sql FROM sqlite_master WHERE name='models'").fetchone()[0]
    assert "UNIQUE(repo, commit_id, channel)" in sql
    assert dump_baseline(old) == before
    old.close()

    snapshots = {r["model_id"]: dict(r) for r in db.execute("SELECT * FROM archive_snapshots")}
    assert set(snapshots) == {1, 4, 7, 9}
    assert len({s["archive_id"] for s in snapshots.values()}) == 4
    assert all(uuid.UUID(s["archive_id"]).version == 4 for s in snapshots.values())
    expected_counts = {1: (3, 5, 15), 4: (1, 1, 3), 7: (1, 1, 2), 9: (1, 1, 10)}
    for model_id, snap in snapshots.items():
        model = db.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        assert snap["repo"] == model["repo"]
        assert snap["commit_id"] == model["commit_id"]
        assert snap["license"] == model["license"]
        assert snap["source_provider"] == "huggingface"
        assert snap["gated"] is None
        assert snap["created_at"] == model["created"] == snap["recorded_at"]
        assert snap["manifest_version"] == 1
        assert snap["manifest_sha256"] is None
        assert snap["inventory_sha256"] is None
        assert snap["state"] == model["status"]
        assert (snap["file_count"], snap["part_count"], snap["total_bytes"]) == \
            expected_counts[model_id]
        assert snap["last_verified_at"] == (model["verified_at"] if model["status"] == "verified" else None)
    assert snapshots[4]["last_verified_at"] == TS2
    assert snapshots[7]["last_verified_at"] is None      # stale verified_at is not trusted

    files = {(r["archive_id"], r["path"]): dict(r) for r in db.execute(
        "SELECT * FROM archive_snapshot_files")}
    archive1 = snapshots[1]["archive_id"]
    weights = files[(archive1, "weights.gguf")]
    assert weights["path_key"] == "weights.gguf"
    assert weights["sha256"] == "1" * 64 and weights["git_sha1"] is None
    assert weights["part_count"] == 3
    stored_parts = [dict(r) for r in db.execute(
        "SELECT * FROM parts WHERE file_id=10 ORDER BY idx")]
    assert weights["parts_sha256"] == mc.parts_digest(stored_parts)

    cafe = files[(archive1, "Caf\u00e9.TXT")]
    assert cafe["path_key"] == "caf\u00e9.txt"
    assert cafe["sha256"] is None and cafe["git_sha1"] == "d" * 40
    cafe_parts = [dict(r) for r in db.execute("SELECT * FROM parts WHERE file_id=11 ORDER BY idx")]
    assert cafe["parts_sha256"] == mc.parts_digest(cafe_parts)

    empty = files[(archive1, "empty.txt")]
    assert empty["part_count"] == 0 and empty["parts_sha256"] == EMPTY_PARTS

    draft = files[(snapshots[9]["archive_id"], "part.bin")]
    assert draft["part_count"] == 1
    assert draft["parts_sha256"] is None
    assert draft["sha256"] is None and draft["git_sha1"] == "a" * 40

    for table in ("archive_storage_bindings", "verification_runs", "sync_outbox",
                  "local_model_shared_map"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    # The old nine-column positional INSERT still works, and duplicate revision rows
    # are now allowed for separate immutable snapshots.
    with db:
        db.execute("INSERT INTO models VALUES(?,?,?,?,?,?,?,?,?)",
                   (50, "owner/complete", "a" * 40, "mit", -1001, TS1, "stored", None, None))
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 5
    assert db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 6
    assert db.execute("SELECT COUNT(*) FROM parts").fetchone()[0] == 8
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    db.close()


def test_append_only_verification_runs_trigger(tmp_path):
    path = tmp_path / "home" / "vault.db"
    db = mc.ensure_schema(path)
    [identity] = db.execute("SELECT value FROM local_identity WHERE key='device_id'").fetchall()
    # Insert a model row + snapshot to reference, then a verification run.
    with db:
        cur = db.execute("INSERT INTO models(repo, commit_id, license, channel, created, status) "
                         "VALUES('o/m', ?, NULL, -1, ?, 'stored')", ("b" * 40, TS1))
        model_id = cur.lastrowid
        archive_id = str(uuid.uuid4())
        db.execute("INSERT INTO archive_snapshots(archive_id, model_id, repo, commit_id, license, "
                   "created_at, file_count, part_count, total_bytes, state, recorded_at) "
                   "VALUES(?,?,?,?,?,?,0,0,0,'stored',?)",
                   (archive_id, model_id, "o/m", "b" * 40, None, TS1, TS1))
        run_id = str(uuid.uuid4())
        db.execute("INSERT INTO verification_runs(id, archive_id, device_id, result, checked_files, "
                   "checked_parts, checked_bytes, tool_version, started_at, recorded_at) "
                   "VALUES(?,?,?,'passed',0,0,0,'test',?,?)",
                   (run_id, archive_id, identity[0], TS1, TS1))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE verification_runs SET result='failed' WHERE id=?", (run_id,))
    db.rollback()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM verification_runs WHERE id=?", (run_id,))
    db.rollback()
    assert db.execute("SELECT result FROM verification_runs WHERE id=?", (run_id,)).fetchone()[0] == "passed"
    db.close()


def test_fresh_and_upgraded_v1_schemas_match(tmp_path):
    fresh_path = tmp_path / "fresh" / "vault.db"
    old_path = tmp_path / "old" / "vault.db"
    old_path.parent.mkdir()
    old = sqlite3.connect(old_path)
    old.executescript(mv.SCHEMA)
    old.close()

    fresh = mc.ensure_schema(fresh_path)
    upgraded = mc.ensure_schema(old_path)
    assert schema_signature(fresh) == schema_signature(upgraded)
    for db in (fresh, upgraded):
        assert db.execute("PRAGMA user_version").fetchone()[0] == mc.SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    fresh.close()
    upgraded.close()


def test_failed_migration_rolls_back_and_keeps_backup(tmp_path, monkeypatch):
    home = tmp_path / "old-home"
    home.mkdir()
    path = home / "vault.db"
    before = build_v1(path)

    def boom(db, baseline_schema):
        db.execute("CREATE TABLE half_done(x INTEGER)")
        raise RuntimeError("simulated upgrade failure")

    monkeypatch.setattr(mc, "MIGRATIONS", [(1, "boom", boom)])
    with pytest.raises(mv.VaultError, match="simulated upgrade failure"):
        mc.ensure_schema(path)

    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    assert raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='half_done'").fetchone()[0] == 0
    assert raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='schema_migrations'").fetchone()[0] == 0
    raw.row_factory = sqlite3.Row
    assert dump_baseline(raw) == before
    raw.close()
    backups = list((home / "backups").glob("vault-v0-*.db"))
    assert len(backups) == 1
    check = sqlite3.connect(backups[0])
    assert check.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    check.close()


def test_failed_fresh_migration_leaves_no_partial_tables(tmp_path, monkeypatch):
    path = tmp_path / "fresh" / "vault.db"

    def boom(db, baseline_schema):
        for statement in mc._split_sql(baseline_schema):
            db.execute(statement)
        db.execute("CREATE TABLE half_done(x INTEGER)")
        raise RuntimeError("fresh failure")

    monkeypatch.setattr(mc, "MIGRATIONS", [(1, "boom", boom)])
    with pytest.raises(mv.VaultError, match="fresh failure"):
        mc.ensure_schema(path)

    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    assert raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                       "AND name NOT LIKE 'sqlite_%'").fetchone()[0] == 0
    raw.close()
    assert not (path.parent / "backups").exists()


def test_newer_catalogue_version_is_refused_without_changes(tmp_path):
    path = tmp_path / "new" / "vault.db"
    path.parent.mkdir()
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 99")
    raw.close()
    with pytest.raises(mv.VaultError, match="newer version"):
        mc.ensure_schema(path)
    check = sqlite3.connect(path)
    assert check.execute("PRAGMA user_version").fetchone()[0] == 99
    check.close()
    assert not (path.parent / "backups").exists()


def version_1_database(path):
    """What ModelVault 1.3.0 leaves on a computer, plus the unreleased table for model details."""
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    mc._apply_migration(db, 1, "catalogue_foundation", mc._migrate_1, mv.SCHEMA)
    db.execute("INSERT INTO models VALUES(1,'owner/tiny',?,'mit',-1,?,'verified',?,9)", ("a" * 40, TS1, TS2))
    for kind, detail in (("live", ""), ("gone", "it doesn't exist or is private"), ("archived", "")):
        db.execute("INSERT INTO events(model_id, at, kind, detail) VALUES(1,?,?,?)", (TS3, kind, detail))
    db.execute("CREATE TABLE details(repo TEXT, commit_id TEXT, facts TEXT, at TEXT, PRIMARY KEY(repo, commit_id))")
    db.execute("INSERT INTO details VALUES('owner/tiny',?,?,?)", ("a" * 40, '{"architecture": "llama"}', TS4))
    return db


def test_a_database_from_1_3_0_keeps_its_details_and_checks(tmp_path):
    path = tmp_path / "vault.db"
    version_1_database(path).close()
    db = mc.ensure_schema(path)
    [saved] = db.execute("SELECT * FROM metadata_snapshots").fetchall()
    assert (saved["facts"], saved["source"], saved["captured_at"]) == ('{"architecture": "llama"}', "huggingface", TS4)
    assert [r["state"] for r in db.execute("SELECT * FROM upstream_checks ORDER BY id")] == [
        "available", "missing_or_private"]
    assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='details'").fetchone()
    assert len(list((tmp_path / "backups").glob("vault-v1-*.db"))) == 1
    db.close()


def test_two_windows_can_upgrade_the_same_database(tmp_path):
    path = tmp_path / "vault.db"
    late = version_1_database(path)      # this one saw version 1 before the other upgraded it
    mc.ensure_schema(path).close()
    mc._apply_migration(late, 2, "again", mc._migrate_2, mv.SCHEMA)
    assert late.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 2
    late.close()
