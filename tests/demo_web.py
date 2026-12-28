"""The web page on fake services, for looking at the design. Never touches the real vault.

    .venv\\Scripts\\python tests\\demo_web.py
"""
import json
import os
import sys
from argparse import Namespace
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import isolated

isolated.new_home("demo")      # before modelvault is loaded
os.environ.setdefault("FAKE_PAUSE", "0.4")

import modelvault as mv
import mv_catalogue as mc
import mv_watch
import mv_web
from fake_cli import install

isolated.check(mv.HOME)

if __name__ == "__main__":
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": -1001}), "utf-8")
    mv.SESSION.with_name(mv.SESSION.name + ".session").touch()      # an empty stand-in for the login
    install()
    mv_web.SCRIPT = Path(__file__).parent / "fake_cli.py"
    db = mv.open_db()
    for number, (repo, status, original) in enumerate([
            ("demo/finished-model-GGUF", "verified", "missing_or_private"), ("demo/damaged-model-GGUF", "damaged", "changed")], 1):
        with db:
            db.execute("INSERT INTO models VALUES(?,?,?,?,-1001,?,?,?,NULL)", (
                number, repo, "d" * 40, "mit", mv.now(), status, mv.now() if status == "verified" else None))
            db.execute("INSERT INTO files VALUES(?,?,?,?,?,NULL,?)", (
                number, number, "model-Q4_K_M.gguf", 9_300_000_000, "0" * 64, 1_887_436_800))
            for i, (offset, size) in enumerate(mv.split_parts(9_300_000_000, 1_887_436_800)):
                db.execute("INSERT INTO parts VALUES(?,?,?,?,?,1)", (number, i, offset, size, "0" * 64))
        mv.log_event(db, number, "archived")
        with db:
            mc.write_v1_snapshot(db, mv.find_model(db, str(number)))
        mv_watch.save_check(db, mv.find_model(db, str(number)), {
            "state": original, "latest": None, "renamed": None,
            "detail": "Hugging Face says it doesn't exist or is private" if original == "missing_or_private" else ""})
    db.close()
    mv_web.cmd_web(Namespace(port=int(os.environ.get("PORT", 8378)), no_browser=True))
