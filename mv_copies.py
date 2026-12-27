"""Second copies: a private Hugging Face copy, or files on an external drive.

Restore and repair also come here to find a copy that still works.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
from pathlib import Path

import httpx2
from huggingface_hub.errors import HfHubHTTPError, RepositoryNotFoundError
from telethon import errors

import modelvault as mv

PRIVATE_LIMIT = 100_000_000_000      # free private storage on Hugging Face
WAIT_CHECKS, WAIT_SECONDS = 120, 15  # up to half an hour for Hugging Face to finish copying
NAMES = {"telegram": "Telegram", "drive": "the drive copy", "mirror": "the private Hugging Face copy",
         "original": "the original on Hugging Face"}


# ---------------------------------------------------------------- reading from any copy

class Telegram:
    kind = "telegram"

    def __init__(self, m):
        self.m, self.client = m, None

    async def open(self):
        self.client = await mv.connect(mv.load_config())

    async def part(self, f, p, progress, start=0, sha=None):
        messages = await mv.get_part_messages(self.client, self.m["channel"], [p])
        async for data in mv.read_part(self.client, messages[p["message_id"]], p, progress, start, sha):
            yield data

    async def close(self):
        if self.client:
            await self.client.disconnect()


class Drive:
    kind = "drive"

    def __init__(self, folder: Path):
        self.folder = folder

    async def open(self):
        if not self.folder.is_dir():
            raise mv.SourceError(f"{self.folder} isn't connected")

    def reader(self, f):
        async def read(offset, length):
            with open(mv.safe_target(self.folder, f["path"]), "rb") as src:
                src.seek(offset)
                while length and (data := src.read(min(mv.BLOCK, length))):
                    length -= len(data)
                    yield data
        return read

    async def part(self, f, p, progress, start=0, sha=None):
        stream = self.reader(f)(p["offset"] + start, p["size"] - start)
        async for data in mv.checked(stream, p, progress, sha, f"{mv.shown(f['path'])} on the drive"):
            yield data

    async def close(self):
        pass


class Hub:
    def __init__(self, kind: str, repo: str, commit: str):
        self.kind, self.repo, self.commit, self.http = kind, repo, commit, None

    async def open(self):
        self.http = mv.web_client()

    def reader(self, f):
        return mv.hf_source(self.http, self.repo, self.commit, f["path"])

    async def part(self, f, p, progress, start=0, sha=None):
        stream = self.reader(f)(p["offset"] + start, p["size"] - start)
        async for data in mv.checked(stream, p, progress, sha, f"{mv.shown(f['path'])} on Hugging Face"):
            yield data

    async def close(self):
        if self.http:
            await self.http.aclose()


async def guarded(source, *args):
    """Read from a copy, turning its own problems into SourceError.

    An error while writing the result (a full disk, say) isn't raised in here, so
    it is never mistaken for a bad copy.
    """
    try:
        async for data in source.part(*args):
            yield data
    except (errors.RPCError, OSError, httpx2.HTTPError, asyncio.TimeoutError) as e:
        raise mv.SourceError(f"{e or type(e).__name__}")


def model_copies(db, model_id: int) -> list:
    return db.execute("SELECT * FROM copies WHERE model_id=? ORDER BY id", (model_id,)).fetchall()


class Sources:
    """Every place a model can be read from, best first. Opened only when needed."""

    def __init__(self, db, m, only: str | None = None, skip=()):
        rows = model_copies(db, m["id"])
        found = [Telegram(m),
                 *(Drive(Path(r["location"])) for r in rows if r["kind"] == "drive"),
                 *(Hub("mirror", r["location"], r["commit_id"]) for r in rows
                   if r["kind"] == "mirror" and r["status"] in ("ready", "partial")),
                 Hub("original", m["repo"], m["commit_id"])]
        self.usable = [s for s in found if s.kind not in skip and only in (None, s.kind)]
        if not self.usable:
            raise mv.VaultError(f"There is no {NAMES[only].removeprefix('the ')} of this model.")
        self.opened, self.problems, self.used = [], {}, set()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        for s in self.opened:
            await s.close()

    def drop(self, source, problem) -> None:
        self.usable.remove(source)
        self.note(source, problem)

    def note(self, source, problem) -> None:
        if source.kind not in self.problems:
            print(f"\n{NAMES[source.kind][0].upper()}{NAMES[source.kind][1:]} can't be used for this: {problem}")
        self.problems[source.kind] = str(problem)

    async def ready(self):
        """Usable copies in order, opening each the first time it is reached."""
        for s in list(self.usable):
            if s not in self.opened:
                try:
                    self.opened.append(s)
                    await s.open()
                except (mv.VaultError, errors.RPCError, OSError, asyncio.TimeoutError) as e:
                    self.drop(s, e)
                    continue
            yield s

    def none_left(self, f) -> mv.VaultError:
        tried = "\n".join(f"  {NAMES[kind]}: {problem}" for kind, problem in self.problems.items())
        return mv.DamagedError(f"No working copy of {mv.shown(f['path'])} was found.\n{tried}\n"
                               "If that was a connection problem, run the same command to continue.")

    async def restore_part(self, f, p, out, whole, progress):
        """Write one part from the first copy that has it intact."""
        async for s in self.ready():
            before = progress.done
            try:
                result = await mv.restore_part(lambda start, sha: guarded(s, f, p, progress, start, sha),
                                               p, out, whole, progress)
            except mv.DamagedError as e:          # only this part is bad
                self.note(s, e)
            except mv.SourceError as e:           # the whole copy is out of reach
                self.drop(s, e)
            else:
                if s.kind not in self.used and s.kind != "telegram":
                    print(f"\nReading from {NAMES[s.kind]}.")
                self.used.add(s.kind)
                return result
            progress.done = before
        raise self.none_left(f)


# ---------------------------------------------------------------- export to a drive

def save_copy(db, m, kind: str, location: str, commit: str, status: str) -> None:
    with db:
        db.execute("INSERT INTO copies(model_id, kind, location, commit_id, status, created) VALUES(?,?,?,?,?,?) "
                   "ON CONFLICT(model_id, kind, location) DO UPDATE SET commit_id=excluded.commit_id, "
                   "status=excluded.status", (m["id"], kind, location, commit, status, mv.now()))


def set_status(db, copy, status: str) -> None:
    with db:
        db.execute("UPDATE copies SET status=? WHERE id=?", (status, copy["id"]))


async def cmd_export(args) -> None:
    db = mv.open_db()
    m = mv.find_model(db, args.model)
    files = mv.model_files(db, m["id"])
    await mv.cmd_restore(args)
    folder = mv.restore_folder(args.folder, m)
    print("Reading the drive back to check it...")
    if bad := [f["path"] for f in files if not mv.disk_matches(mv.safe_target(folder, f["path"]), f)]:
        raise mv.VaultError(f"The drive didn't keep these files correctly: {mv.shown(', '.join(bad))}. "
                            "It may be failing, so don't rely on this copy.")
    manifest = mv.make_manifest(db, m)
    (folder / mv.manifest_name(db, m)).write_text(
        json.dumps(manifest, indent=1, ensure_ascii=False), "utf-8")
    save_copy(db, m, "drive", str(folder.resolve()), m["commit_id"], "ready")
    mv.log_event(db, m["id"], "copied", f"to {folder.resolve()}")
    print("This drive now holds a checked second copy. Restore and repair will use it if Telegram can't.")


# ---------------------------------------------------------------- private Hugging Face copy

@contextlib.contextmanager
def hub_errors():
    try:
        yield
    except HfHubHTTPError as e:
        code = e.response.status_code if e.response is not None else None
        if code in (401, 403):
            raise mv.VaultError("Hugging Face refused that. Your token needs write access, and gated models "
                                "need their terms accepted first. To log in again: hf auth login")
        raise mv.VaultError(f"Hugging Face didn't accept that: {mv.shown(e)}")
    except httpx2.HTTPError as e:
        raise mv.VaultError(f"Couldn't reach Hugging Face: {type(e).__name__}")


def mirror_name(repo: str) -> str:
    """A name Hugging Face accepts: up to 96 characters, no doubled dashes or dots."""
    name = re.sub(r"[^\w.\-]", "-", repo)
    return re.sub(r"([-.])[-.]+", r"\1", name)[:96].strip("-.")


def private_storage(api, me: str) -> int:
    """Bytes already used by this account's private models and datasets."""
    total = 0
    for listing, details in ((api.list_models, api.model_info), (api.list_datasets, api.dataset_info)):
        for r in listing(author=me):
            if r.private:
                total += details(r.id, expand=["usedStorage"]).used_storage or 0
    return total


def compare_mirror(files, repo: str, commit: str) -> tuple[str, list[str]]:
    """(version to read, archived files that version doesn't have)."""
    best = None
    for revision in (commit, None):       # the copy keeps the history, so look for the archived version first
        try:
            info = mv.inspect_repo(repo, revision)
        except mv.VaultError:
            continue
        have = {f["path"]: f for f in info["files"]}
        missing = []
        for f in files:
            copy = have.get(f["path"])
            if copy is None:
                missing.append(f["path"])
            elif copy["sha256"] is not None:
                # LFS files carry a SHA-256 on the hub; compare that.
                if f["sha256"] != copy["sha256"]:
                    missing.append(f["path"])
            elif f["git_sha1"] != copy["git_sha1"]:
                # Small non-LFS files only expose a git blob SHA-1 on the hub;
                # archived files also have a computed SHA-256 now.
                missing.append(f["path"])
        if best is None or len(missing) < len(best[1]):
            best = info["commit"], missing
    if best is None:
        raise mv.VaultError(f"{repo} can't be read on Hugging Face. It may have been deleted.")
    return best


async def downloadable(http, repo: str, commit: str, path: str) -> bool:
    """Ask for one byte. Files that are still being copied can't be downloaded yet."""
    headers = {"Range": "bytes=0-0", "Accept-Encoding": "identity"}
    if token := mv.get_token():
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with http.stream("GET", mv.hf_hub_url(repo, path, revision=commit), headers=headers) as r:
            return r.status_code in (200, 206)
    except httpx2.HTTPError:
        return False


async def check_mirror(files, repo: str, commit: str) -> tuple[str, list[str], list[str]]:
    """(version, files that don't match, files that can't be downloaded yet)."""
    with hub_errors():
        if not mv.HfApi().model_info(repo).private:
            raise mv.VaultError(f"{repo} is not private. Make it private in its settings on Hugging Face, or delete it.")
    version, missing = await asyncio.to_thread(compare_mirror, files, repo, commit)
    there = [f["path"] for f in files if f["size"] and f["path"] not in missing]
    return version, missing, await still_copying(repo, version, there)


async def still_copying(repo: str, version: str, paths: list[str]) -> list[str]:
    async with mv.web_client() as http:
        return [p for p in paths if not await downloadable(http, repo, version, p)]


async def finish_mirror(db, m, files, repo: str) -> None:
    print("Waiting for Hugging Face to finish copying. You can stop with Ctrl+C and run this again later.")
    version, missing, waiting = await check_mirror(files, repo, m["commit_id"])
    for _ in range(WAIT_CHECKS):
        if not waiting:
            break
        await asyncio.sleep(WAIT_SECONDS)
        waiting = await still_copying(repo, version, waiting)
    if waiting:
        raise mv.VaultError(f"Hugging Face is still copying {len(waiting)} files. "
                            f"Run `mirror {m['id']}` again later to check.")
    save_copy(db, m, "mirror", repo, version, "partial" if missing else "ready")
    mv.log_event(db, m["id"], "copied", f"to {repo} on Hugging Face")
    print(f"\nPrivate copy: https://huggingface.co/{repo}")
    if missing:
        print("It has a newer version, so these archived files can't be restored from it:")
        for path in missing:
            print(f"  {mv.shown(path)}")
    else:
        print("Its listed hashes match your archive, and every file can be downloaded.")


def plan_mirror(api, m, me: str, args) -> bool:
    """Show what would be copied and ask. Returns False if the owner says no."""
    try:
        info = mv.inspect_repo(m["repo"], None)
    except mv.VaultError as e:
        raise mv.VaultError(f"{e}\nHugging Face can only copy a model that is still there. "
                            f"Use `export {m['id']} <drive>` instead.")
    size = api.model_info(m["repo"], expand=["usedStorage"]).used_storage or sum(f["size"] for f in info["files"])
    used = private_storage(api, me)
    print(f"\n{m['repo']}\n  copies the whole repo with its history: {mv.human(size)}\n"
          f"  your private storage: {mv.human(used)} used of about {mv.human(PRIVATE_LIMIT)}")
    if size + used > PRIVATE_LIMIT:
        raise mv.VaultError(f"That would come to {mv.human(size + used)}, over the free private limit. "
                            "Nothing was copied.")
    if info["commit"] != m["commit_id"]:
        print(f"  The original has changed since you archived it (now {info['commit'][:12]}, archived "
              f"{m['commit_id'][:12]}).\n  The copy will start from the current version.")
        if not args.accept_newer:
            if args.yes:
                raise mv.VaultError("Add --accept-newer if you want a copy of the newer version.")
            if input("Copy the newer version anyway? [y/N] ").strip().lower() not in ("y", "yes"):
                return False
    return args.yes or input(f"Make a private copy at {me}/{mirror_name(m['repo'])}? [y/N] "
                             ).strip().lower() in ("y", "yes")


def repo_exists(api, repo: str) -> bool:
    try:
        api.model_info(repo)
        return True
    except RepositoryNotFoundError:
        return False


async def cmd_mirror(args) -> None:
    db = mv.open_db()
    m = mv.find_model(db, args.model)
    files = mv.model_files(db, m["id"])
    if m["status"] == "incomplete":
        raise mv.VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
    if not mv.get_token():
        raise mv.VaultError("A private copy needs your Hugging Face login. In your own terminal, run "
                            "`.venv\\Scripts\\hf auth login` with a token that has write access.")
    api = mv.HfApi()
    with hub_errors():
        me = api.whoami()["name"]
        repo = f"{me}/{mirror_name(m['repo'])}"
        known = any(c["kind"] == "mirror" and c["location"] == repo for c in model_copies(db, m["id"]))
        exists = repo_exists(api, repo)
        if exists and not known:
            raise mv.VaultError(f"You already have a repo called {repo} that ModelVault didn't make, "
                                "so nothing was changed.")
        if not exists:
            if not plan_mirror(api, m, me, args):
                print("Nothing was copied.")
                return
            # Saved first, so an interrupted copy is recognised next time.
            save_copy(db, m, "mirror", repo, m["commit_id"], "pending")
            api.duplicate_repo(m["repo"], repo, private=True)
    await finish_mirror(db, m, files, repo)


# ---------------------------------------------------------------- checking copies

async def check_copy(db, m, files, copy) -> str:
    """A sentence about a healthy copy. Raises VaultError for any other kind."""
    if copy["kind"] == "drive":
        folder = Path(copy["location"])
        if not folder.is_dir():
            raise mv.VaultError("that drive isn't connected, so it wasn't checked")
        bad = [f["path"] for f in files if not mv.disk_matches(mv.safe_target(folder, f["path"]), f)]
        set_status(db, copy, "damaged" if bad else "ready")
        if bad:
            raise mv.VaultError(f"missing or changed: {mv.shown(', '.join(bad))}")
        return "every file matches"
    _, missing, waiting = await check_mirror(files, copy["location"], m["commit_id"])
    if waiting:
        raise mv.VaultError(f"{len(waiting)} files can't be downloaded yet")
    if missing:
        raise mv.VaultError(f"it has different versions of: {mv.shown(', '.join(missing))}")
    return "its listed hashes match"


async def cmd_copies(args) -> int:
    db = mv.open_db()
    m = mv.find_model(db, args.model)
    files, found, failed = mv.model_files(db, m["id"]), model_copies(db, m["id"]), 0
    if not found:
        print(f"No second copies yet. Make one with `export {m['id']} <drive>` or `mirror {m['id']}`.")
    for copy in found:
        try:
            print(f"  {copy['location']}: {await check_copy(db, m, files, copy)}")
        except mv.VaultError as e:
            failed = 1
            print(f"  {copy['location']}: {e}", file=sys.stderr)
    return failed
