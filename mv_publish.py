"""Makes a stored model public, and takes it down again.

The model is read from Telegram and streamed into a release of one public GitHub repo, without
touching the disk. `models.json` in that repo lists what is public, and the download site reads it.
The channel stays private: only file names, sizes and hashes go into the list.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import math
import os
import re
from pathlib import PurePosixPath
from urllib.parse import quote

from huggingface_hub.errors import DisabledRepoError, GatedRepoError, HfHubHTTPError, RepositoryNotFoundError
from telethon import errors

import modelvault as mv
import mv_catalogue as mc
import mv_categories
import mv_details
import mv_watch

API, UPLOADS = "https://api.github.com", "https://uploads.github.com"
LIST = "models.json"
LIST_VERSION = 1
MAX_ASSETS = 1000                # per release, set by GitHub
LONGEST_WAIT = 120               # seconds to sit out a break GitHub asks for. Longer ones are reported
EMPTY = hashlib.sha256(b"").hexdigest()
REPO_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
KEY_SHAPE = re.compile(r"github_pat_[A-Za-z0-9_]{30,300}")
# Visitors get these names inside commands they paste into a terminal.
SAFE_NAME = re.compile(r"[A-Za-z0-9_.+()=,@ -]+")
# Licences that let anyone pass the files on. Others, like Llama's or Gemma's, add conditions a person has to check.
SHAREABLE = {"apache-2.0", "mit", "bsd", "bsd-2-clause", "bsd-3-clause", "bsd-3-clause-clear", "isc", "zlib", "unlicense",
             "cc0-1.0", "cc-by-2.0", "cc-by-2.5", "cc-by-3.0", "cc-by-4.0", "cc-by-sa-3.0", "cc-by-sa-4.0",
             "afl-3.0", "artistic-2.0", "ms-pl", "ncsa", "postgresql", "wtfpl"}


# ---------------------------------------------------------------- the repo and its key

def settings_file():
    return mv.HOME / "github.json"


def save_settings(repo: str, key: str) -> None:
    if os.name == "nt":
        key = "dpapi:" + base64.b64encode(mv.dpapi("Protect", key.encode())).decode()
    fresh = mv.HOME / "github.new"
    fresh.write_text(json.dumps({"repo": repo, "key": key}), "utf-8")
    if os.name != "nt":
        fresh.chmod(0o600)
    os.replace(fresh, settings_file())


def load_settings() -> dict:
    try:
        saved = json.loads(settings_file().read_text("utf-8"))
        repo, key = saved["repo"], saved["key"]
        if key.startswith("dpapi:"):
            key = mv.dpapi("Unprotect", base64.b64decode(key[6:])).decode()
    except FileNotFoundError:
        raise mv.VaultError("Publishing isn't set up on this computer. Run: python modelvault.py setup --github")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise mv.VaultError("The saved GitHub key can't be read here. Run: python modelvault.py setup --github")
    return {"repo": repo, "key": key}


# ---------------------------------------------------------------- what would be published

def asset_names(paths: list[str]) -> dict[str, str]:
    """path -> a file name GitHub keeps as it is. Refuses paths that aren't safe to show in a command."""
    names, taken = {}, set()
    for path in paths:
        pieces = path.split("/")
        if any(not SAFE_NAME.fullmatch(p) or p in (".", "..") or p[0] in "- " or p[-1] in ". " for p in pieces):
            raise mv.VaultError(f"The file name {mv.shown(path)!r} has characters that aren't safe to publish.")
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", path)
        if name[0] == ".":           # GitHub puts "default" in front of these
            name = f"_{name}"
        start, n = name, 2
        while name.lower() in taken:
            name, n = f"{n}_{start}", n + 1
        taken.add(name.lower())
        names[path] = name
    return names


def describe(db, m) -> dict:
    """The public entry for a model, which is the same on every computer that has it."""
    files = sorted(mv.model_files(db, m["id"]), key=lambda f: f["path"])
    if m["status"] == "incomplete" or not all(mv.file_complete(db, f) for f in files):
        raise mv.VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
    names, found = asset_names([f["path"] for f in files]), []
    for f in files:
        parts = mv.file_parts(db, f["id"])
        sha = f["sha256"] or (EMPTY if not parts else parts[0]["sha256"] if len(parts) == 1 else None)
        if sha is None or (len(parts) == 1 and parts[0]["sha256"] != sha):
            raise mv.VaultError(f"The checksums saved for {mv.shown(f['path'])} don't agree. "
                                f"Run: python modelvault.py verify {m['id']}")
        name = names[f["path"]]
        found.append({"path": f["path"], "size": f["size"], "sha256": sha, "parts": [
            {"name": name if len(parts) == 1 else f"{name}.part{p['idx'] + 1:03d}", "size": p["size"],
             "sha256": p["sha256"]} for p in parts]})
    if sum(len(f["parts"]) for f in found) > MAX_ASSETS:
        raise mv.VaultError(f"This model has more than {MAX_ASSETS} files, which is GitHub's limit for one release.")
    contents = json.dumps([m["repo"], m["commit_id"], [[f["path"], f["size"], f["sha256"]] for f in found]])
    slug = re.sub(r"[^A-Za-z0-9]+", "-", m["repo"]).strip("-")[:60]
    return {"id": f"{slug}-{hashlib.sha256(contents.encode()).hexdigest()[:12]}", "repo": m["repo"],
            "commit": m["commit_id"], "license": m["license"], "size": sum(f["size"] for f in found), "files": found}


def about_model(db, m) -> dict:
    """What is known about the model itself, for the public page. Only facts that were saved, and nothing from this PC."""
    found = mv_details.known(db, m)
    facts = {"family": found["family"], **{name: found["facts"].get(name) for name in ("architecture", "parameters", "context", "task", "base")}}
    return with_category(db, m["repo"], {name: value for name, value in facts.items() if value})


def with_category(db, repo: str, about: dict) -> dict:
    """The facts with the category chosen on this PC. Without a choice here they stay as they are."""
    mine = mv_categories.get(db, repo)
    if mine is None:
        return about
    rest = {name: value for name, value in about.items() if name not in ("category", "uncensored")}
    return {**rest, "category": mine["category"], **({"uncensored": True} if mine["uncensored"] else {})}


def refusal(db, m) -> str | None:
    """Why this model may not be made public, judging by what was saved with it."""
    licence = (m["license"] or "").lower()
    if licence not in SHAREABLE:
        return (f"Its licence is {mv.shown(m['license'])}, which isn't on ModelVault's list of licences that clearly allow sharing."
                if licence else "It doesn't state a licence, so nothing says it may be shared.")
    snap = mc.snapshot_for_model(db, m["id"])
    if snap is not None and snap["gated"]:
        return "It was gated on Hugging Face, so it can't be made public."
    return None


def ask_original(repo: str) -> str:
    """"online" or "gone". Raises for anything that rules out publishing."""
    try:
        gated = mv.HfApi().model_info(repo).gated
    except GatedRepoError:
        gated = True
    except DisabledRepoError:
        raise mv.VaultError("Hugging Face disabled the original, so it can't be made public.")
    except RepositoryNotFoundError:
        if mv_watch.network_is_honest():
            return "gone"
        raise mv.VaultError("Hugging Face isn't answering normally, so ModelVault can't check whether this model is gated. "
                            "Try again later.")
    except (HfHubHTTPError, mv.httpx.HTTPError, OSError, ValueError) as e:
        raise mv.VaultError(f"Couldn't ask Hugging Face whether this model is gated ({type(e).__name__}). Try again later.")
    if gated:
        raise mv.VaultError("It is gated on Hugging Face, so it can't be made public.")
    return "online"


# ---------------------------------------------------------------- GitHub

class Busy(Exception):
    """GitHub had a problem that may be over in a moment."""


class GitHub:
    def __init__(self, cfg: dict):
        self.repo, self.key, self.http = cfg["repo"], cfg["key"], None

    async def __aenter__(self):
        self.http = mv.httpx.AsyncClient(timeout=mv.httpx.Timeout(60, connect=30, read=600))
        return self

    async def __aexit__(self, *_exc):
        await self.http.aclose()

    async def send(self, method: str, url: str, headers=None, **more):
        """One request, waiting out short breaks. Never raises with the key in the message."""
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", **(headers or {})}
        reply = await self.http.request(method, url, headers=headers, **more)
        if reply.status_code in (403, 429) and (wait := asked_to_wait(reply)):
            if wait > LONGEST_WAIT:
                raise mv.VaultError(f"GitHub asks for a break of {math.ceil(wait / 60)} minutes. "
                                    "Run the same command after that and it will continue.")
            await asyncio.sleep(wait)
            raise Busy("GitHub asked for a short break")
        if reply.status_code >= 500:
            raise Busy(f"GitHub had a problem ({reply.status_code})")
        if reply.status_code == 401:
            raise mv.VaultError("GitHub didn't accept the key. It may have expired or been cancelled. "
                                "Make a new one and run: python modelvault.py setup --github")
        if reply.status_code == 403:
            raise mv.VaultError(f"The key isn't allowed to change {self.repo}. It needs read and write access to its contents.")
        if 300 <= reply.status_code < 400:
            raise mv.VaultError(f"{self.repo} has moved on GitHub. Enter its new address with: python modelvault.py setup --github")
        return reply

    async def ask(self, method: str, path: str, ok=(200, 201, 204), **more):
        """A small request. Those that are safe to repeat are repeated after a connection problem."""
        for attempt in range(1, mv.TRIES + 1):
            try:
                reply = await self.send(method, f"{API}/repos/{self.repo}{path}", **more)
                break
            except (Busy, mv.httpx.TransportError) as e:
                if attempt == mv.TRIES or (method == "POST" and not isinstance(e, Busy)):
                    raise mv.VaultError(f"Couldn't reach GitHub: {str(e) or type(e).__name__}. Run the same command to continue.")
                await asyncio.sleep(min(2 ** attempt, 30))
        if reply.status_code not in ok:
            try:
                said = reply.json().get("message", "")
            except (ValueError, AttributeError):
                said = ""
            raise mv.VaultError(f"GitHub refused that ({reply.status_code}): {mv.shown(said)[:300]}")
        return reply

    async def pages(self, path: str) -> list[dict]:
        found, page = [], 1
        while True:
            rows = (await self.ask("GET", f"{path}?per_page=100&page={page}")).json()
            found += rows
            if len(rows) < 100:
                return found
            page += 1

    async def check_repo(self) -> dict:
        reply = await self.ask("GET", "", ok=(200, 404))
        if reply.status_code == 404:
            raise mv.VaultError(f"GitHub has no repo called {self.repo}, or the key can't see it.")
        info = reply.json()
        if info["private"]:
            raise mv.VaultError(f"{self.repo} is private, so nobody could download from it. Make it public on GitHub first.")
        return {"repo": info["full_name"], "expires": reply.headers.get("github-authentication-token-expiration")}

    async def check_writing(self) -> None:
        """Ask for a release without a name: GitHub refuses the key (403) or the missing name (422), and makes nothing."""
        await self.ask("POST", "/releases", ok=(422,), json={"draft": True})

    # the list of public models

    async def read_list(self) -> tuple[list[dict], str | None]:
        """(entries, version to replace). An empty list and None before anything was published."""
        reply = await self.ask("GET", f"/contents/{LIST}", ok=(200, 404))
        if reply.status_code == 404:
            return [], None
        file = reply.json()
        if file["encoding"] == "none":       # GitHub leaves out the contents of files over 1 MB
            data = (await self.ask("GET", f"/git/blobs/{file['sha']}")).json()["content"]
        else:
            data = file["content"]
        try:
            doc = json.loads(base64.b64decode(data))
            entries = doc["models"]
            if doc["version"] != LIST_VERSION or not all(isinstance(e["id"], str) for e in entries):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise mv.VaultError(f"{LIST} in {self.repo} isn't a list this ModelVault understands, so it wasn't changed.")
        return entries, file["sha"]

    async def change_list(self, change, message: str) -> None:
        """Save a changed list, starting again from the newest one if another PC was faster."""
        owner = self.repo.split("/")[0]
        # Without this, GitHub signs the commit with the account's own email address, which everyone could read.
        who = {"name": owner, "email": f"{owner}@users.noreply.github.com"}
        for attempt in range(1, mv.TRIES + 1):
            entries, version = await self.read_list()
            data = json.dumps({"version": LIST_VERSION, "models": change(entries)}, indent=1, ensure_ascii=False)
            reply = await self.ask("PUT", f"/contents/{LIST}", ok=(200, 201, 409, 422), json={
                "message": message, "content": base64.b64encode(data.encode()).decode(), "author": who, "committer": who,
                **({"sha": version} if version else {})})
            if reply.status_code < 400:
                return
            await asyncio.sleep(attempt)
        raise mv.VaultError(f"Another computer keeps changing {LIST}. Run the same command again.")

    # releases

    async def find_release(self, tag: str) -> dict | None:
        return next((r for r in await self.pages("/releases") if r["tag_name"] == tag), None)

    async def assets(self, release: dict) -> dict[str, dict]:
        return {a["name"]: a for a in await self.pages(f"/releases/{release['id']}/assets")}

    async def remove_release(self, tag: str) -> bool:
        release = await self.find_release(tag)
        if release:
            await self.ask("DELETE", f"/releases/{release['id']}", ok=(204, 404))
            await self.ask("DELETE", f"/git/refs/tags/{tag}", ok=(204, 404, 422))
        return release is not None

    async def stored(self, release: dict, part: dict) -> bool:
        """Whether GitHub holds exactly this part. Anything else under its name is removed."""
        for attempt in range(1, mv.TRIES + 1):
            asset = (await self.assets(release)).get(part["name"])
            if asset is None or asset["state"] != "uploaded" or asset.get("digest"):
                break
            await asyncio.sleep(2 * attempt)     # the checksum can come a moment after the upload
        if asset is None:
            return False
        if asset["state"] == "uploaded" and not asset.get("digest"):
            raise mv.VaultError(f"GitHub hasn't given a checksum for {part['name']} yet. Run the same command later to continue.")
        if same(asset, part):
            return True
        await self.ask("DELETE", f"/releases/assets/{asset['id']}", ok=(204, 404))
        return False

    async def upload(self, release: dict, part: dict, read, progress) -> None:
        """Stream one part into the release until GitHub's own checksum of it is right."""
        url = f"{UPLOADS}/repos/{self.repo}/releases/{release['id']}/assets?name={quote(part['name'])}"
        for attempt in range(1, mv.TRIES + 1):
            before, problem = progress.done, "its checksum is wrong"
            try:
                reply = await self.send("POST", url, content=read(), headers={
                    "Content-Type": "application/octet-stream", "Content-Length": str(part["size"])})
                if reply.status_code >= 400:
                    problem = f"GitHub refused it ({reply.status_code})"
            except (Busy, mv.httpx.TransportError) as e:
                problem = str(e) or type(e).__name__
            if await self.stored(release, part):
                progress.done = before + part["size"]
                return
            progress.done = before
            await asyncio.sleep(min(2 ** attempt, 30))
        raise mv.VaultError(f"Uploading {part['name']} to GitHub kept failing: {problem}. Run the same command to continue.")


def asked_to_wait(reply) -> int:
    """Seconds GitHub wants us to pause, or 0 if this isn't about speed."""
    if after := reply.headers.get("retry-after", ""):
        return int(after) if after.isdigit() else 60
    if reply.headers.get("x-ratelimit-remaining") == "0":
        reset = reply.headers.get("x-ratelimit-reset", "")
        return max(1, int(reset) - int(mv.time.time())) if reset.isdigit() else 60
    return 60 if reply.status_code == 429 or "rate limit" in reply.text.lower() else 0


def same(asset: dict | None, part: dict) -> bool:
    return bool(asset) and asset["state"] == "uploaded" and asset["size"] == part["size"] \
        and asset.get("digest") == f"sha256:{part['sha256']}"


# ---------------------------------------------------------------- publishing

async def from_telegram(client, m, p, progress, on_retry=None):
    """Stream one part out of the channel, carrying on after a lost connection.

    GitHub can't continue half an upload, so a short break here must not end it.
    """
    sha, done, failures = hashlib.sha256(), 0, 0
    while True:
        try:
            messages = await mv.get_part_messages(client, m["channel"], [p])
            async for data in mv.read_part(client, messages[p["message_id"]], p, progress, done, sha):
                yield data
                done += len(data)
                failures = 0
            return
        except errors.FloodWaitError as e:
            raise mv.VaultError(f"Telegram asked for a {e.seconds // 60 + 1} minute break. "
                                "Run the same command after that and it will continue.")
        except mv.DamagedError as e:
            raise mv.VaultError(f"{e}\nThe archive needs a repair before it can be published: "
                                f"python modelvault.py repair {m['id']}")
        except (OSError, asyncio.TimeoutError, errors.RPCError) as e:
            failures += 1
            if failures >= mv.TRIES:
                raise mv.VaultError(f"Lost the connection to Telegram: {str(e) or type(e).__name__}. "
                                    "Run the same command to continue.")
            if on_retry and not isinstance(e, errors.TimedOutError):      # those are in mv.SLOW already
                on_retry()
            await asyncio.sleep(min(2 ** failures, 30))


async def send_files(github, release, db, m, entry) -> None:
    """Upload everything the release doesn't have yet."""
    there = await github.assets(release)
    rows = {f["path"]: f for f in mv.model_files(db, m["id"])}
    progress = mv.Progress(entry["size"], "Publishing")
    progress.base = sum(p["size"] for f in entry["files"] for p in f["parts"] if same(there.get(p["name"]), p))
    retries, slow_before, client = 0, mv.SLOW.times, None

    def count_retry():
        nonlocal retries
        retries += 1

    try:
        for f in sorted(entry["files"], key=lambda f: f["size"]):
            whole, complete = mv.FileHash(f["size"]), True
            for part, p in zip(f["parts"], mv.file_parts(db, rows[f["path"]]["id"])):
                if same(there.get(part["name"]), part) or (part["name"] in there and await github.stored(release, part)):
                    progress.add(part["size"])
                    complete = False
                    continue
                client = client or await mv.connect(mv.load_config())
                trials = []

                async def read(p=p, whole=whole):
                    trials.append(whole.copy())
                    async for data in from_telegram(client, m, p, progress, count_retry):
                        trials[-1].update(data)
                        yield data
                await github.upload(release, part, read, progress)
                whole = trials[-1]
            if complete and whole.sha.hexdigest() != f["sha256"]:
                raise mv.DamagedError(f"{mv.shown(f['path'])} doesn't match the original, so nothing was made public.")
    finally:
        if client:
            await client.disconnect()
    progress.finish()
    retries += mv.SLOW.times - slow_before
    if retries:
        times = "once" if retries == 1 else f"{retries} times"
        print(f"Telegram was slow {times}, retried, nothing lost.")


def agreed(args, question: str) -> bool:
    return args.yes or input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


async def cmd_publish(args) -> None:
    with contextlib.closing(mv.open_db()) as db:
        await publish(db, args)


async def publish(db, args) -> None:
    m = mv.find_model(db, args.model)
    entry = describe(db, m)
    if reason := refusal(db, m):
        raise mv.VaultError(f"{reason} Nothing was published.")
    async with GitHub(load_settings()) as github:
        await github.check_repo()
        entries, version = await github.read_list()
        if any(e["id"] == entry["id"] for e in entries):
            print(f"{m['repo']} is already public in {github.repo}.")
            return
        original = await asyncio.to_thread(ask_original, m["repo"])
        print(f"\n{m['repo']}\n  size      {mv.human(entry['size'])}, which is downloaded from Telegram and uploaded to GitHub\n"
              f"  licence   {mv.shown(m['license'])}\n"
              f"  original  {'still on Hugging Face' if original == 'online' else 'gone or private on Hugging Face'}\n"
              f"  goes to   {github.repo}, where anyone can download it\n")
        if not agreed(args, "Make this model public?"):
            print("Nothing was published.")
            return
        if version is None:          # GitHub can't make a release in a repo without any files
            await github.change_list(lambda entries: entries, "Start the list")
        release = await github.find_release(entry["id"])
        if release is None:
            source = f"https://huggingface.co/{m['repo']}"
            release = (await github.ask("POST", "/releases", json={
                "tag_name": entry["id"], "name": m["repo"], "draft": True, "make_latest": "false",
                "body": f"An unchanged copy of {source} at version `{m['commit_id']}`.\n\nLicence: {mv.shown(m['license'])}. "
                        f"The SHA-256 of every file is in `{LIST}`."})).json()
        await send_files(github, release, db, m, entry)
        there = await github.assets(release)
        if not all(same(there.get(p["name"]), p) for f in entry["files"] for p in f["parts"]):
            raise mv.VaultError("GitHub no longer has every file. Run the same command to continue.")
        if release["draft"]:
            await github.ask("PATCH", f"/releases/{release['id']}", json={"draft": False})
        if about := about_model(db, m):
            entry["about"] = about
        entry |= {"published": mv.now(), "sources": [f"https://github.com/{github.repo}/releases/download/{entry['id']}/"]}
        await github.change_list(lambda entries: [entry, *(e for e in entries if e["id"] != entry["id"])], f"Add {m['repo']}")
    mv.log_event(db, m["id"], "published", f"in {github.repo}")
    print(f"{m['repo']} is public now. GitHub's checksums match for every file. The download site shows it within a few minutes.")


async def show_categories(db) -> None:
    """Bring the categories in the public list up to date. A problem here never undoes or fails anything else."""
    if not settings_file().exists():
        return

    def now(entries: list[dict]) -> list[dict]:
        found = []
        for e in entries:
            old = e["about"] if isinstance(e.get("about"), dict) else {}
            new = with_category(db, e["repo"], old) if isinstance(e.get("repo"), str) else old
            found.append(e if new == old else {**e, "about": new})
        return found
    try:
        async with GitHub(load_settings()) as github:
            entries, _ = await github.read_list()
            changed = sum(a is not b for a, b in zip(entries, now(entries)))
            if changed:
                await github.change_list(now, "Update categories")
                print(f"Changed the category of {changed} public model{'' if changed == 1 else 's'}. "
                      "The download site shows it within a few minutes.")
    except mv.VaultError as e:
        print(f"The categories on the download site couldn't be updated now. The next sync tries again. ({e})")


async def cmd_unpublish(args) -> None:
    with contextlib.closing(mv.open_db()) as db:
        await unpublish(db, args)


async def unpublish(db, args) -> None:
    async with GitHub(load_settings()) as github:
        entries, _ = await github.read_list()
        listed = {e["id"]: e.get("repo", e["id"]) for e in entries}
        m, tag = None, args.model
        if tag not in listed:
            m = mv.find_model(db, args.model) if args.model.isdigit() or "/" in args.model else None
            tag = describe(db, m)["id"] if m else None
        if tag not in listed and not (tag and await github.find_release(tag)):
            raise mv.VaultError(f"{mv.shown(args.model)} isn't public, so there is nothing to take down.")
        name = mv.shown(listed.get(tag) or m["repo"])
        if not agreed(args, f"Take down {name} from {github.repo}? Your private copy in Telegram stays."):
            print("Nothing was taken down.")
            return
        if tag in listed:            # first, so the site stops offering files that are about to go
            await github.change_list(lambda entries: [e for e in entries if e["id"] != tag], f"Remove {name}")
        await github.remove_release(tag)
    if m:
        mv.log_event(db, m["id"], "unpublished", f"from {github.repo}")
    print(f"{name} isn't public any more. The download site can show it for a few more minutes.")


def local_numbers(db) -> dict[str, int]:
    """public id -> number in this vault, for the finished models here."""
    found = {}
    for m in db.execute("SELECT * FROM models WHERE status != 'incomplete' ORDER BY id").fetchall():
        try:
            found[describe(db, m)["id"]] = m["id"]
        except mv.VaultError:
            continue
    return found


async def cmd_published(_args) -> None:
    async with GitHub(load_settings()) as github:
        entries, _ = await github.read_list()
    if not entries:
        print("Nothing is public yet.")
    with contextlib.closing(mv.open_db()) as db:
        here = local_numbers(db)
    for e in entries:
        where = f"number {here[e['id']]} here" if e["id"] in here else "stored from another PC"
        print(f"{mv.human(e.get('size', 0)):>9}  {mv.shown(e.get('repo'))}  ({where})\n{'':>11}{mv.shown(e['id'])}")


# ---------------------------------------------------------------- for the pages

def state(db) -> dict:
    """What the page shows: whether publishing is set up, what is public, and what can't be."""
    blocked = {}
    for m in db.execute("SELECT * FROM models WHERE status != 'incomplete' ORDER BY id").fetchall():
        try:
            reason = refusal(db, m)
            describe(db, m)
        except mv.VaultError as e:
            reason = str(e)
        if reason:
            blocked[m["id"]] = reason
    result = {"ready": settings_file().exists(), "repo": None, "public": [], "blocked": blocked, "problem": None}
    if not result["ready"]:
        return result

    async def read(cfg):
        async with GitHub(cfg) as github:
            return (await github.read_list())[0]
    try:
        cfg = load_settings()
        result["repo"] = cfg["repo"]
        here = local_numbers(db)
        result["public"] = [here[e["id"]] for e in asyncio.run(read(cfg)) if e["id"] in here]
    except mv.VaultError as e:
        result["problem"] = str(e)
    return result
