"""Resumable upload tests: exact --resume-id, checkpoint reuse, restart persistence, and safety.

All tests run against the fake Telegram and Hugging Face services in an isolated temp HOME.
"""
import json
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import modelvault as mv
import mv_jobs
import mv_web
from conftest import blob
from test_web import Page

HERE = Path(__file__).parent
ARCHIVE = {
    "action": "archive",
    "repo": "owner/tiny-abliterated",
    "commit": "c" * 40,
    "picks": ["tiny-Q4_K_M.gguf"],
}


@contextmanager
def running_page(vault, monkeypatch):
    monkeypatch.setattr(mv_web, "SCRIPT", HERE / "fake_cli.py")
    monkeypatch.setenv("MODELVAULT_HOME", str(vault.home))
    from fake_cli import make_hub
    vault.hub.repos.update(make_hub().repos)
    server = mv_web.make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    p = Page(server)
    p.vault = vault
    try:
        yield p
    finally:
        server.jobs.close()
        server.shutdown()
        server.server_close()


def db_models():
    db = mv.open_db()
    try:
        return db.execute("SELECT * FROM models ORDER BY id").fetchall()
    finally:
        db.close()


def db_weight_parts(model_id: int | None = None):
    db = mv.open_db()
    try:
        if model_id is None:
            return db.execute(
                "SELECT p.*, f.path FROM parts p JOIN files f ON f.id=p.file_id "
                "WHERE f.path LIKE '%.gguf' ORDER BY f.model_id, p.idx"
            ).fetchall()
        return db.execute(
            "SELECT p.*, f.path FROM parts p JOIN files f ON f.id=p.file_id "
            "WHERE f.model_id=? AND f.path LIKE '%.gguf' ORDER BY p.idx",
            (model_id,),
        ).fetchall()
    finally:
        db.close()


def manifest_messages(tg):
    return [m for m in tg.messages.values() if m.caption and m.caption.startswith("MANIFEST ")]


def test_interrupted_upload_keeps_manifest_unpublished_and_resumes_missing_parts_only(model):
    # 2 small files (config.json, tokenizer.json) + part 0 of tiny-Q4_K_M.gguf succeed; part 1 fails mid-way.
    model.tg.offline_from = 9
    assert model.run("owner/tiny", "--yes") == 1

    models = db_models()
    assert len(models) == 1
    m = models[0]
    assert m["status"] == "incomplete"
    assert m["manifest_message"] is None
    assert manifest_messages(model.tg) == []

    saved_before = db_weight_parts(m["id"])
    assert 1 <= len(saved_before) < 4
    saved_ids = [p["message_id"] for p in saved_before]
    uploaded_before = sum(p["size"] for p in saved_before)

    db = mv.open_db()
    try:
        [summary] = mv.summaries(db)
    finally:
        db.close()
    assert summary["status"] == "incomplete"
    assert summary["uploaded"] >= uploaded_before
    assert summary["uploaded"] < summary["size"]

    # Resume by exact archive ID: previously uploaded parts must NOT be sent again.
    model.tg.offline_from = None
    model.hub.requests.clear()
    before_msg_ids = set(model.tg.messages)
    assert model.run("archive", "owner/tiny", "--resume-id", str(m["id"]), "--yes") == 0

    models_after = db_models()
    assert len(models_after) == 1
    assert models_after[0]["id"] == m["id"]
    assert models_after[0]["status"] == "stored"
    assert models_after[0]["manifest_message"] is not None
    assert len(manifest_messages(model.tg)) == 1

    saved_after = db_weight_parts(m["id"])
    assert len(saved_after) == 4
    assert [p["message_id"] for p in saved_after[:len(saved_before)]] == saved_ids
    # No duplicate part indices or extra messages for completed parts.
    assert [p["idx"] for p in saved_after] == [0, 1, 2, 3]
    new_weight_msgs = [
        mid for mid, msg in model.tg.messages.items()
        if mid not in before_msg_ids and msg.name.endswith(tuple(f"part{i:03d}" for i in range(1, 5)))
    ]
    assert len(new_weight_msgs) == 4 - len(saved_before)

    starts = [
        int(r.headers["range"][6:].split("-")[0])
        for r in model.hub.requests if r.url.path.endswith(".gguf")
    ]
    assert min(starts) == len(saved_before) * mv.PART_SIZE

    assert model.run("verify", str(m["id"])) == 0
    assert db_models()[0]["status"] == "verified"


def test_resume_id_preserves_exact_archive_when_multiple_incomplete_exist(vault):
    vault.hub.add("owner/multi", {
        "config.json": b"{}",
        "multi-Q4_K_M.gguf": blob(4 * mv.PART_SIZE, seed=1),
        "multi-Q8_0.gguf": blob(4 * mv.PART_SIZE, seed=2),
    })

    # First incomplete archive picks Q4_K_M.
    vault.tg.offline_from = 7
    assert vault.run("archive", "owner/multi", "--pick", "multi-Q4_K_M.gguf", "--yes") == 1
    # Second incomplete archive picks Q8_0 (newer id).
    vault.tg.offline_from = 20
    assert vault.run("archive", "owner/multi", "--pick", "multi-Q8_0.gguf", "--yes") == 1

    models = db_models()
    assert len(models) == 2
    first, second = models
    assert first["status"] == second["status"] == "incomplete"

    first_parts_before = [p["message_id"] for p in db_weight_parts(first["id"])]
    second_parts_before = [p["message_id"] for p in db_weight_parts(second["id"])]
    assert len(first_parts_before) >= 1

    # Resuming first['id'] must finish Q4_K_M and leave Q8_0 untouched & incomplete.
    vault.tg.offline_from = None
    assert vault.run("archive", "owner/multi", "--resume-id", str(first["id"]), "--yes") == 0

    models = db_models()
    assert len(models) == 2
    assert models[0]["status"] == "stored"
    assert models[1]["status"] == "incomplete"
    assert [p["message_id"] for p in db_weight_parts(first["id"])][:len(first_parts_before)] == first_parts_before
    assert [p["message_id"] for p in db_weight_parts(second["id"])] == second_parts_before
    assert vault.run("verify", str(first["id"])) == 0


def test_uncommitted_part_cut_mid_upload_recovers_cleanly_on_resume(model):
    # Fail on a block inside a later part before that part is committed to SQLite.
    model.tg.offline_from = 10
    assert model.run("owner/tiny", "--yes") == 1
    assert db_models()[0]["status"] == "incomplete"
    checkpointed = db_weight_parts(1)
    assert 1 <= len(checkpointed) < 4
    valid_ids = [p["message_id"] for p in checkpointed]

    # Simulate resuming after restart: uncommitted blocks didn't create corrupt part rows.
    model.tg.offline_from = None
    assert model.run("archive", "owner/tiny", "--resume-id", "1", "--yes") == 0
    final_parts = db_weight_parts(1)
    assert [p["idx"] for p in final_parts] == [0, 1, 2, 3]
    assert [p["message_id"] for p in final_parts[:len(valid_ids)]] == valid_ids
    assert model.run("verify", "1") == 0


def test_resume_command_refuses_completed_or_invalid_ids(vault, monkeypatch):
    with running_page(vault, monkeypatch) as p:
        # Arbitrary strings / non-integer IDs / shell payloads are rejected.
        for bad in ("1; rm -rf /", "1", None, ["1"], {"id": 1}):
            status, _ = p.post("/api/jobs", {"action": "continue", "id": bad})
            assert status == 400

        # Store a complete archive first, then verify continue is refused.
        assert p.post("/api/jobs", ARCHIVE)[0] == 200
        assert p.wait()["state"] == "done"
        status, reply = p.post("/api/jobs", {"action": "continue", "id": 1})
        assert status == 400 and "finished" in reply["error"]

        db = mv.open_db()
        try:
            m = mv.find_model(db, "1")
            assert m["status"] == "stored"
            with pytest.raises(mv_web.Refused):
                mv_web.job_command(db, {"action": "continue", "id": m["id"]})
        finally:
            db.close()


def test_stop_restart_server_and_resume_preserves_parts_and_progress(vault, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "0.15")

    # Session 1: start upload, wait for at least 1 saved weight part, click Stop, confirm stopped state.
    with running_page(vault, monkeypatch) as s1:
        status, started = s1.post("/api/jobs", ARCHIVE)
        assert status == 200
        job_id = started["id"]

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if db_weight_parts():
                break
            time.sleep(0.05)
        assert db_weight_parts(), "Expected at least one checkpointed weight part before stopping"

        assert s1.post("/api/job/stop", {})[0] == 200
        stopped = s1.wait()
        assert stopped["state"] == "stopped"
        assert stopped["resumable"] is True
        assert stopped["model_id"] == 1
        assert stopped["progress"] is not None
        assert stopped["progress"]["done"] > 0
        assert stopped["progress"]["total"] > stopped["progress"]["done"]

        saved_before = db_weight_parts(1)
        saved_ids = [p["message_id"] for p in saved_before]
        assert db_models()[0]["status"] == "incomplete"
        assert db_models()[0]["manifest_message"] is None

    # Session 2: brand new server instance simulating closing ModelVault & reopening later.
    monkeypatch.setenv("FAKE_PAUSE", "0")
    with running_page(vault, monkeypatch) as s2:
        _, vault_state = s2.get("/api/vault")
        assert len(vault_state["models"]) == 1
        m = vault_state["models"][0]
        assert m["id"] == 1
        assert m["status"] == "incomplete"
        assert m["uploaded"] >= sum(p["size"] for p in saved_before)
        assert m["uploaded"] < m["size"]

        # Resume Upload from the vault/model action.
        status, resumed = s2.post("/api/jobs", {"action": "continue", "id": m["id"]})
        assert status == 200
        assert resumed["id"] != job_id
        finished = s2.wait()
        assert finished["state"] == "done"

        # Verify no duplicate models or parts, and old message IDs were kept verbatim.
        models_after = db_models()
        assert len(models_after) == 1
        assert models_after[0]["status"] == "stored"
        assert models_after[0]["manifest_message"] is not None
        saved_after = db_weight_parts(1)
        db = mv.open_db()
        try:
            expected_parts = sum(
                len(mv.split_parts(f["size"], f["part_size"]))
                for f in mv.model_files(db, 1) if f["path"].endswith(".gguf")
            )
        finally:
            db.close()
        assert len(saved_after) == expected_parts
        assert [p["idx"] for p in saved_after] == list(range(expected_parts))
        assert [p["message_id"] for p in saved_after[:len(saved_before)]] == saved_ids


def test_job_queue_retry_of_stopped_archive_uses_resume_id(vault, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "0.15")

    with running_page(vault, monkeypatch) as s:
        status, started = s.post("/api/jobs", ARCHIVE)
        assert status == 200
        first_id = started["id"]

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if db_weight_parts():
                break
            time.sleep(0.05)
        assert db_weight_parts()
        s.post("/api/job/stop", {})
        stopped = s.wait()
        assert stopped["state"] == "stopped" and stopped["model_id"] == 1

        monkeypatch.setenv("FAKE_PAUSE", "0")
        status, retried = s.post("/api/queue/retry", {"id": first_id})
        assert status == 200
        row = s.server.jobs.row(retried["id"])
        assert row["action"] == "continue"
        assert row["model_id"] == 1
        assert "--resume-id" in json.loads(row["argv"])
        assert s.wait()["state"] == "done"
        assert len(db_models()) == 1


def test_web_and_local_web_ui_include_resume_upload_controls():
    root = HERE.parent
    for rel in ("web/app.js", "web/pages.js"):
        subprocess.run(["node", "--check", str(root / rel)], check=True)
    for rel in ("web/index.html", "local-web/index.html"):
        html = (root / rel).read_text("utf-8")
        assert 'id="job-retry"' in html and "Resume Upload" in html
    assert "Resume Upload" in (root / "web/app.js").read_text("utf-8")
    assert "Resume Upload" in (root / "local-web/src/views/vault.js").read_text("utf-8")
    assert "Resume Upload" in (root / "local-web/src/views/localModel.js").read_text("utf-8")


def test_pause_and_resume_same_upload_with_verification(vault, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "0.12")
    with running_page(vault, monkeypatch) as page:
        status, started = page.post("/api/jobs", {**ARCHIVE, "then_verify": True})
        assert status == 200
        number = started["id"]
        end = time.monotonic() + 25
        while time.monotonic() < end:
            current = page.get("/api/queue")[1]["jobs"][0]
            if current["model_id"] and db_weight_parts():
                break
            time.sleep(0.05)
        assert db_weight_parts()
        assert "Part" in current["progress"]["stage"]
        assert page.post("/api/queue/pause-upload", {"id": number})[0] == 200
        while time.monotonic() < end:
            q = page.get("/api/queue")[1]
            if q["jobs"][0]["state"] == "queued":
                break
            time.sleep(0.05)
        assert q["hold"] and [j["state"] for j in q["jobs"]] == ["queued", "queued"]
        assert page.post("/api/jobs", {"action": "continue", "id": 1})[0] == 409
        saved = [p["message_id"] for p in db_weight_parts()]
    with running_page(vault, monkeypatch) as page:
        assert page.get("/api/queue")[1]["hold"]
        assert page.post("/api/queue/resume", {})[0] == 200
        end = time.monotonic() + 40
        while time.monotonic() < end:
            q = page.get("/api/queue")[1]
            if not any(j["state"] in ("running", "queued") for j in q["jobs"]):
                break
            time.sleep(0.1)
        assert [j["state"] for j in q["jobs"]] == ["done", "done"], q
        assert [p["message_id"] for p in db_weight_parts()][:len(saved)] == saved
        assert db_models()[0]["status"] == "verified"
