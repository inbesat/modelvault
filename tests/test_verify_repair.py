"""Phase 1 verification runs, repair state/cache, and sanitized outbox records."""
import copy
import json
import uuid

import pytest
from telethon import errors as tg_errors

import modelvault as mv
import mv_catalogue as mc
from catalogue_helpers import (
    add_tg_message, git_sha1, sha256_hex, walk_ints, walk_keys, walk_strings,
)
from conftest import CHANNEL, blob

WEIGHTS = "tiny-Q4_K_M.gguf"
LEGACY_REPO = "legacy/model"
LEGACY_COMMIT = "d" * 40
LEGACY_SMALL_FILE = "small.txt"
LEGACY_WEIGHTS = "weights.gguf"
LEGACY_SMALL_DATA = b"abc"
LEGACY_WEIGHTS_DATA = b"hello"

VERIFICATION_KEYS = {
    "client_run_id", "archive_id", "source_kind", "result", "checked_files",
    "checked_parts", "checked_bytes", "tool_version", "failure_summary",
    "started_at", "finished_at",
}
REPAIR_KEYS = {
    "client_repair_id", "archive_id", "parts_replaced", "tool_version", "recorded_at",
}


def snapshot(db, model_id=1):
    return dict(mc.snapshot_for_model(db, model_id))


def model_state(db, model_id=1):
    model = dict(db.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone())
    return model, snapshot(db, model_id)


def runs(db):
    return [dict(r) for r in db.execute("SELECT * FROM verification_runs ORDER BY rowid")]


def outbox(db, kind=None):
    if kind is None:
        rows = db.execute("SELECT * FROM sync_outbox ORDER BY rowid").fetchall()
    else:
        rows = db.execute("SELECT * FROM sync_outbox WHERE entity_kind=? ORDER BY rowid",
                          (kind,)).fetchall()
    return [dict(r) for r in rows]


def events(db, model_id=1):
    return [(r["kind"], r["detail"]) for r in db.execute(
        "SELECT kind, detail FROM events WHERE model_id=? ORDER BY id", (model_id,))]


def bindings(db, archive_id):
    return [dict(r) for r in db.execute(
        "SELECT * FROM archive_storage_bindings WHERE archive_id=? ORDER BY binding_revision",
        (archive_id,))]


def weight_parts(db):
    return [dict(r) for r in db.execute(
        "SELECT p.* FROM parts p JOIN files f ON f.id=p.file_id "
        "WHERE f.path=? ORDER BY p.idx", (WEIGHTS,))]


def parse_payload(row):
    payload = json.loads(row["payload"])
    assert row["payload"] == mc.canonical_bytes(payload).decode("utf-8")
    assert row["payload_sha256"] == mc.canonical_sha256(payload)
    return payload


def assert_payload_safe(payload, db, home, extra_message_ids=()):
    forbidden = {
        "channel", "location", "folder", "drive", "path_local", "token",
        "password", "api_hash", "session", "mirror", "storage", "message_id",
        "part_messages",
    }
    assert forbidden.isdisjoint({key.lower() for key in walk_keys(payload)})
    channels = {r["channel"] for r in db.execute("SELECT channel FROM models")}
    channels |= {r["channel"] for r in db.execute(
        "SELECT channel FROM archive_storage_bindings")}
    message_ids = {r["message_id"] for r in db.execute("SELECT message_id FROM parts")}
    message_ids |= {r["manifest_message"] for r in db.execute(
        "SELECT manifest_message FROM models WHERE manifest_message IS NOT NULL")}
    message_ids |= {r["manifest_message_id"] for r in db.execute(
        "SELECT manifest_message_id FROM archive_storage_bindings "
        "WHERE manifest_message_id IS NOT NULL")}
    message_ids.update(extra_message_ids)
    assert set(walk_ints(payload)).isdisjoint(channels | message_ids)
    for value in walk_strings(payload):
        assert str(home) not in value
        assert "C:\\" not in value and "/tmp/" not in value
        assert "hf_" not in value and "Bearer " not in value
        assert not value.endswith(".modelvault.json")


def legacy_manifest_doc():
    return {
        "modelvault": 1,
        "repo": LEGACY_REPO,
        "commit": LEGACY_COMMIT,
        "license": "mit",
        "channel": CHANNEL,
        "created": "2026-12-20T00:00:00+00:00",
        "files": [
            {
                "path": LEGACY_SMALL_FILE,
                "size": len(LEGACY_SMALL_DATA),
                "sha256": None,
                "git_sha1": git_sha1(LEGACY_SMALL_DATA),
                "part_size": 4,
                "parts": [{
                    "idx": 0, "offset": 0, "size": len(LEGACY_SMALL_DATA),
                    "sha256": sha256_hex(LEGACY_SMALL_DATA), "message_id": 701,
                }],
            },
            {
                "path": LEGACY_WEIGHTS,
                "size": len(LEGACY_WEIGHTS_DATA),
                "sha256": sha256_hex(LEGACY_WEIGHTS_DATA),
                "git_sha1": None,
                "part_size": 4,
                "parts": [
                    {
                        "idx": 0, "offset": 0, "size": 4,
                        "sha256": sha256_hex(LEGACY_WEIGHTS_DATA[:4]),
                        "message_id": 702,
                    },
                    {
                        "idx": 1, "offset": 4, "size": 1,
                        "sha256": sha256_hex(LEGACY_WEIGHTS_DATA[4:]),
                        "message_id": 703,
                    },
                ],
            },
        ],
    }


@pytest.fixture
def legacy(vault, tmp_path):
    path = tmp_path / "legacy.modelvault.json"
    path.write_text(json.dumps(legacy_manifest_doc(), indent=1), "utf-8")
    add_tg_message(vault.tg, 701, LEGACY_SMALL_FILE, LEGACY_SMALL_DATA)
    add_tg_message(vault.tg, 702, LEGACY_WEIGHTS, LEGACY_WEIGHTS_DATA[:4])
    add_tg_message(vault.tg, 703, LEGACY_WEIGHTS, LEGACY_WEIGHTS_DATA[4:])
    vault.hub.add(LEGACY_REPO,
                  {LEGACY_SMALL_FILE: LEGACY_SMALL_DATA,
                   LEGACY_WEIGHTS: LEGACY_WEIGHTS_DATA},
                  commit=LEGACY_COMMIT, licence="mit")
    assert vault.run("import", path) == 0
    return vault


# ---------------------------------------------------------------- verify: passed/failed/error


def test_verify_pass_records_append_only_run_and_outbox(archived, capsys):
    assert archived.run("verify", 1) == 0
    assert "Verified. All 4 files match the originals from Hugging Face." in \
        capsys.readouterr().out

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified" and model["verified_at"] is not None
        assert snap["state"] == "verified"
        assert snap["last_verified_at"] == model["verified_at"]
        assert (snap["file_count"], snap["part_count"], snap["total_bytes"]) == \
            (4, 6, sum(len(data) for data in archived.files.values()))

        [run] = runs(db)
        assert run["archive_id"] == snap["archive_id"]
        assert run["source_kind"] == "telegram"
        assert run["result"] == "passed"
        assert run["failure_summary"] is None
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == \
            (snap["file_count"], snap["part_count"], snap["total_bytes"])
        assert run["tool_version"] == mc.TOOL_VERSION
        assert run["device_id"] == db.execute(
            "SELECT value FROM local_identity WHERE key='device_id'").fetchone()[0]
        assert run["finished_at"] is not None
        assert run["recorded_at"] == snap["last_verified_at"]

        [vrow] = outbox(db, "verification")
        assert vrow["entity_id"] == run["id"]
        assert vrow["operation"] == "record"
        assert vrow["idempotency_key"] == f"verification.record:{run['id']}"
        assert vrow["state"] == "pending" and vrow["attempts"] == 0
        payload = parse_payload(vrow)
        assert set(payload) == VERIFICATION_KEYS
        assert payload == {
            "client_run_id": run["id"],
            "archive_id": snap["archive_id"],
            "source_kind": "telegram",
            "result": "passed",
            "checked_files": 4,
            "checked_parts": 6,
            "checked_bytes": snap["total_bytes"],
            "tool_version": mc.TOOL_VERSION,
            "failure_summary": None,
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
        }
        assert mc.validate_verification_record_payload(payload) == payload
        assert mc.safe_enqueue_verification_record(db, run["id"]) is False
        assert len(outbox(db, "verification")) == 1
        assert events(db) == [("archived", ""), ("verified", "")]
        assert_payload_safe(payload, db, archived.home, archived.tg.messages.keys())
    finally:
        db.close()


def test_verify_failure_after_pass_clears_cache_and_appends_failed_run(archived, capsys):
    assert archived.run("verify", 1) == 0
    capsys.readouterr()
    db = mv.open_db()
    try:
        model_before, snap_before = model_state(db)
        archive_id = snap_before["archive_id"]
        [rev1] = bindings(db, archive_id)
        bad = weight_parts(db)[1]
        cache = archived.home / "manifests" / f"owner_tiny-{archive_id}.modelvault.json"
        cache_bytes = cache.read_bytes()
    finally:
        db.close()

    archived.tg.corrupt(bad["message_id"])
    assert archived.run("verify", 1) == 1
    err = capsys.readouterr().err
    assert "doesn't match" in err
    assert "python modelvault.py repair 1" in err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        passed, failed = runs(db)
        assert passed["result"] == "passed" and passed["failure_summary"] is None
        assert failed["result"] == "failed"
        assert failed["failure_summary"] == "part hash mismatch"
        assert (failed["checked_files"], failed["checked_parts"], failed["checked_bytes"]) == \
            (3, 3, 15 + mv.PART_SIZE)
        assert (passed["checked_files"], passed["checked_parts"], passed["checked_bytes"]) == \
            (4, 6, snap["total_bytes"])
        assert events(db) == [("archived", ""), ("verified", ""),
                              ("damaged", "found while verifying")]
        assert bindings(db, archive_id) == [rev1]
        assert cache.read_bytes() == cache_bytes
        verification_rows = outbox(db, "verification")
        assert len(verification_rows) == 2
        assert len({r["id"] for r in verification_rows}) == 2
        assert {r["entity_id"] for r in verification_rows} == {passed["id"], failed["id"]}
        failed_payload = parse_payload(verification_rows[1])
        assert failed_payload["client_run_id"] == failed["id"]
        assert failed_payload["result"] == "failed"
        assert failed_payload["failure_summary"] == "part hash mismatch"
        assert (failed_payload["checked_files"], failed_payload["checked_parts"],
                failed_payload["checked_bytes"]) == (3, 3, 15 + mv.PART_SIZE)
        assert mc.validate_verification_record_payload(failed_payload) == failed_payload
        assert len(outbox(db, "archive")) == 1
        assert_payload_safe(failed_payload, db, archived.home, archived.tg.messages.keys())
    finally:
        db.close()


def test_verify_missing_part_records_part_missing_failure(archived, capsys):
    db = mv.open_db()
    try:
        bad = weight_parts(db)[2]
    finally:
        db.close()
    del archived.tg.messages[bad["message_id"]]
    assert archived.run("verify", 1) == 1
    assert "missing" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        [run] = runs(db)
        assert run["result"] == "failed" and run["failure_summary"] == "part missing"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (3, 2, 15)
        assert events(db) == [("archived", ""), ("damaged", "found while verifying")]
        [vrow] = outbox(db, "verification")
        payload = parse_payload(vrow)
        assert payload["result"] == "failed" and payload["failure_summary"] == "part missing"
        assert (payload["checked_files"], payload["checked_parts"], payload["checked_bytes"]) == \
            (3, 2, 15)
        assert_payload_safe(payload, db, archived.home, archived.tg.messages.keys())
    finally:
        db.close()


def test_verify_file_hash_mismatch_with_matching_parts(archived, capsys):
    db = mv.open_db()
    try:
        readme = db.execute("SELECT id FROM files WHERE model_id=1 AND path='README.md'").fetchone()
        with db:
            db.execute("UPDATE files SET sha256=? WHERE id=?", ("0" * 64, readme["id"]))
    finally:
        db.close()

    assert archived.run("verify", 1) == 1
    assert "README.md doesn't match the original" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        [run] = runs(db)
        assert run["result"] == "failed" and run["failure_summary"] == "file hash mismatch"
        # The part was read and verified before the whole-file hash mismatch.
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (1, 1, 7)
        assert events(db) == [("archived", ""), ("damaged", "found while verifying")]
        [vrow] = outbox(db, "verification")
        payload = parse_payload(vrow)
        assert payload["failure_summary"] == "file hash mismatch"
        assert (payload["checked_files"], payload["checked_parts"], payload["checked_bytes"]) == \
            (1, 1, 7)
    finally:
        db.close()


def test_verify_archive_totals_mismatch_fails_with_summary(archived, capsys):
    db = mv.open_db()
    try:
        snap_before = snapshot(db)
        archive_id = snap_before["archive_id"]
        with db:
            db.execute("UPDATE archive_snapshots SET file_count=file_count+1 WHERE archive_id=?",
                       (archive_id,))
    finally:
        db.close()

    assert archived.run("verify", 1) == 1
    assert "totals don't match" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        assert snap["file_count"] == snap_before["file_count"] + 1
        [run] = runs(db)
        assert run["result"] == "failed" and run["failure_summary"] == "archive totals mismatch"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == \
            (4, 6, snap["total_bytes"])
        [vrow] = outbox(db, "verification")
        payload = parse_payload(vrow)
        assert payload["failure_summary"] == "archive totals mismatch"
        assert (payload["checked_files"], payload["checked_parts"], payload["checked_bytes"]) == \
            (4, 6, snap["total_bytes"])
        assert events(db) == [("archived", ""), ("damaged", "found while verifying")]
    finally:
        db.close()


def test_verify_connection_error_records_error_without_damage(archived, capsys):
    archived.tg.cut_downloads = [None, None, 1]
    assert archived.run("verify", 1) == 1
    assert "Connection problem" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert snap["state"] == "stored" and snap["last_verified_at"] is None
        [run] = runs(db)
        assert run["result"] == "error" and run["failure_summary"] == "connection failed"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (3, 2, 15)
        assert events(db) == [("archived", "")]
        [vrow] = outbox(db, "verification")
        payload = parse_payload(vrow)
        assert payload["result"] == "error" and payload["failure_summary"] == "connection failed"
        assert (payload["checked_files"], payload["checked_parts"], payload["checked_bytes"]) == \
            (3, 2, 15)
        assert mc.validate_verification_record_payload(payload) == payload
        assert_payload_safe(payload, db, archived.home, archived.tg.messages.keys())
    finally:
        db.close()


def test_verify_error_preserves_existing_verified_cache(archived, capsys):
    assert archived.run("verify", 1) == 0
    capsys.readouterr()
    db = mv.open_db()
    try:
        model_before, snap_before = model_state(db)
        assert model_before["verified_at"] is not None
    finally:
        db.close()

    archived.tg.cut_downloads = [None, None, 1]
    assert archived.run("verify", 1) == 1
    capsys.readouterr()

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified"
        assert model["verified_at"] == model_before["verified_at"]
        assert snap["state"] == "verified"
        assert snap["last_verified_at"] == snap_before["last_verified_at"]
        assert [r["result"] for r in runs(db)] == ["passed", "error"]
        assert runs(db)[1]["failure_summary"] == "connection failed"
        # No new damaged event; both runs are in the outbox.
        assert events(db) == [("archived", ""), ("verified", "")]
        assert len(outbox(db, "verification")) == 2
        assert [json.loads(r["payload"])["result"] for r in outbox(db, "verification")] == \
            ["passed", "error"]
    finally:
        db.close()


def test_verify_config_error_records_error_run(archived, capsys, monkeypatch):
    def broken_config():
        raise mv.VaultError("Telegram isn't connected yet. Run: python modelvault.py setup")

    monkeypatch.setattr(mv, "load_config", broken_config)
    assert archived.run("verify", 1) == 1
    assert "Telegram isn't connected yet" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert snap["state"] == "stored" and snap["last_verified_at"] is None
        [run] = runs(db)
        assert run["result"] == "error"
        assert run["failure_summary"] == "verification could not start"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (0, 0, 0)
        assert events(db) == [("archived", "")]
        [vrow] = outbox(db, "verification")
        payload = parse_payload(vrow)
        assert payload["result"] == "error"
        assert payload["failure_summary"] == "verification could not start"
    finally:
        db.close()


def test_verify_connect_error_records_error_run(archived, capsys, monkeypatch):
    async def refused(_cfg):
        raise ConnectionError("connection lost while connecting")

    monkeypatch.setattr(mv, "connect", refused)
    assert archived.run("verify", 1) == 1
    assert "Connection problem" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert snap["state"] == "stored"
        [run] = runs(db)
        assert run["result"] == "error" and run["failure_summary"] == "connection failed"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (0, 0, 0)
        [vrow] = outbox(db, "verification")
        assert parse_payload(vrow)["failure_summary"] == "connection failed"
        assert events(db) == [("archived", "")]
    finally:
        db.close()


def test_verify_rpc_error_records_telegram_request_failed(archived, capsys, monkeypatch):
    async def refused(*_args, **_kwargs):
        raise tg_errors.RPCError(None, "bad request", 400)

    monkeypatch.setattr(mv, "get_part_messages", refused)
    assert archived.run("verify", 1) == 1
    assert "Telegram refused that" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert snap["state"] == "stored" and snap["last_verified_at"] is None
        [run] = runs(db)
        assert run["result"] == "error"
        assert run["failure_summary"] == "Telegram request failed"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (0, 0, 0)
        assert events(db) == [("archived", "")]
        [vrow] = outbox(db, "verification")
        assert parse_payload(vrow)["failure_summary"] == "Telegram request failed"
    finally:
        db.close()


@pytest.mark.parametrize(("exc", "summary"), [
    (mv.VaultError("not configured"), "verification could not start"),
    (ConnectionError("lost"), "connection failed"),
    (TimeoutError("slow"), "connection failed"),
    (OSError("disk"), "connection failed"),
    (mv.httpx.ConnectError("no internet"), "connection failed"),
    (tg_errors.RPCError(None, "bad", 400), "Telegram request failed"),
    (RuntimeError("boom"), "unexpected verification error"),
    (ValueError("bad"), "unexpected verification error"),
])
def test_verification_error_summary_categories(exc, summary):
    assert mv.verification_error_summary(exc) == summary
    assert summary in mc.VERIFICATION_FAILURE_SUMMARIES


def test_verify_refuses_incomplete_archive_without_recording_run(model, capsys):
    model.tg.offline_from = 9
    assert model.run("owner/tiny", "--yes") == 1
    capsys.readouterr()
    assert model.run("verify", 1) == 1
    assert "isn't finished" in capsys.readouterr().err

    db = mv.open_db()
    try:
        [row] = db.execute("SELECT status FROM models").fetchall()
        assert row["status"] == "incomplete"
        assert runs(db) == []
        assert outbox(db, "verification") == []
        assert "damaged" not in {kind for kind, _detail in events(db)}
    finally:
        db.close()


def test_verify_refuses_incomplete_snapshot_without_recording_run(archived, capsys):
    db = mv.open_db()
    try:
        snap_before = snapshot(db)
        with db:
            db.execute("UPDATE archive_snapshots SET state='incomplete' WHERE archive_id=?",
                       (snap_before["archive_id"],))
    finally:
        db.close()

    assert archived.run("verify", 1) == 1
    assert "isn't finished" in capsys.readouterr().err

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert snap["state"] == "incomplete"
        assert runs(db) == []
        assert outbox(db, "verification") == []
        assert events(db) == [("archived", "")]
    finally:
        db.close()


def test_record_verification_run_validates_and_clamps_counts(archived):
    db = mv.open_db()
    try:
        snap = snapshot(db)
        archive_id = snap["archive_id"]
        started = "2026-12-27T12:00:00+00:00"
        finished = "2026-12-27T12:00:01+00:00"

        with pytest.raises(mv.VaultError, match="whole archive"):
            mc.record_verification_run(
                db, run_id=str(uuid.uuid4()), archive_id=archive_id, result="passed",
                checked_files=snap["file_count"] - 1, checked_parts=snap["part_count"],
                checked_bytes=snap["total_bytes"], failure_summary=None,
                started_at=started, finished_at=finished)
        with pytest.raises(mv.VaultError):
            mc.record_verification_run(
                db, run_id=str(uuid.uuid4()), archive_id=archive_id, result="failed",
                checked_files=0, checked_parts=0, checked_bytes=0,
                failure_summary="raw C:\\secret part missing",
                started_at=started, finished_at=finished)
        assert runs(db) == [] and outbox(db, "verification") == []
        model, _snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None

        run_id = str(uuid.uuid4())
        payload = mc.record_verification_run(
            db, run_id=run_id, archive_id=archive_id, result="failed",
            checked_files=999, checked_parts=999,
            checked_bytes=snap["total_bytes"] + 1000,
            failure_summary="part missing", started_at=started, finished_at=finished)
        assert (payload["checked_files"], payload["checked_parts"], payload["checked_bytes"]) == \
            (snap["file_count"], snap["part_count"], snap["total_bytes"])
        [run] = runs(db)
        assert run["id"] == run_id and run["result"] == "failed"
        assert run["failure_summary"] == "part missing"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == \
            (snap["file_count"], snap["part_count"], snap["total_bytes"])
        model, snap_after = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap_after["state"] == "damaged" and snap_after["last_verified_at"] is None
        [vrow] = outbox(db, "verification")
        assert parse_payload(vrow) == payload
        assert mc.safe_enqueue_verification_record(db, run_id) is False
    finally:
        db.close()


def test_verify_succeeds_when_outbox_validation_fails(archived, monkeypatch, capsys):
    def reject(_payload):
        raise RuntimeError("injected validation failure")

    monkeypatch.setattr(mc, "validate_verification_record_payload", reject)
    assert archived.run("verify", 1) == 0
    assert "Verified." in capsys.readouterr().out

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified" and snap["state"] == "verified"
        [run] = runs(db)
        assert run["result"] == "passed"
        assert outbox(db, "verification") == []
        assert len(outbox(db, "archive")) == 1
    finally:
        db.close()


def test_failed_verify_still_marks_damaged_when_outbox_validation_fails(
        archived, monkeypatch, capsys):
    db = mv.open_db()
    try:
        bad = weight_parts(db)[1]
    finally:
        db.close()
    archived.tg.corrupt(bad["message_id"])

    def reject(_payload):
        raise RuntimeError("injected validation failure")

    monkeypatch.setattr(mc, "validate_verification_record_payload", reject)
    assert archived.run("verify", 1) == 1
    capsys.readouterr()

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        [run] = runs(db)
        assert run["result"] == "failed" and run["failure_summary"] == "part hash mismatch"
        assert outbox(db, "verification") == []
        assert len(outbox(db, "archive")) == 1
    finally:
        db.close()


def test_verify_tolerates_outbox_storage_failure(archived, monkeypatch, capsys):
    def fail(*_args, **_kwargs):
        raise RuntimeError("injected storage failure")

    monkeypatch.setattr(mc, "enqueue_outbox", fail)
    assert archived.run("verify", 1) == 0
    capsys.readouterr()

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified" and snap["state"] == "verified"
        assert runs(db)[0]["result"] == "passed"
        assert outbox(db, "verification") == []
        assert len(outbox(db, "archive")) == 1
    finally:
        db.close()


def test_pending_and_dead_outbox_rows_do_not_block_verify_or_restore(archived, tmp_path):
    db = mv.open_db()
    try:
        with db:
            db.execute("UPDATE sync_outbox SET state='dead', attempts=3, last_error='HTTP 409' "
                       "WHERE entity_kind='archive'")
    finally:
        db.close()

    assert archived.run("verify", 1) == 0
    db = mv.open_db()
    try:
        rows = outbox(db)
        assert {(r["entity_kind"], r["state"]) for r in rows} == {
            ("archive", "dead"), ("verification", "pending")}
    finally:
        db.close()

    folder = tmp_path / "restore"
    assert archived.run("restore", 1, folder) == 0
    restored_dir = folder / "owner_tiny"
    restored = {p.relative_to(restored_dir).as_posix(): p.read_bytes()
                for p in restored_dir.rglob("*") if p.is_file()}
    assert restored == archived.files

    db = mv.open_db()
    try:
        archive_row = outbox(db, "archive")[0]
        assert (archive_row["state"], archive_row["attempts"], archive_row["published_at"]) == \
            ("dead", 3, None)
        verification_row = outbox(db, "verification")[0]
        assert (verification_row["state"], verification_row["attempts"],
                verification_row["published_at"]) == ("pending", 0, None)
    finally:
        db.close()


# ---------------------------------------------------------------- legacy v1 verify and repair


def test_legacy_v1_verify_uses_git_hash_and_keeps_v1_snapshot(legacy, capsys):
    assert legacy.run("verify", 1) == 0
    assert "Verified. All 2 files match the originals from Hugging Face." in \
        capsys.readouterr().out

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified" and model["verified_at"] is not None
        assert snap["manifest_version"] == 1
        assert snap["inventory_sha256"] is None and snap["manifest_sha256"] is None
        assert snap["state"] == "verified"
        assert snap["last_verified_at"] == model["verified_at"]
        assert bindings(db, snap["archive_id"]) == []
        [run] = runs(db)
        assert run["result"] == "passed" and run["failure_summary"] is None
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (2, 3, 8)
        assert outbox(db, "archive") == []
        [vrow] = outbox(db, "verification")
        payload = parse_payload(vrow)
        assert payload["result"] == "passed"
        assert payload["archive_id"] == snap["archive_id"]
        assert payload["client_run_id"] == run["id"]
        assert (payload["checked_files"], payload["checked_parts"], payload["checked_bytes"]) == \
            (2, 3, 8)
        assert mc.validate_verification_record_payload(payload) == payload
        assert_payload_safe(payload, db, legacy.home, legacy.tg.messages.keys())
    finally:
        db.close()


def test_legacy_v1_verify_failure_keeps_v1_snapshot(legacy, capsys):
    legacy.tg.corrupt(702)
    assert legacy.run("verify", 1) == 1
    capsys.readouterr()

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["manifest_version"] == 1
        assert snap["inventory_sha256"] is None and snap["manifest_sha256"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        assert bindings(db, snap["archive_id"]) == []
        [run] = runs(db)
        assert run["result"] == "failed" and run["failure_summary"] == "part hash mismatch"
        assert (run["checked_files"], run["checked_parts"], run["checked_bytes"]) == (1, 1, 3)
        assert outbox(db, "archive") == []
        [vrow] = outbox(db, "verification")
        assert parse_payload(vrow)["failure_summary"] == "part hash mismatch"
    finally:
        db.close()


def test_legacy_v1_repair_reissues_v1_manifest_without_bindings(legacy, capsys):
    legacy.tg.corrupt(702)
    assert legacy.run("repair", 1, "--yes") == 0
    out = capsys.readouterr().out
    assert "Repaired 1 parts." in out
    assert "python modelvault.py verify 1" in out

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        archive_id = snap["archive_id"]
        assert model["status"] == "stored" and model["verified_at"] is None
        assert model["manifest_message"] is not None
        assert snap["manifest_version"] == 1
        assert snap["inventory_sha256"] is None and snap["manifest_sha256"] is None
        assert snap["state"] == "stored" and snap["last_verified_at"] is None
        assert bindings(db, archive_id) == []
        assert runs(db) == []
        assert outbox(db, "archive") == []
        assert outbox(db, "verification") == []
        [repair_row] = outbox(db, "repair")
        payload = parse_payload(repair_row)
        assert set(payload) == REPAIR_KEYS
        assert payload["archive_id"] == archive_id
        assert payload["parts_replaced"] == 1
        assert payload["tool_version"] == mc.TOOL_VERSION
        assert uuid.UUID(payload["client_repair_id"]).version == 4
        assert mc.validate_repair_record_payload(payload) == payload
        assert repair_row["entity_id"] == payload["client_repair_id"]
        assert repair_row["operation"] == "record"
        assert repair_row["idempotency_key"] == f"repair.record:{payload['client_repair_id']}"
        assert events(db) == [("imported", "from its manifest"),
                              ("damaged", "found while repairing"),
                              ("repaired", "1 parts uploaded again")]
        part_rows = [(r["path"], r["idx"], r["message_id"]) for r in db.execute(
            "SELECT f.path, p.idx, p.message_id FROM parts p JOIN files f ON f.id=p.file_id "
            "ORDER BY f.path, p.idx")]
        assert part_rows[0] == (LEGACY_SMALL_FILE, 0, 701)
        assert part_rows[1][:2] == (LEGACY_WEIGHTS, 0) and part_rows[1][2] not in (702, 703)
        assert part_rows[2] == (LEGACY_WEIGHTS, 1, 703)
        new_part_msg = part_rows[1][2]
        assert legacy.tg.messages[new_part_msg].data == LEGACY_WEIGHTS_DATA[:4]
        assert 702 in legacy.tg.messages      # old damaged part is kept, not deleted
        manifest_message_id = model["manifest_message"]
        cache = legacy.home / "manifests" / "legacy_model-dddddddd.modelvault.json"
        assert [p.name for p in (legacy.home / "manifests").iterdir()] == [cache.name]
        doc = json.loads(cache.read_text("utf-8"))
        assert doc["modelvault"] == 1
        assert doc["repo"] == LEGACY_REPO and doc["commit"] == LEGACY_COMMIT
        assert doc["channel"] == CHANNEL
        by_path = {f["path"]: f for f in doc["files"]}
        assert by_path[LEGACY_SMALL_FILE]["sha256"] is None
        assert by_path[LEGACY_SMALL_FILE]["parts"][0]["message_id"] == 701
        assert by_path[LEGACY_WEIGHTS]["parts"][0]["message_id"] == new_part_msg
        assert by_path[LEGACY_WEIGHTS]["parts"][1]["message_id"] == 703
        posted = [msg for msg in legacy.tg.messages.values() if msg.name == cache.name]
        assert len(posted) == 1
        assert posted[0].id == manifest_message_id
        assert posted[0].data == cache.read_bytes()
        assert_payload_safe(payload, db, legacy.home, legacy.tg.messages.keys())
    finally:
        db.close()

    # The only way back to verified is a fresh full verify.
    assert legacy.run("verify", 1) == 0
    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified" and model["verified_at"] is not None
        assert snap["state"] == "verified" and snap["last_verified_at"] == model["verified_at"]
        assert snap["manifest_version"] == 1
        assert snap["inventory_sha256"] is None and snap["manifest_sha256"] is None
        assert bindings(db, snap["archive_id"]) == []
        assert [r["result"] for r in runs(db)] == ["passed"]
        assert len(outbox(db, "repair")) == 1
        assert len(outbox(db, "verification")) == 1
        assert outbox(db, "archive") == []
    finally:
        db.close()


# ---------------------------------------------------------------- repair


def test_healthy_repair_writes_nothing_and_preserves_verified(archived, capsys):
    assert archived.run("verify", 1) == 0
    capsys.readouterr()
    db = mv.open_db()
    try:
        before_model, before_snap = model_state(db)
        before_runs = runs(db)
        before_bindings = bindings(db, before_snap["archive_id"])
        before_outbox = outbox(db)
        before_events = events(db)
    finally:
        db.close()
    messages_before = {mid: (msg.data, msg.name, msg.caption)
                       for mid, msg in archived.tg.messages.items()}
    assert before_events == [("archived", ""), ("verified", "")]

    assert archived.run("repair", 1, "--yes") == 0
    assert "Nothing needs repairing" in capsys.readouterr().out
    assert {mid: (msg.data, msg.name, msg.caption)
            for mid, msg in archived.tg.messages.items()} == messages_before

    db = mv.open_db()
    try:
        after_model, after_snap = model_state(db)
        assert after_model == before_model and after_snap == before_snap
        assert after_model["status"] == "verified" and after_model["verified_at"] is not None
        assert runs(db) == before_runs
        assert bindings(db, after_snap["archive_id"]) == before_bindings
        assert outbox(db) == before_outbox
        assert events(db) == before_events
    finally:
        db.close()


def test_repair_scan_marks_damaged_before_asking_and_decline_leaves_damaged(
        archived, monkeypatch, capsys):
    assert archived.run("verify", 1) == 0
    capsys.readouterr()
    db = mv.open_db()
    try:
        bad = weight_parts(db)[1]
    finally:
        db.close()
    archived.tg.corrupt(bad["message_id"])
    message_count = len(archived.tg.messages)
    seen = {}

    def decline(prompt):
        seen["prompt"] = prompt
        db = mv.open_db()
        try:
            model, snap = model_state(db)
            seen["state"] = (model["status"], model["verified_at"], snap["state"],
                             snap["last_verified_at"], events(db))
        finally:
            db.close()
        return "n"

    monkeypatch.setattr("builtins.input", decline)
    assert archived.run("repair", 1) == 0
    out = capsys.readouterr().out
    assert "Nothing was uploaded." in out
    assert "bad: tiny-Q4_K_M.gguf, part 2" in out
    assert "Upload 1 parts again" in seen["prompt"]
    assert seen["state"] == (
        "damaged", None, "damaged", None,
        [("archived", ""), ("verified", ""), ("damaged", "found while repairing")])
    assert len(archived.tg.messages) == message_count

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert (model["status"], model["verified_at"], snap["state"],
                snap["last_verified_at"]) == ("damaged", None, "damaged", None)
        assert events(db) == [("archived", ""), ("verified", ""),
                              ("damaged", "found while repairing")]
        assert len(bindings(db, snap["archive_id"])) == 1
        assert [r["result"] for r in runs(db)] == ["passed"]
        assert outbox(db, "repair") == []
        assert len(outbox(db, "archive")) == 1
        assert len(outbox(db, "verification")) == 1
    finally:
        db.close()


def test_repair_replaces_part_reissues_binding_and_enqueues_repair(archived, capsys):
    assert archived.run("verify", 1) == 0
    capsys.readouterr()
    db = mv.open_db()
    try:
        before_model, before_snap = model_state(db)
        archive_id = before_snap["archive_id"]
        [rev1] = bindings(db, archive_id)
        before_parts = weight_parts(db)
        before_runs = runs(db)
        before_archive_outbox = outbox(db, "archive")
        before_verification_outbox = outbox(db, "verification")
    finally:
        db.close()

    bad_part = before_parts[1]
    bad_msg_id = bad_part["message_id"]
    archived.tg.corrupt(bad_msg_id)
    assert archived.run("repair", 1, "--yes") == 0
    out = capsys.readouterr().out
    assert "Repaired 1 parts." in out
    assert "python modelvault.py verify 1" in out

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert model["manifest_message"] != before_model["manifest_message"]
        assert snap["state"] == "stored" and snap["last_verified_at"] is None
        assert snap["manifest_version"] == 2
        assert snap["archive_id"] == archive_id
        assert snap["inventory_sha256"] == before_snap["inventory_sha256"]
        assert snap["manifest_sha256"] != before_snap["manifest_sha256"]

        all_bindings = bindings(db, archive_id)
        assert len(all_bindings) == 2
        b1, b2 = all_bindings
        assert b1 == rev1
        assert b2["binding_revision"] == 2
        assert b2["channel"] == rev1["channel"]
        assert b2["supersedes_manifest_sha256"] == rev1["manifest_sha256"]
        assert b2["manifest_sha256"] != rev1["manifest_sha256"]
        assert b2["manifest_sha256"] == snap["manifest_sha256"]
        assert b2["manifest_message_id"] == model["manifest_message"]

        after_parts = weight_parts(db)
        for before, after in zip(before_parts, after_parts):
            assert after["sha256"] == before["sha256"]
            assert after["offset"] == before["offset"] and after["size"] == before["size"]
            if before["idx"] == bad_part["idx"]:
                assert after["message_id"] not in (bad_msg_id, before["message_id"])
                assert archived.tg.messages[after["message_id"]].data == \
                    archived.files[WEIGHTS][before["offset"]:before["offset"] + before["size"]]
            else:
                assert after["message_id"] == before["message_id"]
        assert bad_msg_id in archived.tg.messages      # old damaged part is kept

        cache = archived.home / "manifests" / f"owner_tiny-{archive_id}.modelvault.json"
        assert [p.name for p in (archived.home / "manifests").iterdir()] == [cache.name]
        cache_bytes = cache.read_bytes()
        doc = json.loads(cache_bytes.decode("utf-8"))
        assert doc["repo"] == "owner/tiny"      # compatibility alias kept
        assert doc["archive_id"] == archive_id
        assert doc["storage"]["binding_revision"] == 2
        assert doc["storage"]["supersedes_manifest_sha256"] == rev1["manifest_sha256"]
        checked = mc.validate_manifest_v2(doc)
        assert checked["manifest_sha256"] == b2["manifest_sha256"]
        messages_for = {(x["path"], x["idx"]): x["message_id"]
                        for x in doc["storage"]["part_messages"]}
        assert messages_for[(WEIGHTS, bad_part["idx"])] == after_parts[bad_part["idx"]]["message_id"]
        for part in before_parts:
            if part["idx"] != bad_part["idx"]:
                assert messages_for[(WEIGHTS, part["idx"])] == part["message_id"]
        posted = [msg for msg in archived.tg.messages.values() if msg.name == cache.name]
        assert len(posted) == 2
        newest = max(posted, key=lambda msg: msg.id)
        assert newest.id == b2["manifest_message_id"]
        assert newest.data == cache_bytes

        assert events(db) == [("archived", ""), ("verified", ""),
                              ("damaged", "found while repairing"),
                              ("repaired", "1 parts uploaded again")]
        assert runs(db) == before_runs
        assert outbox(db, "archive") == before_archive_outbox
        assert outbox(db, "verification") == before_verification_outbox

        [repair_row] = outbox(db, "repair")
        payload = parse_payload(repair_row)
        assert set(payload) == REPAIR_KEYS
        assert payload["archive_id"] == archive_id
        assert payload["parts_replaced"] == 1
        assert payload["tool_version"] == mc.TOOL_VERSION
        assert uuid.UUID(payload["client_repair_id"]).version == 4
        assert mc.validate_repair_record_payload(payload) == payload
        assert repair_row["entity_id"] == payload["client_repair_id"]
        assert repair_row["operation"] == "record"
        assert repair_row["idempotency_key"] == f"repair.record:{payload['client_repair_id']}"
        assert repair_row["state"] == "pending" and repair_row["attempts"] == 0
        assert_payload_safe(payload, db, archived.home, archived.tg.messages.keys())
    finally:
        db.close()

    assert archived.run("verify", 1) == 0
    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified" and model["verified_at"] is not None
        assert snap["state"] == "verified" and snap["last_verified_at"] == model["verified_at"]
        assert snap["manifest_version"] == 2 and snap["manifest_sha256"] == b2["manifest_sha256"]
        assert len(bindings(db, archive_id)) == 2
        assert [r["result"] for r in runs(db)] == ["passed", "passed"]
        assert len(outbox(db, "repair")) == 1
        assert len(outbox(db, "archive")) == 1
        assert len(outbox(db, "verification")) == 2
        assert events(db)[-1] == ("verified", "")
    finally:
        db.close()


def test_repair_multiple_bad_parts_reports_count_in_one_outbox_row(archived, capsys):
    db = mv.open_db()
    try:
        parts = weight_parts(db)
    finally:
        db.close()
    archived.tg.corrupt(parts[1]["message_id"])
    del archived.tg.messages[parts[2]["message_id"]]
    assert archived.run("repair", 1, "--yes") == 0
    assert "Repaired 2 parts." in capsys.readouterr().out

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and snap["state"] == "stored"
        assert len(bindings(db, snap["archive_id"])) == 2
        [repair_row] = outbox(db, "repair")
        payload = parse_payload(repair_row)
        assert payload["parts_replaced"] == 2
        assert mc.validate_repair_record_payload(payload) == payload
        assert events(db)[-1] == ("repaired", "2 parts uploaded again")
    finally:
        db.close()


def test_repair_failure_stays_damaged_without_manifest_or_repair_row(archived, capsys):
    assert archived.run("verify", 1) == 0
    capsys.readouterr()
    db = mv.open_db()
    try:
        before_snap = snapshot(db)
        archive_id = before_snap["archive_id"]
        before_bindings = bindings(db, archive_id)
        before_parts = weight_parts(db)
    finally:
        db.close()

    bad = before_parts[1]
    archived.tg.corrupt(bad["message_id"])
    archived.files[WEIGHTS] = blob(10 * mv.BLOCK + 12345, seed=9)
    message_count = len(archived.tg.messages)
    cache = archived.home / "manifests" / f"owner_tiny-{archive_id}.modelvault.json"
    cache_bytes = cache.read_bytes()

    assert archived.run("repair", 1, "--yes") == 1
    assert "isn't the archived version" in capsys.readouterr().err
    assert len(archived.tg.messages) == message_count

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "damaged" and model["verified_at"] is None
        assert snap["state"] == "damaged" and snap["last_verified_at"] is None
        assert snap["manifest_version"] == 2
        assert snap["manifest_sha256"] == before_snap["manifest_sha256"]
        assert bindings(db, archive_id) == before_bindings
        assert weight_parts(db) == before_parts
        assert cache.read_bytes() == cache_bytes
        assert [p.name for p in (archived.home / "manifests").iterdir()] == [cache.name]
        assert events(db) == [("archived", ""), ("verified", ""),
                              ("damaged", "found while repairing")]
        assert [r["result"] for r in runs(db)] == ["passed"]
        assert outbox(db, "repair") == []
        assert len(outbox(db, "archive")) == 1
        assert len(outbox(db, "verification")) == 1
    finally:
        db.close()


def test_repair_refuses_incomplete_archive_without_side_effects(model, capsys):
    model.tg.offline_from = 9
    assert model.run("owner/tiny", "--yes") == 1
    capsys.readouterr()
    assert model.run("repair", 1) == 1
    assert "same link" in capsys.readouterr().err

    db = mv.open_db()
    try:
        [row] = db.execute("SELECT status FROM models").fetchall()
        assert row["status"] == "incomplete"
        assert db.execute("SELECT COUNT(*) FROM verification_runs").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 0
        kinds = {r["kind"] for r in db.execute("SELECT kind FROM events")}
        assert "damaged" not in kinds and "repaired" not in kinds
    finally:
        db.close()


def test_repair_succeeds_when_outbox_validation_fails(archived, monkeypatch, capsys):
    db = mv.open_db()
    try:
        bad = weight_parts(db)[1]
    finally:
        db.close()
    archived.tg.corrupt(bad["message_id"])

    def reject(_payload):
        raise RuntimeError("injected validation failure")

    monkeypatch.setattr(mc, "validate_repair_record_payload", reject)
    assert archived.run("repair", 1, "--yes") == 0
    capsys.readouterr()

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and model["verified_at"] is None
        assert snap["state"] == "stored" and snap["last_verified_at"] is None
        assert len(bindings(db, snap["archive_id"])) == 2
        assert ("repaired", "1 parts uploaded again") in events(db)
        assert outbox(db, "repair") == []
        assert len(outbox(db, "archive")) == 1
    finally:
        db.close()


def test_repair_tolerates_outbox_storage_failure(archived, monkeypatch, capsys):
    db = mv.open_db()
    try:
        bad = weight_parts(db)[1]
    finally:
        db.close()
    archived.tg.corrupt(bad["message_id"])

    def fail(*_args, **_kwargs):
        raise RuntimeError("injected storage failure")

    monkeypatch.setattr(mc, "enqueue_outbox", fail)
    assert archived.run("repair", 1, "--yes") == 0
    capsys.readouterr()

    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "stored" and snap["state"] == "stored"
        assert len(bindings(db, snap["archive_id"])) == 2
        assert ("repaired", "1 parts uploaded again") in events(db)
        assert outbox(db, "repair") == []
        assert len(outbox(db, "archive")) == 1
    finally:
        db.close()


# ---------------------------------------------------------------- privacy across all payload kinds


def test_all_outbox_payloads_are_allowlisted_and_private(archived, capsys):
    assert archived.run("verify", 1) == 0
    db = mv.open_db()
    try:
        bad = weight_parts(db)[1]
    finally:
        db.close()
    archived.tg.corrupt(bad["message_id"])
    assert archived.run("verify", 1) == 1
    assert archived.run("repair", 1, "--yes") == 0
    archived.tg.cut_downloads = [None, None, 1]
    assert archived.run("verify", 1) == 1
    capsys.readouterr()

    db = mv.open_db()
    try:
        rows = outbox(db)
        by_kind = {}
        for row in rows:
            payload = parse_payload(row)
            by_kind.setdefault(row["entity_kind"], []).append(payload)
            assert_payload_safe(payload, db, archived.home, archived.tg.messages.keys())

        [archive_payload] = by_kind["archive"]
        assert mc.validate_archive_record_payload(copy.deepcopy(archive_payload)) == archive_payload

        verification_payloads = by_kind["verification"]
        assert len(verification_payloads) == 3
        assert {p["result"] for p in verification_payloads} == {"passed", "failed", "error"}
        recorded = {r["id"]: r for r in runs(db)}
        assert {p["client_run_id"] for p in verification_payloads} == set(recorded)
        for p in verification_payloads:
            assert set(p) == VERIFICATION_KEYS
            assert mc.validate_verification_record_payload(p) == p
            r = recorded[p["client_run_id"]]
            assert (p["result"], p["failure_summary"], p["checked_files"],
                    p["checked_parts"], p["checked_bytes"]) == (
                r["result"], r["failure_summary"], r["checked_files"],
                r["checked_parts"], r["checked_bytes"])
        summaries = {p["result"]: p["failure_summary"] for p in verification_payloads}
        assert summaries == {"passed": None, "failed": "part hash mismatch",
                             "error": "connection failed"}

        [repair_payload] = by_kind["repair"]
        assert set(repair_payload) == REPAIR_KEYS
        assert repair_payload["parts_replaced"] == 1
        assert mc.validate_repair_record_payload(repair_payload) == repair_payload
        assert len(rows) == 5
    finally:
        db.close()


def test_legacy_repair_can_finish_after_interrupted_manifest(legacy, monkeypatch):
    legacy.tg.corrupt(702)

    async def interrupted(*args):
        raise mv.VaultError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(mv, "post_manifest", interrupted)
        assert legacy.run("repair", 1, "--yes") == 1
    assert legacy.run("repair", 1, "--yes") == 0
    assert legacy.run("verify", 1) == 0
    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["manifest_message"] is not None and snap["manifest_version"] == 1
        assert len(outbox(db, "repair")) == 1
    finally:
        db.close()


def test_manifest_sent_before_local_repair_commit_can_be_retried(archived, monkeypatch):
    db = mv.open_db()
    try:
        archived.tg.corrupt(weight_parts(db)[0]["message_id"])
    finally:
        db.close()

    def interrupted(*args, **kwargs):
        raise mv.VaultError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(mc, "mark_snapshot_stored", interrupted)
        assert archived.run("repair", 1, "--yes") == 1
    assert archived.run("sync") == 0
    assert archived.run("repair", 1, "--yes") == 0
    assert archived.run("verify", 1) == 0
    assert archived.run("sync") == 0
    db = mv.open_db()
    try:
        model, snap = model_state(db)
        assert model["status"] == "verified"
        assert len(bindings(db, snap["archive_id"])) == 2
        assert len(outbox(db, "repair")) == 1
        assert mc.recall(db, "repair:" + snap["archive_id"]) is None
    finally:
        db.close()
