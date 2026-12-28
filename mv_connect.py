"""Lets one website, the owner's, use ModelVault on this computer.

A website can't start programs, so `connect` teaches Windows the modelvault:// link once.
The site's button opens that link, the owner allows it, and a small server with no window
answers on 127.0.0.1. It only answers that site, and only to store, sort into categories, verify, sync and look
things up. It can also save a stored model to the Downloads folder, make it public, take it down or make the
storage group, but asks on this computer every time.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

import modelvault as mv
import mv_group
import mv_health
import mv_jobs
import mv_publish
import mv_web

try:
    import winreg
except ImportError:
    winreg = None

PORT = 8391                      # web/app.js and web/vercel.json name it too
KEY = r"Software\Classes\modelvault"
# Storing, checking and looking things up. "share" only sends a changed category to the storage group and the public list.
ACTIONS = ("archive", "continue", "verify", "sync", "check", "scan", "enrich", "doctor", "share")
ASKS_FIRST = ("restore", "publish", "unpublish", "group")
COPY_KINDS = {"drive": "External drive copy", "mirror": "Private Hugging Face copy"}
COPY_STATUSES = ("ready", "pending", "partial", "damaged")


def on_windows() -> bool:
    return os.name == "nt"


# ---------------------------------------------------------------- the site and the browsers allowed

def settings() -> dict:
    """{"site": address or None, "allowed": fingerprints of the browsers the owner said yes to}"""
    try:
        saved = json.loads((mv.HOME / "site.json").read_text("utf-8"))
        return {"site": saved["site"], "allowed": list(saved["allowed"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"site": None, "allowed": []}


def save_settings(new: dict) -> None:
    mv.HOME.mkdir(parents=True, exist_ok=True)
    fresh = mv.HOME / "site.new"
    fresh.write_text(json.dumps(new), "utf-8")
    os.replace(fresh, mv.HOME / "site.json")


def fingerprint(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8", "replace")).hexdigest()


def site_address(typed: str) -> str:
    """The address the way browsers send it, like https://name.vercel.app"""
    problem = mv.VaultError("Use the address of your website, like https://name.vercel.app")
    typed = typed.strip()
    try:
        url = urlsplit(typed if "://" in typed else f"https://{typed}")
        host, port = url.hostname or "", url.port
    except ValueError:
        raise problem
    named = re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", host)
    local = url.scheme == "http" and host.endswith(".localhost")     # for trying the site before it is online
    if not named or "@" in url.netloc or not (url.scheme == "https" or local):
        raise problem
    usual = 443 if url.scheme == "https" else 80
    return f"{url.scheme}://{host}" + (f":{port}" if port not in (None, usual) else "")


def cmd_connect(args) -> None:
    if not on_windows():
        raise mv.VaultError("The Connect button only works on Windows. Use `python modelvault.py web` here.")
    if args.remove:
        found = False
        for path in (rf"{KEY}\shell\open\command", rf"{KEY}\shell\open", rf"{KEY}\shell", KEY):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
                found = True
            except FileNotFoundError:
                pass
        found = found or settings()["site"] is not None
        (mv.HOME / "site.json").unlink(missing_ok=True)
        print("Removed. The website can't use this computer any more." if found else "There was nothing to remove.")
        return
    if not args.site:
        raise mv.VaultError("Add the address of your website: python modelvault.py connect https://name.vercel.app")
    site, before = site_address(args.site), settings()
    save_settings({"site": site, "allowed": before["allowed"] if before["site"] == site else []})
    quiet = Path(sys.executable).with_name("pythonw.exe")      # doesn't open a window
    command = f'"{quiet if quiet.exists() else sys.executable}" "{mv_web.SCRIPT}" open "%1"'
    for path, values in ((KEY, {"": "URL:ModelVault", "URL Protocol": ""}),
                         (rf"{KEY}\shell\open\command", {"": command})):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            for name, value in values.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    print(f"Ready. Open {site} on this computer and click Connect to PC.\n"
          "Only that website can use ModelVault here. It can't delete or replace anything in your channel, and ModelVault "
          "asks you before it saves a model on this computer, makes one public or takes one down.\n"
          "To undo this: python modelvault.py connect --remove")
    if not mv.CONFIG.exists():
        print("Telegram isn't connected on this computer yet. Run: python modelvault.py setup")


# ---------------------------------------------------------------- the button

def message_box(text: str, kind: int) -> int:
    import ctypes
    in_front = 0x10000 | 0x40000      # MB_SETFOREGROUND | MB_TOPMOST
    return ctypes.windll.user32.MessageBoxW(None, text, "ModelVault", kind | in_front)


def ask_owner(text: str) -> bool:
    return message_box(text, 0x4 | 0x20 | 0x100) == 6      # yes or no, with No as the default


def tell_owner(text: str) -> None:
    message_box(text, 0x40)


def downloads_folder() -> Path:
    """Where Windows keeps this person's downloads, which may be on another drive."""
    usual = Path.home() / "Downloads"
    if not on_windows():
        return usual
    import ctypes
    from ctypes import wintypes
    ask = ctypes.windll.shell32.SHGetKnownFolderPath
    ask.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
    found = ctypes.c_wchar_p()
    failed = ask(uuid.UUID("374de290-123f-4565-9164-39c4925e467b").bytes_le, 0, None, ctypes.byref(found))
    try:
        return usual if failed or not found.value else Path(found.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)


def download_folder(db, m) -> Path:
    """The folder to hand to `restore`. Two versions of one model must not share it."""
    folder = downloads_folder() / "ModelVault"
    versions = db.execute("SELECT COUNT(DISTINCT commit_id) FROM models WHERE repo=?", (m["repo"],)).fetchone()[0]
    return folder / m["commit_id"][:8] if versions > 1 else folder


def helper_running() -> bool:
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        c.request("GET", "/")
        return c.getresponse().getheader("Server", "").startswith("ModelVault")
    except (OSError, http.client.HTTPException):
        return False
    finally:
        c.close()


def cmd_open(args) -> int:
    if args.url is None:
        return serve()
    link = re.fullmatch(r"modelvault://connect/?\?code=([A-Za-z0-9_-]{43})", args.url)
    if not link:
        tell_owner("That link isn't from ModelVault's Connect button, so nothing was started.")
        return 1
    now = settings()
    if not now["site"]:
        tell_owner("Tell ModelVault which website to trust first. In its folder, run:\n\n"
                   "python modelvault.py connect https://your-site")
        return 1
    code = fingerprint(link[1])
    if code not in now["allowed"]:
        if not ask_owner(f"Allow {now['site']} to use ModelVault on this computer?\n\n"
                         "It can store Hugging Face models in your Telegram channel, verify them and list them. "
                         "It can't delete or replace anything in your channel, and ModelVault asks you again before it "
                         "saves a model on this computer, makes one public or takes one down.\n\n"
                         "Choose No if you didn't just click Connect to PC."):
            return 1
        save_settings({**now, "allowed": [*now["allowed"], code][-10:]})
    if helper_running():
        return 0
    try:
        process = mv_web.start_hidden("open")
        # pythonw has no console. Surface early failures here instead of leaving
        # the browser waiting for a helper that has already exited.
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return 0
        if helper_running():  # another click started it first
            return 0
        tell_owner(f"ModelVault stopped during startup. Check whether another app is using port {PORT}. "
                   "Close that app if appropriate, then click Connect to PC again.")
    except OSError:
        tell_owner("Windows couldn't start ModelVault. Check the installation and folder permissions, "
                   "then click Connect to PC again.")
    return 1


# ---------------------------------------------------------------- answering the site

def public_copies(copies) -> list[dict]:
    """Second copies as the website may see them: no paths, no mirror names."""
    result = []
    for copy in copies if isinstance(copies, list) else []:
        kind = copy.get("kind") if isinstance(copy, dict) else None
        kind = kind if isinstance(kind, str) and kind in COPY_KINDS else "other"
        status = copy.get("status") if isinstance(copy, dict) else None
        status = status if isinstance(status, str) and status in COPY_STATUSES else "unknown"
        result.append({"kind": kind, "status": status, "label": COPY_KINDS.get(kind, "Second copy")})
    return result


def public_model(model: dict) -> dict:
    return {**model, "copies": public_copies(model.get("copies"))}


def get_vault(query) -> dict:
    vault = mv_web.get_vault(query)
    # A saved config alone cannot sign in after the Telegram session was removed.
    state, _ = mv_health.telegram_state()
    return {**vault, "connected": state == "ready", "telegram_state": state,
            "models": [public_model(m) for m in vault["models"]]}


def get_model(query) -> dict:
    return public_model(mv_web.get_model(query))


def get_status(query) -> dict:
    """Without this computer's folders and its number in the catalogue."""
    status = mv_web.get_status(query)
    del status["device"]
    for part in ("telegram", "catalogue"):
        status[part] = {**status[part], "detail": mv_jobs.without_paths(status[part]["detail"])}
    return status


class SiteHandler(mv_web.Handler):
    files, origin = {}, "site"
    gets = {**mv_web.GETS, "/api/vault": get_vault, "/api/model": get_model, "/api/status": get_status}

    def site(self) -> str | None:
        """The website, if this request comes from it."""
        site = settings()["site"]
        return site if site and self.headers.get("Origin") == site else None

    def extra_headers(self) -> dict:
        site = self.site()
        return {"Vary": "Origin", **({"Access-Control-Allow-Origin": site} if site else {})}

    def check_sender(self, changes: bool) -> None:
        if self.headers.get("Host", "") not in self.server.hosts:
            raise mv_web.Refused(403, "Wrong address.")
        if not self.site():
            raise mv_web.Refused(403, "This website can't use ModelVault.")

    def check_token(self) -> None:
        if fingerprint(self.headers.get("X-ModelVault-Token", "")) not in settings()["allowed"]:
            raise mv_web.Refused(401, "This browser isn't connected yet. Click Connect to PC.")
        self.server.last_used = time.monotonic()

    def do_OPTIONS(self):
        """Browsers ask this before a website's request to this computer."""
        try:
            self.check_sender(changes=True)
        except mv_web.Refused as e:
            self.reply(e.status, b"", "text/plain")
            return
        self.send_response(204)
        for name, value in {**self.extra_headers(), "Access-Control-Allow-Methods": "GET, POST",
                            "Access-Control-Allow-Headers": "X-ModelVault-Token, Content-Type",
                            "Access-Control-Allow-Private-Network": "true", "Access-Control-Max-Age": "600"}.items():
            self.send_header(name, value)
        self.end_headers()

    def job_view(self, job):
        """Without this computer's folders, except that a download is in Downloads."""
        if job and job["message"]:
            job = {**job, "message": job["message"].replace(str(downloads_folder()), "Downloads")}
        return mv_jobs.public(job)

    def open_page(self) -> None:
        """Show ModelVault's own page on this computer, for what the website may not do. The site gets no link to it."""
        page, log = self.server.page, mv.HOME / "web.log"
        if page is not None and page.poll() is None and (found := re.search(r"http://127\.0\.0\.1:\d+/#token=\S+", log.read_text("utf-8"))):
            webbrowser.open(found[0])
            return
        self.server.page = mv_web.start_hidden("web", "--idle")

    def download(self, body: dict) -> int:
        """Save a stored model on this computer. The site only names it: the folder is chosen here."""
        db = mv.open_db()
        try:
            m = mv_web.known_model(db, body)
            mv_web.need(m["status"] != "incomplete", "This model isn't finished yet, so it can't be downloaded.")
            size, folder = sum(f["size"] for f in mv.model_files(db, m["id"])), download_folder(db, m)
        finally:
            db.close()
        drive = folder.anchor
        room = f" ({drive} has {mv.human(shutil.disk_usage(drive).free)} free)" if os.path.exists(drive) else ""
        return self.start_if_allowed(f"Download {m['repo']} to this computer?\n\n"
                              f"Size: {mv.human(size)}{room}\nFolder: {mv.restore_folder(str(folder), m)}\n\n"
                              "Choose No if you didn't just click Download on the website.", "nothing was downloaded",
                                     {"action": "restore", "title": f"Downloading {m['repo']}", "model_id": m["id"], "repo": m["repo"],
                                      "argv": ["restore", str(m["id"]), str(folder)]})

    def publishing(self, body: dict) -> int:
        """Make a stored model public, or take it down."""
        db = mv.open_db()
        try:
            job = mv_web.job_command(db, body)
            m = mv_web.known_model(db, body)
            size, cfg = mv_publish.describe(db, m)["size"], mv_publish.load_settings()
            if body["action"] == "publish" and (reason := mv_publish.refusal(db, m)):
                raise mv_web.Refused(409, f"This model can't be made public. {reason}")
        finally:
            db.close()
        if body["action"] == "publish":
            question, no = (f"Make {m['repo']} public?\n\nAnyone will be able to download it from {cfg['repo']} on GitHub.\n"
                            f"Size: {mv.human(size)}, downloaded from Telegram and uploaded again."), "nothing was published"
        else:
            question, no = (f"Take down {m['repo']}?\n\nIt will be deleted from {cfg['repo']} on GitHub. "
                            "Your private copy in Telegram stays."), "nothing was taken down"
        return self.start_if_allowed(f"{question}\n\nChoose No if you didn't just click this on the website.", no, job)

    def start_if_allowed(self, question: str, no: str, job: dict) -> int:
        """Ask on this computer, and only start the command after a yes."""
        self.server.jobs.refuse_twin(job["argv"])
        if not self.server.asking.acquire(blocking=False):
            raise mv_web.Refused(409, "ModelVault is already showing a question on this PC. Answer that one first.")
        try:
            if not ask_owner(question):
                raise mv_web.Refused(409, f"You chose No on this PC, so {no}.")
            return self.server.jobs.add(**job, origin=self.origin)
        finally:
            self.server.last_used = time.monotonic()
            self.server.asking.release()

    def storage_group(self) -> int:
        """Make the storage group, or repair it. The answer holds an invite link, so this asks every time."""
        db = mv.open_db()
        try:
            there = mv_group.saved(db) is not None
            job = mv_web.job_command(db, {"action": "group"})
        finally:
            db.close()
        question = ("Make a new invite link for the storage group and show it on the website?\n\nWhoever opens the link can see every "
                    f"model in the group. It works for {mv_group.LINK_USES} people, for {mv_group.LINK_DAYS} days." if there else
                    f"Make a private Telegram group called \"{mv_group.TITLE}\"?\n\nIt gets a topic for each category, and new "
                    "models are stored there. Your channel stays as it is. The website then shows an invite link for your own "
                    "Telegram accounts.")
        return self.start_if_allowed(f"{question}\n\nChoose No if you didn't just click this on the website.",
                                     "no link was made" if there else "nothing was made", job)

    def start(self, body: dict) -> dict:
        if body.get("action") == "group":
            return {"id": self.storage_group()}
        if body.get("action") == "restore":
            return {"id": self.download(body)}
        if body.get("action") in ("publish", "unpublish"):
            return {"id": self.publishing(body)}
        if body.get("action") not in ACTIONS:
            raise mv_web.Refused(403, "The website can't do that. Use the terminal on this computer.")
        return super().start(body)

    def retry(self, number: int) -> int:
        """Trying again needs the same yes as the first time."""
        row = self.server.jobs.row(number)
        if row["action"] in ASKS_FIRST:
            return self.start({"action": row["action"], "id": row["model_id"]})["id"]
        if row["action"] not in ACTIONS:
            raise mv_web.Refused(403, "The website can't do that. Open ModelVault on this PC.")
        return super().retry(number)

    def act(self, body: dict) -> dict:
        if self.path == "/api/disconnect":
            queue = self.server.jobs.view()
            if any(j["state"] == "running" or (j["state"] == "queued" and not queue["hold"])
                   for j in queue["jobs"]):
                raise mv_web.Refused(409, "A transfer is running. Wait for it to finish, or stop it first.")
            self.server.close_soon()
            return {}
        if self.path == "/api/queue/next" and type(body.get("id")) is int:
            if self.server.jobs.row(body["id"])["action"] not in ACTIONS:
                raise mv_web.Refused(403, "Change the order of this transfer on the PC.")
        if self.path in ("/api/jobs", "/api/job/stop", "/api/category") or self.path.startswith("/api/queue/"):
            return super().act(body)
        if self.path == "/api/open-page":
            self.open_page()
            return {}
        if self.path == "/api/setup":      # the page's Connect Telegram button, which opens setup on this computer
            if mv_health.telegram_state()[0] == "ready":
                raise mv_web.Refused(409, "Telegram is already connected on this PC.")
            return super().act(body)
        if self.path == "/api/github":     # its Set up publishing button, which opens a page on this computer
            if mv_publish.settings_file().exists():
                raise mv_web.Refused(409, "Publishing is already set up on this PC. To change it, open ModelVault there.")
            return super().act(body)
        raise mv_web.Refused(404, "Nothing here.")


class SiteServer(mv_web.Server):
    idle = True

    def __init__(self, port: int):
        super().__init__(port, SiteHandler)
        self.asking = threading.Lock()      # held while a question is on the screen
        self.page = None                    # the local page this helper opened, if any

    def in_use(self) -> bool:
        return super().in_use() or self.asking.locked()


def make_site_server(port: int) -> SiteServer:
    try:
        return SiteServer(port)
    except OSError:
        raise mv.VaultError(f"Port {port} is already in use by another program, so the website can't connect.")


def serve() -> int:
    server = make_site_server(PORT)
    print(f"Answering {settings()['site']} on this computer. Close this to disconnect it.", flush=True)
    try:
        server.serve_forever()
    finally:
        server.jobs.close()
        server.server_close()
    return 0
