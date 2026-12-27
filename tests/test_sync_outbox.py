"""Phase 1 local sync outbox: archive record, allowlist, idempotency, isolation."""
import copy
import json
import sqlite3
from pathlib import Path

import pytest

import modelvault as mv
import mv_catalogue as mc
from catalogue_helpers import (
    EMPTY_PARTS, FIXTURE_DOC, FIXTURE_INVENTORY_SHA, FIXTURE_PARTS_SHA, walk_ints,
    walk_keys, walk_strings,
)


def archive_row(db):
    return [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox WHERE entity_kind='archive' AND operation='record' "
        "ORDER BY id").fetchall()]


def test_enqueue_outbox_is_canonical_allowlisted_and_idempotent(archived):
    db = mv.open_db()
    [row] = archive_row(db)
    payload = json.loads(row["payload"])
    assert row["payload"] == mc.canonical_bytes(payload).decode("utf-8")
    assert row["payload_sha256"] == mc.canonical_sha256(payload)
    assert mc.validate_archive_record_payload(copy.deepcopy(payload)) == payload

    # Re-enqueueing the same idempotency key is a no-op, even with other bytes.
    changed = copy.deepcopy(payload)
    changed["file_count"] = 99
    assert mc.enqueue_outbox(
        db, entity_kind="archive", operation="record", entity_id=payload["archive_id"],
        idempotency_key=f"archive.record:{payload['archive_id']}", payload=changed) is False
    [again] = archive_row(db)
    assert again == row
    # safe_enqueue is also idempotent and leaves the first row untouched.
    assert mc.safe_enqueue_archive_record(db, payload["archive_id"]) is False
    assert archive_row(db) == [row]

    # The schema rejects a second row with the same idempotency key directly.
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO sync_outbox(id, entity_kind, entity_id, operation, idempotency_key, "
            "payload, payload_sha256, state, attempts, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,'pending',0,?,?)",
            ("00000000-0000-4000-8000-000000000001", "archive", payload["archive_id"],
             "record", row["idempotency_key"], row["payload"], row["payload_sha256"],
             row["created_at"], row["updated_at"]))
    db.close()


def valid_archive_payload():
    return {
        "archive_id": FIXTURE_DOC["archive_id"],
        "source": {
            "provider": "huggingface", "repo": "owner/example",
            "repo_key": "owner/example", "revision": "a" * 40,
            "license": "apache-2.0", "gated": False,
        },
        "manifest_version": 2,
        "created_at": FIXTURE_DOC["created_at"],
        "inventory_sha256": FIXTURE_INVENTORY_SHA,
        "file_count": 2, "part_count": 2, "total_bytes": 5,
        "files": [
            {
                "path": "model.gguf", "path_key": "model.gguf", "size_bytes": 5,
                "sha256": FIXTURE_DOC["files"][0]["sha256"], "git_sha1": None,
                "part_size": 4, "part_count": 2, "parts_sha256": FIXTURE_PARTS_SHA,
            },
            {
                "path": "readme.txt", "path_key": "readme.txt", "size_bytes": 0,
                "sha256": mc.EMPTY_FILE_SHA256, "git_sha1": "b" * 40,
                "part_size": 4, "part_count": 0, "parts_sha256": EMPTY_PARTS,
            },
        ],
    }


def test_static_archive_payload_is_valid():
    payload = valid_archive_payload()
    assert mc.validate_archive_record_payload(payload) == payload


def invalid_archive_payloads():
    cases = []

    def add(name, change):
        payload = valid_archive_payload()
        change(payload)
        cases.append(pytest.param(payload, id=name))

    add("extra-top-key", lambda p: p.update(channel=-1001))
    add("missing-files", lambda p: p.pop("files"))
    add("wrong-version", lambda p: p.update(manifest_version=1))
    add("bad-inventory", lambda p: p.update(inventory_sha256="A" * 64))
    add("bad-created", lambda p: p.update(created_at="2026-12-01"))
    add("bad-repo-key", lambda p: p["source"].update(repo_key="owner/other"))
    add("extra-source-key", lambda p: p["source"].update(location="C:/secret"))
    add("gated-int", lambda p: p["source"].update(gated=0))
    add("bad-provider", lambda p: p["source"].update(provider="gitlab"))
    add("file-count", lambda p: p.update(file_count=p["file_count"] + 1))
    add("part-count", lambda p: p.update(part_count=p["part_count"] + 1))
    add("total-bytes", lambda p: p.update(total_bytes=p["total_bytes"] + 1))
    add("extra-file-key", lambda p: p["files"][0].update(message_id=77))
    add("bad-path-key", lambda p: p["files"][0].update(path_key="wrong"))
    add("uppercase-sha", lambda p: p["files"][0].update(sha256="A" * 64))
    add("bad-part-count", lambda p: p["files"][0].update(part_count=99))
    add("bad-parts-sha", lambda p: p["files"][0].update(parts_sha256="0" * 63))
    add("no-files", lambda p: p.update(files=[]))
    add("unsorted-files", lambda p: p["files"].reverse())
    add("windows-collision", lambda p: p["files"].append(
        {**copy.deepcopy(p["files"][0]), "path": p["files"][0]["path"].upper()}))
    return cases


@pytest.mark.parametrize("payload", invalid_archive_payloads())
def test_archive_record_payload_validation_rejects_unsafe_or_inconsistent_payloads(payload):
    with pytest.raises(mv.VaultError) as caught:
        mc.validate_archive_record_payload(payload)
    assert "Traceback" not in str(caught.value)


def test_archive_record_payload_has_no_forbidden_keys_or_private_values(archived):
    db = mv.open_db()
    [row] = archive_row(db)
    payload = json.loads(row["payload"])
    channel = db.execute("SELECT channel FROM models WHERE id=1").fetchone()["channel"]
    message_ids = {r["manifest_message"] for r in db.execute(
        "SELECT manifest_message FROM models WHERE manifest_message IS NOT NULL")}
    message_ids |= {r["message_id"] for r in db.execute(
        "SELECT p.message_id FROM parts p")}
    local_paths = {str(archived.home), str(archived.tmp), str(archived.home / "vault.db")}
    db.close()

    keys = list(walk_keys(payload))
    forbidden = {"channel", "location", "folder", "drive", "path_local", "token",
                 "password", "api_hash", "session", "mirror", "storage", "message_id",
                 "part_messages"}
    assert forbidden.isdisjoint({k.lower() for k in keys})
    assert message_ids.isdisjoint(set(walk_ints(payload)))
    values = list(walk_strings(payload))
    for secret in (str(channel), *local_paths, "C:\\", "hf_", "Bearer "):
        assert all(secret not in value for value in values)
    assert all(not value.endswith(".modelvault.json") for value in values)


def test_archive_succeeds_when_outbox_validation_fails(model, monkeypatch):
    def reject(_payload):
        raise RuntimeError("injected validation failure")

    monkeypatch.setattr(mc, "validate_archive_record_payload", reject)
    assert model.run("owner/tiny", "--yes") == 0
    db = mv.open_db()
    try:
        assert db.execute("SELECT status FROM models WHERE id=1").fetchone()[0] == "stored"
        snap = mc.snapshot_for_model(db, 1)
        assert snap["state"] == "stored" and snap["inventory_sha256"]
        assert snap["manifest_sha256"]
        assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    finally:
        db.close()


def test_v2_import_succeeds_when_outbox_validation_fails(vault, tmp_path, monkeypatch):
    def reject(_payload):
        raise RuntimeError("injected validation failure")

    monkeypatch.setattr(mc, "validate_archive_record_payload", reject)
    path = tmp_path / "fixture.modelvault.json"
    path.write_text(json.dumps(FIXTURE_DOC, indent=1), "utf-8")
    assert vault.run("import", path) == 0
    db = mv.open_db()
    try:
        assert db.execute("SELECT status FROM models WHERE id=1").fetchone()[0] == "stored"
        snap = mc.snapshot_for_model(db, 1)
        assert snap["archive_id"] == FIXTURE_DOC["archive_id"]
        assert snap["state"] == "stored"
        assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    finally:
        db.close()


def test_local_core_has_no_supabase_or_postgrest_dependency():
    root = Path(__file__).resolve().parent.parent
    modules = [root / "modelvault.py", *sorted(root.glob("mv_*.py"))]
    assert modules
    for module in modules:
        text = module.read_text(encoding="utf-8").lower()
        assert "supabase" not in text, module.name
        assert "postgrest" not in text, module.name
