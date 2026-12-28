"""The local web page: the same commands as the terminal, on 127.0.0.1 only.

Every action runs as a separate `modelvault.py` process, so the page can't behave
differently from the command line, and closing the browser doesn't stop anything.
"""
from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from urllib.parse import parse_qs, urlsplit

import modelvault as mv
import mv_catalogue as mc
import mv_details
import mv_publish
import mv_search
import mv_watch

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "modelvault.py"
FILES = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
         "/app.js": ("app.js", "text/javascript"), "/search.js": ("search.js", "text/javascript"),
         "/icon.svg": ("icon.svg", "image/svg+xml")}
# Private desktop UI assets served exclusively on `modelvault.py web` (never exposed via mv_connect.py).
LOCAL_FILES = {
    "/": ("local-web", "index.html", "text/html"),
    "/icon.svg": ("local-web", "icon.svg", "image/svg+xml"),
    "/search.js": ("web", "search.js", "text/javascript"),
    "/styles/tokens.css": ("local-web", "styles/tokens.css", "text/css"),
    "/styles/app.css": ("local-web", "styles/app.css", "text/css"),
    "/src/app.js": ("local-web", "src/app.js", "text/javascript"),
    "/src/api.js": ("local-web", "src/api.js", "text/javascript"),
    "/src/components/ui.js": ("local-web", "src/components/ui.js", "text/javascript"),
    "/src/views/vault.js": ("local-web", "src/views/vault.js", "text/javascript"),
    "/src/views/find.js": ("local-web", "src/views/find.js", "text/javascript"),
    "/src/views/add.js": ("local-web", "src/views/add.js", "text/javascript"),
    "/src/views/localModel.js": ("local-web", "src/views/localModel.js", "text/javascript"),
    "/src/views/sharedCatalogue.js": ("local-web", "src/views/sharedCatalogue.js", "text/javascript"),
    "/src/views/syncDashboard.js": ("local-web", "src/views/syncDashboard.js", "text/javascript"),
    "/src/views/onboarding.js": ("local-web", "src/views/onboarding.js", "text/javascript"),
}
BODY_LIMIT = 100_000
FEATURES = ["sync", "download", "publish", "details"]      # the website may be newer than the ModelVault on this computer
# As options, because the Python that comes with the Windows setup file ignores PYTHON... variables.
PYTHON_OPTIONS = ["-u", "-X", "utf8"]
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self' https://huggingface.co; "
                               "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
}


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- running commands

class Job:
    """One command in its own process, with its latest progress and output."""

    def __init__(self, title: str, argv: list[str]):
        self.title, self.progress, self.stopping = title, None, False
        self.state, self.message = "running", ""
        self.log = collections.deque(maxlen=200)
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        self.process = subprocess.Popen(
            [sys.executable, *PYTHON_OPTIONS, str(SCRIPT), *argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", **flags,
            env={**os.environ, mv.PROGRESS_ENV: "1"})
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self) -> None:
        for line in self.process.stdout:
            if line.startswith(mv.PROGRESS_MARK):
                self.progress = json.loads(line[len(mv.PROGRESS_MARK):])
            elif line.strip():
                self.log.append(line.rstrip())
        code = self.process.wait()
        # The page has buttons for the next step, so skip hints about what to type.
        said = [line.strip() for line in self.log if "python modelvault.py " not in line]
        self.message = said[-1] if said else ""
        self.state = "done" if code == 0 else "stopped" if self.stopping else "failed"

    def stop(self) -> None:
        """Ask the command to stop. Finished parts are already saved, so force is safe too."""
        self.stopping = True
        for patience in (3, 7):      # a command that is still starting up can miss the first request
            try:
                self.process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                self.process.wait(patience)
                return
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                return               # it had already ended
        self.process.kill()

    def view(self) -> dict:
        return {"title": self.title, "state": self.state, "progress": self.progress,
                "message": self.message, "log": list(self.log)}


def start_hidden(*argv: str) -> subprocess.Popen:
    """Run a command on its own, without a window."""
    # python.exe and not pythonw.exe: this gives it a console nobody sees, which stopping a transfer needs.
    python = Path(sys.executable).with_name("python.exe")
    with open(mv.HOME / f"{argv[0]}.log", "w", encoding="utf-8") as log:
        return subprocess.Popen([str(python if python.exists() else sys.executable), *PYTHON_OPTIONS, str(SCRIPT), *argv],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=SCRIPT.parent,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Jobs:
    """At most one command at a time, because they share one Telegram login."""

    def __init__(self):
        self.lock, self.current = threading.Lock(), None

    def start(self, title: str, argv: list[str]) -> None:
        with self.lock:
            if self.busy():
                raise Refused(409, "Something is already running. Wait for it to finish, or stop it first.")
            self.current = Job(title, argv)

    def busy(self) -> bool:
        return bool(self.current and self.current.state == "running")

    def close(self) -> None:
        if self.busy():
            self.current.stop()


def need(ok, message: str) -> None:
    if not ok:
        raise Refused(400, message)


def known_model(db, body: dict):
    need(type(body.get("id")) is int, "Which model?")
    return mv.find_model(db, str(body["id"]))


def chosen_folder(body: dict) -> str:
    folder = body.get("folder")
    need(isinstance(folder, str) and folder.strip() and len(folder) < 1000, "Type the folder to use.")
    folder = folder.strip().strip('"')
    full = PureWindowsPath(folder).is_absolute() if os.name == "nt" else folder.startswith("/")
    need(full, "Use a full folder path, like E:\\restored.")
    return folder


def job_command(db, body: dict) -> tuple[str, list[str]]:
    """(title, arguments) for an action from the page. Everything in it is checked here."""
    action = body.get("action")
    if action == "archive":
        repo, commit, picks = body.get("repo"), body.get("commit"), body.get("picks")
        need(isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9_][\w.\-]*(/[\w.\-]+)?", repo), "Which model?")
        need(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit), "Which version of the model?")
        need(isinstance(picks, list) and len(picks) <= 500 and all(isinstance(p, str) for p in picks),
             "Choose which files to archive.")
        return f"Storing {repo}", ["archive", f"https://huggingface.co/{repo}/tree/{commit}", "--yes",
                                     *(f"--pick={p}" for p in picks)]
    if action == "sync":
        return "Reading the channel", ["sync"]
    need(action in ("continue", "verify", "check", "repair", "copies", "restore", "export", "publish", "unpublish"),
         "Unknown action.")
    m = known_model(db, body)
    name, number = m["repo"], str(m["id"])
    if action == "continue":
        need(m["status"] == "incomplete", "That archive is already finished.")
        return f"Storing {name}", ["archive", name, "--yes"]
    if action in ("restore", "export"):
        replace = ["--replace"] if body.get("replace") is True else []
        title = "Restoring" if action == "restore" else "Copying to a drive:"
        return f"{title} {name}", [action, number, chosen_folder(body), *replace]
    if action in ("publish", "unpublish"):       # the page has already asked
        return f"Making {name} public" if action == "publish" else f"Taking down {name}", [action, number, "--yes"]
    titles = {"verify": "Verifying", "check": "Checking the original of", "repair": "Repairing",
              "copies": "Checking second copies of"}
    return f"{titles[action]} {name}", [action, number, *(["--yes"] if action == "repair" else [])]


# ---------------------------------------------------------------- answers for the page

def telegram_ready() -> bool:
    try:
        return bool(mv.load_config())
    except mv.VaultError:
        return False


def get_vault(_query) -> dict:
    db = mv.open_db()
    try:
        return {"features": FEATURES, "connected": telegram_ready(), "models": mv.summaries(db), "marks": mv_search.marked(db)}
    finally:
        db.close()


def get_model(query) -> dict:
    db = mv.open_db()
    try:
        number = query.get("id", "")
        need(number.isdigit(), "Which model?")
        m = mv.find_model(db, number)
        [summary] = [s for s in mv.summaries(db) if s["id"] == m["id"]]
        files = [{"path": mv.shown(f["path"]), "size": f["size"], "hash": f["sha256"] or f["git_sha1"],
                  "parts": len(mv.file_parts(db, f["id"])),
                  "needed": len(mv.split_parts(f["size"], f["part_size"]))} for f in mv.model_files(db, m["id"])]
        events = [{**e, "word": mv_watch.WORDS.get(e["kind"], e["kind"])} for e in mv_watch.timeline(db, m)]
        return {**summary, "files": files, "timeline": events}
    finally:
        db.close()


def get_inspect(query) -> dict:
    repo, revision, only = mv.parse_link(query.get("link", ""))
    info = mv.inspect_repo(repo, revision)
    small, choices, default = mv.build_choices(info["files"])
    if only:
        default = {i for i, c in enumerate(choices) if any(f["path"] == only for f in c["files"])}
        need(default or any(f["path"] == only for f in small), f"{only} isn't in this model.")
    return {"repo": info["repo"], "commit": info["commit"], "license": info["license"], "gated": info["gated"],
            "small": {"count": len(small), "size": sum(f["size"] for f in small)},
            "choices": [{"name": c["name"], "size": c["size"], "count": len(c["files"]), "suggested": i in default}
                        for i, c in enumerate(choices)]}


def get_evidence(query) -> dict:
    return asyncio.run(mv_search.evidence(mv.parse_link(query.get("repo", ""))[0]))


def get_card(query) -> dict:
    repo = mv.parse_link(query.get("repo", ""))[0]

    async def read():
        async with mv.web_client() as http:
            return await mv_search.read_card(http, repo)
    card = asyncio.run(read())
    return {"text": None if card is None else mv_search.card_text(card).strip()}


def get_details(query) -> dict:
    need(query.get("id", "").isdigit(), "Which model?")
    db = mv.open_db()
    try:
        return mv_details.of_model(db, mv.find_model(db, query["id"]))
    finally:
        db.close()


def get_publishing(_query) -> dict:
    db = mv.open_db()
    try:
        return mv_publish.state(db)
    finally:
        db.close()


def post_mark(body) -> dict:
    need(isinstance(body.get("repo"), str) and isinstance(body.get("important"), bool), "Which model?")
    db = mv.open_db()
    try:
        mv_search.set_mark(db, mv.parse_link(body["repo"])[0], body["important"])
    finally:
        db.close()
    return {}


GETS = {"/api/vault": get_vault, "/api/model": get_model, "/api/inspect": get_inspect,
        "/api/evidence": get_evidence, "/api/card": get_card, "/api/details": get_details,
        "/api/publishing": get_publishing}


def _snapshot_meta(db, model_id: int) -> dict:
    snap = mc.snapshot_for_model(db, model_id)
    if snap is None:
        return {"archive_id": None, "manifest_version": None, "inventory_sha256": None,
                "manifest_sha256": None, "gated": None, "binding_revision": None,
                "file_count": None, "part_count": None, "outbox_state": None}
    binding = mc.latest_binding(db, snap["archive_id"])
    row = db.execute(
        "SELECT state FROM sync_outbox WHERE entity_kind='archive' AND operation='record' AND entity_id=? LIMIT 1",
        (snap["archive_id"],),
    ).fetchone()
    if snap["manifest_version"] == 1:
        outbox_state = "legacy_v1"
    elif row is not None:
        outbox_state = row["state"]
    else:
        outbox_state = None
    return {
        "archive_id": snap["archive_id"],
        "manifest_version": snap["manifest_version"],
        "inventory_sha256": snap["inventory_sha256"],
        "manifest_sha256": snap["manifest_sha256"],
        "gated": bool(snap["gated"]) if snap["gated"] is not None else None,
        "binding_revision": binding["binding_revision"] if binding is not None else None,
        "file_count": snap["file_count"],
        "part_count": snap["part_count"],
        "outbox_state": outbox_state,
    }


def _outbox_counts(db) -> dict:
    rows = db.execute("SELECT state, COUNT(*) AS n FROM sync_outbox GROUP BY state").fetchall()
    counts = {"pending": 0, "in_flight": 0, "done": 0, "dead": 0}
    for r in rows:
        if r["state"] in counts:
            counts[r["state"]] = int(r["n"])
    legacy_v1 = db.execute("SELECT COUNT(*) FROM archive_snapshots WHERE manifest_version = 1").fetchone()[0]
    v2_count = db.execute("SELECT COUNT(*) FROM archive_snapshots WHERE manifest_version = 2").fetchone()[0]
    counts["legacy_v1_archives"] = int(legacy_v1)
    counts["v2_archives"] = int(v2_count)
    return counts


def get_local_vault(_query) -> dict:
    """Rich local-only vault state for the private desktop UI; never inherited by mv_connect.py."""
    db = mv.open_db()
    try:
        summaries = mv.summaries(db)
        models = [{**s, **_snapshot_meta(db, s["id"])} for s in summaries]
        return {
            "features": FEATURES,
            "connected": telegram_ready(),
            "publishing_ready": mv_publish.settings_file().exists(),
            "local_device_id": mc.local_device_id(db),
            "tool_version": mc.TOOL_VERSION,
            "outbox_summary": _outbox_counts(db),
            "models": models,
            "marks": mv_search.marked(db),
        }
    finally:
        db.close()


def get_local_model(query) -> dict:
    """Detailed local archive view including verification_runs and outbox status."""
    db = mv.open_db()
    try:
        number = query.get("id", "")
        need(number.isdigit(), "Which model?")
        m = mv.find_model(db, number)
        [summary] = [s for s in mv.summaries(db) if s["id"] == m["id"]]
        files = [{"path": mv.shown(f["path"]), "size": f["size"], "sha256": f["sha256"],
                  "git_sha1": f["git_sha1"], "hash": f["sha256"] or f["git_sha1"],
                  "part_size": f["part_size"], "parts": len(mv.file_parts(db, f["id"])),
                  "needed": len(mv.split_parts(f["size"], f["part_size"]))}
                 for f in mv.model_files(db, m["id"])]
        events = [{**e, "word": mv_watch.WORDS.get(e["kind"], e["kind"])} for e in mv_watch.timeline(db, m)]
        meta = _snapshot_meta(db, m["id"])
        runs = []
        outbox_rows = []
        if meta["archive_id"]:
            run_rows = db.execute(
                "SELECT id, result, checked_files, checked_parts, checked_bytes, tool_version, "
                "failure_summary, started_at, finished_at, recorded_at "
                "FROM verification_runs WHERE archive_id=? ORDER BY recorded_at DESC, rowid DESC",
                (meta["archive_id"],),
            ).fetchall()
            runs = [dict(r) for r in run_rows]
            run_ids = {r["id"] for r in runs}
            candidates = db.execute(
                "SELECT id, entity_kind, entity_id, operation, idempotency_key, state, attempts, "
                "last_error, created_at, updated_at, published_at "
                "FROM sync_outbox ORDER BY created_at DESC LIMIT 200"
            ).fetchall()
            for r in candidates:
                if r["entity_id"] == meta["archive_id"] or r["entity_id"] in run_ids:
                    outbox_rows.append(dict(r))
        return {**summary, **meta, "files": files, "timeline": events,
                "verification_runs": runs, "outbox_rows": outbox_rows}
    finally:
        db.close()


def get_local_outbox(_query) -> dict:
    """Read-only local outbox and device identity summary (pending cloud sync milestones E1-E6)."""
    db = mv.open_db()
    try:
        archive_refs = {
            r["archive_id"]: (r["model_id"], r["repo"], r["commit_id"], r["manifest_version"])
            for r in db.execute(
                "SELECT archive_id, model_id, repo, commit_id, manifest_version FROM archive_snapshots"
            ).fetchall()
        }
        run_archive = {
            r["id"]: r["archive_id"]
            for r in db.execute("SELECT id, archive_id FROM verification_runs").fetchall()
        }
        raw_rows = db.execute(
            "SELECT id, entity_kind, entity_id, operation, idempotency_key, state, attempts, "
            "last_error, payload, created_at, updated_at, published_at "
            "FROM sync_outbox ORDER BY created_at DESC LIMIT 200"
        ).fetchall()
        rows = []
        for r in raw_rows:
            item = {k: r[k] for k in r.keys() if k != "payload"}
            if item["entity_kind"] == "archive":
                arch_id = item["entity_id"]
            elif item["entity_kind"] == "verification":
                arch_id = run_archive.get(item["entity_id"])
            else:
                try:
                    arch_id = json.loads(r["payload"]).get("archive_id")
                except (ValueError, TypeError, AttributeError):
                    arch_id = None
            ref = archive_refs.get(arch_id) if arch_id else None
            item["local_model_id"] = ref[0] if ref else None
            item["repo"] = ref[1] if ref else None
            item["commit_short"] = ref[2][:8] if ref else None
            item["manifest_version"] = ref[3] if ref else None
            rows.append(item)
        return {
            "local_device_id": mc.local_device_id(db),
            "telegram_connected": telegram_ready(),
            "cloud_sync": {
                "available": False,
                "enabled": False,
                "status_label": "Pending Milestones E1-E6 (E0 draft in docs/architecture/SYNC_CONTRACT.md)",
            },
            "counts": _outbox_counts(db),
            "rows": rows,
        }
    finally:
        db.close()


LOCAL_GETS = {
    "/api/local/vault": get_local_vault,
    "/api/local/model": get_local_model,
    "/api/local/outbox": get_local_outbox,
    "/api/inspect": get_inspect,
    "/api/evidence": get_evidence,
    "/api/card": get_card,
    "/api/publishing": get_publishing,
}


def _post_jobs(handler, body: dict) -> dict:
    db = mv.open_db()
    try:
        handler.server.jobs.start(*job_command(db, body))
    finally:
        db.close()
    return {}


def _post_job_stop(handler, _body: dict) -> dict:
    handler.server.jobs.close()
    return {}


def _post_mark(_handler, body: dict) -> dict:
    return post_mark(body)


def _post_setup(_handler, _body: dict) -> dict:
    start_hidden("setup", "--web")
    return {}


def _post_github(_handler, _body: dict) -> dict:
    start_hidden("setup", "--github")
    return {}


LOCAL_POSTS = {
    "/api/jobs": _post_jobs,
    "/api/job/stop": _post_job_stop,
    "/api/mark": _post_mark,
    "/api/setup": _post_setup,
    "/api/github": _post_github,
}


# ---------------------------------------------------------------- server

class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let another program listen on the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int, handler=None):
        super().__init__(("127.0.0.1", port), handler or Handler)
        self.token, self.jobs = secrets.token_urlsafe(32), Jobs()
        self.hosts = {f"{name}:{self.server_address[1]}" for name in ("127.0.0.1", "localhost")}

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), ConnectionError):     # a closed tab isn't an error
            super().handle_error(request, client_address)


class _LoopbackHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "ModelVault", ""
    timeout = 60
    unread = False           # whether a request's body is still waiting
    files = {}
    gets = {}
    expired = "This page is from an earlier session. Open the link from the terminal again."

    def extra_headers(self) -> dict:
        return {}

    def log_message(self, *_args):
        pass

    def reply(self, status: int, data: bytes, kind: str) -> None:
        self.send_response(status)
        for name, value in {**HEADERS, **self.extra_headers(), "Content-Type": f"{kind}; charset=utf-8",
                            "Content-Length": str(len(data))}.items():
            self.send_header(name, value)
        if status >= 400:       # an unread body would be taken for the next request
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)
        if status >= 400 and self.unread:
            self.skip_body()

    def skip_body(self) -> None:
        """Windows drops the answer when a connection closes with part of the request still unread."""
        size = self.headers.get("Content-Length", "")
        if size.isdigit():
            self.connection.settimeout(2)
            try:
                self.rfile.read(min(int(size), BODY_LIMIT))
            except OSError:
                pass

    def check_sender(self, changes: bool) -> None:
        """Refuse anything that didn't come from this page."""
        host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
        if host not in self.server.hosts:
            raise Refused(403, "Wrong address.")
        if origin != f"http://{host}" if (changes or origin is not None) else False:
            raise Refused(403, "Other websites can't use ModelVault.")
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            raise Refused(403, "Other websites can't use ModelVault.")

    def check_token(self) -> None:
        given = self.headers.get("X-ModelVault-Token", "")
        if not secrets.compare_digest(given.encode("utf-8", "replace"), self.server.token.encode()):
            raise Refused(401, self.expired)

    def body(self) -> dict:
        if self.headers.get_content_type() != "application/json":
            raise Refused(415, "Send JSON.")
        size = self.headers.get("Content-Length", "")
        need(size.isdigit(), "Send JSON.")
        if int(size) > BODY_LIMIT:
            raise Refused(413, "That request is too large.")
        self.unread = False
        try:
            data = json.loads(self.rfile.read(int(size)))
        except ValueError:
            data = None
        need(isinstance(data, dict), "Send JSON.")
        return data

    def answer(self, work) -> None:
        try:
            status, result = 200, work()
        except Refused as e:
            status, result = e.status, {"error": str(e)}
        except mv.VaultError as e:
            status, result = 400, {"error": str(e)}
        except Exception:     # keep serving, and keep the details in the terminal
            traceback.print_exc()
            status, result = 500, {"error": "Something went wrong. The terminal window has the details."}
        if isinstance(result, tuple):
            self.reply(status, *result)
        else:
            self.reply(status, json.dumps(result).encode(), "application/json")

    def _read_static_file(self, path: str) -> tuple[bytes, str]:
        entry = self.files[path]
        if len(entry) == 3:
            folder, name, kind = entry
            root = (HERE / folder).resolve()
            target = (root / name).resolve()
        else:
            name, kind = entry
            web_root = (HERE / "web").resolve()
            setup_root = (HERE / "setup-page").resolve()
            target = (web_root / name).resolve()
            root = setup_root if target.is_relative_to(setup_root) else web_root
        if not target.is_relative_to(root) or not target.is_file():
            raise Refused(404, "Nothing here.")
        return target.read_bytes(), kind

    def _dispatch_get(self):
        self.check_sender(changes=False)
        url = urlsplit(self.path)
        if url.path in self.files:
            return self._read_static_file(url.path)
        if not url.path.startswith("/api/"):
            raise Refused(404, "Nothing here.")
        self.check_token()
        if url.path == "/api/job":
            job = self.server.jobs.current
            return {"job": job.view() if job else None}
        if url.path not in self.gets:
            raise Refused(404, "Nothing here.")
        return self.gets[url.path]({k: v[0] for k, v in parse_qs(url.query).items()})


class Handler(_LoopbackHandler):
    files, gets = FILES, GETS

    def do_GET(self):
        self.answer(self._dispatch_get)

    def do_POST(self):
        def work():
            self.check_sender(changes=True)
            self.check_token()
            return self.act(self.body())
        self.unread = True
        self.answer(work)

    def act(self, body: dict) -> dict:
        handler = _LEGACY_POSTS.get(self.path)
        if handler is None:
            raise Refused(404, "Nothing here.")
        return handler(self, body)


_LEGACY_POSTS = dict(LOCAL_POSTS)


class LocalDesktopHandler(_LoopbackHandler):
    """Standalone private desktop handler; never inherits mv_web.Handler.act, mv_web.GETS, or Connect routes."""

    files = LOCAL_FILES
    gets = LOCAL_GETS
    posts = LOCAL_POSTS

    def do_GET(self):
        self.answer(self._dispatch_get)

    def do_POST(self):
        def work():
            self.check_sender(changes=True)
            self.check_token()
            url = urlsplit(self.path)
            if url.path not in self.posts:
                raise Refused(404, "Nothing here.")
            return self.posts[url.path](self, self.body())
        self.unread = True
        self.answer(work)


def make_server(port: int, handler=None) -> Server:
    try:
        return Server(port, handler)
    except OSError:
        raise mv.VaultError(f"Port {port} is already in use, perhaps by another ModelVault window. "
                            "Close that one, or choose another with --port 8400.")


def make_local_server(port: int) -> Server:
    return make_server(port, LocalDesktopHandler)


def cmd_web(args) -> None:
    server = (make_local_server if getattr(args, "desktop", False) else make_server)(args.port)
    # The part after # stays in the browser: it is never sent to a server or written to a log.
    address = f"http://127.0.0.1:{server.server_address[1]}/#token={server.token}"
    print(f"ModelVault is open at:\n  {address}\n\nThe link only works on this computer and only until you close "
          "this window.\nYou can close the browser during a transfer, but keep this window open. Ctrl+C stops it.")
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if server.jobs.busy():
            print("\nStopping the running transfer. Finished parts are kept.")
        else:
            print("\nClosed.")
    finally:
        server.jobs.close()
        server.server_close()
