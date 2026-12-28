"""Watching the originals on Hugging Face, and repairing damaged archives."""
from __future__ import annotations

import httpx2
from huggingface_hub.errors import (
    DisabledRepoError, GatedRepoError, HfHubHTTPError, RepositoryNotFoundError, RevisionNotFoundError,
)

import modelvault as mv
import mv_catalogue as mc
import mv_copies
import mv_group

# A public repo that should always exist. If it seems missing too, the network is lying.
KNOWN_REPO = "openai-community/gpt2"

WORDS = {"live": "live", "changed": "changed", "gone": "gone or private", "unknown": "unknown",
         "archived": "archived", "verified": "verified", "damaged": "damaged", "repaired": "repaired",
         "copied": "second copy", "imported": "imported", "synced": "synced",
         "published": "made public", "unpublished": "taken down"}

SENTENCES = {"live": "is still online and unchanged", "changed": "has changed since you archived it",
             "gone": "is gone or private", "unknown": "couldn't be checked just now"}


# What `events` calls each answer. Only a clear answer counts as gone.
KINDS = {"available": "live", "gated": "live", "changed": "changed", "missing_or_private": "gone", "disabled": "gone"}


def ask_original(repo: str, commit: str) -> dict:
    """{"state", "detail", "latest", "renamed"} for one original. The states are mc.UPSTREAM_STATES."""
    def answer(state, detail="", latest=None, renamed=None):
        return {"state": state, "detail": detail, "latest": latest, "renamed": renamed}
    try:
        info = mv.HfApi().model_info(repo)
    except GatedRepoError:
        return answer("gated", "now gated")
    except RepositoryNotFoundError:      # Hugging Face doesn't say which of the two it is
        return answer("missing_or_private", "Hugging Face says it doesn't exist or is private")
    except DisabledRepoError:
        return answer("disabled", "disabled by Hugging Face")
    except HfHubHTTPError as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        if code == 429:
            return answer("rate_limited", "Hugging Face asked for a break")
        return answer("unknown", f"couldn't check: {type(e).__name__}")
    except (httpx2.HTTPError, OSError) as e:
        return answer("network_error", f"couldn't check: {type(e).__name__}")
    except ValueError as e:
        return answer("unknown", f"couldn't check: {type(e).__name__}")
    renamed = info.id if info.id != repo else None
    notes = [f"renamed to {info.id}"] if renamed else []
    if info.sha != commit:
        try:
            mv.HfApi().model_info(repo, revision=commit)
        except RevisionNotFoundError:
            notes.append("your version is no longer there")
        except (HfHubHTTPError, httpx2.HTTPError, OSError, ValueError):
            pass
        return answer("changed", ", ".join([f"now at version {info.sha[:12]}", *notes]), info.sha, renamed)
    if info.gated:
        return answer("gated", ", ".join(["now gated", *notes]), info.sha, renamed)
    return answer("available", ", ".join(notes), info.sha, renamed)


def network_is_honest() -> bool:
    try:
        mv.HfApi().model_info(KNOWN_REPO)
        return True
    except (HfHubHTTPError, httpx2.HTTPError, OSError, ValueError):
        return False


def save_check(db, m, found: dict) -> None:
    with db:
        db.execute("INSERT INTO upstream_checks(repo, commit_id, state, latest_commit, renamed_to, detail, checked_at) "
                   "VALUES(?,?,?,?,?,?,?)", (m["repo"], m["commit_id"], found["state"], found["latest"], found["renamed"],
                                             found["detail"], mv.now()))
        db.execute("INSERT INTO events(model_id, at, kind, detail) VALUES(?,?,?,?)",
                   (m["id"], mv.now(), KINDS.get(found["state"], "unknown"), found["detail"]))


def cmd_check(args) -> None:
    db = mv.open_db()
    if args.model:
        models = [mv.find_model(db, args.model)]
    else:
        models = db.execute("SELECT * FROM models WHERE status != 'incomplete' ORDER BY id").fetchall()
    if not models:
        print("The vault is empty, so there is nothing to check.")
    honest = None
    for m in models:
        found = ask_original(m["repo"], m["commit_id"])
        if found["state"] == "missing_or_private":
            honest = network_is_honest() if honest is None else honest
            if not honest:
                found |= {"state": "network_error", "detail": "Hugging Face isn't answering normally"}
        save_check(db, m, found)
        result, detail = KINDS.get(found["state"], "unknown"), found["detail"]
        print(f"{m['id']:>4}  {WORDS[result]:<15}  {m['repo']}" + (f"  ({mv.shown(detail)})" if detail else ""))
        if found["state"] == "rate_limited" and not args.model:
            print("Hugging Face asked for a break, so the rest wasn't checked. Try again in an hour.")
            break
    if args.model:
        print(f"The original {SENTENCES[result]}.")


def timeline(db, m) -> list[dict]:
    """Events oldest first, with repeated identical check results folded together."""
    rows = [dict(r) for r in db.execute("SELECT at, kind, detail FROM events WHERE model_id=? ORDER BY id",
                                        (m["id"],))]
    kinds = {r["kind"] for r in rows}
    # Models saved before the events table existed only have these two dates.
    if not kinds & {"archived", "imported"}:
        rows.insert(0, {"at": m["created"], "kind": "archived", "detail": ""})
    if m["verified_at"] and "verified" not in kinds:
        rows.append({"at": m["verified_at"], "kind": "verified", "detail": ""})
        rows.sort(key=lambda r: r["at"])
    folded: list[dict] = []
    for r in rows:
        last = folded[-1] if folded else None
        if last and r["kind"] in ("live", "changed", "gone", "unknown") and \
                (r["kind"], r["detail"]) == (last["kind"], last["detail"]):
            last["until"], last["checks"] = r["at"], last["checks"] + 1
        else:
            folded.append({**r, "detail": r["detail"] or "", "until": r["at"], "checks": 1})
    return folded


def cmd_history(args) -> None:
    db = mv.open_db()
    m = mv.find_model(db, args.model)
    print(f"{m['repo']} @ {m['commit_id'][:12]}")
    for e in timeline(db, m):
        more = f"  ({e['checks']} checks, last {e['until'][:16].replace('T', ' ')})" if e["checks"] > 1 else ""
        print(f"  {e['at'][:16].replace('T', ' ')} UTC  {WORDS.get(e['kind'], e['kind']):<15}  "
              f"{mv.shown(e['detail'])}{more}".rstrip())


async def bad_parts(client, channel, parts, progress) -> list:
    """Read every part back and return the ones that are missing or changed."""
    bad = []
    for p in parts:
        before = progress.done
        try:
            messages = await mv.get_part_messages(client, channel, [p])
            async for _ in mv.read_part(client, messages[p["message_id"]], p, progress):
                pass
        except mv.DamagedError:
            bad.append(p)
            progress.done = before
            progress.add(p["size"])
    return bad


async def replace_part(client, db, m, f, part, read, progress) -> None:
    msg_id, sha, _ = await mv.send_part(client, m["channel"], read, f, part["idx"],
                                        mv.model_label(m), progress, mv.FileHash(f["size"]), mv_group.topic_of(db, m))
    if sha != part["sha256"]:
        await client.delete_messages(m["channel"], [msg_id])     # only the part just uploaded
        raise mv.SourceError(f"What Hugging Face sent for {mv.shown(f['path'])} isn't the archived version, "
                             "so nothing was replaced.")
    with db:
        db.execute("UPDATE parts SET message_id=? WHERE file_id=? AND idx=?", (msg_id, f["id"], part["idx"]))
        key = "repair:" + mc.snapshot_for_model(db, m["id"])["archive_id"]
        mc.remember(db, key, str(int(mc.recall(db, key) or 0) + 1))


async def repair_part(sources, client, db, m, f, part, progress) -> None:
    """Upload one part again from the first other copy that has it intact."""
    async for s in sources.ready():
        before = progress.done
        try:
            if s.kind == "drive":        # cheap to check first, so a bad copy is never uploaded
                async for _ in mv_copies.guarded(s, f, part, mv.Progress(part["size"], "Checking the drive")):
                    pass
            await replace_part(client, db, m, f, part, s.reader(f), progress)
            return
        except mv.DamagedError as e:
            sources.note(s, e)
        except mv.SourceError as e:
            progress.done = before
            sources.note(s, e)
    raise sources.none_left(f)


async def cmd_repair(args) -> None:
    db = mv.open_db()
    try:
        m = mv.find_model(db, args.model)
        files = mv.model_files(db, m["id"])
        if not all(mv.file_complete(db, f) for f in files):
            raise mv.VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
        snap = mc.snapshot_for_model(db, m["id"])
        if snap is None:
            raise mv.VaultError("This archive has no catalogue snapshot.")
        if snap["state"] == "incomplete":
            raise mv.VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
        archive_id = snap["archive_id"]
        cfg = mv.load_config()
        client = await mv.connect(cfg)
        try:
            scan = mv.Progress(sum(f["size"] for f in files), "Looking for damage")
            bad = [(f, p) for f in files
                   for p in await bad_parts(client, m["channel"], mv.file_parts(db, f["id"]), scan)]
            scan.finish()
            if not bad:
                pending = mc.recall(db, "repair:" + archive_id)
                # Older versions replaced parts without recording a pending repair.
                if not pending and snap["manifest_version"] == 2 and m["status"] == "damaged":
                    latest = mc.latest_binding(db, archive_id)
                    if latest:
                        doc = mc.build_v2_manifest_for_snapshot(
                            db, m["id"], m["channel"], latest["binding_revision"],
                            latest["supersedes_manifest_sha256"])
                        pending = mc.manifest_sha256_of(doc) != latest["manifest_sha256"]
                if pending:
                    await mv.post_manifest(client, db, m)
                    print(f"Finished the interrupted repair. Run: python modelvault.py verify {m['id']}")
                else:
                    print("Nothing needs repairing. Every part is there and matches its checksum.")
                return
            with db:
                mc.mark_model_damaged(db, m["id"])
                db.execute("INSERT INTO events(model_id, at, kind, detail) VALUES(?,?,?,?)",
                           (m["id"], mv.now(), "damaged", "found while repairing"))
            size = sum(p["size"] for _, p in bad)
            for f, p in bad:
                print(f"  bad: {mv.shown(f['path'])}, part {p['idx'] + 1}")
            if not args.yes and input(f"Upload {len(bad)} parts again ({mv.human(size)})? [Y/n] "
                                      ).strip().lower() not in ("", "y", "yes"):
                print("Nothing was uploaded.")
                return
            await mv_group.place(client, db, cfg, m)
            progress = mv.Progress(size, "Repairing")
            async with mv_copies.Sources(db, m, skip=("telegram",)) as sources:
                for f, p in bad:
                    await repair_part(sources, client, db, m, f, p, progress)
            progress.finish()
            await mv.post_manifest(client, db, m)
            print(f"Repaired {len(bad)} parts. The damaged messages are still in the channel, and "
                  "you can delete them yourself.")
            print(f"To confirm the whole model: python modelvault.py verify {m['id']}")
        finally:
            await client.disconnect()
    finally:
        db.close()
