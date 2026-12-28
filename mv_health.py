"""How safe the vault is: which archives need attention, quick scans, a recovery kit and connection checks."""
from __future__ import annotations

import asyncio
import hashlib
import platform
import re
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import modelvault as mv
import mv_catalogue as mc
import mv_group
import mv_versions

OLD_CHECK = timedelta(days=180)      # a full check older than this is worth repeating
VERSION = mc.TOOL_VERSION.split()[-1]


# ---------------------------------------------------------------- scanning without downloading

async def look_at_parts(client, channel: int, parts, progress) -> list[tuple]:
    """(part, problem) for every part whose message is missing or has another size. Downloads no files."""
    bad = []
    for i in range(0, len(parts), 100):
        some = parts[i:i + 100]
        found = {m.id: m for m in await client.get_messages(channel, ids=[p["message_id"] for p in some]) if m and m.document}
        for p in some:
            message = found.get(p["message_id"])
            if message is None:
                bad.append((p, "missing"))
            elif message.document.size != p["size"]:
                bad.append((p, "wrong_size"))
            progress.add(1)
    return bad


async def cmd_scan(args) -> int:
    """Check that every part is still in the channel at the right size. Contents are only checked by `verify`."""
    db, client = mv.open_db(), None
    try:
        models = [mv.find_model(db, args.model)] if args.model else \
            db.execute("SELECT * FROM models WHERE status != 'incomplete' ORDER BY id").fetchall()
        if not models:
            print("The vault is empty, so there is nothing to scan.")
            return 0
        plan = []
        for m in models:
            files = mv.model_files(db, m["id"])
            if not all(mv.file_complete(db, f) for f in files):
                if not args.model:
                    continue
                raise mv.VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
            plan.append((m, [(f, p) for f in files for p in mv.file_parts(db, f["id"])]))
        client = await mv.connect(mv.load_config())
        progress, damaged = mv.CountProgress(sum(len(parts) for _, parts in plan), "Looking at the parts"), 0
        lines = []
        for m, parts in plan:
            path_of = {p["message_id"]: f["path"] for f, p in parts}
            bad = await look_at_parts(client, m["channel"], [p for _, p in parts], progress)
            archive = mc.snapshot_for_model(db, m["id"])["archive_id"]
            with db:
                db.execute("INSERT INTO part_scans(archive_id, parts, problems, scanned_at) VALUES(?,?,?,?)",
                           (archive, len(parts), len(bad), mv.now()))
                for p, problem in bad:
                    mc.note_part_problem(db, archive, path_of[p["message_id"]], p["idx"], problem)
                if bad and m["status"] != "damaged":
                    mc.mark_model_damaged(db, m["id"])
                    db.execute("INSERT INTO events(model_id, at, kind, detail) VALUES(?,?,?,?)",
                               (m["id"], mv.now(), "damaged", "found while scanning"))
            damaged += bool(bad)
            lines.append(f"{m['id']:>4}  {m['repo']}: " + (f"{len(bad)} of {len(parts)} parts are missing or have the wrong size"
                                                           if bad else f"all {len(parts)} parts are there"))
        progress.finish()
        print("\n".join(lines))
        if damaged:
            print(f"{damaged} of {len(plan)} models need repairing.")
            return 1
        print(f"Every part of {len(plan)} model{'s' if len(plan) > 1 else ''} is in the channel at the right size. "
              "Verify also checks what is inside them.")
        return 0
    finally:
        if client:
            await client.disconnect()
        db.close()


# ---------------------------------------------------------------- what needs attention

def health_of(db, m) -> dict:
    """The state of one archive, with the reasons it needs attention. Worst first."""
    snap = mc.snapshot_for_model(db, m["id"])
    archive = snap["archive_id"] if snap else None
    bad = db.execute("SELECT path, idx, problem, found_at FROM part_problems WHERE archive_id=? AND fixed_at IS NULL "
                     "ORDER BY path, idx", (archive,)).fetchall()
    scan = db.execute("SELECT * FROM part_scans WHERE archive_id=? ORDER BY id DESC", (archive,)).fetchone()
    passed = db.execute("SELECT MAX(finished_at) FROM verification_runs WHERE archive_id=? AND result='passed'",
                        (archive,)).fetchone()[0] or m["verified_at"]
    copies = db.execute("SELECT kind, status FROM copies WHERE model_id=? ORDER BY id", (m["id"],)).fetchall()
    good = [c for c in copies if c["status"] == "ready"]
    original = mv_versions.upstream(db, m)
    gone = original["state"] in ("missing_or_private", "disabled")
    reasons = []
    if archive and mc.recall(db, "repair:" + archive):
        reasons.append({"level": "bad", "code": "unfinished_repair", "text": "A repair was interrupted. Repair it again to finish."})
    elif m["status"] == "damaged" or bad:
        reasons.append({"level": "bad", "code": "damaged", "text": "Some parts are missing or damaged."})
    if m["status"] == "incomplete":
        reasons.append({"level": "bad", "code": "unfinished", "text": "The archive isn't finished."})
    else:
        if gone and not good:
            reasons.append({"level": "warn", "code": "only_copy", "text": "The original is gone and there is no second copy."})
        if not passed and m["status"] != "damaged":
            reasons.append({"level": "warn", "code": "never_verified", "text": "It was never checked in full."})
        elif passed and datetime.now(timezone.utc) - datetime.fromisoformat(passed) > OLD_CHECK:
            reasons.append({"level": "note", "code": "old_check", "text": "The last full check is over six months old."})
        if not good and not gone:
            reasons.append({"level": "note", "code": "one_copy", "text": "There is no second copy."})
        if original["at"] is None:
            reasons.append({"level": "note", "code": "never_looked_up", "text": "The original was never looked up."})
    return {"id": m["id"], "repo": m["repo"], "commit": m["commit_id"], "status": m["status"],
            "level": reasons[0]["level"] if reasons else "good", "reasons": reasons, "last_verified": passed,
            "last_scan": {"at": scan["scanned_at"], "parts": scan["parts"], "problems": scan["problems"]} if scan else None,
            "bad_parts": [{**dict(b), "path": mv.shown(b["path"])} for b in bad], "copies": len(good),
            "other_copies": len(copies) - len(good), "original": original}


def health(db) -> dict:
    rows = [health_of(db, m) for m in db.execute("SELECT * FROM models ORDER BY id").fetchall()]
    done = [r for r in rows if r["status"] != "incomplete"]
    return {"models": rows, "counts": {
        "all": len(done), "verified": len([r for r in done if r["last_verified"] and r["level"] != "bad"]),
        "damaged": len([r for r in done if r["level"] == "bad"]), "unfinished": len(rows) - len(done),
        "second_copy": len([r for r in done if r["copies"]]),
        "gone": len([r for r in done if r["original"]["state"] in ("missing_or_private", "disabled")])}}


def cmd_health(_args) -> None:
    found = health(mv.open_db())
    if not found["models"]:
        print("The vault is empty.")
    words = {"good": "good", "note": "fine", "warn": "at risk", "bad": "needs help"}
    for r in found["models"]:
        print(f"{r['id']:>4}  {words[r['level']]:<10}  {r['repo']} @ {r['commit'][:8]}")
        for reason in r["reasons"]:
            print(f"{'':>18}{reason['text']}")


# ---------------------------------------------------------------- recovery kit

KIT_NOTE = """What this folder is for
=======================

If this computer is lost, these files let ModelVault find every model in your Telegram channel again.
They hold no models and no login. They do name your models and channel, so keep the folder private.

1. Install ModelVault on another computer and connect the same Telegram account and channel.
2. Run: python modelvault.py sync
   That is usually enough, because the channel holds these lists too.
3. If the lists were deleted from the channel, run: python modelvault.py import "<this folder>"
4. Run: python modelvault.py verify <number>    for each model you need.

The .json files are the lists, one for each archive. checksums.txt has the SHA-256 of each.
"""


def cmd_kit(args) -> None:
    """Write everything needed to find the archives again, except the login and the models themselves."""
    db = mv.open_db()
    folder = Path(args.folder).expanduser() / f"ModelVault recovery kit {datetime.now():%Y-%m-%d}"
    models = [m for m in db.execute("SELECT * FROM models WHERE status != 'incomplete' ORDER BY id")
              if all(mv.file_complete(db, f) for f in mv.model_files(db, m["id"]))]
    if not models:
        raise mv.VaultError("There are no finished archives yet, so there is nothing to put in a recovery kit.")
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for m in models:
        name = f"{m['id']:04d}-{re.sub(r'[^A-Za-z0-9.-]+', '-', m['repo'])[:80]}-{m['commit_id'][:8]}.json"
        data = mc.canonical_bytes(mv.make_manifest(db, m))
        mc.validate_manifest(mc.parse_manifest_bytes(data))      # never write a kit that can't be read back
        (folder / name).write_bytes(data)
        if (folder / name).read_bytes() != data:
            raise mv.VaultError(f"{folder} didn't keep what was written to it. Try another drive.")
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    (folder / "checksums.txt").write_text("\n".join(lines) + "\n", "utf-8")
    (folder / "READ ME.txt").write_text(KIT_NOTE, "utf-8")
    db.close()
    print(f"Saved the lists of {len(models)} {"archive" if len(models) == 1 else "archives"} in {folder}. Keep it private, on another drive if you can.")


# ---------------------------------------------------------------- is everything connected

def telegram_state() -> tuple[str, str]:
    """("ready" | "not_set_up" | "unreadable", what to do about it), without connecting."""
    try:
        mv.load_config()
    except mv.SettingsError as e:
        return "unreadable", str(e)
    except mv.VaultError as e:
        return "not_set_up", str(e)
    if not mv.SESSION.with_name(mv.SESSION.name + ".session").exists():
        return "no_login", "The Telegram login is missing. Run setup again."
    return "ready", ""


def status() -> dict:
    """What this ModelVault is and can do. Quick, and works even when something is broken."""
    state, detail = telegram_state()
    answer = {"version": VERSION, "python": platform.python_version(), "telegram": {"state": state, "detail": detail},
              "catalogue": {"ok": True, "version": mc.SCHEMA_VERSION, "detail": ""}, "device": None, "last_sync": None,
              "group": {"ready": False}}
    try:
        db = mv.open_db()
        try:
            answer["device"] = mc.local_device_id(db)
            answer["last_sync"] = mc.recall(db, "last_sync")
            answer["group"]["ready"] = mv_group.saved(db) is not None
        finally:
            db.close()
    except (mv.VaultError, sqlite3.Error) as e:
        answer["catalogue"] = {"ok": False, "version": None, "detail": str(e)}
    return answer


async def cmd_doctor(_args) -> int:
    """Try each connection for real and say what is wrong. Changes nothing."""
    problems = []

    def say(name: str, problem: str | None, fine: str) -> None:
        print(f"  {'PROBLEM' if problem else 'ok':<8} {name}: {problem or fine}")
        if problem:
            problems.append(f"{name}: {problem}")
    print(f"ModelVault {VERSION} on Python {platform.python_version()}")
    try:
        db = mv.open_db()
        result = db.execute("PRAGMA quick_check").fetchone()[0]
        count = db.execute("SELECT COUNT(*) FROM models").fetchone()[0]
        db.close()
        say("Catalogue", None if result == "ok" else f"the file is damaged ({result}). Backups are in {mv.HOME / 'backups'}",
            f"{count} archives")
    except (mv.VaultError, sqlite3.Error) as e:
        say("Catalogue", str(e), "")
    free = shutil.disk_usage(mv.HOME).free
    say("Disk", f"only {mv.human(free)} free where the catalogue is kept" if free < 200_000_000 else None, f"{mv.human(free)} free")
    state, detail = telegram_state()
    if state in ("not_set_up", "unreadable"):
        say("Telegram", detail, "")
    else:
        client = None
        try:
            cfg = mv.load_config()
            client = await mv.connect(cfg)
            say("Telegram", None, "signed in")
            chat = await client.get_entity(cfg["channel"])
            say("Channel", mv.channel_problem(chat), "private, and this account can open it")
            say_group = await mv_group.problem(client, cfg)
            if say_group is not None:
                say("Storage group", say_group or None, "private, and every topic is there")
        except mv.VaultError as e:
            say("Telegram", str(e), "")
        except (mv.errors.RPCError, ValueError):
            say("Channel", "this account can't open the channel ModelVault uses", "")
        except (OSError, asyncio.TimeoutError):
            say("Telegram", "there is no connection to Telegram right now", "")
        finally:
            if client:
                await client.disconnect()
    import mv_watch
    say("Hugging Face", None if await asyncio.to_thread(mv_watch.network_is_honest) else "it isn't answering normally", "reachable")
    print(problems[0] if len(problems) == 1 else f"{len(problems)} problems found. {problems[0]}" if problems else "Everything works.")
    return 1 if problems else 0
