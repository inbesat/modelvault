"""Isolated synthetic server harness for end-to-end browser verification of ModelVault (`local-web/`).

Uses a disposable temporary MODELVAULT_HOME with `tests/fake_cli.py` (never touches real vaults or network).
"""
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="mv-integrated-browser-")
os.environ["MODELVAULT_HOME"] = HOME
os.environ.setdefault("FAKE_PAUSE", "0.02")

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]

import fake_cli
import modelvault as mv
import mv_catalogue as mc
import mv_search
import mv_web


def seed_vault() -> None:
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": -1001}), "utf-8")
    fake_cli.install()
    # 1) Archive and verify a genuine v2 model through CLI pipeline (fills snapshot + verification_runs + outbox)
    assert mv.main(["archive", "owner/tiny-abliterated", "--yes"]) == 0
    assert mv.main(["verify", "1"]) == 0

    # 2) Add a second damaged model with a local drive copy + bookmark to exercise repair & export views cleanly
    db = mv.open_db()
    with db:
        cur = db.execute(
            "INSERT INTO models(repo, commit_id, license, channel, created, status) VALUES(?,?,?,?,?,?)",
            ("owner/damaged-test-model", "d" * 40, "mit", -1001, mv.now(), "damaged"),
        )
        m2 = cur.lastrowid
        db.execute(
            "INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) VALUES(?,?,?,?,?,?)",
            (m2, "weights-Q4_K_M.gguf", 6_000_000, "a" * 64, None, 2_000_000),
        )
        fid = db.execute("SELECT id FROM files WHERE model_id=?", (m2,)).fetchone()["id"]
        for i in range(3):
            db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)", (fid, i, i * 2_000_000, 2_000_000, "b" * 64, 900 + i))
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
