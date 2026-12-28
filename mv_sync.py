"""Keeps this computer's list the same as the channel, when more than one computer stores models.

Every finished model has a manifest in the channel. `sync` reads those and changes only the list on
this computer. It never posts, edits or deletes anything in Telegram.
"""
from __future__ import annotations

import re
from pathlib import Path

from telethon import errors

import modelvault as mv
import mv_catalogue as mc

LARGEST = mc.MAX_MANIFEST_BYTES      # far above any real manifest, and small enough to hold in memory
REPO = re.compile(r"[A-Za-z0-9_][\w.\-]*(/[\w.\-]+)?", re.ASCII)


def read_manifest(data: bytes, channel: int) -> dict | None:
    """What a manifest in the channel says, or None if anything about it is wrong.

    ModelVault 1.0 and 1.1 wrote version 1. Later ones write version 2, which gives each archive its own id.
    """
    try:
        info = mc.validate_manifest(mc.parse_manifest_bytes(data))
        if info["channel"] != channel or not REPO.fullmatch(info["repo"]):
            return None
        mv.safe_targets(Path(mv.HOME), info["files"])
    except (mv.VaultError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    if info["storage"]:
        places = {(p["path"], p["idx"]): p["message_id"] for p in info["storage"]["part_messages"]}
        for f in info["files"]:
            f["parts"] = [{**p, "message_id": places[f["path"], p["idx"]]} for p in f["parts"]]
    return info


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


def same_contents(a, b) -> bool:
    """Older manifests leave out the SHA-256 of small files, so compare the hashes that both have."""
    both = [k for k in ("sha256", "git_sha1") if a[k] and b[k]]
    return a["size"] == b["size"] and bool(both) and all(a[k] == b[k] for k in both)


def add_files(db, known, files: dict) -> str | None:
    """Version 1 manifests of one version belong together, and each lists only the files its computer knew about."""
    mine = {f["path"]: [p["message_id"] for p in mv.file_parts(db, f["id"])] for f in mv.model_files(db, known["id"])}
    seen = known["manifest_message"] or 0
    change = [f for path, (f, message_id) in files.items()
              if path not in mine or (message_id > seen and mine[path] != [p["message_id"] for p in f["parts"]])]
    if not change:
        return None
    for f in change:
        put_file(db, known["id"], f)
    db.execute("UPDATE models SET status='stored', verified_at=NULL, manifest_message=? WHERE id=?",
               (max(seen, *(message_id for _, message_id in files.values())), known["id"]))
    mc.write_v1_snapshot(db, mv.find_model(db, str(known["id"])))
    return "updated"


def newer_binding(db, known, info: dict, message_id: int) -> str | None:
    """A version 2 archive never changes, except for where its parts are after a repair."""
    if mc.snapshot_for_model(db, known["id"])["inventory_sha256"] != info["inventory_sha256"]:
        return None
    binding = mc.latest_binding(db, info["archive_id"])
    if binding and binding["manifest_sha256"] == info["manifest_sha256"]:
        db.execute("UPDATE models SET manifest_message=? WHERE id=?", (message_id, known["id"]))
        return None
    if message_id <= (known["manifest_message"] or 0):
        return None
    mc.move_binding(db, known["id"], info, message_id)
    return "updated"


def merge(db, manifests: list[tuple[int, dict]]) -> tuple[str | None, int | None]:
    """Bring one archive up to date. Returns ("added" or "updated" or None, its number here)."""
    last, newest = manifests[-1]
    old = newest["manifest_version"] == 1
    files = {f["path"]: (f, message_id) for message_id, info in (manifests if old else manifests[-1:])
             for f in info["files"]}
    key = (newest["repo"], newest["revision"], newest["channel"])
    here = db.execute("SELECT m.*, s.archive_id, s.manifest_version FROM models m LEFT JOIN archive_snapshots s "
                      "ON s.model_id=m.id WHERE m.repo=? AND m.commit_id=? AND m.channel=? ORDER BY m.id", key).fetchall()
    finished = [m for m in here if m["status"] != "incomplete"]
    with db:
        contents = {m["id"]: {f["path"]: f for f in mv.model_files(db, m["id"])} for m in here}
        if any(path in files and not same_contents(f, files[path][0])
               for mine in contents.values() for path, f in mine.items()):
            return None, None      # the same version can't have other contents, so don't believe it
        for m in finished:
            if old and m["manifest_version"] == 1:
                return add_files(db, m, files), m["id"]
            if not old and m["archive_id"] == newest["archive_id"]:
                return newer_binding(db, m, newest, last), m["id"]
        if any(contents[m["id"]].keys() == files.keys() for m in finished if m["status"] != "damaged"):
            return None, None      # stored from both computers, and one entry is enough
        draft = next((m["id"] for m in here if m["status"] == "incomplete" and contents[m["id"]].keys() <= files.keys()
                      and not mc.was_checked(db, m["archive_id"])), None)
        owner = None if old else mc.snapshot_by_id(db, newest["archive_id"])
        if owner and owner["model_id"] != draft:
            return None, None      # the id belongs to another model
        number = mc.model_row(db, {**newest, "created_at": manifests[0][1]["created_at"]}, draft)
        if old:
            for f, _ in files.values():
                put_file(db, number, f)
            mc.write_v1_snapshot(db, mv.find_model(db, str(number)))
        else:
            mc.import_v2_manifest(db, newest, number)
        db.execute("UPDATE models SET manifest_message=? WHERE id=?", (last, number))
    return "updated" if draft else "added", number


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
    archives: dict[tuple, list] = {}
    for message_id, info in manifests:
        archives.setdefault((info["archive_id"],) if info["archive_id"] else (info["repo"], info["revision"]),
                            []).append((message_id, info))
    db, results = mv.open_db(), []
    try:
        for group in archives.values():
            result, number = merge(db, group)
            if result:
                results.append(result)
                mv.log_event(db, number, "synced", {"added": "found in the channel",
                                                    "updated": "newer details found in the channel"}[result])
                print(f"  {result:<8} {mv.model_label(mv.find_model(db, str(number)))}")
        with db:
            mc.remember(db, "last_sync", mv.now())
    finally:
        db.close()
    if skipped:
        print(f"{skipped} manifest{'' if skipped == 1 else 's'} in the channel couldn't be read, so "
              f"{'it was' if skipped == 1 else 'they were'} skipped.")
    said = [f"{word} {models(results.count(word.lower()))}." for word in ("Added", "Updated") if word.lower() in results]
    if said:
        print(" ".join(said))
    elif archives:
        print("Nothing new. Every finished model in the channel is already on this PC's list.")
    else:
        print("Nothing new. There are no finished models in the channel yet.")
