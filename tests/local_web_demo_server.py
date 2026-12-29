"""Isolated synthetic server harness for end-to-end browser verification of ModelVault (`local-web/`).

Uses a disposable temporary MODELVAULT_HOME with `tests/fake_cli.py` (never touches real vaults or network).
"""
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]

import isolated

HOME = str(isolated.new_home("local-web"))      # before modelvault is loaded
os.environ.setdefault("FAKE_PAUSE", "0.02")

import fake_cli
import modelvault as mv
import mv_catalogue as mc
import mv_categories
import mv_details
import mv_search
import mv_watch
import mv_web


def seed_vault() -> None:
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": -1001}), "utf-8")
    mv.SESSION.with_name(mv.SESSION.name + ".session").touch()
    fake_cli.install()
    # 1) Archive and verify a genuine v2 model through CLI pipeline (fills snapshot + verification_runs + outbox)
    assert mv.main(["archive", "owner/tiny-abliterated", "--yes", "--category=coding"]) == 0
    assert mv.main(["verify", "1"]) == 0

    db = mv.open_db()
    with db:
        mv_details.save(
            db,
            "owner/tiny-abliterated",
            "c" * 40,
            {"architecture": "qwen3", "parameters": 8_000_000_000, "context": 32768,
             "task": "text-generation", "precision": ["BF16"]},
        )
        mv_watch.save_check(db, mv.find_model(db, "1"), {"state": "available", "latest": "c" * 40, "renamed": None, "detail": ""})

        # 2) Add a damaged model (uncategorized so Category Triage renders) + drive backup + upstream gone check
        cur = db.execute(
            "INSERT INTO models(repo, commit_id, license, channel, created, status) VALUES(?,?,?,?,?,?)",
            ("owner/damaged-test-model", "d" * 40, "mit", -1001, mv.now(), "damaged"),
        )
        m2 = cur.lastrowid
        db.execute(
            "INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) VALUES(?,?,?,?,?,?)",
            (m2, "weights-Q4_K_M.gguf", 6_000_000, "a" * 64, None, 2_000_000),
        )
        fid2 = db.execute("SELECT id FROM files WHERE model_id=?", (m2,)).fetchone()["id"]
        for i in range(3):
            db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (fid2, i, i * 2_000_000, 2_000_000, "b" * 64, 900 + i))
        snap_id = "22222222-2222-4222-8222-222222222222"
        mc.create_draft_snapshot(
            db, m2, "owner/damaged-test-model", "d" * 40, "mit", False,
            [{"path": "weights-Q4_K_M.gguf", "size": 6_000_000, "sha256": "a" * 64, "git_sha1": None, "part_size": 2_000_000}],
            mv.now(), archive_id=snap_id,
        )
        db.execute("UPDATE archive_snapshots SET state='damaged' WHERE archive_id=?", (snap_id,))
        db.execute(
            "INSERT INTO copies(model_id, kind, location, commit_id, status, created) VALUES(?,?,?,?,?,?)",
            (m2, "drive", str(Path(HOME) / "DriveBackup"), "d" * 40, "ready", mv.now()),
        )

        # 3) Add an incomplete resumable draft archive (uncensored) so Resume Upload UI can be inspected
        cur3 = db.execute(
            "INSERT INTO models(repo, commit_id, license, channel, created, status) VALUES(?,?,?,?,?,?)",
            ("owner/plain-uncensored-abliterated-long-name-to-test-how-the-page-wraps", "e" * 40, "mit", -1001, mv.now(), "incomplete"),
        )
        m3 = cur3.lastrowid
        db.execute(
            "INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) VALUES(?,?,?,?,?,?)",
            (m3, "model.safetensors", 3_000_000, "c" * 64, None, 1_500_000),
        )
        fid3 = db.execute("SELECT id FROM files WHERE model_id=?", (m3,)).fetchone()["id"]
        db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (fid3, 0, 0, 1_500_000, "e" * 64, 950))
        mv_categories.put(db, "owner/plain-uncensored-abliterated-long-name-to-test-how-the-page-wraps", "chat", True)

        # 4) Seed second revision of Model 1 to showcase revision comparison
        cur4 = db.execute(
            "INSERT INTO models(repo, commit_id, license, channel, created, status) VALUES(?,?,?,?,?,?)",
            ("owner/tiny-abliterated", "f" * 40, "apache-2.0", -1001, mv.now(), "stored"),
        )
        m4 = cur4.lastrowid
        db.execute(
            "INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) VALUES(?,?,?,?,?,?)",
            (m4, "tiny-Q8_0.gguf", 12_000_000, "d" * 64, None, 6_000_000),
        )
        fid4 = db.execute("SELECT id FROM files WHERE model_id=?", (m4,)).fetchone()["id"]
        for i in range(2):
            db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (fid4, i, i * 6_000_000, 6_000_000, "f" * 64, 960 + i))

        mv_search.set_mark(db, "owner/bookmarked-not-archived", True)
    db.close()
    mv.log_event(mv.open_db(), 2, "damaged", "part hash mismatch")


if __name__ == "__main__":
    seed_vault()
    mv_web.SCRIPT = Path(__file__).resolve().parent / "fake_cli.py"
    server = mv_web.make_local_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/#token={server.token}"
    print(json.dumps({"url": url, "home": HOME}), flush=True)
    try:
        sys.stdin.read()
    finally:
        server.jobs.close()
        server.shutdown()
        server.server_close()
