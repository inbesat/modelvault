"""The local web page: the same commands as the terminal, on 127.0.0.1 only.

Every action runs as a separate `modelvault.py` process, so the page can't behave
differently from the command line, and closing the browser doesn't stop anything.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from urllib.parse import parse_qs, urlsplit

import modelvault as mv
import mv_catalogue as mc
import mv_categories
import mv_details
import mv_group
import mv_health
import mv_publish
import mv_search
import mv_versions
import mv_watch
from mv_jobs import PYTHON_OPTIONS, Queue, Refused

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "modelvault.py"
FILES = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
         "/app.js": ("app.js", "text/javascript"), "/search.js": ("search.js", "text/javascript"),
         "/pages.js": ("pages.js", "text/javascript"), "/theme.js": ("theme.js", "text/javascript"),
         "/icon.svg": ("icon.svg", "image/svg+xml")}
# Private desktop UI assets served exclusively on `modelvault.py web` (never exposed via mv_connect.py).
LOCAL_FILES = {
    "/": ("local-web", "index.html", "text/html"),
    "/icon.svg": ("local-web", "icon.svg", "image/svg+xml"),
    "/search.js": ("web", "search.js", "text/javascript"),
    "/theme.js": ("local-web", "theme.js", "text/javascript"),
    "/styles/tokens.css": ("local-web", "styles/tokens.css", "text/css"),
    "/styles/app.css": ("local-web", "styles/app.css", "text/css"),
    "/src/app.js": ("local-web", "src/app.js", "text/javascript"),
    "/src/api.js": ("local-web", "src/api.js", "text/javascript"),
    "/src/components/ui.js": ("local-web", "src/components/ui.js", "text/javascript"),
    "/src/views/vault.js": ("local-web", "src/views/vault.js", "text/javascript"),
    "/src/views/find.js": ("local-web", "src/views/find.js", "text/javascript"),
    "/src/views/add.js": ("local-web", "src/views/add.js", "text/javascript"),
    "/src/views/localModel.js": ("local-web", "src/views/localModel.js", "text/javascript"),
    "/src/views/transfers.js": ("local-web", "src/views/transfers.js", "text/javascript"),
    "/src/views/health.js": ("local-web", "src/views/health.js", "text/javascript"),
    "/src/views/pc.js": ("local-web", "src/views/pc.js", "text/javascript"),
    "/src/views/onboarding.js": ("local-web", "src/views/onboarding.js", "text/javascript"),
}
BODY_LIMIT = 100_000
PORTS = range(8377, 8387)        # the first free one, unless the owner chose
IDLE_SECONDS = 15 * 60           # an open page asks more often than this
FEATURES = ["sync", "download", "publish", "details", "queue", "status", "health", "versions", "saved-card", "enrich", "scan",
            "check", "doctor", "queue-controls", "categories", "storage-group"]      # the website may be newer than the ModelVault on this computer
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self' https://huggingface.co; "
                               "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
}


# ---------------------------------------------------------------- running commands

def start_hidden(*argv: str) -> subprocess.Popen:
    """Run a command on its own, without a window."""
    # python.exe and not pythonw.exe: this gives it a console nobody sees, which stopping a transfer needs.
    python = Path(sys.executable).with_name("python.exe")
    with open(mv.HOME / f"{argv[0]}.log", "w", encoding="utf-8") as log:
        return subprocess.Popen([str(python if python.exists() else sys.executable), *PYTHON_OPTIONS, str(SCRIPT), *argv],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=SCRIPT.parent,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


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


def category_options(body: dict) -> list[str]:
    """The category chosen on the store page. An older website doesn't send one."""
    if body.get("category") is None:
        return []
    need(isinstance(body["category"], str) and body["category"] in mv_categories.NAMES, "Choose a category.")
    return [f"--category={body['category']}", "--uncensored" if body.get("uncensored") is True else "--no-uncensored"]


TITLES = {"verify": "Verifying", "check": "Checking the original of", "repair": "Repairing", "scan": "Looking for the parts of",
          "copies": "Checking second copies of", "enrich": "Filling in details of", "mirror": "Copying to Hugging Face:"}
ALL_TITLES = {"check": "Checking every original", "scan": "Looking for the parts of every model",
              "enrich": "Filling in missing details"}


def job_command(db, body: dict) -> dict:
    """What to run for an action from the page. Everything in it is checked here."""
    action = body.get("action")

    def job(title, argv, m=None, repo=None):
        return {"action": action, "title": title, "argv": argv, "model_id": m["id"] if m else None, "repo": m["repo"] if m else repo}
    if action == "archive":
        repo, commit, picks = body.get("repo"), body.get("commit"), body.get("picks")
        need(isinstance(repo, str) and re.fullmatch(r"[A-Za-z0-9_][\w.\-]*(/[\w.\-]+)?", repo), "Which model?")
        need(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit), "Which version of the model?")
        need(isinstance(picks, list) and len(picks) <= 500 and all(isinstance(p, str) for p in picks),
             "Choose which files to archive.")
        return job(f"Storing {repo}", ["archive", f"https://huggingface.co/{repo}/tree/{commit}", "--yes",
                                       *(f"--pick={p}" for p in picks), *category_options(body)], repo=repo)
    if action == "sync":
        return job("Reading the channel", ["sync"])
    if action == "group":            # the page has already asked
        return job("Setting up the storage group", ["group", "--yes"])
    if action == "doctor":
        return job("Testing the connections", ["doctor"])
    if action in ALL_TITLES and "id" not in body:
        return job(ALL_TITLES[action], [action])
    if action == "import":
        return job("Adding lists from a recovery kit", ["import", chosen_folder(body)])
    if action == "kit":
        return job("Saving a recovery kit", ["kit", chosen_folder(body)])
    need(action in (*TITLES, "continue", "restore", "export", "publish", "unpublish"), "Unknown action.")
    m = known_model(db, body)
    name, number = m["repo"], str(m["id"])
    if action == "continue":
        need(m["status"] == "incomplete", "That archive is already finished.")
        return job(f"Storing {name}", ["archive", name, "--resume-id", number, "--yes"], m)
    if action in ("restore", "export"):
        replace = ["--replace"] if body.get("replace") is True else []
        title = "Restoring" if action == "restore" else "Copying to a drive:"
        return job(f"{title} {name}", [action, number, chosen_folder(body), *replace], m)
    if action in ("publish", "unpublish"):       # the page has already asked
        return job(f"Making {name} public" if action == "publish" else f"Taking down {name}", [action, number, "--yes"], m)
    return job(f"{TITLES[action]} {name}", [action, number, *(["--yes"] if action in ("repair", "mirror") else [])], m)


# ---------------------------------------------------------------- answers for the page

def telegram_ready() -> bool:
    try:
        return bool(mv.load_config())
    except mv.VaultError:
        return False


def get_vault(_query) -> dict:
    db = mv.open_db()
    try:
        models = mv.summaries(db)
        mv_details.describe_list(db, models)
        return {"features": FEATURES, "connected": telegram_ready(), "models": models, "marks": mv_search.marked(db)}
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
    db = mv.open_db()
    try:
        category = mv_categories.for_page(db, info["repo"], info.get("details", {}).get("task"), info.get("tags"))
    finally:
        db.close()
    return {"repo": info["repo"], "commit": info["commit"], "license": info["license"], "gated": info["gated"],
            "category": category,
            "small": {"count": len(small), "size": sum(f["size"] for f in small)},
            "facts": info.get("details", {}),
            "choices": [{"name": c["name"], "size": c["size"], "count": len(c["files"]), "suggested": i in default,
                         **mv_details.read_names([f["path"] for f in c["files"]], {})}
                        for i, c in enumerate(choices)]}


def get_evidence(query) -> dict:
    return asyncio.run(mv_search.evidence(mv.parse_link(query.get("repo", ""))[0]))


def get_card(query) -> dict:
    if "id" in query:                # the card saved with a stored model
        need(query["id"].isdigit(), "Which model?")
        db = mv.open_db()
        try:
            found = mv_details.known(db, mv.find_model(db, query["id"]))
        finally:
            db.close()
        text = found["card"]
        return {"text": None if text is None else mv_search.card_text(text).strip(), "from": found["card_from"], "at": found["card_at"]}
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


def get_health(_query) -> dict:
    db = mv.open_db()
    try:
        return mv_health.health(db)
    finally:
        db.close()


def get_versions(query) -> dict:
    need(query.get("id", "").isdigit(), "Which model?")
    db = mv.open_db()
    try:
        return {"versions": mv_versions.of_model(db, mv.find_model(db, query["id"]))}
    finally:
        db.close()


def get_compare(query) -> dict:
    need(query.get("from", "").isdigit() and query.get("to", "").isdigit(), "Which two archives?")
    db = mv.open_db()
    try:
        a, b = mv.find_model(db, query["from"]), mv.find_model(db, query["to"])
        need(a["repo"].lower() == b["repo"].lower(), "Choose two archives of the same model.")
        return mv_versions.compare(db, a, b)
    finally:
        db.close()


def get_status(_query) -> dict:
    return {**mv_health.status(), "features": FEATURES, "publishing": mv_publish.settings_file().exists()}


def post_mark(body) -> dict:
    need(isinstance(body.get("repo"), str) and isinstance(body.get("important"), bool), "Which model?")
    db = mv.open_db()
    try:
        mv_search.set_mark(db, mv.parse_link(body["repo"])[0], body["important"])
    finally:
        db.close()
    return {}


def post_category(body) -> bool:
    """Save a category on this PC. Returns whether it still has to be sent somewhere."""
    need(isinstance(body.get("category"), str) and body["category"] in mv_categories.NAMES, "Choose a category.")
    need(isinstance(body.get("uncensored", False), bool), "Is it uncensored?")
    db = mv.open_db()
    try:
        m = known_model(db, body)
        with db:
            changed = mv_categories.put(db, m["repo"], body["category"], body.get("uncensored", False))
        return changed and mv_categories.somebody_listens(db)
    finally:
        db.close()


GETS = {"/api/vault": get_vault, "/api/model": get_model, "/api/inspect": get_inspect,
        "/api/evidence": get_evidence, "/api/card": get_card, "/api/details": get_details,
        "/api/publishing": get_publishing, "/api/health": get_health, "/api/versions": get_versions,
        "/api/compare": get_compare, "/api/status": get_status}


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
        mv_details.describe_list(db, summaries)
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
        known = mv_details.known(db, m)
        return {**summary, **meta, "files": files, "timeline": events,
                "facts": known["facts"], "formats": known["formats"], "quantizations": known["quantizations"],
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
    "/api/details": get_details,
    "/api/publishing": get_publishing,
    "/api/health": get_health,
    "/api/versions": get_versions,
    "/api/compare": get_compare,
    "/api/status": get_status,
}


def _queue_more(handler, path: str, query: dict):
    """Serve live queue state and per-job logs for both web handlers."""
    if path == "/api/queue":
        found = handler.server.jobs.view()
        return {**found, "jobs": [handler.job_view(j) for j in found["jobs"]]}
    if path == "/api/queue/job":
        need(query.get("id", "").isdigit(), "Which transfer?")
        return handler.job_view(handler.server.jobs.shown(handler.server.jobs.row(int(query["id"])), log=True))
    return None


def _run_queue_action(handler, what: str, body: dict) -> dict:
    """Apply a queue control command, delegating retry hooks through handler.retry."""
    jobs = handler.server.jobs
    if what in ("next", "pause-upload"):
        need(type(body.get("id")) is int, "Which transfer?")
        (jobs.promote if what == "next" else jobs.pause_upload)(body["id"])
        return {}
    if what in ("cancel", "retry"):
        need(type(body.get("id")) is int, "Which transfer?")
        return {"id": handler.retry(body["id"])} if what == "retry" else jobs.cancel(body["id"]) or {}
    if what == "pause":
        jobs.hold("You paused the queue. The transfer that was running finishes first.")
    elif what == "resume":
        jobs.go_on()
    else:
        raise Refused(404, "Nothing here.")
    return {}


def _run_category_action(handler, body: dict) -> dict:
    """Save a category and queue sending it to the places that show it."""
    if post_category(body):
        try:
            handler.server.jobs.add(action="share", title="Sending the changed category",
                                    argv=["category", "--share"], origin=handler.origin)
        except Refused:
            pass             # one is waiting already, and it sends every change
    return {}


def _post_jobs(handler, body: dict) -> dict:
    return handler.start(body)


def _post_job_stop(handler, _body: dict) -> dict:
    handler.server.jobs.stop_current()
    return {}


def _post_mark(_handler, body: dict) -> dict:
    return post_mark(body)


def _post_category(handler, body: dict) -> dict:
    return _run_category_action(handler, body)


def _post_queue_next(handler, body: dict) -> dict:
    return _run_queue_action(handler, "next", body)


def _post_queue_pause_upload(handler, body: dict) -> dict:
    return _run_queue_action(handler, "pause-upload", body)


def _post_queue_cancel(handler, body: dict) -> dict:
    return _run_queue_action(handler, "cancel", body)


def _post_queue_retry(handler, body: dict) -> dict:
    return _run_queue_action(handler, "retry", body)


def _post_queue_pause(handler, body: dict) -> dict:
    return _run_queue_action(handler, "pause", body)


def _post_queue_resume(handler, body: dict) -> dict:
    return _run_queue_action(handler, "resume", body)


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
    "/api/category": _post_category,
    "/api/queue/next": _post_queue_next,
    "/api/queue/pause-upload": _post_queue_pause_upload,
    "/api/queue/cancel": _post_queue_cancel,
    "/api/queue/retry": _post_queue_retry,
    "/api/queue/pause": _post_queue_pause,
    "/api/queue/resume": _post_queue_resume,
    "/api/setup": _post_setup,
    "/api/github": _post_github,
}


# ---------------------------------------------------------------- server

class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let another program listen on the same port.
    allow_reuse_address = os.name != "nt"
    idle = False             # whether to close by itself when nobody uses it

    def __init__(self, port: int, handler=None):
        super().__init__(("127.0.0.1", port), handler or Handler)
        self.token, self.jobs = secrets.token_urlsafe(32), Queue(SCRIPT)
        self.hosts = {f"{name}:{self.server_address[1]}" for name in ("127.0.0.1", "localhost")}
        self.last_used, self.closing = time.monotonic(), False
        self.jobs.recover()

    def in_use(self) -> bool:
        return self.jobs.busy()

    def close_soon(self) -> None:
        if not self.closing:
            self.closing = True      # shutdown() waits for the server's own loop, so it can't be called from it
            threading.Thread(target=self.shutdown, daemon=True).start()

    def service_actions(self) -> None:
        if self.in_use():
            self.last_used = time.monotonic()
        elif self.idle and time.monotonic() - self.last_used > IDLE_SECONDS:
            self.close_soon()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), ConnectionError):     # a closed tab isn't an error
            super().handle_error(request, client_address)


class _LoopbackHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "ModelVault", ""
    timeout = 60
    unread = False           # whether a request's body is still waiting
    files, gets, origin = {}, {}, "page"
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
        self.server.last_used = time.monotonic()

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
        except sqlite3.Error:
            traceback.print_exc()
            status, result = 503, {"error": "The catalogue on this PC is busy or can't be read. Try again in a moment."}
        except Exception:     # keep serving, and keep the details in the terminal or the helper's log
            traceback.print_exc()
            status, result = 500, {"error": "ModelVault hit a problem it didn't expect. Its log has the details."}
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
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/job":         # what version 1.3.0 of the website asks for
            return {"job": self.job_view(self.server.jobs.current())}
        if url.path not in self.gets:
            return self.more(url.path, query)
        return self.gets[url.path](query)

    def more(self, _path: str, _query: dict):
        """Anything a page offers that needs its server and not only the list."""
        raise Refused(404, "Nothing here.")

    def job_view(self, job):
        return job

    def start(self, body: dict) -> dict:
        """Put a command in the queue, and any follow-up checks the page asked for."""
        db = mv.open_db()
        try:
            job = job_command(db, body)
        finally:
            db.close()
        number = self.server.jobs.add(**job, origin=self.origin)
        after_publish = number
        if job["action"] in ("archive", "continue") and body.get("then_verify") is True:
            after_publish = self.server.jobs.add(action="verify", title=f"Verifying {job['repo']}", argv=["verify", "@stored"], repo=job["repo"],
                                                 origin=self.origin, after=number)
        if job["action"] in ("archive", "continue") and body.get("then_publish") is True:
            self.server.jobs.add(action="publish", title=f"Making {job['repo']} public",
                                 argv=["publish", "@stored", "--yes"], repo=job["repo"],
                                 origin=self.origin, after=after_publish)
        return {"id": number}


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

    def more(self, path: str, query: dict):
        result = _queue_more(self, path, query)
        return result if result is not None else super().more(path, query)

    def queue(self, body: dict) -> dict:
        return _run_queue_action(self, self.path.rpartition("/")[2], body)

    def retry(self, number: int) -> int:
        return self.server.jobs.retry(number)

    def category(self, body: dict) -> dict:
        return _run_category_action(self, body)

    def act(self, body: dict) -> dict:
        if self.path == "/api/jobs":
            return self.start(body)
        if self.path.startswith("/api/queue/"):
            return self.queue(body)
        if self.path == "/api/job/stop":
            self.server.jobs.stop_current()
            return {}
        if self.path == "/api/mark":
            return post_mark(body)
        if self.path == "/api/category":
            return self.category(body)
        if self.path == "/api/setup":
            start_hidden("setup", "--web")
            return {}
        if self.path == "/api/github":
            start_hidden("setup", "--github")
            return {}
        raise Refused(404, "Nothing here.")


class LocalDesktopHandler(_LoopbackHandler):
    """Standalone private desktop handler; never inherits mv_web.Handler.act, mv_web.GETS, or Connect routes."""

    files = LOCAL_FILES
    gets = LOCAL_GETS
    posts = LOCAL_POSTS

    def retry(self, number: int) -> int:
        return self.server.jobs.retry(number)

    def more(self, path: str, query: dict):
        result = _queue_more(self, path, query)
        return result if result is not None else super().more(path, query)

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


def make_server(port: int | None = None, handler=None) -> Server:
    for number in PORTS if port is None else [port]:
        try:
            return Server(number, handler)
        except OSError:
            continue
    raise mv.VaultError("That port is already in use, perhaps by another ModelVault window. "
                        "Close that one, or choose another with --port 8400.")


def make_local_server(port: int | None = None) -> Server:
    return make_server(port, LocalDesktopHandler)


def cmd_web(args) -> None:
    server = (make_local_server if getattr(args, "desktop", False) else make_server)(args.port)
    server.idle = getattr(args, "idle", False)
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
            print("\nStopping the running transfer. Finished parts are kept, and what was waiting stays in the list.")
        else:
            print("\nClosed.")
    finally:
        server.jobs.close()
        server.server_close()
