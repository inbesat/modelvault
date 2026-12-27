"""Local catalogue foundation: schema migrations, manifests, snapshots, outbox.

Phase 1 keeps ModelVault local-first: SQLite is upgraded in numbered,
transactional steps with a pre-upgrade backup, while the existing v1 tables keep
their exact columns and order. Only the standard library is used here so the
Windows installer can package this module beside modelvault.py.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

UUID_GLOB = (
    "[0-9a-f]" * 8 + "-" + "[0-9a-f]" * 4 + "-" + "[0-9a-f]" * 4 + "-"
    + "[0-9a-f]" * 4 + "-" + "[0-9a-f]" * 12
)
HEX = "0123456789abcdef"


# ---------------------------------------------------------------- portable helpers

def path_key(path: str) -> str:
    """Shared Windows-safe path key: compatibility normalization + casefold."""
    return unicodedata.normalize("NFKC", path).casefold()


def canonical_bytes(value) -> bytes:
    """Deterministic UTF-8 JSON bytes used for every manifest/outbox hash."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def canonical_sha256(value) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def parts_digest(parts) -> str:
    """Canonical SHA-256 of a file's ordered parts (message IDs excluded)."""
    rows = [{"idx": int(p["idx"]), "offset": int(p["offset"]),
             "size": int(p["size"]), "sha256": p["sha256"]}
            for p in sorted(parts, key=lambda p: p["idx"])]
    return canonical_sha256(rows)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _uuid_check(col: str) -> str:
    return f"length({col}) = 36 AND {col} GLOB '{UUID_GLOB}'"


def _sha_check(col: str, size: int = 64, nullable: bool = True) -> str:
    core = f"(length({col}) = {size} AND trim({col}, '{HEX}') = '')"
    return f"({col} IS NULL OR {core})" if nullable else core


def _vault_error(message: str) -> Exception:
    try:
        import modelvault
        return modelvault.VaultError(message)
    except Exception:
        return RuntimeError(message)


def _split_sql(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


def _split_parts(size: int, part_size: int) -> list[tuple[int, int]]:
    return [(offset, min(part_size, size - offset)) for offset in range(0, size, part_size)]


# ---------------------------------------------------------------- migration 1 schema

def _foundation_ddl() -> list[str]:
    return [
        """CREATE TABLE IF NOT EXISTS schema_migrations(
  version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS local_identity(
  key TEXT PRIMARY KEY, value TEXT NOT NULL, created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS local_model_shared_map(
  model_id INTEGER PRIMARY KEY REFERENCES models(id) ON DELETE CASCADE,
  shared_model_id TEXT, shared_repository_id TEXT, shared_revision_id TEXT,
  synced_at TEXT, updated_at TEXT NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS archive_snapshots(
  archive_id TEXT PRIMARY KEY,
  model_id INTEGER NOT NULL UNIQUE REFERENCES models(id) ON DELETE CASCADE,
  repo TEXT NOT NULL, commit_id TEXT NOT NULL, license TEXT,
  source_provider TEXT NOT NULL DEFAULT 'huggingface' CHECK(source_provider='huggingface'),
  gated INTEGER CHECK(gated IN (0, 1)),
  created_at TEXT NOT NULL,
  manifest_version INTEGER NOT NULL DEFAULT 2 CHECK(manifest_version IN (1, 2)),
  manifest_sha256 TEXT, inventory_sha256 TEXT,
  file_count INTEGER NOT NULL CHECK(file_count >= 0),
  part_count INTEGER NOT NULL CHECK(part_count >= 0),
  total_bytes INTEGER NOT NULL CHECK(total_bytes >= 0),
  state TEXT NOT NULL CHECK(state IN ('incomplete', 'stored', 'verified', 'damaged')),
  last_verified_at TEXT, recorded_at TEXT,
  CHECK({_uuid_check('archive_id')}),
  CHECK({_sha_check('manifest_sha256')}),
  CHECK({_sha_check('inventory_sha256')}))""",
        f"""CREATE TABLE IF NOT EXISTS archive_snapshot_files(
  archive_id TEXT NOT NULL REFERENCES archive_snapshots(archive_id) ON DELETE CASCADE,
  path TEXT NOT NULL, path_key TEXT NOT NULL,
  size INTEGER NOT NULL CHECK(size >= 0),
  sha256 TEXT, git_sha1 TEXT,
  part_size INTEGER NOT NULL CHECK(part_size > 0),
  part_count INTEGER NOT NULL CHECK(part_count >= 0),
  parts_sha256 TEXT,
  PRIMARY KEY(archive_id, path), UNIQUE(archive_id, path_key),
  CHECK(sha256 IS NOT NULL OR git_sha1 IS NOT NULL),
  CHECK({_sha_check('sha256')}),
  CHECK({_sha_check('git_sha1', size=40)}),
  CHECK({_sha_check('parts_sha256')}))""",
        f"""CREATE TABLE IF NOT EXISTS archive_storage_bindings(
  id INTEGER PRIMARY KEY,
  archive_id TEXT NOT NULL REFERENCES archive_snapshots(archive_id) ON DELETE CASCADE,
  binding_revision INTEGER NOT NULL CHECK(binding_revision >= 1),
  storage_kind TEXT NOT NULL DEFAULT 'telegram' CHECK(storage_kind='telegram'),
  channel INTEGER NOT NULL, manifest_message_id INTEGER,
  manifest_sha256 TEXT NOT NULL, supersedes_manifest_sha256 TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(archive_id, binding_revision),
  CHECK(manifest_message_id IS NULL OR manifest_message_id > 0),
  CHECK({_sha_check('manifest_sha256', nullable=False)}),
  CHECK({_sha_check('supersedes_manifest_sha256')}))""",
        f"""CREATE TABLE IF NOT EXISTS verification_runs(
  id TEXT PRIMARY KEY,
  archive_id TEXT NOT NULL REFERENCES archive_snapshots(archive_id) ON DELETE CASCADE,
  device_id TEXT NOT NULL,
  source_kind TEXT NOT NULL DEFAULT 'telegram' CHECK(source_kind='telegram'),
  result TEXT NOT NULL CHECK(result IN ('passed', 'failed', 'error')),
  checked_files INTEGER NOT NULL CHECK(checked_files >= 0),
  checked_parts INTEGER NOT NULL CHECK(checked_parts >= 0),
  checked_bytes INTEGER NOT NULL CHECK(checked_bytes >= 0),
  tool_version TEXT NOT NULL, failure_summary TEXT,
  started_at TEXT NOT NULL, finished_at TEXT, recorded_at TEXT NOT NULL,
  CHECK({_uuid_check('id')}),
  CHECK({_uuid_check('archive_id')}),
  CHECK({_uuid_check('device_id')}),
  CHECK(failure_summary IS NULL OR length(failure_summary) <= 500))""",
        f"""CREATE TABLE IF NOT EXISTS sync_outbox(
  id TEXT PRIMARY KEY,
  entity_kind TEXT NOT NULL, entity_id TEXT NOT NULL, operation TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending', 'in_flight', 'done', 'dead')),
  attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
  next_attempt_at TEXT, last_error TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, published_at TEXT,
  CHECK({_uuid_check('id')}),
  CHECK({_sha_check('payload_sha256', nullable=False)}))""",
        """CREATE TRIGGER IF NOT EXISTS verification_runs_no_update
BEFORE UPDATE ON verification_runs
BEGIN SELECT RAISE(ABORT, 'verification_runs is append-only'); END""",
        """CREATE TRIGGER IF NOT EXISTS verification_runs_no_delete
BEFORE DELETE ON verification_runs
BEGIN SELECT RAISE(ABORT, 'verification_runs is append-only'); END""",
        "CREATE INDEX IF NOT EXISTS models_repo_channel_status ON models(repo, channel, status)",
        "CREATE INDEX IF NOT EXISTS models_repo ON models(repo)",
        "CREATE INDEX IF NOT EXISTS events_model_id_id ON events(model_id, id)",
        "CREATE INDEX IF NOT EXISTS verification_runs_archive_recorded "
        "ON verification_runs(archive_id, recorded_at DESC)",
        "CREATE INDEX IF NOT EXISTS sync_outbox_pending "
        "ON sync_outbox(state, next_attempt_at, created_at)",
        "CREATE INDEX IF NOT EXISTS sync_outbox_entity ON sync_outbox(entity_kind, entity_id)",
    ]


def _migrate_1(db: sqlite3.Connection, baseline_schema: str) -> None:
    # Fresh databases start from the v1 baseline inside this transaction; an old
    # v1 database simply sees the IF NOT EXISTS statements as no-ops.
    for statement in _split_sql(baseline_schema):
        db.execute(statement)

    # The only existing-table rebuild: keep the exact nine models columns/order
    # but drop UNIQUE(repo, commit_id, channel) so immutable snapshots can coexist.
    db.execute("DROP TABLE IF EXISTS models_new")
    db.execute("""CREATE TABLE models_new(
  id INTEGER PRIMARY KEY, repo TEXT NOT NULL, commit_id TEXT NOT NULL,
  license TEXT, channel INTEGER NOT NULL, created TEXT NOT NULL,
  status TEXT NOT NULL, verified_at TEXT, manifest_message INTEGER)""")
    db.execute("INSERT INTO models_new(id, repo, commit_id, license, channel, created, "
               "status, verified_at, manifest_message) "
               "SELECT id, repo, commit_id, license, channel, created, status, verified_at, "
               "manifest_message FROM models")
    db.execute("DROP TABLE models")
    db.execute("ALTER TABLE models_new RENAME TO models")

    for statement in _foundation_ddl():
        db.execute(statement)

    states = {"incomplete", "stored", "verified", "damaged"}
    now = _now()
    db.execute("INSERT OR IGNORE INTO local_identity(key, value, created_at) VALUES('device_id', ?, ?)",
               (str(uuid.uuid4()), now))

    for m in db.execute("SELECT * FROM models ORDER BY id").fetchall():
        state = m["status"]
        if state not in states:
            raise ValueError(f"unsupported legacy model status: {state!r}")
        archive_id = str(uuid.uuid4())
        files = []
        for f in db.execute("SELECT * FROM files WHERE model_id=? ORDER BY id", (m["id"],)).fetchall():
            stored = db.execute("SELECT * FROM parts WHERE file_id=? ORDER BY idx",
                                (f["id"],)).fetchall()
            complete = len(stored) == len(_split_parts(f["size"], f["part_size"]))
            files.append((f, stored, complete))
        part_count = sum(len(stored) for _, stored, _ in files)
        total_bytes = sum(f["size"] for f, _, _ in files)
        db.execute(
            "INSERT INTO archive_snapshots(archive_id, model_id, repo, commit_id, license, "
            "source_provider, gated, created_at, manifest_version, manifest_sha256, "
            "inventory_sha256, file_count, part_count, total_bytes, state, last_verified_at, "
            "recorded_at) VALUES(?,?,?,?,?,'huggingface',NULL,?,1,NULL,NULL,?,?,?,?,?,?)",
            (archive_id, m["id"], m["repo"], m["commit_id"], m["license"], m["created"],
             len(files), part_count, total_bytes, state,
             m["verified_at"] if state == "verified" else None, m["created"]))
        for f, stored, complete in files:
            db.execute(
                "INSERT INTO archive_snapshot_files(archive_id, path, path_key, size, sha256, "
                "git_sha1, part_size, part_count, parts_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
                (archive_id, f["path"], path_key(f["path"]), f["size"], f["sha256"],
                 f["git_sha1"], f["part_size"], len(stored),
                 parts_digest(stored) if complete else None))


MIGRATIONS = [(1, "catalogue_foundation", _migrate_1)]


# ---------------------------------------------------------------- migration runner

def _backup_database(db: sqlite3.Connection, db_path: Path, old_version: int) -> None:
    backup_dir = db_path.parent / "backups"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = backup_dir / f"vault-v{old_version}-{stamp}.db"
    temp = target.with_name(target.name + ".tmp")
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = sqlite3.connect(str(temp))
        try:
            db.backup(dest)
        finally:
            dest.close()
        check = sqlite3.connect(str(temp))
        try:
            result = check.execute("PRAGMA quick_check").fetchone()
        finally:
            check.close()
        if not result or result[0] != "ok":
            raise RuntimeError("backup failed quick_check")
        temp.replace(target)
    except Exception as e:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise _vault_error(
            f"Couldn't back up the catalogue before upgrading: {e}. Nothing was changed."
        ) from e


def _apply_migration(db: sqlite3.Connection, version: int, name: str, func,
                     baseline_schema: str) -> None:
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            func(db, baseline_schema)
            db.execute(f"PRAGMA user_version = {int(version)}")
            db.execute("INSERT INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
                       (version, name, _now()))
            db.execute("COMMIT")
        except BaseException as e:
            if db.in_transaction:
                db.execute("ROLLBACK")
            if isinstance(e, Exception):
                raise _vault_error(
                    f"Couldn't upgrade the catalogue to version {version}: {e}"
                ) from e
            raise
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def ensure_schema(db_file, baseline_schema: str | None = None) -> sqlite3.Connection:
    """Open the local catalogue, backing up and upgrading an older database."""
    db_path = Path(db_file)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if baseline_schema is None:
        import modelvault
        baseline_schema = modelvault.SCHEMA

    db = sqlite3.connect(str(db_path), isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise _vault_error(
                "This vault was created by a newer version of ModelVault "
                f"(catalogue version {version}). Update ModelVault before opening it."
            )
        had_tables = bool(db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0])
        if version == 0 and not had_tables:
            # Catalogue metadata is tiny; 1 KB pages keep a fresh vault compact.
            db.execute("PRAGMA page_size = 1024")
        pending = [m for m in MIGRATIONS if m[0] > version]
        if pending and had_tables:
            _backup_database(db, db_path, version)
        for mig_version, name, func in pending:
            _apply_migration(db, mig_version, name, func, baseline_schema)
        db.execute("PRAGMA foreign_keys = ON")
        problems = db.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise _vault_error(
                "The catalogue failed its integrity check after upgrading "
                f"({len(problems)} foreign-key problem(s))."
            )
        db.isolation_level = ""      # restore normal Python-managed transactions
        return db
    except BaseException:
        db.close()
        raise
