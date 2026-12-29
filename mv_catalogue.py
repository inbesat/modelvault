"""Local catalogue foundation: schema migrations, manifests, snapshots, outbox.

Phase 1 keeps ModelVault local-first: SQLite is upgraded in numbered,
transactional steps with a pre-upgrade backup, while the existing v1 tables keep
their exact columns and order. Only the standard library is used here so the
Windows installer can package this module beside modelvault.py.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA_VERSION = 2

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


def _vault_error(message: str, kind: str = "VaultError") -> Exception:
    try:
        import modelvault
        return getattr(modelvault, kind)(message)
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
        write_v1_snapshot(db, m)


def write_v1_snapshot(db, m) -> None:
    """Record what a model from a v1 manifest or an old catalogue holds now, without inventing hashes."""
    files = []
    for f in db.execute("SELECT * FROM files WHERE model_id=? ORDER BY id", (m["id"],)).fetchall():
        stored = db.execute("SELECT * FROM parts WHERE file_id=? ORDER BY idx", (f["id"],)).fetchall()
        complete = len(stored) == len(_split_parts(f["size"], f["part_size"]))
        files.append((f, stored, complete))
    known = snapshot_for_model(db, m["id"])
    archive_id = known["archive_id"] if known is not None else str(uuid.uuid4())
    totals = (len(files), sum(len(stored) for _, stored, _ in files), sum(f["size"] for f, _, _ in files),
              m["status"], m["verified_at"] if m["status"] == "verified" else None)
    if known is not None:
        db.execute("UPDATE archive_snapshots SET file_count=?, part_count=?, total_bytes=?, state=?, "
                   "last_verified_at=? WHERE archive_id=?", (*totals, archive_id))
        db.execute("DELETE FROM archive_snapshot_files WHERE archive_id=?", (archive_id,))
    else:
        db.execute(
            "INSERT INTO archive_snapshots(archive_id, model_id, repo, commit_id, license, "
            "source_provider, gated, created_at, manifest_version, manifest_sha256, "
            "inventory_sha256, file_count, part_count, total_bytes, state, last_verified_at, "
            "recorded_at) VALUES(?,?,?,?,?,'huggingface',NULL,?,1,NULL,NULL,?,?,?,?,?,?)",
            (archive_id, m["id"], m["repo"], m["commit_id"], m["license"], m["created"], *totals, m["created"]))
    for f, stored, complete in files:
        db.execute(
            "INSERT INTO archive_snapshot_files(archive_id, path, path_key, size, sha256, "
            "git_sha1, part_size, part_count, parts_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
            (archive_id, f["path"], path_key(f["path"]), f["size"], f["sha256"],
             f["git_sha1"], f["part_size"], len(stored), parts_digest(stored) if complete else None))


UPSTREAM_STATES = ("available", "changed", "gated", "missing_or_private", "disabled", "rate_limited",
                   "network_error", "unknown")
JOB_STATES = ("queued", "running", "done", "failed", "cancelled", "interrupted", "skipped")
PART_PROBLEMS = ("missing", "wrong_size", "changed")


def _one_of(col: str, values) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _version_2_ddl() -> list[str]:
    return [
        # What a model said about itself at one version. A row is never changed, so a later
        # answer from Hugging Face is kept beside the earlier one.
        f"""CREATE TABLE metadata_snapshots(
  id INTEGER PRIMARY KEY, repo TEXT NOT NULL, commit_id TEXT NOT NULL,
  source TEXT NOT NULL CHECK({_one_of("source", ("huggingface", "archive"))}),
  format INTEGER NOT NULL DEFAULT 1, facts TEXT NOT NULL, card TEXT,
  content_sha256 TEXT NOT NULL, captured_at TEXT NOT NULL,
  UNIQUE(repo, commit_id, source, content_sha256),
  CHECK({_sha_check('content_sha256', nullable=False)}))""",
        f"""CREATE TABLE upstream_checks(
  id INTEGER PRIMARY KEY, repo TEXT NOT NULL, commit_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK({_one_of("state", UPSTREAM_STATES)}),
  latest_commit TEXT, renamed_to TEXT, detail TEXT, checked_at TEXT NOT NULL)""",
        "CREATE INDEX upstream_checks_repo ON upstream_checks(repo, commit_id, id)",
        f"""CREATE TABLE part_problems(
  archive_id TEXT NOT NULL REFERENCES archive_snapshots(archive_id) ON DELETE CASCADE,
  path TEXT NOT NULL, idx INTEGER NOT NULL,
  problem TEXT NOT NULL CHECK({_one_of("problem", PART_PROBLEMS)}),
  found_at TEXT NOT NULL, fixed_at TEXT,
  PRIMARY KEY(archive_id, path, idx, found_at))""",
        # When every part was last looked up in the channel without downloading it.
        f"""CREATE TABLE part_scans(
  id INTEGER PRIMARY KEY,
  archive_id TEXT NOT NULL REFERENCES archive_snapshots(archive_id) ON DELETE CASCADE,
  parts INTEGER NOT NULL, problems INTEGER NOT NULL, scanned_at TEXT NOT NULL)""",
        "CREATE INDEX part_scans_archive ON part_scans(archive_id, id)",
        f"""CREATE TABLE jobs(
  id INTEGER PRIMARY KEY, action TEXT NOT NULL, title TEXT NOT NULL, model_id INTEGER, repo TEXT,
  argv TEXT NOT NULL, same_as TEXT NOT NULL, origin TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued' CHECK({_one_of("state", JOB_STATES)}),
  after_job INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  retry_of INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0, 1)),
  progress TEXT, message TEXT NOT NULL DEFAULT '', log TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT)""",
        "CREATE INDEX jobs_state ON jobs(state, id)",
        # Two of the same can't wait or run at once, even if two pages ask in the same moment.
        "CREATE UNIQUE INDEX jobs_one_of_each ON jobs(same_as) WHERE state IN ('queued', 'running')",
    ]


def metadata_sha256(facts: dict, card: str | None) -> str:
    return canonical_sha256({"facts": facts, "card": card})


def _migrate_2(db: sqlite3.Connection, _baseline_schema: str) -> None:
    for statement in _version_2_ddl():
        db.execute(statement)
    # Unreleased versions kept model details in a table of their own.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='details'").fetchone():
        for row in db.execute("SELECT repo, commit_id, facts, at FROM details").fetchall():
            facts = json.loads(row["facts"])
            db.execute("INSERT INTO metadata_snapshots(repo, commit_id, source, facts, content_sha256, captured_at) "
                       "VALUES(?,?,'huggingface',?,?,?)",
                       (row["repo"], row["commit_id"], json.dumps(facts), metadata_sha256(facts, None), row["at"]))
        db.execute("DROP TABLE details")
    # Keep what earlier checks found. They only knew these four answers.
    known = {"live": "available", "changed": "changed", "gone": "missing_or_private", "unknown": "unknown"}
    for row in db.execute("SELECT m.repo, m.commit_id, e.kind, e.detail, e.at FROM events e "
                          "JOIN models m ON m.id = e.model_id "
                          "WHERE e.kind IN ('live', 'changed', 'gone', 'unknown') ORDER BY e.id").fetchall():
        db.execute("INSERT INTO upstream_checks(repo, commit_id, state, detail, checked_at) VALUES(?,?,?,?,?)",
                   (row["repo"], row["commit_id"], known[row["kind"]], row["detail"], row["at"]))


MIGRATIONS = [(1, "catalogue_foundation", _migrate_1), (2, "details_checks_and_transfers", _migrate_2)]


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
            if db.execute("PRAGMA user_version").fetchone()[0] >= version:
                db.execute("ROLLBACK")      # another ModelVault window upgraded it a moment ago
                return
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


# ---------------------------------------------------------------- manifest validation

MAX_MANIFEST_BYTES = 16 * 1024 * 1024
TOOL_VERSION = "modelvault 1.6.1"      # the same as VERSION in installer/build.py
EMPTY_FILE_SHA256 = hashlib.sha256(b"").hexdigest()
VERIFICATION_FAILURE_SUMMARIES = frozenset({
    "part missing",
    "part hash mismatch",
    "file hash mismatch",
    "archive totals mismatch",
    "connection failed",
    "Telegram request failed",
    "verification could not start",
    "unexpected verification error",
})
_INT64_MIN, _INT64_MAX = -(2 ** 63), 2 ** 63 - 1

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_SHA1_RE = re.compile(r"[0-9a-f]{40}")
_REPO_RE = re.compile(r"[\w.\-]+(?:/[\w.\-]+)?")
_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
_BAD_PATH_CHARS = re.compile(r'[:*?"<>|\\]')
_DEVICE_NAME = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)
_RESERVED_REPOS = {"datasets", "spaces", "collections", "papers", "docs", "blog", "models"}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _int_field(value, what: str, *, minimum=None, maximum=_INT64_MAX) -> int:
    if not _is_int(value):
        raise _vault_error(f"{what} must be a whole number.")
    if minimum is not None and value < minimum:
        raise _vault_error(f"{what} is out of range.")
    if value > maximum:
        raise _vault_error(f"{what} is out of range.")
    return value


def _require_sha256(value, what: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise _vault_error(f"{what} must be 64 lowercase hexadecimal characters.")
    return value


def _require_sha1(value, what: str) -> str:
    if not isinstance(value, str) or not _SHA1_RE.fullmatch(value):
        raise _vault_error(f"{what} must be 40 lowercase hexadecimal characters.")
    return value


def _require_uuid(value, what: str) -> str:
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        raise _vault_error(f"{what} must be a lowercase UUID.")
    try:
        uuid.UUID(value)
    except ValueError:
        raise _vault_error(f"{what} must be a lowercase UUID.") from None
    return value


def repo_key(repo: str) -> str:
    """Frozen shared normalization for repository names: trim + ASCII case-fold."""
    return repo.strip().translate(_ASCII_LOWER)


def validate_repo(repo, what: str = "The repository name") -> str:
    if not isinstance(repo, str) or not 1 <= len(repo) <= 256 or not _REPO_RE.fullmatch(repo):
        raise _vault_error(f"{what} isn't a valid Hugging Face repository name.")
    parts = repo.split("/")
    if any(part in (".", "..") for part in parts) or parts[0] in _RESERVED_REPOS:
        raise _vault_error(f"{what} isn't a valid Hugging Face repository name.")
    return repo


def validate_source_path(path, what: str = "A manifest file path") -> str:
    if not isinstance(path, str) or not path or len(path) > 4096:
        raise _vault_error(f"{what} isn't a safe relative path.")
    if path.startswith("/") or _BAD_PATH_CHARS.search(path) or any(unicodedata.category(c) == "Cc" for c in path):
        raise _vault_error(f"{what} isn't a safe relative path.")
    for segment in path.split("/"):
        if segment in ("", ".", "..") or segment[-1] in ". " or _DEVICE_NAME.fullmatch(segment):
            raise _vault_error(f"{what} isn't a safe relative path.")
    return path


def validate_timestamp(value, what: str = "The timestamp") -> str:
    if not isinstance(value, str) or not _TS_RE.fullmatch(value):
        raise _vault_error(f"{what} isn't an RFC 3339 UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        raise _vault_error(f"{what} isn't an RFC 3339 UTC timestamp.") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise _vault_error(f"{what} isn't an RFC 3339 UTC timestamp.")
    return value


def _exact_keys(value, keys, what: str) -> None:
    if not isinstance(value, dict) or set(value.keys()) != set(keys):
        raise _vault_error(f"{what} has missing or unexpected fields.")


def _part_count(size: int, part_size: int) -> int:
    return 0 if size == 0 else (size + part_size - 1) // part_size


def _validate_source(source) -> dict:
    _exact_keys(source, ("provider", "repo", "revision", "license", "gated"), "The manifest source")
    if source["provider"] != "huggingface":
        raise _vault_error("The manifest source provider must be huggingface.")
    repo = validate_repo(source["repo"])
    revision = _require_sha1(source["revision"], "The manifest revision")
    license_ = source["license"]
    if license_ is not None and not isinstance(license_, str):
        raise _vault_error("The manifest license must be text or null.")
    if not isinstance(source["gated"], bool):
        raise _vault_error("The manifest gated flag must be true or false.")
    return {"provider": "huggingface", "repo": repo, "revision": revision,
            "license": license_, "gated": source["gated"]}


def _validate_part_list(path: str, size: int, part_size: int, parts, *, message_ids: bool) -> list:
    if not isinstance(parts, list):
        raise _vault_error(f"The parts of {path!r} must be a list.")
    expected = _part_count(size, part_size)
    if len(parts) != expected:
        raise _vault_error(f"{path!r} has the wrong number of parts.")
    keys = ("idx", "offset", "size", "sha256", "message_id") if message_ids else \
           ("idx", "offset", "size", "sha256")
    normalized = []
    for i, part in enumerate(parts):
        _exact_keys(part, keys, f"A part of {path!r}")
        idx = _int_field(part["idx"], f"The part number of {path!r}", minimum=0)
        if idx != i:
            raise _vault_error(f"The parts of {path!r} aren't numbered in order.")
        offset = _int_field(part["offset"], f"A part offset of {path!r}", minimum=0)
        length = _int_field(part["size"], f"A part size of {path!r}", minimum=0)
        want_offset = i * part_size
        want_length = min(part_size, size - want_offset)
        if offset != want_offset or length != want_length:
            raise _vault_error(f"The parts of {path!r} don't cover the file exactly.")
        item = {"idx": idx, "offset": offset, "size": length,
                "sha256": _require_sha256(part["sha256"], f"A part hash of {path!r}")}
        if message_ids:
            item["message_id"] = _int_field(part["message_id"], f"A part message id of {path!r}",
                                            minimum=1)
        normalized.append(item)
    return normalized


def _validate_v1_file(file) -> dict:
    _exact_keys(file, ("path", "size", "sha256", "git_sha1", "part_size", "parts"),
                "A manifest file")
    path = validate_source_path(file["path"])
    size = _int_field(file["size"], f"The size of {path!r}", minimum=0)
    sha256 = file["sha256"]
    if sha256 is not None:
        _require_sha256(sha256, f"The SHA-256 of {path!r}")
    git_sha1 = file["git_sha1"]
    if git_sha1 is not None:
        _require_sha1(git_sha1, f"The git hash of {path!r}")
    if sha256 is None and git_sha1 is None:
        raise _vault_error(f"{path!r} has neither a SHA-256 nor a git hash.")
    part_size = _int_field(file["part_size"], f"The part size of {path!r}", minimum=1)
    parts = _validate_part_list(path, size, part_size, file["parts"], message_ids=True)
    return {"path": path, "size": size, "sha256": sha256, "git_sha1": git_sha1,
            "part_size": part_size, "part_count": len(parts),
            "parts_sha256": parts_digest(parts), "parts": parts}


def _validate_v2_file(file) -> dict:
    _exact_keys(file, ("path", "size", "sha256", "git_sha1", "part_size", "part_count",
                       "parts_sha256", "parts"), "A manifest file")
    path = validate_source_path(file["path"])
    size = _int_field(file["size"], f"The size of {path!r}", minimum=0)
    sha256 = _require_sha256(file["sha256"], f"The SHA-256 of {path!r}")
    git_sha1 = file["git_sha1"]
    if git_sha1 is not None:
        _require_sha1(git_sha1, f"The git hash of {path!r}")
    part_size = _int_field(file["part_size"], f"The part size of {path!r}", minimum=1)
    part_count = _int_field(file["part_count"], f"The part count of {path!r}", minimum=0)
    parts_sha256 = _require_sha256(file["parts_sha256"], f"The parts hash of {path!r}")
    parts = _validate_part_list(path, size, part_size, file["parts"], message_ids=False)
    if part_count != len(parts) or part_count != _part_count(size, part_size):
        raise _vault_error(f"The part count of {path!r} doesn't match its size.")
    if parts_digest(parts) != parts_sha256:
        raise _vault_error(f"The parts hash of {path!r} doesn't match its parts.")
    return {"path": path, "size": size, "sha256": sha256, "git_sha1": git_sha1,
            "part_size": part_size, "part_count": part_count,
            "parts_sha256": parts_sha256, "parts": parts}


def _validate_unique_paths(files, *, require_sorted: bool) -> None:
    seen = set()
    paths = []
    for f in files:
        key = path_key(f["path"])
        if key in seen:
            raise _vault_error(f"Two files have the same name on Windows: {f['path']!r}.")
        seen.add(key)
        paths.append(f["path"])
    if require_sorted and paths != sorted(paths):
        raise _vault_error("The manifest files aren't sorted by path.")


def _validate_v1(doc) -> dict:
    _exact_keys(doc, ("modelvault", "repo", "commit", "license", "channel", "created", "files"),
                "The manifest")
    if not _is_int(doc["modelvault"]) or doc["modelvault"] != 1:
        raise _vault_error("That isn't a ModelVault manifest file.")
    repo = validate_repo(doc["repo"])
    revision = _require_sha1(doc["commit"], "The manifest revision")
    license_ = doc["license"]
    if license_ is not None and not isinstance(license_, str):
        raise _vault_error("The manifest license must be text or null.")
    channel = _int_field(doc["channel"], "The manifest channel", minimum=_INT64_MIN)
    created = validate_timestamp(doc["created"], "The manifest created time")
    raw_files = doc["files"]
    if not isinstance(raw_files, list) or not raw_files:
        raise _vault_error("The manifest has no files.")
    files = [_validate_v1_file(f) for f in raw_files]
    _validate_unique_paths(files, require_sorted=False)
    part_count = sum(f["part_count"] for f in files)
    total_bytes = sum(f["size"] for f in files)
    _int_field(total_bytes, "The manifest total size", minimum=0)
    _int_field(part_count, "The manifest part count", minimum=0)
    return {"manifest_version": 1, "archive_id": None, "inventory_sha256": None,
            "manifest_sha256": None, "created_at": created, "repo": repo,
            "revision": revision, "license": license_, "gated": None, "channel": channel,
            "files": files, "file_count": len(files), "part_count": part_count,
            "total_bytes": total_bytes, "storage": None}


def _validate_v2(doc) -> dict:
    required = {"manifest_version", "archive_id", "inventory_sha256", "created_at", "source",
                "files", "storage"}
    if set(doc.keys()) not in (required, required | {"repo"}):
        raise _vault_error("The manifest has missing or unexpected fields.")
    if not _is_int(doc["manifest_version"]) or doc["manifest_version"] != 2:
        raise _vault_error("That isn't a ModelVault manifest file.")
    archive_id = _require_uuid(doc["archive_id"], "The manifest archive id")
    created = validate_timestamp(doc["created_at"], "The manifest created time")
    source = _validate_source(doc["source"])
    raw_files = doc["files"]
    if not isinstance(raw_files, list) or not raw_files:
        raise _vault_error("The manifest has no files.")
    files = [_validate_v2_file(f) for f in raw_files]
    _validate_unique_paths(files, require_sorted=True)
    inventory = _require_sha256(doc["inventory_sha256"], "The manifest inventory hash")
    computed = inventory_sha256_for(archive_id, created, source, files)
    if computed != inventory:
        raise _vault_error("The manifest's inventory hash doesn't match its contents.")
    if "repo" in doc:
        if not isinstance(doc["repo"], str) or doc["repo"] != source["repo"]:
            raise _vault_error("The manifest's repo name doesn't match its source.")
    storage = _validate_storage(doc["storage"], files)
    manifest_sha = canonical_sha256({k: v for k, v in doc.items() if k != "repo"})
    part_count = sum(f["part_count"] for f in files)
    total_bytes = sum(f["size"] for f in files)
    _int_field(total_bytes, "The manifest total size", minimum=0)
    _int_field(part_count, "The manifest part count", minimum=0)
    return {"manifest_version": 2, "archive_id": archive_id, "inventory_sha256": inventory,
            "manifest_sha256": manifest_sha, "created_at": created, "source": source,
            "repo": source["repo"], "revision": source["revision"],
            "license": source["license"], "gated": source["gated"],
            "channel": storage["channel"], "files": files, "file_count": len(files),
            "part_count": part_count, "total_bytes": total_bytes, "storage": storage}


def _validate_storage(storage, files) -> dict:
    _exact_keys(storage, ("kind", "channel", "binding_revision",
                          "supersedes_manifest_sha256", "part_messages"),
                "The manifest storage binding")
    if storage["kind"] != "telegram":
        raise _vault_error("The manifest storage kind must be telegram.")
    channel = _int_field(storage["channel"], "The manifest channel", minimum=_INT64_MIN)
    revision = _int_field(storage["binding_revision"], "The manifest binding revision", minimum=1)
    supersedes = storage["supersedes_manifest_sha256"]
    if revision == 1:
        if supersedes is not None:
            raise _vault_error("A first manifest binding cannot supersede another manifest.")
    else:
        _require_sha256(supersedes, "The superseded manifest hash")
    raw_messages = storage["part_messages"]
    if not isinstance(raw_messages, list):
        raise _vault_error("The manifest part messages must be a list.")
    messages = []
    for item in raw_messages:
        _exact_keys(item, ("path", "idx", "message_id"), "A manifest part message")
        if not isinstance(item["path"], str):
            raise _vault_error("A manifest part message has an invalid path.")
        idx = _int_field(item["idx"], "A manifest part number", minimum=0)
        message_id = _int_field(item["message_id"], "A manifest message id", minimum=1)
        messages.append({"path": item["path"], "idx": idx, "message_id": message_id})
    expected = [(f["path"], i) for f in files for i in range(f["part_count"])]
    got = [(m["path"], m["idx"]) for m in messages]
    if got != expected:
        raise _vault_error("The manifest's part messages don't cover its parts exactly.")
    return {"kind": "telegram", "channel": channel, "binding_revision": revision,
            "supersedes_manifest_sha256": supersedes, "part_messages": messages}


def parse_manifest_bytes(raw: bytes):
    """Parse an untrusted manifest without executing or decoding anything unusual."""
    if not isinstance(raw, (bytes, bytearray)):
        raise _vault_error("That isn't a ModelVault manifest file.")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise _vault_error("That manifest is too large to be a ModelVault manifest.")

    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def no_constants(_value):
        raise ValueError("non-finite number")

    try:
        text = bytes(raw).decode("utf-8")
        parsed = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except (UnicodeDecodeError, ValueError, TypeError) as e:
        raise _vault_error("That isn't a ModelVault manifest file.") from e
    if not isinstance(parsed, dict):
        raise _vault_error("That isn't a ModelVault manifest file.")
    return parsed


def validate_manifest(doc) -> dict:
    """Validate a v1 or v2 manifest and return its normalized fields and hashes."""
    if not isinstance(doc, dict):
        raise _vault_error("That isn't a ModelVault manifest file.")
    if "modelvault" in doc:
        if not _is_int(doc["modelvault"]) or doc["modelvault"] != 1:
            raise _vault_error("That isn't a ModelVault manifest file.")
        return _validate_v1(doc)
    if "manifest_version" in doc:
        if not _is_int(doc["manifest_version"]) or doc["manifest_version"] != 2:
            raise _vault_error("That isn't a ModelVault manifest file.")
        return _validate_v2(doc)
    raise _vault_error("That isn't a ModelVault manifest file.")


validate_manifest_v1 = _validate_v1
validate_manifest_v2 = _validate_v2


# ---------------------------------------------------------------- manifest v2 building

def inventory_sha256_for(archive_id: str, created_at: str, source: dict, files: list) -> str:
    logical = {
        "manifest_version": 2,
        "archive_id": archive_id,
        "created_at": created_at,
        "source": {k: source[k] for k in ("provider", "repo", "revision", "license", "gated")},
        "files": [{k: f[k] for k in ("path", "size", "sha256", "git_sha1", "part_size",
                                     "part_count", "parts_sha256", "parts")} for f in files],
    }
    return canonical_sha256(logical)


def make_v2_file(path, size, sha256, git_sha1, part_size, parts) -> dict:
    """Validate and normalize one v2 file object from DB rows or a manifest."""
    path = validate_source_path(path)
    size = _int_field(size, f"The size of {path!r}", minimum=0)
    sha256 = _require_sha256(sha256, f"The SHA-256 of {path!r}")
    if git_sha1 is not None:
        _require_sha1(git_sha1, f"The git hash of {path!r}")
    part_size = _int_field(part_size, f"The part size of {path!r}", minimum=1)
    raw = []
    try:
        for part in parts:
            raw.append({"idx": part["idx"], "offset": part["offset"],
                        "size": part["size"], "sha256": part["sha256"]})
    except (KeyError, IndexError, TypeError) as e:
        raise _vault_error(f"A part of {path!r} is missing a field.") from e
    try:
        raw.sort(key=lambda p: p["idx"])
    except TypeError as e:
        raise _vault_error(f"The part numbers of {path!r} must be whole numbers.") from e
    normalized_parts = _validate_part_list(path, size, part_size, raw, message_ids=False)
    return {"path": path, "size": size, "sha256": sha256, "git_sha1": git_sha1,
            "part_size": part_size, "part_count": len(normalized_parts),
            "parts_sha256": parts_digest(normalized_parts), "parts": normalized_parts}


def make_storage(channel, binding_revision, supersedes_manifest_sha256, part_messages) -> dict:
    entries = []
    try:
        for message in part_messages:
            entries.append({"path": message["path"], "idx": message["idx"],
                            "message_id": message["message_id"]})
    except (KeyError, IndexError, TypeError) as e:
        raise _vault_error("A part message is missing a field.") from e
    try:
        entries.sort(key=lambda m: (m["path"], m["idx"]))
    except TypeError as e:
        raise _vault_error("The part message paths and numbers must be sortable.") from e
    return {"kind": "telegram", "channel": channel, "binding_revision": binding_revision,
            "supersedes_manifest_sha256": supersedes_manifest_sha256, "part_messages": entries}


def build_v2_manifest(archive_id, created_at, source, files, storage, *, repo_alias: bool = True) -> dict:
    archive_id = _require_uuid(archive_id, "The archive id")
    created_at = validate_timestamp(created_at, "The archive creation time")
    source = _validate_source(source)
    if not isinstance(files, list) or not files:
        raise _vault_error("The manifest has no files.")
    normalized_files = [_validate_v2_file(f) for f in files]
    normalized_files.sort(key=lambda f: f["path"])
    _validate_unique_paths(normalized_files, require_sorted=True)
    storage = _validate_storage(storage, normalized_files)
    inventory = inventory_sha256_for(archive_id, created_at, source, normalized_files)
    doc = {"manifest_version": 2, "archive_id": archive_id, "inventory_sha256": inventory,
           "created_at": created_at, "source": source, "files": normalized_files,
           "storage": storage}
    if repo_alias:
        doc["repo"] = source["repo"]
    return doc


def manifest_sha256_of(doc: dict) -> str:
    """Hash the complete v2 document without the optional top-level repo alias."""
    return canonical_sha256({k: v for k, v in doc.items() if k != "repo"})


# ---------------------------------------------------------------- snapshots and bindings

def snapshot_for_model(db, model_id: int):
    return db.execute("SELECT * FROM archive_snapshots WHERE model_id=?", (model_id,)).fetchone()


def snapshot_by_id(db, archive_id: str):
    return db.execute("SELECT * FROM archive_snapshots WHERE archive_id=?", (archive_id,)).fetchone()


def snapshot_files(db, archive_id: str) -> list:
    rows = db.execute("SELECT * FROM archive_snapshot_files WHERE archive_id=?", (archive_id,)).fetchall()
    return sorted(rows, key=lambda r: r["path"])


def latest_binding(db, archive_id: str):
    return db.execute("SELECT * FROM archive_storage_bindings WHERE archive_id=? "
                      "ORDER BY binding_revision DESC LIMIT 1", (archive_id,)).fetchone()


def next_binding_revision(db, archive_id: str) -> int:
    row = db.execute("SELECT COALESCE(MAX(binding_revision), 0) FROM archive_storage_bindings "
                     "WHERE archive_id=?", (archive_id,)).fetchone()
    return int(row[0]) + 1


def create_draft_snapshot(db, model_id: int, repo: str, commit_id: str, license,
                          gated, files, created_at: str, archive_id: str | None = None) -> str:
    """Insert an incomplete local draft snapshot with its durable archive UUID."""
    archive_id = _require_uuid(archive_id or str(uuid.uuid4()), "The archive id")
    repo = validate_repo(repo)
    commit_id = _require_sha1(commit_id, "The archive revision")
    if license is not None and not isinstance(license, str):
        raise _vault_error("The archive license must be text or null.")
    created_at = validate_timestamp(created_at, "The archive creation time")
    if gated is not None:
        if isinstance(gated, bool):
            gated = 1 if gated else 0
        elif not (_is_int(gated) and gated in (0, 1)):
            raise _vault_error("The archive gated flag is invalid.")
    normalized = []
    planned_parts = 0
    total_bytes = 0
    seen = set()
    try:
        entries = list(files)
    except TypeError:
        raise _vault_error("The archive files are invalid.") from None
    for f in entries:
        path = validate_source_path(f["path"])
        key = path_key(path)
        if key in seen:
            raise _vault_error(f"Two files have the same name on Windows: {path!r}.")
        seen.add(key)
        size = _int_field(f["size"], f"The size of {path!r}", minimum=0)
        part_size = _int_field(f["part_size"], f"The part size of {path!r}", minimum=1)
        sha256 = f["sha256"]
        if sha256 is not None:
            _require_sha256(sha256, f"The SHA-256 of {path!r}")
        git_sha1 = f["git_sha1"]
        if git_sha1 is not None:
            _require_sha1(git_sha1, f"The git hash of {path!r}")
        if sha256 is None and git_sha1 is None:
            raise _vault_error(f"{path!r} has neither a SHA-256 nor a git hash.")
        planned_parts += _part_count(size, part_size)
        total_bytes += size
        normalized.append((path, key, size, sha256, git_sha1, part_size))
    if not normalized:
        raise _vault_error("The archive has no files.")
    _int_field(planned_parts, "The archive part count", minimum=0)
    _int_field(total_bytes, "The archive total size", minimum=0)
    db.execute(
        "INSERT INTO archive_snapshots(archive_id, model_id, repo, commit_id, license, "
        "source_provider, gated, created_at, manifest_version, manifest_sha256, "
        "inventory_sha256, file_count, part_count, total_bytes, state, last_verified_at, "
        "recorded_at) VALUES(?,?,?,?,?,'huggingface',?,?,2,NULL,NULL,?,?,?,'incomplete',NULL,?)",
        (archive_id, model_id, repo, commit_id, license, gated, created_at, len(normalized),
         planned_parts, total_bytes, created_at))
    for path, key, size, sha256, git_sha1, part_size in normalized:
        db.execute(
            "INSERT INTO archive_snapshot_files(archive_id, path, path_key, size, sha256, "
            "git_sha1, part_size, part_count, parts_sha256) VALUES(?,?,?,?,?,?,?,0,NULL)",
            (archive_id, path, key, size, sha256, git_sha1, part_size))
    return archive_id


def seal_snapshot(db, model_id: int) -> dict:
    """Compute all file/part hashes, freeze the inventory, and upgrade drafts to v2."""
    snap = snapshot_for_model(db, model_id)
    if snap is None:
        raise _vault_error("This archive has no catalogue snapshot to seal.")
    if snap["state"] != "incomplete":
        raise _vault_error("That archive is already finished.")
    archive_id = _require_uuid(snap["archive_id"], "The archive id")
    repo = validate_repo(snap["repo"])
    revision = _require_sha1(snap["commit_id"], "The archive revision")
    license_ = snap["license"]
    if license_ is not None and not isinstance(license_, str):
        raise _vault_error("The archive license must be text or null.")
    gated = bool(snap["gated"]) if snap["gated"] is not None else False
    created = validate_timestamp(snap["created_at"], "The archive creation time")
    rows = db.execute("SELECT * FROM files WHERE model_id=?", (model_id,)).fetchall()
    if not rows:
        raise _vault_error("This archive has no files to seal.")
    manifest_files = []
    seen = set()
    for f in sorted(rows, key=lambda r: r["path"]):
        path = validate_source_path(f["path"])
        key = path_key(path)
        if key in seen:
            raise _vault_error(f"Two files have the same name on Windows: {path!r}.")
        seen.add(key)
        if not isinstance(f["size"], int) or f["size"] < 0:
            raise _vault_error(f"The stored size of {path!r} is invalid.")
        if not isinstance(f["part_size"], int) or f["part_size"] <= 0:
            raise _vault_error(f"The stored part size of {path!r} is invalid.")
        if f["sha256"] is None:
            raise _vault_error(f"Can't finish archiving {path!r}: its SHA-256 is not known.")
        parts_rows = db.execute("SELECT * FROM parts WHERE file_id=? ORDER BY idx",
                                (f["id"],)).fetchall()
        if len(parts_rows) != _part_count(f["size"], f["part_size"]):
            raise _vault_error(f"Can't finish archiving: {path!r} is missing parts.")
        raw_parts = []
        try:
            for p in parts_rows:
                raw_parts.append({"idx": p["idx"], "offset": p["offset"], "size": p["size"],
                                  "sha256": p["sha256"], "message_id": p["message_id"]})
        except (KeyError, IndexError, TypeError):
            raise _vault_error(f"Can't finish archiving {path!r}: its parts are incomplete.") from None
        try:
            checked = _validate_part_list(path, f["size"], f["part_size"], raw_parts,
                                          message_ids=True)
        except Exception:
            raise _vault_error(f"Can't finish archiving {path!r}: its parts are incomplete.") from None
        file_doc = make_v2_file(path, f["size"], f["sha256"], f["git_sha1"], f["part_size"], checked)
        manifest_files.append(file_doc)
    source = _validate_source({"provider": "huggingface", "repo": repo, "revision": revision,
                               "license": license_, "gated": gated})
    inventory = inventory_sha256_for(archive_id, created, source, manifest_files)
    db.execute("DELETE FROM archive_snapshot_files WHERE archive_id=?", (archive_id,))
    for f in manifest_files:
        db.execute(
            "INSERT INTO archive_snapshot_files(archive_id, path, path_key, size, sha256, "
            "git_sha1, part_size, part_count, parts_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
            (archive_id, f["path"], path_key(f["path"]), f["size"], f["sha256"],
             f["git_sha1"], f["part_size"], f["part_count"], f["parts_sha256"]))
    part_count = sum(f["part_count"] for f in manifest_files)
    total_bytes = sum(f["size"] for f in manifest_files)
    _int_field(part_count, "The archive part count", minimum=0)
    _int_field(total_bytes, "The archive total size", minimum=0)
    db.execute(
        "UPDATE archive_snapshots SET repo=?, commit_id=?, license=?, gated=?, created_at=?, "
        "manifest_version=2, manifest_sha256=NULL, inventory_sha256=?, file_count=?, "
        "part_count=?, total_bytes=? WHERE archive_id=?",
        (repo, revision, license_, 1 if gated else 0, created, inventory,
         len(manifest_files), part_count, total_bytes, archive_id))
    return {"archive_id": archive_id, "inventory_sha256": inventory, "source": source,
            "files": manifest_files, "created_at": created}


def _snapshot_source(snap) -> dict:
    return _validate_source({
        "provider": snap["source_provider"], "repo": snap["repo"],
        "revision": snap["commit_id"], "license": snap["license"],
        "gated": bool(snap["gated"]) if snap["gated"] is not None else False,
    })


def build_v2_manifest_for_snapshot(db, model_id: int, channel: int, binding_revision: int,
                                   supersedes_manifest_sha256, *, repo_alias: bool = True) -> dict:
    snap = snapshot_for_model(db, model_id)
    if snap is None or snap["manifest_version"] != 2 or snap["inventory_sha256"] is None:
        raise _vault_error("This archive has no sealed v2 snapshot.")
    archive_id = _require_uuid(snap["archive_id"], "The archive id")
    created = validate_timestamp(snap["created_at"], "The archive creation time")
    source = _snapshot_source(snap)
    sf_rows = snapshot_files(db, archive_id)
    if not sf_rows:
        raise _vault_error("This archive snapshot has no files.")
    manifest_files = []
    part_messages = []
    for sf in sf_rows:
        path = validate_source_path(sf["path"])
        f = db.execute("SELECT * FROM files WHERE model_id=? AND path=?",
                       (model_id, path)).fetchone()
        if f is None:
            raise _vault_error(f"The archive is missing {path!r}.")
        if (f["size"] != sf["size"] or f["part_size"] != sf["part_size"]
                or f["sha256"] != sf["sha256"] or f["git_sha1"] != sf["git_sha1"]):
            raise _vault_error("The stored archive doesn't match its sealed snapshot.")
        parts_rows = db.execute("SELECT * FROM parts WHERE file_id=? ORDER BY idx",
                                (f["id"],)).fetchall()
        raw_parts = []
        try:
            for p in parts_rows:
                raw_parts.append({"idx": p["idx"], "offset": p["offset"], "size": p["size"],
                                  "sha256": p["sha256"], "message_id": p["message_id"]})
        except (KeyError, IndexError, TypeError):
            raise _vault_error("The stored archive parts are incomplete.") from None
        try:
            checked = _validate_part_list(path, sf["size"], sf["part_size"], raw_parts,
                                          message_ids=True)
        except Exception:
            raise _vault_error("The stored archive parts don't match its sealed snapshot.") from None
        parts_no_msg = [{k: p[k] for k in ("idx", "offset", "size", "sha256")} for p in checked]
        if parts_digest(parts_no_msg) != sf["parts_sha256"]:
            raise _vault_error("The stored archive parts don't match its sealed snapshot.")
        file_doc = make_v2_file(path, sf["size"], sf["sha256"], sf["git_sha1"],
                                sf["part_size"], parts_no_msg)
        if file_doc["part_count"] != sf["part_count"] or \
                file_doc["parts_sha256"] != sf["parts_sha256"]:
            raise _vault_error("The stored archive parts don't match its sealed snapshot.")
        manifest_files.append(file_doc)
        for p in checked:
            part_messages.append({"path": path, "idx": p["idx"],
                                  "message_id": p["message_id"]})
    storage = make_storage(channel, binding_revision, supersedes_manifest_sha256, part_messages)
    doc = build_v2_manifest(archive_id, created, source, manifest_files, storage,
                            repo_alias=repo_alias)
    if doc["inventory_sha256"] != snap["inventory_sha256"]:
        raise _vault_error("The sealed snapshot's inventory hash doesn't match its files.")
    return doc


def record_binding(db, archive_id: str, channel: int, binding_revision: int,
                   manifest_sha256: str, manifest_message_id, supersedes_manifest_sha256,
                   created_at: str | None = None) -> int:
    archive_id = _require_uuid(archive_id, "The archive id")
    channel = _int_field(channel, "The channel", minimum=_INT64_MIN)
    revision = _int_field(binding_revision, "The binding revision", minimum=1)
    manifest_sha256 = _require_sha256(manifest_sha256, "The manifest hash")
    if manifest_message_id is not None:
        manifest_message_id = _int_field(manifest_message_id, "The manifest message id", minimum=1)
    if revision == 1:
        if supersedes_manifest_sha256 is not None:
            raise _vault_error("The first binding cannot supersede another manifest.")
    else:
        _require_sha256(supersedes_manifest_sha256, "The superseded manifest hash")
    created_at = validate_timestamp(created_at or _now(), "The binding time")
    cur = db.execute(
        "INSERT INTO archive_storage_bindings(archive_id, binding_revision, storage_kind, "
        "channel, manifest_message_id, manifest_sha256, supersedes_manifest_sha256, created_at) "
        "VALUES(?,?,'telegram',?,?,?,?,?)",
        (archive_id, revision, channel, manifest_message_id, manifest_sha256,
         supersedes_manifest_sha256, created_at))
    return cur.lastrowid


def mark_snapshot_stored(db, archive_id: str, manifest_sha256: str, when: str | None = None) -> None:
    archive_id = _require_uuid(archive_id, "The archive id")
    manifest_sha256 = _require_sha256(manifest_sha256, "The manifest hash")
    when = validate_timestamp(when or _now(), "The snapshot time")
    db.execute("UPDATE archive_snapshots SET manifest_version=2, manifest_sha256=?, state='stored', "
               "last_verified_at=NULL, recorded_at=? WHERE archive_id=?",
               (manifest_sha256, when, archive_id))


# ---------------------------------------------------------------- manifest import

def _insert_manifest_rows(db, model_id: int, files: list, message_ids: dict) -> None:
    for f in files:
        cur = db.execute(
            "INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) "
            "VALUES(?,?,?,?,?,?)",
            (model_id, f["path"], f["size"], f["sha256"], f["git_sha1"], f["part_size"]))
        file_id = cur.lastrowid
        for p in f["parts"]:
            message_id = message_ids.get((f["path"], p["idx"]))
            if message_id is None:
                raise _vault_error("The manifest is missing a part message.")
            db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)",
                       (file_id, p["idx"], p["offset"], p["size"], p["sha256"], message_id))


def _insert_snapshot(db, *, model_id: int, archive_id: str, repo: str, commit_id: str,
                     license, gated, created_at: str, manifest_version: int,
                     manifest_sha256, inventory_sha256, state: str, recorded_at: str,
                     files: list) -> None:
    file_count = len(files)
    part_count = sum(f["part_count"] for f in files)
    total_bytes = sum(f["size"] for f in files)
    _int_field(part_count, "The archive part count", minimum=0)
    _int_field(total_bytes, "The archive total size", minimum=0)
    db.execute(
        "INSERT INTO archive_snapshots(archive_id, model_id, repo, commit_id, license, "
        "source_provider, gated, created_at, manifest_version, manifest_sha256, "
        "inventory_sha256, file_count, part_count, total_bytes, state, last_verified_at, "
        "recorded_at) VALUES(?,?,?,?,?,'huggingface',?,?,?,?,?,?,?,?,?,NULL,?)",
        (archive_id, model_id, repo, commit_id, license, gated, created_at, manifest_version,
         manifest_sha256, inventory_sha256, file_count, part_count, total_bytes, state,
         recorded_at))
    for f in files:
        db.execute(
            "INSERT INTO archive_snapshot_files(archive_id, path, path_key, size, sha256, "
            "git_sha1, part_size, part_count, parts_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
            (archive_id, f["path"], path_key(f["path"]), f["size"], f["sha256"],
             f["git_sha1"], f["part_size"], f["part_count"], f["parts_sha256"]))


def was_checked(db, archive_id) -> bool:
    return db.execute("SELECT 1 FROM verification_runs WHERE archive_id=?", (archive_id,)).fetchone() is not None


def model_row(db, info: dict, draft: int | None = None) -> int:
    """A list entry for a manifest. An unfinished one here can be reused: it keeps its number and history."""
    if draft is None:
        return db.execute("INSERT INTO models(repo, commit_id, license, channel, created, status) "
                          "VALUES(?,?,?,?,?,'stored')", (info["repo"], info["revision"], info["license"],
                                                         info["channel"], info["created_at"])).lastrowid
    db.execute("DELETE FROM archive_snapshots WHERE model_id=?", (draft,))
    db.execute("DELETE FROM parts WHERE file_id IN (SELECT id FROM files WHERE model_id=?)", (draft,))
    db.execute("DELETE FROM files WHERE model_id=?", (draft,))
    db.execute("UPDATE models SET license=?, created=?, status='stored', verified_at=NULL WHERE id=?",
               (info["license"], info["created_at"], draft))
    return draft


def import_v1_manifest(db, info: dict) -> int:
    if info.get("manifest_version") != 1:
        raise _vault_error("That isn't a version 1 manifest.")
    repo, revision, license_, channel = info["repo"], info["revision"], info["license"], info["channel"]
    created = info["created_at"]
    if db.execute("SELECT 1 FROM models WHERE repo=? AND commit_id=? AND channel=?",
                  (repo, revision, channel)).fetchone():
        raise _vault_error("That model is already in the catalogue.", "AlreadyThere")
    model_id = model_row(db, info)
    messages = {(f["path"], p["idx"]): p["message_id"]
                for f in info["files"] for p in f["parts"]}
    _insert_manifest_rows(db, model_id, info["files"], messages)
    archive_id = str(uuid.uuid4())
    _insert_snapshot(db, model_id=model_id, archive_id=archive_id, repo=repo,
                     commit_id=revision, license=license_, gated=None, created_at=created,
                     manifest_version=1, manifest_sha256=None, inventory_sha256=None,
                     state="stored", recorded_at=_now(), files=info["files"])
    return model_id


def import_v2_manifest(db, info: dict, model_id: int | None = None) -> int:
    if info.get("manifest_version") != 2:
        raise _vault_error("That isn't a version 2 manifest.")
    archive_id = info["archive_id"]
    manifest_sha = info["manifest_sha256"]
    inventory = info["inventory_sha256"]
    existing = snapshot_by_id(db, archive_id)
    if existing is not None:
        latest = latest_binding(db, archive_id)
        existing_hash = existing["manifest_sha256"]
        if existing_hash is None and latest is not None:
            existing_hash = latest["manifest_sha256"]
        if existing_hash == manifest_sha and existing["inventory_sha256"] == inventory:
            raise _vault_error("That model is already in the catalogue.", "AlreadyThere")
        raise _vault_error("That manifest conflicts with an archive already in the catalogue.")
    repo, revision = info["repo"], info["revision"]
    license_, channel = info["license"], info["channel"]
    created = info["created_at"]
    gated = 1 if info["gated"] else 0
    if model_id is None:
        model_id = model_row(db, info)
    messages = {(m["path"], m["idx"]): m["message_id"]
                for m in info["storage"]["part_messages"]}
    _insert_manifest_rows(db, model_id, info["files"], messages)
    recorded = _now()
    _insert_snapshot(db, model_id=model_id, archive_id=archive_id, repo=repo,
                     commit_id=revision, license=license_, gated=gated, created_at=created,
                     manifest_version=2, manifest_sha256=manifest_sha,
                     inventory_sha256=inventory, state="stored", recorded_at=recorded,
                     files=info["files"])
    record_binding(db, archive_id=archive_id, channel=channel,
                   binding_revision=info["storage"]["binding_revision"],
                   manifest_sha256=manifest_sha, manifest_message_id=None,
                   supersedes_manifest_sha256=info["storage"]["supersedes_manifest_sha256"],
                   created_at=recorded)
    return model_id


def move_binding(db, model_id: int, info: dict, message_id: int) -> None:
    """Point a known archive at the messages in a newer manifest of it, after a repair on another computer."""
    archive_id, storage = info["archive_id"], info["storage"]
    db.executemany(
        "UPDATE parts SET message_id=? WHERE idx=? AND file_id=(SELECT id FROM files WHERE model_id=? AND path=?)",
        [(p["message_id"], p["idx"], model_id, p["path"]) for p in storage["part_messages"]])
    # Both computers may have repaired it. The next repair has to follow the manifest used now.
    db.execute("DELETE FROM archive_storage_bindings WHERE archive_id=? AND binding_revision>=?",
               (archive_id, storage["binding_revision"]))
    stamp = _now()
    record_binding(db, archive_id, storage["channel"], storage["binding_revision"], info["manifest_sha256"],
                   message_id, storage["supersedes_manifest_sha256"], created_at=stamp)
    mark_snapshot_stored(db, archive_id, info["manifest_sha256"], when=stamp)
    db.execute("UPDATE models SET status='stored', verified_at=NULL, manifest_message=? WHERE id=?",
               (message_id, model_id))


# ---------------------------------------------------------------- sync outbox (local only)

def enqueue_outbox(db, *, entity_kind: str, operation: str, entity_id: str,
                   idempotency_key: str, payload: dict) -> bool:
    """Insert one canonical allowlisted payload; repeated keys are no-ops."""
    payload_bytes = canonical_bytes(payload)
    payload_text = payload_bytes.decode("utf-8")
    payload_sha = hashlib.sha256(payload_bytes).hexdigest()
    stamp = _now()
    cur = db.execute(
        "INSERT OR IGNORE INTO sync_outbox(id, entity_kind, entity_id, operation, "
        "idempotency_key, payload, payload_sha256, state, attempts, next_attempt_at, "
        "last_error, created_at, updated_at, published_at) "
        "VALUES(?,?,?,?,?,?,?,'pending',0,NULL,NULL,?,?,NULL)",
        (str(uuid.uuid4()), entity_kind, entity_id, operation, idempotency_key,
         payload_text, payload_sha, stamp, stamp))
    return cur.rowcount > 0


def build_archive_record_payload(db, archive_id: str) -> dict:
    archive_id = _require_uuid(archive_id, "The archive id")
    snap = snapshot_by_id(db, archive_id)
    if snap is None:
        raise _vault_error("This archive has no snapshot.")
    if snap["state"] == "incomplete" or snap["manifest_version"] != 2 \
            or snap["inventory_sha256"] is None:
        raise _vault_error("Only a complete v2 archive can be published.")
    source = _snapshot_source(snap)
    files = snapshot_files(db, archive_id)
    payload = {
        "archive_id": archive_id,
        "source": {
            "provider": "huggingface",
            "repo": source["repo"],
            "repo_key": repo_key(source["repo"]),
            "revision": source["revision"],
            "license": source["license"],
            "gated": source["gated"],
        },
        "manifest_version": 2,
        "created_at": snap["created_at"],
        "inventory_sha256": snap["inventory_sha256"],
        "file_count": snap["file_count"],
        "part_count": snap["part_count"],
        "total_bytes": snap["total_bytes"],
        "files": [
            {
                "path": f["path"],
                "path_key": f["path_key"],
                "size_bytes": f["size"],
                "sha256": f["sha256"],
                "git_sha1": f["git_sha1"],
                "part_size": f["part_size"],
                "part_count": f["part_count"],
                "parts_sha256": f["parts_sha256"],
            }
            for f in files
        ],
    }
    return payload


def validate_archive_record_payload(payload) -> dict:
    _exact_keys(payload, ("archive_id", "source", "manifest_version", "created_at",
                          "inventory_sha256", "file_count", "part_count", "total_bytes",
                          "files"), "The archive record payload")
    _require_uuid(payload["archive_id"], "The payload archive id")
    source = payload["source"]
    _exact_keys(source, ("provider", "repo", "repo_key", "revision", "license", "gated"),
                "The payload source")
    if source["provider"] != "huggingface":
        raise _vault_error("The payload provider must be huggingface.")
    repo = validate_repo(source["repo"])
    if not isinstance(source["repo_key"], str) or source["repo_key"] != repo_key(repo):
        raise _vault_error("The payload repository key is invalid.")
    _require_sha1(source["revision"], "The payload revision")
    if source["license"] is not None and not isinstance(source["license"], str):
        raise _vault_error("The payload license is invalid.")
    if not isinstance(source["gated"], bool):
        raise _vault_error("The payload gated flag is invalid.")
    if not _is_int(payload["manifest_version"]) or payload["manifest_version"] != 2:
        raise _vault_error("The payload manifest version is invalid.")
    validate_timestamp(payload["created_at"], "The payload creation time")
    _require_sha256(payload["inventory_sha256"], "The payload inventory hash")
    file_count = _int_field(payload["file_count"], "The payload file count", minimum=0)
    part_count = _int_field(payload["part_count"], "The payload part count", minimum=0)
    total_bytes = _int_field(payload["total_bytes"], "The payload total size", minimum=0)
    raw_files = payload["files"]
    if not isinstance(raw_files, list) or not raw_files:
        raise _vault_error("The payload has no files.")
    files = []
    seen = set()
    for f in raw_files:
        _exact_keys(f, ("path", "path_key", "size_bytes", "sha256", "git_sha1",
                        "part_size", "part_count", "parts_sha256"), "A payload file")
        path = validate_source_path(f["path"])
        key = path_key(path)
        if key in seen:
            raise _vault_error("The payload lists two files with the same Windows name.")
        seen.add(key)
        if not isinstance(f["path_key"], str) or f["path_key"] != key:
            raise _vault_error("The payload path key is invalid.")
        size = _int_field(f["size_bytes"], f"The payload size of {path!r}", minimum=0)
        _require_sha256(f["sha256"], f"The payload SHA-256 of {path!r}")
        if f["git_sha1"] is not None:
            _require_sha1(f["git_sha1"], f"The payload git hash of {path!r}")
        part_size = _int_field(f["part_size"], f"The payload part size of {path!r}", minimum=1)
        parts = _int_field(f["part_count"], f"The payload part count of {path!r}", minimum=0)
        if parts != _part_count(size, part_size):
            raise _vault_error(f"The payload part count of {path!r} doesn't match its size.")
        _require_sha256(f["parts_sha256"], f"The payload parts hash of {path!r}")
        files.append(f)
    paths = [f["path"] for f in files]
    if paths != sorted(paths):
        raise _vault_error("The payload files aren't sorted by path.")
    if file_count != len(files) or part_count != sum(int(f["part_count"]) for f in files) \
            or total_bytes != sum(int(f["size_bytes"]) for f in files):
        raise _vault_error("The payload totals don't match its files.")
    return payload


def safe_enqueue_archive_record(db, archive_id: str) -> bool:
    """Queue one archive.record row; an unsafe/failed payload never blocks local work."""
    try:
        payload = build_archive_record_payload(db, archive_id)
        validate_archive_record_payload(payload)
        return enqueue_outbox(db, entity_kind="archive", operation="record",
                              entity_id=archive_id,
                              idempotency_key=f"archive.record:{archive_id}", payload=payload)
    except Exception:
        return False


# ---------------------------------------------------------------- verification runs and repair

def _validate_tool_version(value, what: str = "The tool version") -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 80 \
            or any(ord(c) < 32 for c in value):
        raise _vault_error(f"{what} is invalid.")
    return value


def local_device_id(db) -> str:
    row = db.execute("SELECT value FROM local_identity WHERE key='device_id'").fetchone()
    if row is None:
        value = str(uuid.uuid4())
        db.execute("INSERT INTO local_identity(key, value, created_at) VALUES('device_id', ?, ?)",
                   (value, _now()))
        return value
    return _require_uuid(row["value"], "The local device id")


def remember(db, key: str, value: str) -> None:
    """Keep one small fact about this computer, like when it last read the channel."""
    db.execute("INSERT OR REPLACE INTO local_identity(key, value, created_at) VALUES(?,?,?)", (key, value, _now()))


def forget(db, key: str) -> None:
    db.execute("DELETE FROM local_identity WHERE key=?", (key,))


def recall(db, key: str) -> str | None:
    row = db.execute("SELECT value FROM local_identity WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def mark_model_damaged(db, model_id: int) -> str | None:
    """Mark a model/snapshot damaged and clear both verification caches."""
    snap = snapshot_for_model(db, model_id)
    db.execute("UPDATE models SET status='damaged', verified_at=NULL WHERE id=?", (model_id,))
    if snap is None:
        return None
    archive_id = snap["archive_id"]
    db.execute("UPDATE archive_snapshots SET state='damaged', last_verified_at=NULL "
               "WHERE archive_id=?", (archive_id,))
    return archive_id


def note_part_problem(db, archive_id: str, path: str, idx: int, problem: str) -> None:
    """Remember a bad part until it is repaired. Finding it again isn't a second problem."""
    if not db.execute("SELECT 1 FROM part_problems WHERE archive_id=? AND path=? AND idx=? AND fixed_at IS NULL",
                      (archive_id, path, idx)).fetchone():
        db.execute("INSERT OR IGNORE INTO part_problems(archive_id, path, idx, problem, found_at) VALUES(?,?,?,?,?)",
                   (archive_id, path, idx, problem, _now()))


def fix_part_problems(db, archive_id: str) -> None:
    db.execute("UPDATE part_problems SET fixed_at=? WHERE archive_id=? AND fixed_at IS NULL", (_now(), archive_id))


def _check_verification_record_payload(payload) -> dict:
    _exact_keys(payload, ("client_run_id", "archive_id", "source_kind", "result",
                          "checked_files", "checked_parts", "checked_bytes",
                          "tool_version", "failure_summary", "started_at", "finished_at"),
                "The verification record payload")
    _require_uuid(payload["client_run_id"], "The verification run id")
    _require_uuid(payload["archive_id"], "The verification archive id")
    if payload["source_kind"] != "telegram":
        raise _vault_error("The verification source kind must be telegram.")
    result = payload["result"]
    if result not in ("passed", "failed", "error"):
        raise _vault_error("The verification result is invalid.")
    _int_field(payload["checked_files"], "The checked file count", minimum=0)
    _int_field(payload["checked_parts"], "The checked part count", minimum=0)
    _int_field(payload["checked_bytes"], "The checked byte count", minimum=0)
    _validate_tool_version(payload["tool_version"])
    summary = payload["failure_summary"]
    if summary is not None:
        if not isinstance(summary, str) or len(summary) > 500 \
                or summary not in VERIFICATION_FAILURE_SUMMARIES:
            raise _vault_error("The verification failure summary is invalid.")
    if result == "passed" and summary is not None:
        raise _vault_error("A passed verification cannot have a failure summary.")
    validate_timestamp(payload["started_at"], "The verification start time")
    if payload["finished_at"] is not None:
        validate_timestamp(payload["finished_at"], "The verification finish time")
    return payload


def validate_verification_record_payload(payload) -> dict:
    return _check_verification_record_payload(payload)


def build_verification_record_payload(db, run_id: str) -> dict:
    run_id = _require_uuid(run_id, "The verification run id")
    row = db.execute("SELECT * FROM verification_runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise _vault_error("This verification run doesn't exist.")
    return {
        "client_run_id": row["id"],
        "archive_id": row["archive_id"],
        "source_kind": row["source_kind"],
        "result": row["result"],
        "checked_files": row["checked_files"],
        "checked_parts": row["checked_parts"],
        "checked_bytes": row["checked_bytes"],
        "tool_version": row["tool_version"],
        "failure_summary": row["failure_summary"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def safe_enqueue_verification_record(db, run_id: str) -> bool:
    """Queue one verification.record row without endangering the local verify."""
    try:
        payload = build_verification_record_payload(db, run_id)
        validate_verification_record_payload(payload)
        return enqueue_outbox(db, entity_kind="verification", operation="record",
                              entity_id=run_id,
                              idempotency_key=f"verification.record:{run_id}",
                              payload=payload)
    except Exception:
        return False


def record_verification_run(db, *, run_id: str, archive_id: str, result: str,
                            checked_files: int, checked_parts: int, checked_bytes: int,
                            failure_summary, started_at: str, finished_at: str | None,
                            tool_version: str = TOOL_VERSION) -> dict:
    """Append one verification run, update caches/state, and enqueue its outbox row."""
    snap = snapshot_by_id(db, archive_id)
    if snap is None:
        raise _vault_error("This archive has no snapshot.")
    if snap["state"] == "incomplete":
        raise _vault_error("This archive isn't finished, so it can't be verified.")
    payload = {
        "client_run_id": run_id,
        "archive_id": archive_id,
        "source_kind": "telegram",
        "result": result,
        "checked_files": checked_files,
        "checked_parts": checked_parts,
        "checked_bytes": checked_bytes,
        "tool_version": tool_version,
        "failure_summary": failure_summary,
        "started_at": started_at,
        "finished_at": finished_at,
    }
    _check_verification_record_payload(payload)
    if result == "passed":
        if (checked_files, checked_parts, checked_bytes) != (
                snap["file_count"], snap["part_count"], snap["total_bytes"]):
            raise _vault_error("A passed verification must cover the whole archive.")
    else:
        payload["checked_files"] = min(checked_files, snap["file_count"])
        payload["checked_parts"] = min(checked_parts, snap["part_count"])
        payload["checked_bytes"] = min(checked_bytes, snap["total_bytes"])
    recorded = _now()
    with db:
        device_id = local_device_id(db)
        db.execute(
            "INSERT INTO verification_runs(id, archive_id, device_id, source_kind, result, "
            "checked_files, checked_parts, checked_bytes, tool_version, failure_summary, "
            "started_at, finished_at, recorded_at) "
            "VALUES(?,?,?,'telegram',?,?,?,?,?,?,?,?,?)",
            (run_id, archive_id, device_id, result, payload["checked_files"],
             payload["checked_parts"], payload["checked_bytes"], payload["tool_version"],
             payload["failure_summary"], payload["started_at"], payload["finished_at"],
             recorded))
        if result == "passed":
            db.execute("UPDATE archive_snapshots SET state='verified', last_verified_at=? "
                       "WHERE archive_id=?", (recorded, archive_id))
            db.execute("UPDATE models SET status='verified', verified_at=? WHERE id=?",
                       (recorded, snap["model_id"]))
        elif result == "failed":
            db.execute("UPDATE archive_snapshots SET state='damaged', last_verified_at=NULL "
                       "WHERE archive_id=?", (archive_id,))
            db.execute("UPDATE models SET status='damaged', verified_at=NULL WHERE id=?",
                       (snap["model_id"],))
        safe_enqueue_verification_record(db, run_id)
    return payload


def build_repair_record_payload(archive_id: str, parts_replaced: int, *,
                                client_repair_id: str | None = None,
                                recorded_at: str | None = None,
                                tool_version: str = TOOL_VERSION) -> dict:
    return {
        "client_repair_id": client_repair_id or str(uuid.uuid4()),
        "archive_id": archive_id,
        "parts_replaced": parts_replaced,
        "tool_version": tool_version,
        "recorded_at": recorded_at or _now(),
    }


def _check_repair_record_payload(payload) -> dict:
    _exact_keys(payload, ("client_repair_id", "archive_id", "parts_replaced",
                          "tool_version", "recorded_at"), "The repair record payload")
    _require_uuid(payload["client_repair_id"], "The repair id")
    _require_uuid(payload["archive_id"], "The repair archive id")
    _int_field(payload["parts_replaced"], "The repaired part count", minimum=1)
    _validate_tool_version(payload["tool_version"])
    validate_timestamp(payload["recorded_at"], "The repair time")
    return payload


def validate_repair_record_payload(payload) -> dict:
    return _check_repair_record_payload(payload)


def safe_enqueue_repair_record(db, archive_id: str, parts_replaced: int, *,
                               client_repair_id: str | None = None,
                               recorded_at: str | None = None) -> bool:
    """Queue one repair.record row without endangering the local repair."""
    try:
        payload = build_repair_record_payload(
            archive_id, parts_replaced, client_repair_id=client_repair_id,
            recorded_at=recorded_at)
        validate_repair_record_payload(payload)
        return enqueue_outbox(db, entity_kind="repair", operation="record",
                              entity_id=payload["client_repair_id"],
                              idempotency_key=f"repair.record:{payload['client_repair_id']}",
                              payload=payload)
    except Exception:
        return False
