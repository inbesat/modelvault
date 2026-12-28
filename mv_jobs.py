"""The transfer queue: one command at a time, remembered in the catalogue.

Commands share one Telegram login, so they never run side by side. A lock file keeps it that way when the
local page and the website's helper are both open. The list survives closing the browser, ModelVault or the
computer. What was running then is marked as interrupted, and what was waiting stays on hold until the owner
says to go on.
"""
from __future__ import annotations

import collections
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time

import modelvault as mv
import mv_catalogue as mc

# As options, because the Python that comes with the Windows setup file ignores PYTHON... variables.
PYTHON_OPTIONS = ["-u", "-X", "utf8"]
KEEP = 300                       # finished transfers to remember
SAVE_EVERY = 2                   # seconds between writing progress down
WAIT = 0.25
OVER = ("done", "failed", "cancelled", "interrupted", "skipped")
CLOSED = "ModelVault was closed while this was running. Finished parts are kept."
STORED = re.compile(r"(?:Stored as number|Already in the vault as number) (\d+)")
TWIN = "That is already running or waiting in Transfers."
TELEGRAM_BREAK = "Telegram asked for a"


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class FileLock:
    """Held by the one process that is running commands. Windows lets go of it even after a crash."""

    def __init__(self, path):
        self.path, self.file = path, None

    def take(self) -> bool:
        if self.file:
            return True
        try:
            file = open(self.path, "a+b")
        except OSError:
            return False
        try:
            if os.name == "nt":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            return False
        self.file = file
        return True

    def give_back(self) -> None:
        if self.file:
            self.file.close()
            self.file = None


class Run:
    """One command in its own process, with its latest progress and output."""

    def __init__(self, row, script):
        self.id, self.title, self.progress, self.stopping = row["id"], row["title"], None, False
        self.model_id = row["model_id"]
        self.log, self.message, self.state = collections.deque(maxlen=200), "", "running"
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        self.process = subprocess.Popen(
            [sys.executable, *PYTHON_OPTIONS, str(script), *json.loads(row["argv"])], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", **flags,
            env={**os.environ, mv.PROGRESS_ENV: "1"})
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self) -> None:
        for line in self.process.stdout:
            if line.startswith(mv.PROGRESS_MARK):
                payload = json.loads(line[len(mv.PROGRESS_MARK):])
                if isinstance(payload.get("model_id"), int) and self.model_id is None:
                    self.model_id = payload["model_id"]
                self.progress = {k: v for k, v in payload.items() if k != "model_id"}
            elif line.strip():
                self.log.append(line.rstrip())
        # The page has buttons for the next step, so skip hints about what to type.
        said = [line.strip() for line in list(self.log) if "python modelvault.py " not in line]
        self.message = said[-1] if said else ""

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


class Queue:
    def __init__(self, script):
        self.script, self.guard = script, threading.RLock()      # the guard protects `thread` and `run`
        self.lock, self.thread, self.run, self.closing = FileLock(mv.HOME / "queue.lock"), None, None, False
        self.last = None

    def open(self) -> sqlite3.Connection:
        db = mv.open_db()
        db.execute("PRAGMA busy_timeout = 30000")      # the running command writes to the catalogue too
        return db

    # ------------------------------------------------------------ asking for work

    def add(self, *, action: str, title: str, argv: list[str], model_id: int | None = None, repo: str | None = None,
            origin: str = "page", after: int | None = None, retry_of: int | None = None) -> int:
        db = self.open()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if action == "continue" and model_id is not None and db.execute(
                        "SELECT 1 FROM jobs WHERE model_id=? AND action IN ('archive','continue') "
                        "AND state IN ('running','queued')", (model_id,)).fetchone():
                    raise Refused(409, TWIN)
                number = db.execute(
                    "INSERT INTO jobs(action, title, model_id, repo, argv, same_as, origin, after_job, retry_of, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)", (action, title, model_id, repo, json.dumps(argv),
                                                    json.dumps([argv, after]), origin, after, retry_of, mv.now())).lastrowid
                db.execute("DELETE FROM jobs WHERE id IN (SELECT id FROM jobs WHERE state NOT IN ('queued', 'running') "
                           "ORDER BY id DESC LIMIT -1 OFFSET ?)", (KEEP,))
        except sqlite3.IntegrityError:
            raise Refused(409, TWIN)
        finally:
            db.close()
        with self.guard:
            if self.thread is None:      # nothing else is on its way
                self.last = number
        self.wake()
        return number

    def refuse_twin(self, argv: list[str]) -> None:
        """For work that asks a question first: don't ask about something that is already on its way."""
        db = self.open()
        try:
            twin = db.execute("SELECT 1 FROM jobs WHERE same_as=? AND state IN ('queued', 'running')",
                              (json.dumps([argv, None]),)).fetchone()
        finally:
            db.close()
        if twin:
            raise Refused(409, TWIN)

    def retry(self, number: int) -> int:
        row = self.row(number)
        if row["state"] not in OVER or row["state"] == "done":
            raise Refused(409, "Only a transfer that didn't finish can be tried again.")
        argv = json.loads(row["argv"])
        if "@stored" in argv:
            raise Refused(409, "Try the transfer before this one again instead.")
        if row["action"] in ("archive", "continue") and row["model_id"] is not None:
            db = self.open()
            try:
                m = db.execute("SELECT id, repo, status FROM models WHERE id=?", (row["model_id"],)).fetchone()
            finally:
                db.close()
            if m and m["status"] == "incomplete":
                return self.add(action="continue", title=f"Storing {m['repo']}",
                                argv=["archive", m["repo"], "--resume-id", str(m["id"]), "--yes"],
                                model_id=m["id"], repo=m["repo"], origin=row["origin"], retry_of=number)
        return self.add(action=row["action"], title=row["title"], argv=argv, model_id=row["model_id"], repo=row["repo"],
                        origin=row["origin"], retry_of=number)

    def cancel(self, number: int) -> None:
        self.row(number)
        db = self.open()
        try:
            with db:
                db.execute("UPDATE jobs SET state='cancelled', finished_at=?, message='Cancelled before it started.' "
                           "WHERE id=? AND state='queued'", (mv.now(), number))
                db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND state='running'", (number,))
        finally:
            db.close()

    def stop_current(self) -> None:
        current = self.current()
        number = current["id"] if current else None
        if number is not None:
            self.cancel(number)

    def hold(self, reason: str) -> None:
        self.set_hold(reason)

    def go_on(self) -> None:
        db = self.open()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if mc.recall(db, "pausing"):
                    raise Refused(409, "Wait for the upload to pause first.")
                mc.remember(db, "queue_hold", "")
        finally:
            db.close()
        self.wake()

    def pause_upload(self, number: int) -> None:
        """Stop at a saved checkpoint without dropping the job or its follow-up check."""
        db = self.open()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                changed = db.execute(
                    "UPDATE jobs SET cancel_requested=1 WHERE id=? AND state='running' AND cancel_requested=0 "
                    "AND action IN ('archive','continue') AND model_id IS NOT NULL", (number,)).rowcount
                if not changed:
                    raise Refused(409, "Only a running upload with a saved archive can be paused.")
                mc.remember(db, "pausing", str(number))
                mc.remember(db, "queue_hold", "You paused the upload. Completed parts are saved.")
        finally:
            db.close()

    def promote(self, number: int) -> None:
        db = self.open()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM jobs WHERE id=? AND state='queued' AND after_job IS NULL",
                                  (number,)).fetchone():
                    raise Refused(409, "Choose a waiting transfer without a dependency.")
                mc.remember(db, "queue_next", str(number))
        finally:
            db.close()

    @staticmethod
    def waiting(db):
        priority = mc.recall(db, "queue_next")
        return db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY "
                          "CASE WHEN id=? THEN 0 WHEN after_job=? THEN 1 ELSE 2 END, id",
                          (priority, priority)).fetchall()

    # ------------------------------------------------------------ looking

    def row(self, number):
        db = self.open()
        try:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (number,)).fetchone()
        finally:
            db.close()
        if row is None:
            raise Refused(404, "That transfer isn't in the list any more.")
        return row

    def shown(self, row, log=False) -> dict:
        live = self.run if self.run and self.run.id == row["id"] else None
        progress = live.progress if live else json.loads(row["progress"] or "null")
        found = {name: row[name] for name in ("id", "action", "title", "model_id", "repo", "state", "message", "origin",
                                              "after_job", "retry_of", "created_at", "started_at", "finished_at")}
        return {**found, "progress": progress, "stopping": bool(row["cancel_requested"]) and row["state"] == "running",
                **({"log": list(live.log) if live else row["log"].splitlines()} if log else {})}

    def view(self) -> dict:
        db = self.open()
        try:
            db.execute("BEGIN")
            rows = db.execute("SELECT * FROM jobs WHERE state='running'").fetchall() + self.waiting(db)
            over = db.execute("SELECT * FROM jobs WHERE state NOT IN ('queued', 'running') ORDER BY id DESC LIMIT 100").fetchall()
            hold = mc.recall(db, "queue_hold")
        finally:
            db.close()
        return {"jobs": [self.shown(r) for r in [*rows, *over]], "hold": hold or None}

    def current(self) -> dict | None:
        """The running transfer, or the last one this window ran, in the shape version 1.3.0 of the website expects."""
        with self.guard:
            number = self.run.id if self.run else self.last
        db = self.open()
        try:
            running = db.execute("SELECT * FROM jobs WHERE state='running' LIMIT 1").fetchone()
            row = running or db.execute("SELECT * FROM jobs WHERE id=?", (number,)).fetchone()
            if not row:
                return None
            row, hold = self.shown(row, log=True), mc.recall(db, "queue_hold")
        finally:
            db.close()
        resumable = row["state"] in ("cancelled", "interrupted", "failed") and not (row["after_job"] and not row["started_at"])
        if hold and row["state"] == "queued":
            row |= {"state": "stopped", "message": hold}
        states = {"cancelled": "stopped", "interrupted": "failed", "skipped": "failed", "queued": "running"}
        return {"id": row["id"], "action": row["action"], "model_id": row["model_id"], "title": row["title"],
                "state": states.get(row["state"], row["state"]), "resumable": resumable,
                "stopping": row["stopping"], "progress": row["progress"], "message": row["message"], "log": row["log"]}

    def busy(self) -> bool:
        with self.guard:
            return self.thread is not None

    # ------------------------------------------------------------ running

    def set_hold(self, reason: str) -> None:
        db = self.open()
        try:
            with db:
                mc.remember(db, "queue_hold", reason)
        finally:
            db.close()

    def wake(self) -> None:
        """Make sure someone is working through the list."""
        with self.guard:
            if self.thread is None and not self.closing:
                self.thread = threading.Thread(target=self.work, daemon=True)
                self.thread.start()

    def recover(self) -> None:
        """After a restart: say what was cut off, and don't start old work without asking."""
        if not self.lock.take():
            return                   # another window is running transfers right now
        try:
            self.clean_up(hold=True)
        finally:
            self.lock.give_back()

    def clean_up(self, hold: bool) -> None:
        """Only call this while holding the lock: then nothing can really be running."""
        db = self.open()
        try:
            with db:
                db.execute("UPDATE jobs SET state='interrupted', finished_at=?, message=? WHERE state='running'",
                                 (mv.now(), CLOSED))
                mc.forget(db, "pausing")
                waiting = db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0]
                if hold and waiting and not mc.recall(db, "queue_hold"):
                    mc.remember(db, "queue_hold", "ModelVault was closed while transfers were waiting.")
        finally:
            db.close()

    def next_row(self):
        """The oldest transfer that may start, marking those that can't any more. Needs the lock."""
        db = self.open()
        try:
            db.execute("BEGIN IMMEDIATE")
            if mc.recall(db, "queue_hold"):
                return None
            for row in self.waiting(db):
                before = db.execute("SELECT * FROM jobs WHERE id=?", (row["after_job"],)).fetchone() if row["after_job"] else None
                if before and before["state"] in ("queued", "running"):
                    continue
                argv, stored = json.loads(row["argv"]), row["model_id"]
                if "@stored" in argv:
                    stored = before["model_id"] if before else None
                    argv = [str(stored) if a == "@stored" else a for a in argv]
                if (before and before["state"] != "done") or "None" in argv:
                    with db:
                        db.execute("UPDATE jobs SET state='skipped', finished_at=?, message=? WHERE id=? AND state='queued'",
                                   (mv.now(), "Skipped, because the transfer before it didn't finish.", row["id"]))
                    continue
                with db:
                    taken = db.execute("UPDATE jobs SET state='running', started_at=?, argv=?, model_id=?, message='' "
                                       "WHERE id=? AND state='queued'", (mv.now(), json.dumps(argv), stored, row["id"])).rowcount
                if taken:
                    return db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
            return None
        finally:
            db.close()

    def anything_waiting(self) -> bool:
        db = self.open()
        try:
            return not mc.recall(db, "queue_hold") and \
                db.execute("SELECT 1 FROM jobs WHERE state='queued'").fetchone() is not None
        finally:
            db.close()

    def work(self) -> None:
        try:
            while not self.closing:
                if not self.lock.take():
                    if not self.anything_waiting():
                        return
                    time.sleep(WAIT * 4)      # another window is busy. It may also take this one's work
                    continue
                self.clean_up(hold=False)
                while not self.closing and (row := self.next_row()):
                    self.do(row)
                self.lock.give_back()
                with self.guard:
                    if self.closing or not self.anything_waiting():
                        self.thread = None    # under the guard, so `wake` can't miss this
                        return
        finally:
            self.lock.give_back()
            with self.guard:
                if self.thread is threading.current_thread():
                    self.thread = None

    def do(self, row) -> None:
        try:
            run = Run(row, self.script)
        except OSError as e:
            db = self.open()
            with db:
                db.execute("UPDATE jobs SET state='failed', finished_at=?, message=? WHERE id=?",
                           (mv.now(), f"Windows couldn't start it: {e.strerror}", row["id"]))
            db.close()
            return
        with self.guard:
            self.run, self.last = run, row["id"]
        db, saved = self.open(), time.monotonic()
        try:
            while run.process.poll() is None:
                time.sleep(WAIT)
                asked = db.execute("SELECT cancel_requested FROM jobs WHERE id=?", (row["id"],)).fetchone()
                if self.closing or (asked and asked[0]):
                    run.stop()
                    break
                if run.model_id is not None and row["model_id"] is None:
                    with db:
                        db.execute("UPDATE jobs SET model_id=? WHERE id=? AND model_id IS NULL", (run.model_id, row["id"]))
                if run.progress and time.monotonic() - saved > SAVE_EVERY:
                    saved = time.monotonic()
                    with db:
                        db.execute("UPDATE jobs SET progress=? WHERE id=?", (json.dumps(run.progress), row["id"]))
            code = run.process.wait()
            run.reader.join(5)
            state = "done" if code == 0 else "failed" if not run.stopping else "interrupted" if self.closing else "cancelled"
            message = CLOSED if state == "interrupted" else run.message
            stored = row["model_id"] or run.model_id
            if stored is None and state == "done" and (hit := STORED.search("\n".join(run.log))):
                stored = int(hit[1])
            with db:
                db.execute("BEGIN IMMEDIATE")
                if mc.recall(db, "pausing") == str(row["id"]):
                    mc.forget(db, "pausing")
                    if state == "cancelled" and stored is not None:
                        argv = ["archive", row["repo"], "--resume-id", str(stored), "--yes"]
                        db.execute("UPDATE jobs SET state='queued', cancel_requested=0, argv=?, started_at=NULL, "
                                   "progress=?, model_id=?, message='Paused. Completed parts are saved.' WHERE id=?",
                                   (json.dumps(argv), json.dumps(run.progress), stored, row["id"]))
                        mc.remember(db, "queue_next", str(row["id"]))
                        return
                    mc.remember(db, "queue_hold", "The upload ended while pausing. Check its result before continuing.")
                db.execute("UPDATE jobs SET state=?, finished_at=?, message=?, log=?, progress=?, model_id=? WHERE id=?",
                           (state, mv.now(), message, "\n".join(run.log), json.dumps(run.progress) if run.progress else None,
                            stored, row["id"]))
                waiting = db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0]
                if waiting and state == "interrupted":
                    mc.remember(db, "queue_hold", "ModelVault was closed while transfers were waiting.")
                elif waiting and state == "failed" and TELEGRAM_BREAK in "\n".join(run.log):
                    mc.remember(db, "queue_hold", message)      # everything else would only be refused too
        finally:
            if run.process.poll() is None:      # something went wrong here, so don't leave it running unseen
                run.stop()
            db.close()
            with self.guard:
                self.run = None

    def close(self) -> None:
        """Stop the running command and end. What was waiting is kept."""
        with self.guard:
            self.closing, thread = True, self.thread
        if thread:
            thread.join(20)


# ---------------------------------------------------------------- what the website may see

PATHS = re.compile(r"(?:(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\)[^\n\"<>|]*?(?=\. [A-Z]|[.,:]?$|\"|\)| and | or |, )", re.MULTILINE)


def without_paths(text: str) -> str:
    """Folders on this computer aren't the website's business."""
    return PATHS.sub("a folder on this PC", text)


def public(job: dict | None) -> dict | None:
    if job is None:
        return None
    return {**job, "message": without_paths(job["message"]),
            **({"log": [without_paths(line) for line in job["log"]]} if "log" in job else {})}
