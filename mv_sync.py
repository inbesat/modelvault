"""Keeps this computer's list the same as the channel, when more than one computer stores models.

Every finished model has a manifest in the channel. `sync` reads those and changes only the list on
this computer. It never posts, edits or deletes anything in Telegram.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from telethon import errors

import modelvault as mv

LARGEST = 20_000_000      # far above any real manifest, and small enough to hold in memory
REPO = re.compile(r"[A-Za-z0-9_][\w.\-]*(/[\w.\-]+)?", re.ASCII)


def number(value, least: int = 0) -> bool:
    return type(value) is int and value >= least


def code(value, length: int) -> bool:
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def file_is_right(f: dict) -> bool:
    if not (number(f["size"]) and number(f["part_size"], 1) and isinstance(f["path"], str)):
        return False
    hashes = [(f["sha256"], 64), (f["git_sha1"], 40)]
    if all(h is None for h, _ in hashes) or not all(h is None or code(h, n) for h, n in hashes):
        return False
    if f["size"] / f["part_size"] > 1_000_000:
        return False
    parts = [(p["idx"], p["offset"], p["size"]) for p in f["parts"]]
    return (parts == [(i, *place) for i, place in enumerate(mv.split_parts(f["size"], f["part_size"]))]
            and all(code(p["sha256"], 64) and number(p["message_id"], 1) for p in f["parts"]))


def read_manifest(data: bytes, channel: int) -> dict | None:
    """The manifest in a channel file, or None if anything about it is wrong."""
    try:
        d = json.loads(data)
        datetime.fromisoformat(d["created"])
        right = (d["modelvault"] == 1 and d["channel"] == channel and d["files"] and code(d["commit"], 40)
                 and REPO.fullmatch(d["repo"]) and not any(set(name) == {"."} for name in d["repo"].split("/"))
                 and (d["license"] is None or isinstance(d["license"], str))
                 and all(file_is_right(f) for f in d["files"]))
        if right:
            mv.safe_targets(Path(mv.HOME), d["files"])
            if len({f["path"] for f in d["files"]}) == len(d["files"]):
                return d
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, mv.VaultError):
        pass
    return None


async def channel_manifests(client, channel: int) -> tuple[list[tuple[int, dict]], int]:
    """(message id, manifest) for each one in the channel, oldest first, and how many couldn't be used."""
    found, skipped = [], 0
    try:
        async for message in client.iter_messages(channel, search="MANIFEST"):
            if not (message.raw_text or "").startswith("MANIFEST ") or not message.document:
                continue
            manifest = None
            if message.document.size <= LARGEST:
                data = b"".join([bytes(d) async for d in client.iter_download(message, request_size=mv.BLOCK)])
                manifest = read_manifest(data, channel)
            if manifest:
                found.append((message.id, manifest))
            else:
                skipped += 1
    except errors.BotMethodInvalidError:
        raise mv.VaultError("Telegram doesn't let a bot search a channel. Download the MANIFEST files from the "
                            "channel yourself and use `import`, or run setup with your own account.")
    return sorted(found, key=lambda pair: pair[0]), skipped


def put_file(db, model_id: int, f: dict) -> None:
    db.execute("INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) VALUES(?,?,?,?,?,?) "
               "ON CONFLICT(model_id, path) DO UPDATE SET part_size=excluded.part_size",
               (model_id, f["path"], f["size"], f["sha256"], f["git_sha1"], f["part_size"]))
    [file_id] = db.execute("SELECT id FROM files WHERE model_id=? AND path=?", (model_id, f["path"])).fetchone()
    db.execute("DELETE FROM parts WHERE file_id=?", (file_id,))
    db.executemany("INSERT INTO parts VALUES(?,?,?,?,?,?)",
                   [(file_id, p["idx"], p["offset"], p["size"], p["sha256"], p["message_id"]) for p in f["parts"]])


def wanted(db, known, mine, f: dict, message_id: int) -> bool:
    """Whether the channel's version of a file should replace what this computer has."""
    if mine is None:
        return True
    if any(mine[k] != f[k] for k in ("size", "sha256", "git_sha1")):
        return False      # the same version can't have other contents, so don't believe it
    parts = mv.file_parts(db, mine["id"])
    if [p["message_id"] for p in parts] == [p["message_id"] for p in f["parts"]]:
        return False
    return not mv.file_complete(db, mine) or message_id > (known["manifest_message"] or 0)


def merge(db, manifests: list[tuple[int, dict]]) -> str | None:
    """Bring one version of one model up to date. Returns "added", "updated" or None."""
    last, newest = manifests[-1]
    # Each computer lists only the files it knew about, so look at every manifest and not only the last.
    files = {f["path"]: (f, message_id) for message_id, d in manifests for f in d["files"]}
    key = (newest["repo"], newest["commit"], newest["channel"])
    with db:
        known = db.execute("SELECT * FROM models WHERE repo=? AND commit_id=? AND channel=?", key).fetchone()
        if known is None:
            model_id = db.execute("INSERT INTO models(repo, commit_id, channel, license, created, status, manifest_message) "
                                 "VALUES(?,?,?,?,?,'stored',?)",
                                 (*key, newest["license"], manifests[0][1]["created"], last)).lastrowid
            for f, _ in files.values():
                put_file(db, model_id, f)
            return "added"
        mine = {f["path"]: f for f in mv.model_files(db, known["id"])}
        change = [f for path, (f, message_id) in files.items() if wanted(db, known, mine.get(path), f, message_id)]
        for f in change:
            put_file(db, known["id"], f)
        if not change:
            return None
        done = all(mv.file_complete(db, f) for f in mv.model_files(db, known["id"]))
        db.execute("UPDATE models SET status=?, verified_at=NULL, manifest_message=? WHERE id=?",
                   ("stored" if done else "incomplete", max(last, known["manifest_message"] or 0), known["id"]))
        return "updated"


def models(n: int) -> str:
    return f"{n} model" if n == 1 else f"{n} models"


async def cmd_sync(_args) -> None:
    cfg = mv.load_config()
    client = await mv.connect(cfg)
    try:
        print("Reading the list of models in the channel...")
        manifests, skipped = await channel_manifests(client, cfg["channel"])
    finally:
        await client.disconnect()
    versions: dict[tuple, list] = {}
    for message_id, d in manifests:
        versions.setdefault((d["repo"], d["commit"]), []).append((message_id, d))
    db, results = mv.open_db(), []
    try:
        for (repo, commit), group in versions.items():
            if result := merge(db, group):
                results.append(result)
                m = db.execute("SELECT id FROM models WHERE repo=? AND commit_id=? AND channel=?",
                               (repo, commit, cfg["channel"])).fetchone()
                mv.log_event(db, m["id"], "synced", {"added": "found in the channel",
                                                     "updated": "newer details found in the channel"}[result])
                print(f"  {result:<8} {repo} @ {commit[:12]}")
    finally:
        db.close()
    if skipped:
        print(f"{skipped} manifest{'' if skipped == 1 else 's'} in the channel couldn't be read, so "
              f"{'it was' if skipped == 1 else 'they were'} skipped.")
    said = [f"{word} {models(results.count(word.lower()))}." for word in ("Added", "Updated") if word.lower() in results]
    if said:
        print(" ".join(said))
    elif versions:
        print("Nothing new. Every finished model in the channel is already on this PC's list.")
    else:
        print("Nothing new. There are no finished models in the channel yet.")
