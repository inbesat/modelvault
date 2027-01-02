#!/usr/bin/env python3
"""ModelVault: save Hugging Face models to your own private Telegram channel.

The model is streamed through memory in small blocks. It is never written to
this computer's disk unless you run `restore`.

    pip install -r requirements.txt

    python modelvault.py setup                 connect Telegram (once)
    python modelvault.py selftest              prove the pipeline with dummy data
    python modelvault.py <hugging face link>   archive a model
    python modelvault.py list                  what is in the vault
    python modelvault.py verify <number>       read it all back and check hashes
    python modelvault.py restore <number> <folder>
    python modelvault.py check [number]        are the originals still on Hugging Face?
    python modelvault.py enrich [number]       save what a model is, for models stored earlier
    python modelvault.py versions <number>     every archive of the same model
    python modelvault.py compare <number> <number>  what changed between two archives
    python modelvault.py scan [number]         are all parts still in the channel? (quick)
    python modelvault.py health                which archives need attention
    python modelvault.py kit <folder>          save the lists needed to find everything again
    python modelvault.py doctor                test every connection
    python modelvault.py history <number>      everything that happened to a model
    python modelvault.py repair <number>       upload only the bad parts again
    python modelvault.py export <number> <drive>  checked second copy on an external drive
    python modelvault.py mirror <number>       private second copy on Hugging Face
    python modelvault.py copies <number>       check the second copies
    python modelvault.py publish <number>      let anyone download it, from a public GitHub repo
    python modelvault.py unpublish <number>    take it down again
    python modelvault.py published             what is public
    python modelvault.py search [words]        find abliterated models
    python modelvault.py mark <link>           mark as important (also: unmark, marks)
    python modelvault.py web                   the same things on a local web page
    python modelvault.py schedule              check the originals every day (asks first)
    python modelvault.py sync                  add models other computers stored in the channel
    python modelvault.py category <number> [name]  show or change its category
    python modelvault.py group                 make the private storage group, with a topic for each category
    python modelvault.py import <manifest.json>   rebuild a lost catalogue entry
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import fnmatch
import getpass
import hashlib
import importlib
import io
import json
import logging
import math
import os
import random
import re
import secrets
import shutil
import signal
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

import httpx2 as httpx           # the client huggingface_hub uses, so its errors are caught too
from huggingface_hub import HfApi, get_token, hf_hub_url
from huggingface_hub.errors import (
    GatedRepoError, HfHubHTTPError, RepositoryNotFoundError, RevisionNotFoundError,
)
from telethon import TelegramClient, errors, events, functions, types, utils

import mv_catalogue as mc

HOME = Path(os.environ.get("MODELVAULT_HOME", Path.home() / ".modelvault"))
CONFIG = HOME / "config.json"
DB_FILE = HOME / "vault.db"
SESSION = HOME / "telegram"

BLOCK = 512 * 1024               # Telegram's largest upload block
PART_SIZE = 3600 * BLOCK         # 1.89 GB, safely under the 2 GB free limit
IN_FLIGHT = 6                    # blocks uploading at once (about 3 MB of memory)
SMALL_LIMIT = 10 * 1024 * 1024   # Telegram uses a different call below this
TRIES = 5
BLOCK_TRIES = 3                  # retries for one 512 KB block before restarting a part
PREFETCH = 8                     # bounded block queue between reader and uploader (~4 MB)
SENDERS = 3                      # parallel MTProto connections per transfer (backs off to 1 on FloodWait)
PROGRESS_ENV, PROGRESS_MARK = "MODELVAULT_PROGRESS", "\x1e"     # how the web page follows a command


class VaultError(Exception):
    """A problem worth explaining to the user without a traceback."""


class SourceError(VaultError):
    """One copy of a model can't be read. Another copy might still work."""


class AlreadyThere(VaultError):
    """The catalogue already has this model."""


class SettingsError(VaultError):
    """The saved Telegram settings are there but can't be used."""


class DamagedError(SourceError):
    """What came back is not what was archived."""


# ---------------------------------------------------------------- small helpers

def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.2f} TB"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def shown(text) -> str:
    """Text from a repo, made safe to print: no terminal control characters."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def split_parts(size: int, part_size: int) -> list[tuple[int, int]]:
    """(offset, length) for every part of a file. An empty file has no parts."""
    return [(o, min(part_size, size - o)) for o in range(0, size, part_size)]


class Progress:
    def __init__(self, total: int, label: str):
        self.total, self.label = max(total, 1), label
        self.done = self.shown = self.base = 0   # base: sent in an earlier run
        self.model_id = None
        self.stage = ""
        self.start = time.monotonic()
        self.peak = 0
        try:
            import psutil
            self.proc = psutil.Process()
        except ImportError:
            self.proc = None

    def emit(self, force: bool = False) -> None:
        t = time.monotonic()
        if not force and t - self.shown < 0.5 and self.done < self.total:
            return
        self.shown = t
        if self.proc:
            self.peak = max(self.peak, self.proc.memory_info().rss)
        speed = (self.done - self.base) / max(t - self.start, 0.01)
        left = (self.total - self.done) / max(speed, 1)
        if os.environ.get(PROGRESS_ENV):
            payload = {"label": self.label.strip(), "done": self.done, "total": self.total,
                       "speed": round(speed), "left": round(left)}
            if self.stage:
                payload["stage"] = self.stage
            if self.model_id is not None:
                payload["model_id"] = self.model_id
            print(PROGRESS_MARK + json.dumps(payload), flush=True)
            return
        line = (f"  {self.label} {100 * self.done / self.total:5.1f}%  {human(self.done)}"
                f" of {human(self.total)}  {human(speed)}/s  {int(left // 60)}m{int(left % 60):02d}s left")
        width = shutil.get_terminal_size().columns - 1     # a wrapped line can't be overwritten
        print("\r" + line[:width].ljust(min(width, len(line) + 3)), end="", flush=True)

    def add(self, n: int) -> None:
        self.done += n
        self.emit()

    def finish(self) -> None:
        print()


class CountProgress(Progress):
    """Progress through a number of things, where bytes would be misleading."""

    def add(self, n: int) -> None:
        self.done += n
        t = time.monotonic()
        if t - self.shown < 0.5 and self.done < self.total:
            return
        self.shown = t
        if os.environ.get(PROGRESS_ENV):
            print(PROGRESS_MARK + json.dumps({"label": self.label, "done": self.done, "total": self.total, "unit": "items"}),
                  flush=True)
        else:
            print(f"\r  {self.label} {self.done} of {self.total}", end="", flush=True)


class SilentProgress:
    """A progress sink for background read-back that has no bar of its own."""
    def __init__(self, total: int = 0, label: str = ""):
        self.total, self.label, self.done = total, label, 0

    def add(self, n: int) -> None:
        self.done += n


class FileHash:
    """Whole-file SHA-256, plus the git hash Hugging Face gives for small files."""

    def __init__(self, size: int):
        self.sha = hashlib.sha256()
        self.git = hashlib.sha1(b"blob %d\0" % size)

    def update(self, data: bytes) -> None:
        self.sha.update(data)
        self.git.update(data)

    def copy(self) -> "FileHash":
        c = object.__new__(FileHash)
        c.sha, c.git = self.sha.copy(), self.git.copy()
        return c

    def matches(self, f) -> bool:
        if f["sha256"]:
            return self.sha.hexdigest() == f["sha256"]
        return self.git.hexdigest() == f["git_sha1"]


def disk_matches(path: Path, f) -> bool:
    """Whether a file on disk is exactly the archived one."""
    if not path.is_file() or path.stat().st_size != f["size"]:
        return False
    whole = FileHash(f["size"])
    with open(path, "rb") as src:
        while data := src.read(BLOCK):
            whole.update(data)
    return whole.matches(f)


# ---------------------------------------------------------------- catalogue

SCHEMA = """
CREATE TABLE IF NOT EXISTS models(
  id INTEGER PRIMARY KEY, repo TEXT NOT NULL, commit_id TEXT NOT NULL,
  license TEXT, channel INTEGER NOT NULL, created TEXT NOT NULL,
  status TEXT NOT NULL, verified_at TEXT, manifest_message INTEGER,
  UNIQUE(repo, commit_id, channel));
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES models(id),
  path TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT, git_sha1 TEXT,
  part_size INTEGER NOT NULL, UNIQUE(model_id, path));
CREATE TABLE IF NOT EXISTS parts(
  file_id INTEGER NOT NULL REFERENCES files(id), idx INTEGER NOT NULL,
  offset INTEGER NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
  message_id INTEGER NOT NULL, PRIMARY KEY(file_id, idx));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES models(id),
  at TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS copies(
  id INTEGER PRIMARY KEY, model_id INTEGER NOT NULL REFERENCES models(id),
  kind TEXT NOT NULL, location TEXT NOT NULL, commit_id TEXT NOT NULL,
  status TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(model_id, kind, location));
CREATE TABLE IF NOT EXISTS marks(repo TEXT PRIMARY KEY, at TEXT NOT NULL);
"""


def open_db() -> sqlite3.Connection:
    HOME.mkdir(parents=True, exist_ok=True)
    import mv_catalogue
    import mv_categories
    db = mv_catalogue.ensure_schema(DB_FILE, SCHEMA)
    try:
        mv_categories.prepare(db)
    except BaseException:
        db.close()
        raise
    return db


def log_event(db, model_id: int, kind: str, detail: str = "") -> None:
    with db:
        db.execute("INSERT INTO events(model_id, at, kind, detail) VALUES(?,?,?,?)",
                   (model_id, now(), kind, detail))


def last_check(db, model_id: int):
    return db.execute("SELECT * FROM events WHERE model_id=? AND kind IN ('live','changed','gone') "
                      "ORDER BY id DESC", (model_id,)).fetchone()


def model_files(db, model_id):
    return db.execute("SELECT * FROM files WHERE model_id=? ORDER BY size, path",
                      (model_id,)).fetchall()


def file_parts(db, file_id):
    return db.execute("SELECT * FROM parts WHERE file_id=? ORDER BY idx", (file_id,)).fetchall()


def file_complete(db, f) -> bool:
    return len(file_parts(db, f["id"])) == len(split_parts(f["size"], f["part_size"]))


def same_selection(db, model_id: int, files) -> bool:
    """Whether a model already holds exactly this selected file set.

    A source listing has no SHA-256 for small non-LFS files, while an archived
    copy learns its real SHA-256 during upload. Prefer the candidate's SHA-256
    when present, otherwise compare git SHA-1 so the computed hash does not hide
    a duplicate.
    """
    stored = {f["path"]: f for f in model_files(db, model_id)}
    chosen = {f["path"]: f for f in files}
    if set(stored) != set(chosen):
        return False
    for path, cand in chosen.items():
        have = stored[path]
        if have["size"] != cand["size"]:
            return False
        if cand["sha256"] is not None:
            if have["sha256"] != cand["sha256"]:
                return False
        elif have["git_sha1"] != cand["git_sha1"]:
            return False
    return True


def find_model(db, key: str):
    if key.isdigit():
        row = db.execute("SELECT * FROM models WHERE id=?", (int(key),)).fetchone()
    else:
        row = db.execute("SELECT * FROM models WHERE repo=? ORDER BY id DESC", (key,)).fetchone()
    if not row:
        raise VaultError(f"'{key}' isn't in the vault. Run `list` to see the numbers.")
    return row


# ---------------------------------------------------------------- Hugging Face

def parse_link(link: str) -> tuple[str, str | None, str | None]:
    """Return (repo, revision, file) from a link or a plain owner/name."""
    link = link.strip().strip("<>\"'")
    if re.match(r"^(www\.)?(huggingface\.co|hf\.co)/", link):
        link = "https://" + link
    if "://" in link:
        url = urlparse(link)
        if url.hostname not in ("huggingface.co", "www.huggingface.co", "hf.co"):
            raise VaultError("That isn't a Hugging Face link.")
        bits = [unquote(b) for b in url.path.split("/") if b]
    else:
        bits = [b for b in link.split("/") if b]
        if len(bits) > 2:
            raise VaultError("Use a full link, or just owner/model-name.")
    if not bits:
        raise VaultError("That link doesn't point to a model.")
    if bits[0] in ("datasets", "spaces", "collections", "papers", "docs", "blog", "models"):
        raise VaultError("ModelVault only archives models, and that link is something else.")
    markers = ("tree", "blob", "resolve", "raw", "commit", "discussions")
    cut = 1 if len(bits) == 1 or bits[1] in markers else 2
    repo, rest = "/".join(bits[:cut]), bits[cut:]
    if not re.fullmatch(r"[\w.\-]+(/[\w.\-]+)?", repo):
        raise VaultError(f"'{repo}' doesn't look like a model name.")
    if len(rest) >= 2 and rest[0] in ("tree", "commit"):
        return repo, rest[1], None
    if len(rest) >= 3 and rest[0] in ("blob", "resolve", "raw"):
        return repo, rest[1], "/".join(rest[2:])
    return repo, None, None


def inspect_repo(repo: str, revision: str | None) -> dict:
    """File list, sizes and hashes. Downloads no weights."""
    try:
        info = HfApi().model_info(repo, revision=revision, files_metadata=True)
    except GatedRepoError:
        raise VaultError("This model is gated. Accept its terms on Hugging Face, then set HF_TOKEN.")
    except RevisionNotFoundError:
        raise VaultError(f"That version of {repo} doesn't exist.")
    except RepositoryNotFoundError:
        raise VaultError(f"Couldn't find {repo}. It may be deleted, private or misspelled.")
    except (HfHubHTTPError, httpx.HTTPError) as e:
        raise VaultError(f"Hugging Face didn't answer properly: {e}")
    licence = getattr(info.card_data, "license", None) if info.card_data else None
    if not licence:
        licence = next((t[8:] for t in info.tags or [] if t.startswith("license:")), None)
    files = [{"path": s.rfilename, "size": s.size or 0,
              "sha256": s.lfs.sha256 if s.lfs else None,
              "git_sha1": None if s.lfs else s.blob_id} for s in info.siblings or []]
    if not files:
        raise VaultError(f"{repo} has no files.")
    import mv_details
    return {"repo": info.id, "commit": info.sha, "gated": bool(info.gated),
            "license": str(licence) if licence else None, "files": files, "details": mv_details.facts_of(info),
            "tags": [t for t in info.tags or [] if isinstance(t, str)]}


def hf_source(http: httpx.AsyncClient, repo: str, commit: str, path: str):
    """read(offset, length) -> async blocks. Reconnects where it left off."""
    url = hf_hub_url(repo, path, revision=commit)

    async def read(offset: int, length: int):
        pos, end, failures = offset, offset + length, 0
        while pos < end:
            headers = {"Range": f"bytes={pos}-{end - 1}", "Accept-Encoding": "identity"}
            if token := get_token():
                headers["Authorization"] = f"Bearer {token}"
            try:
                async with http.stream("GET", url, headers=headers) as r:
                    if r.status_code in (401, 403):
                        raise SourceError("Hugging Face refused the download. If the model is gated, "
                                          "accept its terms there, then set HF_TOKEN.")
                    if r.status_code == 404:
                        raise SourceError(f"{path} is no longer on Hugging Face.")
                    r.raise_for_status()
                    if r.status_code == 206:
                        if not r.headers.get("content-range", "").startswith(f"bytes {pos}-"):
                            raise httpx.RemoteProtocolError("server sent the wrong range")
                    elif pos != 0:
                        raise httpx.RemoteProtocolError("server ignored the range request")
                    async for data in r.aiter_bytes():
                        data = data[: end - pos]
                        if not data:
                            break
                        pos += len(data)
                        failures = 0
                        yield data
                if pos < end:
                    raise httpx.RemoteProtocolError("connection closed early")
            except httpx.HTTPError as e:
                failures += 1
                if failures >= TRIES:
                    raise SourceError(f"Lost the connection to Hugging Face: {e}")
                await asyncio.sleep(min(2 ** failures, 30))
    return read


# ---------------------------------------------------------------- choosing files

SHARD = re.compile(r"-\d{5}-of-\d{5}(?=\.\w+$)")
OLD_COPIES = re.compile(r"(^|/)(pytorch_model.*\.bin.*|tf_model.*\.h5.*|flax_model.*\.msgpack.*)$")


# Extra files some repos keep next to the model: draft heads, adapters, quantising data.
HELPER = re.compile(r"(^|/)(mtp|draft)[-_.][^/]*$|(^|[-_./])(lora|imatrix)([-_.]|$)|mmproj", re.IGNORECASE)


def build_choices(files: list[dict]) -> tuple[list[dict], list[dict], set[int]]:
    """Split a repo into (always-saved small files, weight choices, default choices)."""
    groups: dict[str, list[dict]] = {}
    small = []
    has_st = any(f["path"].endswith(".safetensors") for f in files)
    has_shards = any(f["path"].endswith(".safetensors") and SHARD.search(f["path"]) for f in files)
    for f in files:
        path, name = f["path"], PurePosixPath(f["path"]).name
        if path.endswith(".gguf"):
            key = SHARD.sub("", path)
        elif has_st and OLD_COPIES.search(path):
            key = "Older-format copy of the same weights"
        elif has_shards and name.startswith("consolidated") and path.endswith(".safetensors"):
            key = "Second (consolidated) copy of the same weights"
        elif path.endswith(".safetensors") or f["size"] > SMALL_LIMIT:
            key = "Original weights"
        elif re.search(r"\.(bin|pt|pth|ckpt|h5|msgpack|onnx)$", path):
            key = "Original weights"
        else:
            small.append(f)
            continue
        groups.setdefault(key, []).append(f)
    choices = [{"name": k, "files": v, "size": sum(x["size"] for x in v)} for k, v in groups.items()]
    choices.sort(key=lambda c: (c["name"].endswith(".gguf"), c["size"]))

    default: set[int] = set()
    names = [c["name"] for c in choices]
    ggufs = [i for i, n in enumerate(names) if n.endswith(".gguf")]
    largest = max((choices[i]["size"] for i in ggufs), default=0)
    quants = [i for i in ggufs if not HELPER.search(names[i]) and choices[i]["size"] >= largest / 20] or ggufs
    if quants:
        for want in ("q4_k_m", "q5_k_m", "q4_k", "q4_0", "iq4", "q5", "q6", "q8"):
            hit = next((i for i in quants if want in names[i].lower()), None)
            if hit is not None:
                default.add(hit)
                break
        if not default:
            default.add(quants[0])
        vision = [i for i, n in enumerate(names) if "mmproj" in n.lower()]
        if vision:    # image models need this extra file to see
            default.add(next((i for i in vision if "f16" in names[i].lower()), vision[0]))
    elif "Original weights" in names:
        default.add(names.index("Original weights"))
    elif choices:
        default.add(0)
    return small, choices, default


def choose_files(info: dict, only: str | None, pattern: str | None, take_all: bool, yes: bool,
                 names: list[str] | None = None):
    files = info["files"]
    small, choices, default = build_choices(files)
    if take_all:
        return files
    if only:
        if not any(f["path"] == only for f in files):
            raise VaultError(f"{only} isn't in this model.")
        key = SHARD.sub("", only)
        picked = [f for f in files if SHARD.sub("", f["path"]) == key]
        return picked + [f for f in small if f not in picked]
    if pattern:
        picked = [f for f in files if fnmatch.fnmatch(f["path"].lower(), pattern.lower())]
        if not picked:
            raise VaultError(f"No files match {pattern}.")
        return picked + [f for f in small if f not in picked]
    if names:
        if unknown := set(names) - {c["name"] for c in choices}:
            raise VaultError(f"This model has no version called {shown(min(unknown))}.")
        default = {i for i, c in enumerate(choices) if c["name"] in names}
    elif len(choices) > 1 and not yes:
        print("\nThis model comes in several versions:")
        for i, c in enumerate(choices):
            print(f"  {i + 1:>3}. {human(c['size']):>9}  {shown(c['name'])}{'   <- suggested' if i in default else ''}")
        while True:
            answer = input("Which ones? Numbers like 2,5 or Enter for the suggested: ").strip()
            if not answer:
                break
            picks = re.split(r"[,\s]+", answer.strip(", "))
            if all(p.isdigit() and 1 <= int(p) <= len(choices) for p in picks):
                default = {int(p) - 1 for p in picks}
                break
            print("Please type numbers from the list.")
    return small + [f for i in sorted(default) for f in choices[i]["files"]]


# ---------------------------------------------------------------- Telegram

async def blocks(stream, size: int):
    """Regroup a byte stream into exact BLOCK-sized pieces."""
    buf = bytearray()
    async for data in stream:
        buf += data
        while len(buf) >= size:
            yield bytes(buf[:size])
            del buf[:size]
    if buf:
        yield bytes(buf)


class SenderPool:
    """Spreads block transfers across a small pool of MTProto senders, backing off to 1 on FloodWait."""

    def __init__(self, client, dc_id: int | None = None, count: int = SENDERS):
        self.client = client
        self.dc_id = dc_id
        self.count = max(1, count)
        self._senders: list = [None]
        self._extra: list = []
        self._active = 1
        self._next = 0

    async def _open_same_dc(self, dc_id: int):
        from telethon.network import MTProtoSender
        from telethon.tl.alltlobjects import LAYER
        dc = await self.client._get_dc(dc_id)
        sender = MTProtoSender(self.client.session.auth_key, loggers=self.client._log)
        await sender.connect(self.client._connection(
            dc.ip_address, dc.port, dc.id,
            loggers=self.client._log, proxy=self.client._proxy, local_addr=self.client._local_addr,
        ))
        init = types.InitConnectionRequest(
            api_id=self.client._init_request.api_id,
            device_model=self.client._init_request.device_model,
            system_version=self.client._init_request.system_version,
            app_version=self.client._init_request.app_version,
            system_lang_code=self.client._init_request.system_lang_code,
            lang_pack=self.client._init_request.lang_pack,
            lang_code=self.client._init_request.lang_code,
            query=functions.help.GetConfigRequest(),
        )
        await sender.send(functions.InvokeWithLayerRequest(LAYER, init))
        return sender

    async def __aenter__(self):
        c = self.client
        if (self.count <= 1 or not isinstance(c, TelegramClient)
                or not getattr(c, "_sender", None) or not c.is_connected()
                or not getattr(c.session, "auth_key", None)):
            return self
        home_dc = c.session.dc_id
        target_dc = self.dc_id or home_dc
        senders = [c._sender] if target_dc == home_dc else []
        need = self.count - len(senders)
        for _ in range(need):
            try:
                s = (await self._open_same_dc(target_dc) if target_dc == home_dc
                     else await c._create_exported_sender(target_dc))
                senders.append(s)
                self._extra.append(s)
            except Exception:
                break
        if senders:
            self._senders = senders
            self._active = len(senders)
        return self

    async def __aexit__(self, *_exc):
        if self._extra:
            await asyncio.gather(*(s.disconnect() for s in self._extra), return_exceptions=True)
            self._extra.clear()

    def back_off(self):
        self._active = 1

    async def call(self, request):
        idx = self._next
        self._next += 1
        sender = self._senders[idx % self._active]
        if sender is None:
            return await self.client(request)
        return await self.client._call(sender, request)


async def upload_part(client, channel, read, offset, size, name, caption, progress, whole, topic=None):
    """Stream one part to the channel, or to a topic of the storage group. Returns (message id, sha256)."""
    big, total = size > SMALL_LIMIT, math.ceil(size / BLOCK)
    file_id = random.SystemRandom().getrandbits(63)
    sha, md5, sent, tasks = hashlib.sha256(), hashlib.md5(), 0, set()
    queue: asyncio.Queue = asyncio.Queue(maxsize=max(1, PREFETCH))
    done_mark = object()

    async def produce():
        try:
            async for data in blocks(read(offset, size), BLOCK):
                await queue.put((True, data))
            await queue.put((False, done_mark))
        except BaseException as exc:
            await queue.put((False, exc))

    async with SenderPool(client, count=SENDERS if total > 2 else 1) as pool:
        async def send(i, data):
            req = (functions.upload.SaveBigFilePartRequest(file_id, i, total, data) if big
                   else functions.upload.SaveFilePartRequest(file_id, i, data))
            for attempt in range(1, BLOCK_TRIES + 1):
                try:
                    ok = await pool.call(req)
                    if not ok:
                        raise ConnectionError("Telegram rejected a block")
                    progress.add(len(data))
                    return
                except errors.FloodWaitError:
                    pool.back_off()
                    raise
                except (OSError, asyncio.TimeoutError, errors.ServerError, errors.TimedOutError):
                    if attempt == BLOCK_TRIES:
                        raise
                    await asyncio.sleep(min(2 ** attempt, 10))

        producer = asyncio.create_task(produce())
        try:
            i = 0
            while True:
                has_data, item = await queue.get()
                if not has_data:
                    if item is not done_mark:
                        raise item
                    break
                data = item
                sha.update(data)
                md5.update(data)
                whole.update(data)
                sent += len(data)
                while len(tasks) >= IN_FLIGHT:
                    done, tasks = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        t.result()
                tasks.add(asyncio.create_task(send(i, data)))
                i += 1
            if tasks:
                await asyncio.gather(*tasks)
        finally:
            producer.cancel()
            for t in tasks:
                t.cancel()
            await asyncio.gather(producer, *tasks, return_exceptions=True)
    if sent != size:
        raise ConnectionError(f"expected {size} bytes but got {sent}")

    handle = (types.InputFileBig(file_id, total, name) if big
              else types.InputFile(file_id, total, name, md5.hexdigest()))
    media = types.InputMediaUploadedDocument(
        file=handle, mime_type="application/octet-stream", force_file=True,
        attributes=[types.DocumentAttributeFilename(name)])
    msg = await client.send_file(channel, media, caption=caption, parse_mode=None, silent=True, reply_to=topic)
    if not msg.document or msg.document.size != size:
        raise ConnectionError("Telegram stored a different size than was sent")
    return msg.id, sha.hexdigest()


async def send_part(client, channel, read, f, idx, label, progress, whole, topic=None):
    """Upload one part, trying again after short problems. Returns (message id, sha256, whole)."""
    plan = split_parts(f["size"], f["part_size"])
    offset, size = plan[idx]
    base = PurePosixPath(f["path"]).name
    name = base if len(plan) == 1 else f"{base}.part{idx + 1:03d}"
    caption = f"{label}\n{f['path']}\npart {idx + 1} of {len(plan)}"[:1000]
    for attempt in range(1, TRIES + 1):
        progress.stage = f"Part {idx + 1} of {len(plan)}"
        if attempt > 1:
            progress.stage += f" · Attempt {attempt} of {TRIES}"
        if os.environ.get(PROGRESS_ENV) and isinstance(progress, Progress):
            progress.emit(force=True)
        trial, before = whole.copy(), progress.done
        try:
            msg_id, sha = await upload_part(client, channel, read, offset, size,
                                            name, caption, progress, trial, topic)
            return msg_id, sha, trial
        except errors.FloodWaitError as e:
            raise VaultError(f"Telegram asked for a {e.seconds // 60 + 1} minute break. "
                             "Run the same command after that and it will continue.")
        except (OSError, asyncio.TimeoutError, errors.ServerError, errors.TimedOutError) as e:
            progress.done = before
            if attempt == TRIES:
                raise VaultError(f"Upload kept failing: {e}. Run the same command to continue.")
            delay = min(2 ** attempt, 30)
            if os.environ.get(PROGRESS_ENV) and isinstance(progress, Progress):
                progress.stage = f"Connection interrupted. Retrying part {idx + 1} in {delay}s"
                progress.emit(force=True)
            await asyncio.sleep(delay)


async def upload_file(client, channel, read, f, label, progress, saved, save, topic=None) -> FileHash | bool:
    """Upload whatever parts of a file are missing.

    `saved` holds finished part numbers and `save` records a new one. Returns
    the whole-file hash when every part was sent in this run and matched the
    original, or False when an earlier run had already sent some parts (the
    caller can compute the hash by reading the stored parts back).
    """
    whole, fresh = FileHash(f["size"]), not saved
    for idx, (offset, size) in enumerate(split_parts(f["size"], f["part_size"])):
        if idx in saved:
            continue
        msg_id, sha, whole = await send_part(client, channel, read, f, idx, label, progress, whole, topic)
        save(idx, offset, size, sha, msg_id)
    if not fresh:
        return False
    if not whole.matches(f):
        raise VaultError(f"{shown(f['path'])} doesn't match Hugging Face's checksum, so it wasn't kept.")
    return whole


async def get_part_messages(client, channel, parts):
    """Fetch part messages, checking that each exists with the right size."""
    found = {}
    ids = [p["message_id"] for p in parts]
    for i in range(0, len(ids), 100):
        for m in await client.get_messages(channel, ids=ids[i:i + 100]):
            if m and m.document:
                found[m.id] = m
    for p in parts:
        m = found.get(p["message_id"])
        if not m or m.document.size != p["size"]:
            raise DamagedError(f"Telegram message {p['message_id']} is missing or damaged.")
    return found


async def checked(stream, part, progress, sha, where: str):
    """Pass a part's bytes through, failing if they aren't exactly what was archived."""
    sha = sha or hashlib.sha256()
    async for data in stream:
        data = bytes(data)
        sha.update(data)
        progress.add(len(data))
        yield data
    if sha.hexdigest() != part["sha256"]:
        raise DamagedError(f"{where} doesn't match its checksum.")


def _can_parallel_download(client, message, limit: int) -> bool:
    return (limit > 1 and SENDERS > 1 and isinstance(client, TelegramClient)
            and isinstance(getattr(message, "document", None), types.Document))


async def _parallel_download(client, message, part, start: int):
    """Fetch blocks concurrently across a SenderPool while yielding them strictly in order."""
    doc = message.document
    loc = types.InputDocumentFileLocation(doc.id, doc.access_hash, doc.file_reference, "")
    offsets = list(range(start, part["size"], BLOCK))
    total = len(offsets)
    window = max(1, IN_FLIGHT)
    ready: dict[int, bytes] = {}
    tasks: set[asyncio.Task] = set()
    next_schedule = 0
    next_yield = 0

    async with SenderPool(client, dc_id=doc.dc_id, count=min(SENDERS, total)) as pool:
        async def fetch(idx: int, off: int):
            want = min(BLOCK, part["size"] - off)
            req = functions.upload.GetFileRequest(loc, off, BLOCK)
            for attempt in range(1, BLOCK_TRIES + 1):
                try:
                    res = await pool.call(req)
                    if isinstance(res, types.upload.FileCdnRedirect):
                        return idx, None
                    chunk = bytes(res.bytes)[:want]
                    if len(chunk) != want:
                        raise ConnectionError(f"expected {want} bytes at offset {off} but got {len(chunk)}")
                    return idx, chunk
                except errors.FloodWaitError:
                    pool.back_off()
                    raise
                except errors.FileReferenceExpiredError:
                    return idx, None
                except (OSError, asyncio.TimeoutError, errors.ServerError, errors.TimedOutError):
                    if attempt == BLOCK_TRIES:
                        raise
                    await asyncio.sleep(min(2 ** attempt, 10))

        try:
            while next_yield < total:
                while next_schedule < total and len(tasks) + len(ready) < window:
                    tasks.add(asyncio.create_task(fetch(next_schedule, offsets[next_schedule])))
                    next_schedule += 1
                done, tasks = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                fallback = False
                for t in done:
                    idx, chunk = t.result()
                    if chunk is None:
                        fallback = True
                    else:
                        ready[idx] = chunk
                if fallback:
                    for t in tasks:
                        t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    tasks.clear()
                    ready.clear()
                    resume_at = offsets[next_yield]
                    rem = math.ceil((part["size"] - resume_at) / BLOCK)
                    async for piece in client.iter_download(message, offset=resume_at, limit=rem, request_size=BLOCK):
                        yield piece
                    return
                while next_yield in ready:
                    yield ready.pop(next_yield)
                    next_yield += 1
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def read_part(client, message, part, progress, start=0, sha=None):
    """Stream one part back from Telegram and check it.

    To continue a part, pass a block-aligned `start` and the hash of what came before it.
    """
    # Telethon ignores `offset` when it works out where to stop, so it needs an exact limit.
    limit = math.ceil((part["size"] - start) / BLOCK)
    stream = (_parallel_download(client, message, part, start)
              if _can_parallel_download(client, message, limit)
              else client.iter_download(message, offset=start, limit=limit, request_size=BLOCK))
    async for data in checked(stream, part, progress, sha, f"Telegram message {part['message_id']}"):
        yield data


async def restore_part(fetch, part, out, whole, progress) -> FileHash:
    """Write one part into `out`, keeping any good bytes an earlier run left there.

    `fetch(start, sha)` streams the part from `start` and checks it.
    """
    have = max(0, min(out.seek(0, os.SEEK_END) - part["offset"], part["size"]))
    keep = have if have == part["size"] else have - have % BLOCK
    while True:
        trial, sha, before = whole.copy(), hashlib.sha256(), progress.done
        out.seek(part["offset"])
        left = keep
        while left and (data := out.read(min(BLOCK, left))):
            sha.update(data)
            trial.update(data)
            progress.add(len(data))
            left -= len(data)
        if keep == part["size"]:
            if sha.hexdigest() == part["sha256"]:
                return trial
            keep, progress.done = 0, before
            continue
        try:
            out.seek(part["offset"] + keep)
            out.truncate()
            async for data in fetch(keep, sha):
                out.write(data)
                trial.update(data)
            return trial
        except DamagedError:
            if not keep:
                raise
            keep, progress.done = 0, before     # the leftovers were bad, so start this part over


def dpapi(action: str, data: bytes) -> bytes:
    """Encrypt ("Protect") or decrypt ("Unprotect") with a key only this Windows account has."""
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]
    buffer = ctypes.create_string_buffer(data, len(data))
    given, result = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p)), Blob()
    call = getattr(ctypes.WinDLL("crypt32", use_last_error=True), f"Crypt{action}Data")
    never_ask = 1
    if not call(ctypes.byref(given), None, None, None, None, never_ask, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(ctypes.c_void_p(result.data))


def read_config() -> dict:
    """The saved settings, with the API hash decrypted."""
    try:
        cfg = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}
        if not isinstance(cfg, dict):
            raise ValueError
    except ValueError:
        raise SettingsError("The saved Telegram settings are damaged. Run: python modelvault.py setup --previous")
    secret = cfg.get("api_hash", "")
    if secret.startswith("dpapi:"):
        try:
            cfg["api_hash"] = dpapi("Unprotect", base64.b64decode(secret[6:])).decode()
        except (OSError, ValueError, AttributeError):
            raise SettingsError("The saved Telegram settings belong to another computer or Windows account. "
                             "Run: python modelvault.py setup")
    elif secret and os.name == "nt":
        try:
            save_config(cfg)         # saved by an older version, so protect it now
        except OSError:
            pass                     # the old file still works
    return cfg


def load_config() -> dict:
    cfg = read_config()
    if "channel" not in cfg:
        raise VaultError("Telegram isn't connected yet. Run: python modelvault.py setup")
    return cfg


def saved_app() -> dict | None:
    """The API id and hash from an earlier setup, if they can still be read."""
    try:
        cfg = read_config()
    except VaultError:
        return None
    return {k: cfg[k] for k in ("api_id", "api_hash")} if cfg else None


class SlowTelegram(logging.Filter):
    """Counts how often Telegram was too slow to answer, instead of printing a warning each time.

    Telethon asks again by itself, so those warnings look like errors when nothing is wrong.
    If it gives up, the error itself still arrives.
    """
    times = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg == "Got two timeouts in a row while downloading file":
            return False      # the same waits, already counted
        if record.msg == "Telegram is having internal issues %s: %s" and re.fullmatch("time(d_?)?outerror", str(record.args[0]).lower()):
            self.times += 1
            return False
        return True


SLOW = SlowTelegram()
for _name in ("telethon.client.users", "telethon.client.downloads"):
    logging.getLogger(_name).addFilter(SLOW)

# The last setting makes Telethon end with Telegram's own error, and not with a ValueError nothing here expects.
CLIENT = {"flood_sleep_threshold": 120, "request_retries": 8, "connection_retries": 10, "raise_last_call_error": True}


async def connect(cfg: dict):
    client = TelegramClient(str(SESSION), cfg["api_id"], cfg["api_hash"], **CLIENT)
    try:
        await client.connect()
    except sqlite3.OperationalError:
        raise VaultError("ModelVault is already running in another window.")
    if not await client.is_user_authorized():
        await client.disconnect()
        raise VaultError("The Telegram login has expired. Run setup again.")
    if "channel" in cfg:
        import mv_group
        try:
            await mv_group.meet(client, cfg)
        except errors.RPCError:
            pass                 # what needs the group says so itself
    return client


# ---------------------------------------------------------------- commands

def ask(prompt: str, pattern: str, wanted: str, hidden=False, optional=False) -> str:
    """Ask until the answer has the right shape. Never prints a hidden answer."""
    while True:
        answer = getpass.getpass(prompt) if hidden else input(prompt)
        # Some terminals add bracketed-paste markers or a raw Ctrl+V to pasted text.
        answer = re.sub(r"\x1b\[20[01]~|[\x00-\x1f]", "", answer).strip()
        if re.fullmatch(pattern, answer) or (optional and not answer):
            if hidden and answer:
                print("    Got it.")
            return answer
        print(f"    That isn't right: {wanted}, but got {len(answer)} characters. Try again.")
        if hidden:
            print("    If Ctrl+V does nothing here, right-click to paste. Nothing shows while you paste.")


def ask_token() -> str:
    while True:
        token = ask("  bot token (hidden): ", r"\d+:[\w\-]{30,}",
                    "a bot token looks like 123456:ABC...", hidden=True, optional=True)
        if token or input("  No token entered. Use your own Telegram account instead? [y/N] "
                          ).strip().lower() in ("y", "yes"):
            return token


def ask_app() -> dict:
    print("Step 1. Open https://my.telegram.org > API development tools, and create an app.")
    api_id = int(ask("  api_id: ", r"[0-9]{1,12}", "the api_id is a number"))
    api_hash = ask("  api_hash (hidden while you paste): ", r"[0-9a-fA-F]{32}",
                   "the api_hash has 32 letters and numbers", hidden=True)
    return {"api_id": api_id, "api_hash": api_hash}


def previous_config() -> Path:
    return CONFIG.with_suffix(".previous")


def keep_previous(new: dict) -> None:
    """Before other settings replace working ones, keep a copy so `setup --previous` can bring them back."""
    try:
        old = json.loads(CONFIG.read_text("utf-8"))
        if "channel" in old and (old["channel"], old.get("api_id")) != (new.get("channel"), new.get("api_id")):
            shutil.copyfile(CONFIG, previous_config())
    except (OSError, ValueError, TypeError):
        pass                 # nothing worth keeping


def swap_previous() -> None:
    """Go back to the settings from before the last change. Doing it twice changes nothing."""
    if not previous_config().exists():
        raise VaultError("There are no earlier Telegram settings on this computer. Run: python modelvault.py setup")
    aside = CONFIG.with_suffix(".new")
    if CONFIG.exists():
        os.replace(CONFIG, aside)
    os.replace(previous_config(), CONFIG)
    if aside.exists():
        os.replace(aside, previous_config())
    print("The earlier Telegram settings are back. To test them: python modelvault.py doctor")


def save_config(cfg: dict) -> None:
    if os.name == "nt":
        secret = base64.b64encode(dpapi("Protect", cfg["api_hash"].encode())).decode()
        cfg = {**cfg, "api_hash": f"dpapi:{secret}"}
    keep_previous(cfg)
    fresh = CONFIG.with_suffix(".new")
    fresh.write_text(json.dumps(cfg), "utf-8")
    os.replace(fresh, CONFIG)
    if os.name != "nt":
        for p in HOME.iterdir():
            if p.is_file():
                p.chmod(0o600)


def account_name(me) -> str:
    return shown(f"@{me.username}" if me.username else me.first_name)


async def earlier_login(app: dict):
    """(client, account) from an earlier login that still works, or None."""
    if not SESSION.with_name(SESSION.name + ".session").exists():
        return None
    client = TelegramClient(str(SESSION), app["api_id"], app["api_hash"])
    try:
        await client.connect()
        if await client.is_user_authorized():
            return client, await client.get_me()
    except sqlite3.OperationalError:
        raise VaultError("ModelVault is already running in another window.")
    except errors.RPCError:
        pass     # an unusable old login is the same as none
    await client.disconnect()
    return None


def fresh_client(app: dict):
    """A client with no login. An earlier login on this computer is dropped."""
    try:
        for old in HOME.glob("telegram.session*"):
            old.unlink()
    except PermissionError:
        raise VaultError("ModelVault is already running in another window.")
    return TelegramClient(str(SESSION), app["api_id"], app["api_hash"])


async def log_in():
    """Return (client, app), reusing an earlier login where possible."""
    saved = saved_app()
    app = saved or ask_app()
    if found := await earlier_login(app):
        client, me = found
        kind = "bot" if me.bot else "your own account"
        if input(f"Already logged in as {account_name(me)} ({kind}). Use this login? [Y/n] "
                 ).strip().lower() in ("", "y", "yes"):
            return client, app
        await client.disconnect()
    if saved:
        app = ask_app()
    print("\nStep 2. In Telegram, message @BotFather, send /newbot, and copy the token.")
    print("  (Or leave this empty to use your own account instead of a bot.)")
    token = ask_token()
    client = fresh_client(app)
    try:
        if token:
            await client.start(bot_token=token)
        else:
            await client.start(phone=lambda: input("  phone number with country code: "))
    except (errors.RPCError, ValueError) as e:
        await client.disconnect()
        raise VaultError(f"Telegram refused the login: {e}")
    save_config(app)     # so a later problem doesn't cost another login
    return client, app


CONNECTED = "ModelVault is connected."      # posted by setup, and how a second computer finds the channel


def channel_problem(chat) -> str | None:
    if not isinstance(chat, types.Channel) or not chat.broadcast:
        return ("That's a group or chat, not a channel. In Telegram's menu choose New Channel, "
                "then post the code there.")
    if chat.username or chat.usernames:
        return "That channel is public. Make it private in its settings, then post the code again."
    return None


async def existing_channels(client):
    """This account's private channels that ModelVault has used and can post in."""
    async for dialog in client.iter_dialogs():
        chat = dialog.entity
        if channel_problem(chat):
            continue
        can_post = chat.creator or (chat.admin_rights and chat.admin_rights.post_messages)
        if can_post and (chat.title == "ModelVault"
                         or await client.get_messages(chat, limit=1, search=CONNECTED)):
            yield chat


async def create_channel(client) -> tuple[int, str]:
    result = await client(functions.channels.CreateChannelRequest(
        title="ModelVault", about="Private model archive. Keep this channel private.", broadcast=True))
    chat = result.chats[0]
    return utils.get_peer_id(chat), chat.title


async def find_channel(client, me) -> tuple[int, str]:
    """(id, title) of the private channel to use: an earlier one, a new one, or found by a posted code."""
    print("\nStep 3. Choose the private channel that will hold your models.")
    if not me.bot:       # Telegram doesn't let bots list their chats
        print("  Looking for a channel ModelVault already uses...")
        async for chat in existing_channels(client):
            if input(f"  Use your existing channel '{shown(chat.title)}'? [Y/n] "
                     ).strip().lower() in ("", "y", "yes"):
                return utils.get_peer_id(chat), chat.title
    if not me.bot and input("  Create a NEW private channel called ModelVault? [y/N] "
                            ).strip().lower() in ("y", "yes"):
        return await create_channel(client)

    code = "vault-" + secrets.token_hex(3)
    print("  In Telegram, make a New Channel (not a group) and set it to Private.")
    if me.bot:
        print(f"  Add @{me.username} as an administrator that can post messages.")
    print(f"  Then post this in the channel:   {code}")
    print("  Waiting up to 10 minutes...")
    found = asyncio.get_running_loop().create_future()

    @client.on(events.NewMessage)
    async def seen(event):
        if (event.raw_text or "").strip() != code or found.done():
            return
        chat = await event.get_chat()
        if problem := channel_problem(chat):
            print(f"  {problem} Still waiting...")
        elif not found.done():
            found.set_result((event.chat_id, chat.title))

    try:
        return await asyncio.wait_for(found, 600)
    except asyncio.TimeoutError:
        raise VaultError("Didn't see the code in a private channel. Your login is kept, "
                         "so run setup again to retry this step.")


async def use_channel(client, app: dict, channel: int) -> None:
    try:
        await client.send_message(channel, CONNECTED)
    except errors.RPCError as e:
        raise VaultError(f"Can't post in that channel: {e}")
    save_config({**app, "channel": channel})


def cmd_setup(args):
    HOME.mkdir(parents=True, exist_ok=True)
    if args.previous:
        return swap_previous()
    if args.github:
        return later("mv_setup_github", "cmd_github_page")(args)
    return later("mv_setup", "cmd_setup_page")(args) if args.web else setup_in_terminal()


async def setup_in_terminal() -> None:
    client, app = await log_in()
    try:
        channel, title = await find_channel(client, await client.get_me())
        await use_channel(client, app, channel)
        print(f"\nConnected to '{shown(title)}'. Next, run: python modelvault.py selftest")
        print(f"Keep {HOME} private, because it holds your Telegram login.")
    finally:
        await client.disconnect()


def dummy_source(seed: int):
    """Repeatable random data, so nothing needs to be stored to check it."""
    async def read(offset, length):
        pos, end = offset, offset + length
        while pos < end:
            n, skip = divmod(pos, BLOCK)
            data = random.Random(seed * 1_000_003 + n).randbytes(BLOCK)[skip:skip + end - pos]
            pos += len(data)
            yield data
    return read


async def cmd_selftest(args) -> None:
    cfg = load_config()
    size = args.mb * 1_000_000
    if size < 1:
        raise VaultError("Use a size of at least 1 MB.")
    # Small runs still get split in two, with a first part above the 50 MB bot limit.
    part_size = PART_SIZE if size > PART_SIZE else max(BLOCK, math.ceil(size * 0.6 / BLOCK) * BLOCK)
    read = dummy_source(secrets.randbelow(10**9))
    whole = FileHash(size)
    print(f"Making {human(size)} of dummy data in memory...")
    async for data in read(0, size):
        whole.update(data)
    f = {"path": "selftest.bin", "size": size, "part_size": part_size,
         "sha256": whole.sha.hexdigest(), "git_sha1": None}
    client, parts = await connect(cfg), []
    try:
        up = Progress(size, "Uploading  ")
        await upload_file(client, cfg["channel"], read, f, "ModelVault self-test", up, set(),
                          lambda idx, off, n, sha, mid: parts.append(
                              {"idx": idx, "offset": off, "size": n, "sha256": sha, "message_id": mid}))
        up.finish()
        messages = await get_part_messages(client, cfg["channel"], parts)
        down, back = Progress(size, "Downloading"), FileHash(size)
        for p in parts:
            async for data in read_part(client, messages[p["message_id"]], p, down):
                back.update(data)
        down.finish()
        if not back.matches(f):
            raise VaultError("The file came back different. Don't archive real models yet.")
        print(f"\nPASSED: {len(parts)} parts went up, came back, and joined into an identical file.")
        if peak := max(up.peak, down.peak):
            print(f"Highest memory use: {human(peak)}. Nothing was saved to disk.")
    except errors.RPCError as e:
        raise VaultError(f"FAILED: Telegram said '{e}'. If you used a bot, run setup again "
                         "and leave the token empty to try your own account.")
    finally:
        if parts:
            try:
                await client.delete_messages(cfg["channel"], [p["message_id"] for p in parts])
            except errors.RPCError:
                print("Couldn't delete the test files. You can remove them from the channel yourself.")
        await client.disconnect()


def make_manifest(db, m) -> dict:
    snap = mc.snapshot_for_model(db, m["id"])
    if snap is not None and snap["manifest_version"] == 2:
        if snap["inventory_sha256"] is None:
            raise VaultError("This archive isn't finished, so it has no manifest yet.")
        latest = mc.latest_binding(db, snap["archive_id"])
        if latest is not None:
            revision, supersedes = latest["binding_revision"], latest["supersedes_manifest_sha256"]
            channel = latest["channel"]
        else:
            revision, supersedes, channel = 1, None, m["channel"]
        doc = mc.build_v2_manifest_for_snapshot(db, m["id"], channel, revision, supersedes,
                                                repo_alias=True)
        if latest is not None and mc.manifest_sha256_of(doc) != latest["manifest_sha256"]:
            raise VaultError("This archive's stored files don't match its latest manifest binding.")
        return doc
    return {"modelvault": 1, "repo": m["repo"], "commit": m["commit_id"], "license": m["license"],
            "channel": m["channel"], "created": m["created"],
            "files": [{**{k: f[k] for k in ("path", "size", "sha256", "git_sha1", "part_size")},
                       "parts": [{k: p[k] for k in ("idx", "offset", "size", "sha256", "message_id")}
                                 for p in file_parts(db, f["id"])]}
                      for f in model_files(db, m["id"])]}


def web_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60, connect=30))


def model_label(m) -> str:
    return f"{m['repo']} @ {m['commit_id'][:12]}"


def manifest_name(db, m) -> str:
    safe_repo = re.sub(r"[^\w.\-]+", "_", m["repo"])
    snap = mc.snapshot_for_model(db, m["id"])
    if snap is not None and snap["manifest_version"] == 2:
        return f"{safe_repo}-{snap['archive_id']}.modelvault.json"
    return f"{safe_repo}-{m['commit_id'][:8]}.modelvault.json"


def finish_repair(db, m, archive_id: str) -> None:
    """Commit repair bookkeeping in the same transaction as the posted manifest."""
    key = "repair:" + archive_id
    count = mc.recall(db, key)
    detail = f"{count} parts uploaded again" if count else "Recovered interrupted manifest update"
    db.execute("INSERT INTO events(model_id, at, kind, detail) VALUES(?,?,?,?)",
               (m["id"], now(), "repaired", detail))
    mc.fix_part_problems(db, archive_id)
    if count:
        mc.safe_enqueue_repair_record(db, archive_id, int(count))
        mc.forget(db, key)


async def post_manifest(client, db, m) -> None:
    """Save the manifest here and in the channel, and mark the model as stored.

    A sealed v2 snapshot gets the next storage binding revision (superseding the
    previous manifest hash) and its first binding also queues archive.record.
    Legacy v1 snapshots and snapshot-less legacy rows keep the v1 manifest and
    filename without fabricating v2 hashes.
    """
    import mv_group
    topic = mv_group.topic_of(db, m)
    snap = mc.snapshot_for_model(db, m["id"])
    (HOME / "manifests").mkdir(exist_ok=True)
    name = manifest_name(db, m)
    if snap is not None and snap["manifest_version"] == 2:
        archive_id = snap["archive_id"]
        latest = mc.latest_binding(db, archive_id)
        revision = (latest["binding_revision"] + 1) if latest is not None else 1
        supersedes = latest["manifest_sha256"] if latest is not None else None
        manifest_doc = mc.build_v2_manifest_for_snapshot(
            db, m["id"], m["channel"], revision, supersedes, repo_alias=True)
        checked = mc.validate_manifest_v2(manifest_doc)
        manifest_sha = checked["manifest_sha256"]
        manifest = json.dumps(manifest_doc, indent=1, ensure_ascii=False).encode("utf-8")
        (HOME / "manifests" / name).write_bytes(manifest)
        doc = io.BytesIO(manifest)
        doc.name = name
        msg = await client.send_file(
            m["channel"], doc, force_document=True, parse_mode=None, silent=True, reply_to=topic,
            caption=f"MANIFEST {model_label(m)}\nArchive {archive_id}\n"
                    "Keep this message. It can rebuild the catalogue.")
        stamp = now()
        with db:
            mc.record_binding(db, archive_id, m["channel"], revision, manifest_sha, msg.id,
                              supersedes, created_at=stamp)
            mc.mark_snapshot_stored(db, archive_id, manifest_sha, when=stamp)
            db.execute("UPDATE models SET status='stored', verified_at=NULL, manifest_message=? WHERE id=?",
                       (msg.id, m["id"]))
            if revision == 1:
                mc.safe_enqueue_archive_record(db, archive_id)
            else:
                finish_repair(db, m, archive_id)
        return
    manifest = json.dumps(make_manifest(db, m), indent=1).encode("utf-8")
    (HOME / "manifests" / name).write_bytes(manifest)
    doc = io.BytesIO(manifest)
    doc.name = name
    msg = await client.send_file(m["channel"], doc, force_document=True, parse_mode=None, silent=True, reply_to=topic,
                                 caption=f"MANIFEST {model_label(m)}\n"
                                         "Keep this message. It can rebuild the catalogue.")
    stamp = now()
    with db:
        db.execute("UPDATE models SET status='stored', verified_at=NULL, manifest_message=? WHERE id=?",
                   (msg.id, m["id"]))
        if snap is not None:
            db.execute("UPDATE archive_snapshots SET state='stored', last_verified_at=NULL, recorded_at=? "
                       "WHERE archive_id=?", (stamp, snap["archive_id"]))
            if mc.recall(db, "repair:" + snap["archive_id"]):
                finish_repair(db, m, snap["archive_id"])


async def cmd_archive(args) -> None:
    import mv_group
    cfg = load_config()
    db = open_db()
    m = client = None
    places = mv_group.chats(db, cfg)
    resume_id = getattr(args, "resume_id", None)
    if resume_id is not None:
        m = find_model(db, str(resume_id))
        if m["channel"] not in places:
            raise VaultError("This archive belongs to another Telegram channel.")
        if m["status"] != "incomplete" and all(file_complete(db, f) for f in model_files(db, m["id"])):
            print(f"Already in the vault as number {m['id']}.")
            return
        if m["status"] != "incomplete":
            raise VaultError(f"Archive {m['id']} isn't incomplete, so there is nothing to resume.")
        print(f"Continuing the unfinished archive of {m['repo']} (number {m['id']}).")
    else:
        repo, revision, only = parse_link(args.link)
        if not (revision or only or args.files or args.all or args.pick):
            m = db.execute("SELECT * FROM models WHERE repo=? AND channel IN (?,?) AND status='incomplete' "
                           "ORDER BY id DESC", (repo, places[0], places[-1])).fetchone()
        if m:
            print(f"Continuing the unfinished archive of {repo}.")
        else:
            info = await asyncio.to_thread(inspect_repo, repo, revision)
            print(f"\n{info['repo']}\n  version  {info['commit'][:12]}\n  licence  {shown(info['license'] or 'not stated')}")
            if info["gated"]:
                print("  gated    yes, so you must have accepted its terms")
            chosen = choose_files(info, only, args.files, args.all, args.yes, args.pick)
            safe_targets(HOME, chosen)     # refuse now rather than fail at restore time
            total = sum(f["size"] for f in chosen)
            seconds = total * 8 / 20e6
            print(f"\n{len(chosen)} files, {human(total)}. That uses about {human(total * 2)} of internet data, "
                  f"and takes about {max(1, round(seconds / 60))} min at 20 Mbps upload.")
            if not args.yes and input("Archive it? [Y/n] ").strip().lower() not in ("", "y", "yes"):
                print("Nothing was archived.")
                return
            existing = db.execute("SELECT * FROM models WHERE repo=? AND commit_id=? AND channel IN (?,?) ORDER BY id",
                                  (info["repo"], info["commit"], places[0], places[-1])).fetchall()
            same = [row for row in existing if same_selection(db, row["id"], chosen)]
            duplicate = next((row for row in same if row["status"] != "incomplete"
                              and all(file_complete(db, f) for f in model_files(db, row["id"]))), None)
            if duplicate is not None:
                print(f"Already in the vault as number {duplicate['id']}.")
                return
            m = next((row for row in same if row["status"] == "incomplete"), None)
            if m:
                print("Continuing the unfinished upload of these files.")
            import mv_categories
            mv_categories.choose(db, info, args)
    if m is None:
        client = await connect(cfg)
        try:
            place = await mv_group.destination(client, db, cfg)
        except BaseException:
            await client.disconnect()
            raise
        stamp = now()
        with db:
            cur = db.execute("INSERT INTO models(repo, commit_id, license, channel, created, status) "
                             "VALUES(?,?,?,?,?,'incomplete')",
                             (info["repo"], info["commit"], info["license"], place, stamp))
            m = db.execute("SELECT * FROM models WHERE id=?", (cur.lastrowid,)).fetchone()
            for f in chosen:
                db.execute("INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) "
                           "VALUES(?,?,?,?,?,?)",
                           (m["id"], f["path"], f["size"], f["sha256"], f["git_sha1"], PART_SIZE))
            mc.create_draft_snapshot(
                db, m["id"], info["repo"], info["commit"], info["license"], info["gated"],
                [{"path": f["path"], "size": f["size"], "sha256": f["sha256"],
                  "git_sha1": f["git_sha1"], "part_size": PART_SIZE} for f in chosen],
                created_at=stamp)
        import mv_details
        mv_details.save(db, info["repo"], info["commit"], info.get("details", {}))
    files = model_files(db, m["id"])
    if mc.snapshot_for_model(db, m["id"]) is None:
        with db:
            mc.create_draft_snapshot(
                db, m["id"], m["repo"], m["commit_id"], m["license"], None,
                [{"path": f["path"], "size": f["size"], "sha256": f["sha256"],
                  "git_sha1": f["git_sha1"], "part_size": f["part_size"]} for f in files],
                created_at=m["created"])
    if m["status"] != "incomplete" and all(file_complete(db, f) for f in files):
        print(f"Already in the vault as number {m['id']}.")
        return
    with db:
        db.execute("UPDATE models SET status='incomplete', verified_at=NULL WHERE id=?", (m["id"],))

    client = client or await connect(cfg)
    try:
        topic = await mv_group.place(client, db, cfg, m)
        saved = [p for f in files for p in file_parts(db, f["id"])]
        if saved:
            import mv_health
            print("Checking previously uploaded parts...")
            bad = await mv_health.look_at_parts(client, m["channel"], saved, SilentProgress())
            if bad:
                # Drop only confirmed bad checkpoints after the whole lookup succeeds.
                with db:
                    db.executemany("DELETE FROM parts WHERE file_id=? AND idx=? AND message_id=?",
                                   [(p["file_id"], p["idx"], p["message_id"]) for p, _ in bad])
                print(f"Uploading {len(bad)} missing or incorrectly sized parts again.")
        todo = [f for f in files if not file_complete(db, f)]
        progress = Progress(sum(f["size"] for f in files), "Archiving")
        progress.done = sum(p["size"] for f in files for p in file_parts(db, f["id"]))
        already = progress.done
        progress.base = already
        progress.model_id = m["id"]
        if os.environ.get(PROGRESS_ENV):
            progress.emit(force=True)
        async with web_client() as http:
            for index, f in enumerate(todo, 1):
                if os.environ.get(PROGRESS_ENV):
                    progress.label = f"Upload · File {index} of {len(todo)}"
                def save(idx, offset, size, sha, msg_id, fid=f["id"]):
                    with db:
                        db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)",
                                   (fid, idx, offset, size, sha, msg_id))
                try:
                    whole = await upload_file(
                        client, m["channel"],
                        hf_source(http, m["repo"], m["commit_id"], f["path"]), f,
                        model_label(m), progress,
                        {p["idx"] for p in file_parts(db, f["id"])}, save, topic)
                except VaultError as e:
                    if "checksum" in str(e):
                        with db:
                            db.execute("DELETE FROM parts WHERE file_id=?", (f["id"],))
                    raise
                if isinstance(whole, FileHash):
                    with db:
                        db.execute("UPDATE files SET sha256=? WHERE id=?",
                                   (whole.sha.hexdigest(), f["id"]))
        progress.finish()
        if os.environ.get(PROGRESS_ENV):
            progress.label, progress.stage = "Finishing upload", "Checking saved parts"
            progress.emit(force=True)
        files = model_files(db, m["id"])
        parts = [p for f in files for p in file_parts(db, f["id"])]
        messages = await get_part_messages(client, m["channel"], parts)
        for f in files:
            if f["sha256"] is not None:
                continue
            if f["size"] == 0:
                digest = mc.EMPTY_FILE_SHA256
            else:
                check = FileHash(f["size"])
                for p in file_parts(db, f["id"]):
                    async for data in read_part(client, messages[p["message_id"]], p, SilentProgress()):
                        check.update(data)
                if f["git_sha1"] is not None and check.git.hexdigest() != f["git_sha1"]:
                    raise VaultError(f"{shown(f['path'])} doesn't match Hugging Face's checksum, "
                                     "so it wasn't kept.")
                digest = check.sha.hexdigest()
            with db:
                db.execute("UPDATE files SET sha256=? WHERE id=?", (digest, f["id"]))
        with db:
            mc.seal_snapshot(db, m["id"])
        if os.environ.get(PROGRESS_ENV):
            progress.stage = "Saving recovery manifest"
            progress.emit(force=True)
        await post_manifest(client, db, m)
        log_event(db, m["id"], "archived")
        await mv_group.after_storing(client, db, cfg, m)
        import mv_details
        await mv_details.from_hub(db, m)       # the model card too, because the page can disappear
        print(f"\nStored as number {m['id']}: {human(progress.total - already)} sent in this run, "
              "and every part is in the channel at the right size.")
        print(f"For a full check (downloads it all again): python modelvault.py verify {m['id']}")
    finally:
        db.close()
        await client.disconnect()


def summaries(db) -> list[dict]:
    """Everything `list` and the web page show about each model."""
    marks = {r["repo"] for r in db.execute("SELECT repo FROM marks")}
    found = []
    for m in db.execute("SELECT * FROM models ORDER BY id").fetchall():
        files, seen = model_files(db, m["id"]), last_check(db, m["id"])
        parts = [p["size"] for f in files for p in file_parts(db, f["id"])]
        copies = db.execute("SELECT kind, location, status FROM copies WHERE model_id=? ORDER BY id", (m["id"],))
        found.append({
            "id": m["id"], "repo": m["repo"], "commit": m["commit_id"], "status": m["status"],
            "license": shown(m["license"]) if m["license"] else None, "size": sum(f["size"] for f in files),
            "uploaded": sum(parts),
            "created": m["created"], "verified_at": m["verified_at"], "important": m["repo"] in marks,
            "original": {"kind": seen["kind"], "at": seen["at"]} if seen else None,
            "copies": [dict(c) for c in copies], "parts": parts,
            "weights": [shown(f["path"]) for f in files if f["size"] > SMALL_LIMIT]})
    import mv_categories
    mv_categories.fill(db, found)
    return found


def cmd_list(_args) -> None:
    import mv_categories
    rows = summaries(open_db())
    if not rows:
        print("The vault is empty.")
    for r in rows:
        print(f"{r['id']:>4}  {r['status']:<10}  {human(r['size']):>9}  {r['repo']} @ {r['commit'][:8]}"
              + (f"  [{mv_categories.said(r['category'], r['uncensored'])}]" if r["category"] else "")
              + ("  [important]" if r["important"] else ""))
        seen = r["original"]
        if seen and seen["kind"] != "live":
            word = "gone or private" if seen["kind"] == "gone" else "changed"
            print(f"{'':>29}original {word} on {seen['at'][:10]}")
        for c in r["copies"]:
            print(f"{'':>29}second copy ({c['status']}): {c['location']}")
        for path in r["weights"]:
            print(f"{'':>29}{path}")


def verification_error_summary(exc: Exception) -> str:
    """A small, sanitized category for a verification error run."""
    if isinstance(exc, VaultError):
        return "verification could not start"
    if isinstance(exc, (ConnectionError, TimeoutError, OSError, httpx.HTTPError)):
        return "connection failed"
    if isinstance(exc, errors.RPCError):
        return "Telegram request failed"
    return "unexpected verification error"


async def cmd_verify(args) -> None:
    db = open_db()
    m = find_model(db, args.model)
    files = model_files(db, m["id"])
    if not all(file_complete(db, f) for f in files):
        raise VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
    snap = mc.snapshot_for_model(db, m["id"])
    if snap is None:
        raise VaultError("This archive has no catalogue snapshot.")
    if snap["state"] == "incomplete":
        raise VaultError("This archive isn't finished. Give ModelVault the same link to continue it.")
    archive_id = snap["archive_id"]
    if mc.recall(db, "repair:" + archive_id):      # the parts may be fine, but the channel's list still names the old ones
        raise VaultError("A repair of this archive was interrupted, so other PCs can't read it yet. "
                         f"Finish it first: python modelvault.py repair {m['id']}")
    started_at = now()
    run_id = str(uuid.uuid4())
    progress = Progress(sum(f["size"] for f in files), "Checking")
    checked_files = checked_parts = checked_bytes = 0
    result = "error"
    failure_summary = None
    error = None
    client = None
    try:
        cfg = load_config()
        client = await connect(cfg)
        for index, f in enumerate(files, 1):
            progress.stage = f"File {index} of {len(files)}"
            parts, whole = file_parts(db, f["id"]), FileHash(f["size"])
            try:
                messages = await get_part_messages(client, m["channel"], parts)
            except DamagedError:
                failure_summary = "part missing"
                raise
            for p in parts:
                try:
                    async for data in read_part(client, messages[p["message_id"]], p, progress):
                        whole.update(data)
                except DamagedError:
                    failure_summary = "part hash mismatch"
                    with db:
                        mc.note_part_problem(db, archive_id, f["path"], p["idx"], "changed")
                    raise
                checked_parts += 1
                checked_bytes += p["size"]
            if not whole.matches(f):
                failure_summary = "file hash mismatch"
                raise DamagedError(f"{shown(f['path'])} doesn't match the original.")
            checked_files += 1
        if (checked_files, checked_parts, checked_bytes) != (
                snap["file_count"], snap["part_count"], snap["total_bytes"]):
            failure_summary = "archive totals mismatch"
            raise DamagedError("The archive's saved totals don't match its files.")
        result = "passed"
    except DamagedError as e:
        result = "failed"
        failure_summary = failure_summary or "file hash mismatch"
        error = e
    except Exception as e:
        result = "error"
        failure_summary = verification_error_summary(e)
        error = e
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
    finished_at = now()
    mc.record_verification_run(
        db, run_id=run_id, archive_id=archive_id, result=result,
        checked_files=checked_files, checked_parts=checked_parts,
        checked_bytes=checked_bytes, failure_summary=failure_summary,
        started_at=started_at, finished_at=finished_at)
    if result == "passed":
        progress.finish()
        with db:
            mc.fix_part_problems(db, archive_id)
        log_event(db, m["id"], "verified")
        print(f"Verified. All {len(files)} files match the originals from Hugging Face.")
        return
    if result == "failed":
        log_event(db, m["id"], "damaged", "found while verifying")
        print(f"\nTo upload only the bad parts again: python modelvault.py repair {m['id']}", file=sys.stderr)
    raise error


DEVICE_NAME = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)


def safe_target(folder: Path, name: str) -> Path:
    """Refuse file names that would land outside the chosen folder."""
    pieces = PurePosixPath(name).parts
    if not pieces or any(p in ("..", "/") or re.search(r'[\\:*?"<>|\x00-\x1f]', p) for p in pieces):
        raise VaultError(f"Unsafe file name in archive: {name!r}")
    if os.name == "nt" and any(DEVICE_NAME.fullmatch(p) or p[-1] in ". " for p in pieces):
        raise VaultError(f"Windows can't store a file with this name: {name!r}")
    target = folder.joinpath(*pieces)
    if not target.resolve().is_relative_to(folder.resolve()):
        raise VaultError(f"Unsafe file name in archive: {name!r}")
    return target


def safe_targets(folder: Path, files) -> list[tuple]:
    """(file, path) pairs, refusing names Windows would treat as the same file."""
    pairs, seen = [], {}
    for f in files:
        target = safe_target(folder, f["path"])
        other = seen.setdefault(f["path"].casefold(), f["path"])
        if other != f["path"]:
            raise VaultError(f"Two files have the same name on Windows: {other!r} and {f['path']!r}")
        pairs.append((f, target))
    return pairs


FAT32_LIMIT = 4 * 1024 ** 3 - 1


def file_system(folder: Path) -> str:
    """The file system name of the drive a folder is on, or an empty string."""
    try:
        import psutil
        drives = {d.mountpoint.lower(): d.fstype for d in psutil.disk_partitions()}
    except (ImportError, OSError):
        return ""
    return drives.get(folder.resolve().anchor.lower(), "")


def restore_folder(chosen: str, m) -> Path:
    return Path(chosen).expanduser() / re.sub(r"[^\w.\-]+", "_", m["repo"])


def restore_key(target: Path, f) -> str:
    identity = [str(target.resolve()), f["model_id"], f["path"], f["sha256"]]
    return "restore:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def saved_partial(db, target: Path, f) -> Path | None:
    """Only reuse a scratch file this catalogue created for this exact restore."""
    saved = mc.recall(db, restore_key(target, f))
    if not saved:
        return None
    name, device, inode = json.loads(saved)
    if not re.fullmatch(r"[0-9a-f]{32}\.modelvault-partial", name):
        return None
    path = target.with_name(name)
    if not path.is_file() or path.is_symlink():
        return None
    stat = path.stat()
    if stat.st_nlink != 1 or (stat.st_dev, stat.st_ino) != (device, inode):
        return None
    return path


def plan_restore(db, folder: Path, files, replace: bool) -> list[tuple]:
    """(file, target, partial) for everything still to write, after checking there is room."""
    targets = safe_targets(folder, files)
    if any(t.exists() for _, t in targets):
        print("Checking the files that are already there...")
    todo = [(f, t, saved_partial(db, t, f)) for f, t in targets if not disk_matches(t, f)]
    different = [t for _, t, _ in todo if t.exists()]
    if different and not replace:
        print("These files already exist but are not the archived version:")
        for t in different:
            print(f"  {shown(t)}")
        try:
            answer = input("Replace them? [y/N] ")
        except EOFError:      # started from a web page, where nobody can type
            answer = ""
            print()
        if answer.strip().lower() not in ("y", "yes"):
            raise VaultError("Files with the same names but other contents are already there, so nothing was changed. "
                             f"Move them out of {folder}, or restore to another folder.")
    folder.mkdir(parents=True, exist_ok=True)
    need = sum(f["size"] for f, _, _ in todo)
    started = sum(min(f["size"], p.stat().st_size) for f, _, p in todo if p is not None)
    if need - started > shutil.disk_usage(folder).free:
        raise VaultError(f"This needs {human(need - started)}, and that drive doesn't have enough space.")
    if any(f["size"] > FAT32_LIMIT for f, _, _ in todo) and file_system(folder).upper() == "FAT32":
        raise VaultError("That drive is formatted as FAT32, which can't hold files over 4 GB. Use a drive "
                         "formatted as exFAT or NTFS. (Formatting a drive erases it.)")
    if len(todo) < len(files):
        print(f"{len(files) - len(todo)} files are already there and correct, so they're skipped.")
    return todo


async def cmd_restore(args) -> None:
    copies = importlib.import_module("mv_copies")
    db = open_db()
    m = find_model(db, args.model)
    files = model_files(db, m["id"])
    if not all(file_complete(db, f) for f in files):
        raise VaultError("This archive isn't finished, so it can't be restored in full.")
    folder = restore_folder(args.folder, m)
    async with copies.Sources(db, m, args.source) as sources:
        todo = plan_restore(db, folder, files, args.replace)
        progress = Progress(sum(f["size"] for f, _, _ in todo), "Restoring")
        for index, (f, target, partial) in enumerate(todo, 1):
            progress.stage = f"File {index} of {len(todo)}"
            target.parent.mkdir(parents=True, exist_ok=True)
            whole = FileHash(f["size"])
            key = restore_key(target, f)
            fresh = partial is None
            if fresh:
                partial = target.with_name(uuid.uuid4().hex + ".modelvault-partial")
            with open(partial, "x+b" if fresh else "r+b") as out:
                stat = os.fstat(out.fileno())
                marker = json.dumps([partial.name, stat.st_dev, stat.st_ino])
                if fresh:
                    with db:
                        mc.remember(db, key, marker)
                elif marker != mc.recall(db, key) or stat.st_nlink != 1:
                    raise VaultError("The partial file changed. Please restart the restore.")
                for p in file_parts(db, f["id"]):
                    whole = await sources.restore_part(f, p, out, whole, progress)
                out.truncate(f["size"])
            if not whole.matches(f):
                partial.unlink()
                raise DamagedError(f"{shown(f['path'])} doesn't match the original, so it was removed.")
            os.replace(partial, target)
            with db:
                mc.forget(db, key)
    progress.finish()
    print(f"Restored to {folder}. Every file matches the original.")


def import_manifest(source: Path) -> str:
    """Add one manifest file to the catalogue. Returns what to say about it."""
    try:
        if source.stat().st_size > mc.MAX_MANIFEST_BYTES:
            raise VaultError("That manifest is too large to be a ModelVault manifest.")
        doc = mc.parse_manifest_bytes(source.read_bytes())
        info = mc.validate_manifest(doc)
        db = open_db()
        with db:
            if info["manifest_version"] == 1:
                model_id = mc.import_v1_manifest(db, info)
            else:
                model_id = mc.import_v2_manifest(db, info)
                mc.safe_enqueue_archive_record(db, info["archive_id"])
        log_event(db, model_id, "imported", "from its manifest")
        db.close()
    except sqlite3.IntegrityError:
        raise AlreadyThere("That model is already in the catalogue.")
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise VaultError("That isn't a ModelVault manifest file.")
    return f"Added {info['repo']} as number {model_id}."


def cmd_import(args) -> int:
    source = Path(args.manifest)
    if not source.is_dir():
        print(import_manifest(source))
        return 0
    files = sorted(source.glob("*.json"))      # a recovery kit
    if not files:
        raise VaultError("There are no ModelVault manifests in that folder.")
    added = problems = 0
    for file in files:
        try:
            print(f"  {import_manifest(file)}")
            added += 1
        except AlreadyThere:
            pass
        except VaultError as e:
            problems += 1
            print(f"  {shown(file.name)}: {e}")
    print(f"Added {added} of {len(files)}. " + (f"{problems} couldn't be read." if problems else
                                               "The rest were already in the catalogue." if added < len(files) else ""))
    return 1 if problems else 0


# ---------------------------------------------------------------- start

def later(module: str, name: str):
    """A command kept in its own file, loaded only when it is used."""
    return lambda args: getattr(importlib.import_module(module), name)(args)


def category_options(s, name: str) -> None:
    from mv_categories import NAMES
    s.add_argument(name, choices=NAMES, metavar="CATEGORY", help=", ".join(NAMES),
                   **({} if name.startswith("-") else {"nargs": "?"}))
    s.add_argument("--uncensored", action=argparse.BooleanOptionalAction, help="label it as uncensored, or not")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="modelvault", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--web", action="store_true", help="answer the questions on a page in the browser")
    s.add_argument("--github", action="store_true", help="choose the public GitHub repo for `publish`, on a page in the browser")
    s.add_argument("--previous", action="store_true", help="go back to the Telegram settings from before the last change")
    s.set_defaults(run=cmd_setup)
    s = sub.add_parser("selftest")
    s.add_argument("--mb", type=int, default=100, help="size of the dummy file (default 100)")
    s.set_defaults(run=cmd_selftest)
    s = sub.add_parser("archive")
    s.add_argument("link")
    s.add_argument("--files", help='only weights matching a pattern, like "*Q5_K_M*"')
    s.add_argument("--pick", action="append", metavar="NAME",
                   help="one version by its exact listed name (can be repeated)")
    s.add_argument("--all", action="store_true", help="save every file in the model")
    s.add_argument("--yes", action="store_true", help="accept the suggestions without asking")
    s.add_argument("--resume-id", type=int, metavar="NUMBER",
                   help="continue this exact incomplete archive number")
    category_options(s, "--category")
    s.set_defaults(run=cmd_archive)
    sub.add_parser("list").set_defaults(run=cmd_list)
    s = sub.add_parser("verify")
    s.add_argument("model")
    s.set_defaults(run=cmd_verify)
    s = sub.add_parser("restore")
    s.add_argument("model")
    s.add_argument("folder")
    s.add_argument("--replace", action="store_true", help="replace files that differ, without asking")
    s.add_argument("--from", dest="source", choices=["telegram", "drive", "mirror", "original"],
                   help="use only this copy (default: Telegram, then any other that works)")
    s.set_defaults(run=cmd_restore)
    s = sub.add_parser("export")
    s.add_argument("model")
    s.add_argument("folder", help="a folder on the external drive")
    s.add_argument("--replace", action="store_true", help="replace files that differ, without asking")
    s.set_defaults(run=later("mv_copies", "cmd_export"), source=None)
    s = sub.add_parser("mirror")
    s.add_argument("model")
    s.add_argument("--yes", action="store_true", help="copy without asking")
    s.add_argument("--accept-newer", action="store_true", help="copy even if the original has changed")
    s.set_defaults(run=later("mv_copies", "cmd_mirror"))
    s = sub.add_parser("copies")
    s.add_argument("model")
    s.set_defaults(run=later("mv_copies", "cmd_copies"))
    s = sub.add_parser("publish")
    s.add_argument("model")
    s.add_argument("--yes", action="store_true", help="publish without asking")
    s.set_defaults(run=later("mv_publish", "cmd_publish"))
    s = sub.add_parser("unpublish")
    s.add_argument("model", help="its number, or the name `published` shows")
    s.add_argument("--yes", action="store_true", help="take it down without asking")
    s.set_defaults(run=later("mv_publish", "cmd_unpublish"))
    sub.add_parser("published").set_defaults(run=later("mv_publish", "cmd_published"))
    s = sub.add_parser("check")
    s.add_argument("model", nargs="?", help="one model, or leave out for all")
    s.set_defaults(run=later("mv_watch", "cmd_check"))
    s = sub.add_parser("enrich")
    s.add_argument("model", nargs="?", help="one model, or leave out for every model without details")
    s.set_defaults(run=later("mv_details", "cmd_enrich"))
    s = sub.add_parser("scan")
    s.add_argument("model", nargs="?", help="one model, or leave out for all")
    s.set_defaults(run=later("mv_health", "cmd_scan"))
    sub.add_parser("health").set_defaults(run=later("mv_health", "cmd_health"))
    s = sub.add_parser("kit")
    s.add_argument("folder", help="where to put the recovery kit, ideally on another drive")
    s.set_defaults(run=later("mv_health", "cmd_kit"))
    sub.add_parser("doctor").set_defaults(run=later("mv_health", "cmd_doctor"))
    s = sub.add_parser("versions")
    s.add_argument("model")
    s.set_defaults(run=later("mv_versions", "cmd_versions"))
    s = sub.add_parser("compare")
    s.add_argument("first")
    s.add_argument("second")
    s.set_defaults(run=later("mv_versions", "cmd_compare"))
    s = sub.add_parser("history")
    s.add_argument("model")
    s.set_defaults(run=later("mv_watch", "cmd_history"))
    s = sub.add_parser("repair")
    s.add_argument("model")
    s.add_argument("--yes", action="store_true", help="upload without asking")
    s.set_defaults(run=later("mv_watch", "cmd_repair"))
    s = sub.add_parser("search")
    s.add_argument("words", nargs="*", help="extra words, like qwen or 8b")
    s.add_argument("--label", choices=["documented", "claimed", "unclear"])
    s.add_argument("--sort", choices=["downloads", "updated", "likes"], default="downloads")
    s.add_argument("--limit", type=int, choices=range(1, 51), default=10, metavar="1-50")
    s.set_defaults(run=later("mv_search", "cmd_search"))
    for name in ("mark", "unmark"):
        s = sub.add_parser(name)
        s.add_argument("link")
        s.set_defaults(run=later("mv_search", "cmd_mark"))
    sub.add_parser("marks").set_defaults(run=later("mv_search", "cmd_marks"))
    s = sub.add_parser("web")
    s.add_argument("--port", type=int, choices=range(1024, 65536), metavar="PORT",
                   help="default: 8377, or the next free one")
    s.add_argument("--idle", action="store_true", help="close by itself after 15 minutes without use")
    s.add_argument("--no-browser", action="store_true", help="only print the link")
    s.add_argument("--desktop", action="store_true", help="open the other layout, from the local-web folder")
    s.set_defaults(run=later("mv_web", "cmd_web"))
    s = sub.add_parser("connect")
    s.add_argument("site", nargs="?", help="the address of your ModelVault website")
    s.add_argument("--remove", action="store_true", help="stop the website from using this computer")
    s.set_defaults(run=later("mv_connect", "cmd_connect"))
    # Browsers start this one with text from a website, so it must never get any options.
    s = sub.add_parser("open", help="used by the website's Connect button")
    s.add_argument("url", nargs="?")
    s.set_defaults(run=later("mv_connect", "cmd_open"))
    s = sub.add_parser("schedule")
    s.add_argument("--at", type=lambda t: importlib.import_module("mv_schedule").clock(t), default="12:00",
                   metavar="HH:MM", help="when to check each day (default 12:00)")
    s.add_argument("--remove", action="store_true", help="remove the daily check")
    s.set_defaults(run=later("mv_schedule", "cmd_schedule"))
    sub.add_parser("sync").set_defaults(run=later("mv_sync", "cmd_sync"))
    s = sub.add_parser("category")
    s.add_argument("model", nargs="?")
    category_options(s, "category")
    s.add_argument("--share", action="store_true", help="only send earlier changes to the storage group")
    s.set_defaults(run=later("mv_categories", "cmd_category"))
    s = sub.add_parser("group")
    s.add_argument("--yes", action="store_true", help="make it without asking")
    s.set_defaults(run=later("mv_group", "cmd_group"))
    s = sub.add_parser("import")
    s.add_argument("manifest")
    s.set_defaults(run=cmd_import)
    return p


COMMANDS = {"setup", "selftest", "archive", "list", "verify", "restore", "import",
            "check", "history", "repair", "search", "mark", "unmark", "marks",
            "export", "mirror", "copies", "web", "connect", "open", "schedule", "sync",
            "publish", "unpublish", "published", "enrich", "scan", "health", "kit", "doctor",
            "versions", "compare", "category", "group"}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):     # Windows consoles can't print every file name
            stream.reconfigure(errors="replace")
    try:
        if not argv:
            argv = ["archive", input("Paste a Hugging Face model link: ")] if CONFIG.exists() else ["setup"]
        elif argv[0] not in COMMANDS and not argv[0].startswith("-"):
            argv.insert(0, "archive")
        args = build_parser().parse_args(argv)
        result = args.run(args)
        if asyncio.iscoroutine(result):
            result = asyncio.run(result)
        return result or 0
    except VaultError as e:
        print(f"\n{e}", file=sys.stderr)
    except (errors.ServerError, errors.TimedOutError) as e:
        print(f"\nTelegram is having trouble right now: {e}. Run the same command to continue.", file=sys.stderr)
    except errors.RPCError as e:
        print(f"\nTelegram refused that: {e}", file=sys.stderr)
    except (ConnectionError, httpx.HTTPError) as e:
        print(f"\nConnection problem: {e}. Run the same command to continue.", file=sys.stderr)
    except OSError as e:
        print(f"\nCouldn't read or write a file: {e}", file=sys.stderr)
    except EOFError:
        print("\nThat needs an answer, and there was nobody to ask, so it stopped.", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nStopped. Finished parts are kept, so the same command continues from there.", file=sys.stderr)
    return 1


def stop_on_break() -> None:
    """Treat Ctrl+Break like Ctrl+C. The web page uses it to stop a command."""
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)


if __name__ == "__main__":
    # The mv_* files import this one by name, so run that same copy and not a second one.
    stop_on_break()
    sys.exit(importlib.import_module("modelvault").main())
