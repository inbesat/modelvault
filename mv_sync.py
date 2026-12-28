"""Keeps this computer's list the same as the channel, when more than one computer stores models.

Every finished model has a manifest in the channel or the storage group. `sync` reads those and changes only the
list on this computer. With a storage group it also brings the messages in General up to date. It never deletes
anything in Telegram.
"""
from __future__ import annotations

import re
from pathlib import Path

from telethon import errors

import modelvault as mv
import mv_catalogue as mc
import mv_group
import mv_publish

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


async def channel_manifests(client, channel: int, *, own=False) -> tuple[list[tuple[int, dict]], int]:
    """(message id, manifest) for each one in the channel, oldest first, and how many couldn't be used.

    `own` leaves out what other people sent, because members of a group can write in it.
    """
    found, skipped = [], 0
    try:
        async for message in client.iter_messages(channel, search="MANIFEST"):
            if not (message.raw_text or "").startswith("MANIFEST ") or not message.document or (own and not message.out):
                continue
            manifest = None
            if message.document.size <= LARGEST:
                data = b"".join([bytes(d) async for d in client.iter_download(message, request_size=mv.BLOCK)])
                manifest = read_manifest(data, channel)
            if manifest:
                found.append((message.id, {**manifest, "topic": mv_group.topic_in(message)}))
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
    if binding:
        current = binding["binding_revision"]
        revision = info["storage"]["binding_revision"]
        if revision < current:
            return None
        if binding["manifest_sha256"] == info["manifest_sha256"]:
            if not known["manifest_message"]:
                db.execute("UPDATE models SET manifest_message=? WHERE id=?", (message_id, known["id"]))
            return None
        parent = info["storage"]["supersedes_manifest_sha256"]
        if revision == current:
            if parent != binding["supersedes_manifest_sha256"] or message_id <= (known["manifest_message"] or 0):
                return None
            print(f"Two PCs repaired archive {known['id']} independently. Using the later repair. Verify it again.")
        elif revision != current + 1 or parent != binding["manifest_sha256"]:
            print(f"Skipped conflicting repair history for archive {known['id']}.")
            return None
    mc.move_binding(db, known["id"], info, message_id)
    return "updated"


def repair_history(db, manifests: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """Order distinct repairs by revision and reject broken links in the available history."""
    # Reposting an old document must not give it priority over a repair.
    unique = {}
    for mid, doc in manifests:
        unique.setdefault(doc["manifest_sha256"], (mid, doc))
    chain = []
    # An earlier channel message may have disappeared after this PC saved its binding.
    local = mc.latest_binding(db, manifests[0][1]["archive_id"])
    for mid, doc in sorted(unique.values(), key=lambda item: (item[1]["storage"]["binding_revision"], item[0])):
        storage = doc["storage"]
        if local and storage["binding_revision"] < local["binding_revision"]:
            continue
        if chain:
            prev = chain[-1][1]
            delta = storage["binding_revision"] - prev["storage"]["binding_revision"]
            parent = storage["supersedes_manifest_sha256"]
            if (delta > 1 or doc["inventory_sha256"] != prev["inventory_sha256"]
                    or (delta == 1 and parent != prev["manifest_sha256"])
                    or (delta == 0 and parent != prev["storage"]["supersedes_manifest_sha256"])):
                print(f"Skipped conflicting manifest in message {mid}.")
                continue
            if delta == 0:
                # Independent repairs of one parent converge on the later channel post.
                chain.pop()
        chain.append((mid, doc))
    return chain


def merge(db, manifests: list[tuple[int, dict]]) -> tuple[str | None, int | None]:
    """Bring one archive up to date. Returns ("added" or "updated" or None, its number here)."""
    if manifests[0][1]["manifest_version"] == 2:
        manifests = repair_history(db, manifests)
        if not manifests:
            return None, None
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
            matches = m["manifest_version"] == 1 if old else m["archive_id"] == newest["archive_id"]
            if not matches:
                continue
            if mc.recall(db, "repair:" + m["archive_id"]):
                print(f"Finish repairing archive {m['id']} before syncing its parts.")
                return None, m["id"]
            if old:
                return add_files(db, m, files), m["id"]
            # Follow each link from our local revision, even after several repairs offline.
            result = None
            for mid, doc in manifests:
                if newer_binding(db, m, doc, mid):
                    result = "updated"
            return result, m["id"]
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
    db, results, newest = mv.open_db(), [], True
    try:
        print("Reading the list of models in the channel...")
        manifests, skipped = await channel_manifests(client, cfg["channel"])
        group = await mv_group.known(client, db, cfg)
        if group:
            try:
                more, unread = await channel_manifests(client, group.chat, own=True)
                manifests, skipped = [*manifests, *more], skipped + unread
            except (errors.RPCError, ValueError):
                print("The storage group can't be opened now, so only the channel was read.")
                group, newest = None, False
        archives: dict[tuple, list] = {}
        for message_id, info in manifests:
            name = (info["archive_id"],) if info["archive_id"] else (info["repo"], info["revision"])
            archives.setdefault((info["channel"], *name), []).append((message_id, info))
        progress = mv.CountProgress(len(archives), "Syncing archives")
        for group_of in archives.values():
            result, number = merge(db, group_of)
            progress.add(1)
            if number and result and group and (topic := group_of[-1][1]["topic"]):
                with db:
                    mv_group.note_topic(db, number, topic)
            if result:
                results.append(result)
                mv.log_event(db, number, "synced", {"added": "found in the channel",
                                                    "updated": "newer details found in the channel"}[result])
                print(f"  {result:<8} {mv.model_label(mv.find_model(db, str(number)))}")
        if archives:
            progress.finish()
        moved = 0
        if group:
            try:
                moved = await mv_group.read_cards(client, db, group)
                await mv_group.update_cards(client, db, group)
            except errors.RPCError:
                print("The list in the storage group couldn't be read now. The next sync tries again.")
                newest = False
        with db:
            mc.remember(db, "last_sync", mv.now())
        if newest:               # otherwise another PC may have chosen something newer
            await mv_publish.show_categories(db)
    finally:
        db.close()
        await client.disconnect()
    said = [f"{word} {models(results.count(word.lower()))}." for word in ("Added", "Updated") if word.lower() in results]
    if moved:
        said.append(f"Changed the category of {models(moved)}.")
    if not said:
        said.append("Nothing new.")
    if skipped:
        said.append(f"{skipped} manifest{'s' if skipped != 1 else ''} skipped because they couldn't be read.")
    print(" ".join(said))
