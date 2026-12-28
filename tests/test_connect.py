"""The website's Connect button: who may use this computer, and for what."""
import json
import sqlite3
import os
import pickle
import threading
import time
from types import SimpleNamespace
from pathlib import Path

import pytest

import modelvault as mv
import mv_connect
import mv_health
import mv_publish
import mv_web
from fake_github import KEY, REPO
from test_web import ARCHIVE, ROOT, Page

SITE = "https://vault.example"
CODE = "a" * 43
URL = f"modelvault://connect?code={CODE}"
DRIVE = r"E:\PrivateBackups\vault-drive\owner_tiny"
MIRROR = "owner/private-mirror-repo"


def add_second_copies():
    db = mv.open_db()
    with db:
        db.execute("INSERT INTO models VALUES(1,'owner/tiny',?,NULL,-1,'2026-12-01','stored',NULL,NULL)", ("c" * 40,))
        for kind, location in (("drive", DRIVE), ("mirror", MIRROR)):
            db.execute("INSERT INTO copies(model_id, kind, location, commit_id, status, created) VALUES(?,?,?,?,?,?)",
                       (1, kind, location, "c" * 40, "ready", mv.now()))
    db.close()


class Registry:
    """The few calls that `connect` makes, on a dictionary instead of the real registry."""
    HKEY_CURRENT_USER, REG_SZ = "HKCU", 1

    def __init__(self):
        self.keys = {}

    def CreateKey(self, root, path):
        assert root == "HKCU"
        self.keys.setdefault(path, {})
        return Key(path)

    def SetValueEx(self, key, name, _reserved, kind, value):
        assert kind == self.REG_SZ
        self.keys[key.path][name] = value

    def DeleteKey(self, root, path):
        assert root == "HKCU"
        if path not in self.keys:
            raise FileNotFoundError(path)
        assert not any(k.startswith(path + "\\") for k in self.keys), "Windows refuses keys that have subkeys"
        del self.keys[path]


class Key:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


@pytest.fixture
def pc(vault, monkeypatch):
    """A computer where `connect` was run for SITE. Records what the owner is shown."""
    vault.registry, vault.shown, vault.answer, vault.started = Registry(), [], True, []
    monkeypatch.setattr(mv_connect, "winreg", vault.registry)
    monkeypatch.setattr(mv_connect, "on_windows", lambda: True)
    monkeypatch.setattr(mv_connect, "ask_owner", lambda text: vault.shown.append(text) or vault.answer)
    monkeypatch.setattr(mv_connect, "tell_owner", vault.shown.append)
    monkeypatch.setattr(mv_connect, "helper_running", lambda: False)
    def started(*args):
        vault.started.append(1)

        def wait(timeout):
            raise mv_connect.subprocess.TimeoutExpired("open", timeout)
        return SimpleNamespace(wait=wait)
    monkeypatch.setattr(mv_web, "start_hidden", started)
    assert vault.run("connect", SITE) == 0
    return vault


@pytest.fixture
def helper(pc, monkeypatch):
    monkeypatch.setattr(mv_web, "SCRIPT", ROOT / "fake_cli.py")
    monkeypatch.setenv("MODELVAULT_HOME", str(pc.home))
    from fake_cli import make_hub
    pc.hub.repos.update(make_hub().repos)
    assert pc.run("open", URL) == 0
    server = mv_connect.SiteServer(0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    page = SitePage(server)
    page.vault, page.thread = pc, thread
    yield page
    server.jobs.close()
    server.shutdown()
    server.server_close()


class SitePage(Page):
    """Asks the way the website does."""

    def raw(self, method, path, body=None, headers=None, token=True):
        sent = {"Origin": SITE, "Sec-Fetch-Site": "cross-site"}
        if token:
            sent["X-ModelVault-Token"] = CODE
        return super().raw(method, path, body, {**sent, **(headers or {})}, token=False)


# ---------------------------------------------------------------- connect, run once per computer

def test_connect_teaches_windows_the_button(pc, capsys):
    base = r"Software\Classes\modelvault"
    assert pc.registry.keys[base]["URL Protocol"] == ""
    command = pc.registry.keys[base + r"\shell\open\command"][""]
    assert command.endswith('modelvault.py" open "%1"') and command.startswith('"')
    assert mv_connect.settings() == {"site": SITE, "allowed": []}


def test_connect_can_be_undone(pc, capsys):
    pc.run("open", URL)
    assert pc.run("connect", "--remove") == 0
    assert pc.registry.keys == {} and mv_connect.settings()["site"] is None
    assert pc.run("connect", "--remove") == 0
    assert "nothing to remove" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("typed, site", [
    ("https://Vault.Example/", SITE), ("https://vault.example/some/page?x#y", SITE), ("vault.example", SITE),
    ("https://vault.example:443", SITE), ("https://vault.example:8443", SITE + ":8443"),
    ("http://site.localhost:8380", "http://site.localhost:8380")])
def test_the_site_address_is_tidied(typed, site):
    assert mv_connect.site_address(typed) == site


@pytest.mark.parametrize("typed", ["", "http://vault.example", "ftp://vault.example", "https://", "https://a@b.example",
                                   "null", "*", "https://*", "https://*.example", "file:///c:/x", "https://a b.example",
                                   "http://localhost.evil.example", "https://vault.example:99999", "http://127.0.0.1:1"])
def test_addresses_that_are_not_safe_sites_are_refused(vault, typed):
    with pytest.raises(mv.VaultError, match="https://"):
        mv_connect.site_address(typed)


def test_changing_the_site_forgets_earlier_browsers(pc):
    pc.run("open", URL)
    assert len(mv_connect.settings()["allowed"]) == 1
    pc.run("connect", SITE)
    assert len(mv_connect.settings()["allowed"]) == 1
    pc.run("connect", "https://other.example")
    assert mv_connect.settings() == {"site": "https://other.example", "allowed": []}


def test_connect_needs_windows_and_an_address(vault, monkeypatch, capsys):
    monkeypatch.setattr(mv_connect, "on_windows", lambda: False)
    assert vault.run("connect", SITE) == 1
    assert "Windows" in capsys.readouterr().err
    monkeypatch.setattr(mv_connect, "on_windows", lambda: True)
    assert vault.run("connect") == 1
    assert "address" in capsys.readouterr().err


# ---------------------------------------------------------------- the button

def test_the_owner_is_asked_once_per_browser(pc):
    assert pc.run("open", URL) == 0
    assert len(pc.shown) == 1 and SITE in pc.shown[0] and pc.started == [1]
    pc.run("open", URL.replace("connect?", "connect/?"))     # some browsers add the slash
    assert len(pc.shown) == 1 and len(pc.started) == 2
    pc.run("open", URL.replace("aaa", "bbb"))
    assert len(pc.shown) == 2


def test_saying_no_starts_nothing(pc):
    pc.answer = False
    assert pc.run("open", URL) == 1
    assert pc.started == [] and mv_connect.settings()["allowed"] == []


def test_the_code_itself_is_not_stored(pc):
    pc.run("open", URL)
    assert CODE not in (pc.home / "site.json").read_text("utf-8")


@pytest.mark.parametrize("url", [
    "", "modelvault://", "modelvault://connect", "modelvault://connect?code=short", f"modelvault://archive?code={CODE}",
    f"{URL}&x=1", f"{URL} --yes", f"https://connect?code={CODE}", f"{URL}\n"])
def test_other_links_do_nothing(pc, url):
    assert pc.run("open", url) == 1
    assert pc.started == [] and mv_connect.settings()["allowed"] == []


def test_a_link_cannot_smuggle_in_options(pc):
    for extra in (["archive", "a/b"], ["--site", "https://evil.example"], ["--yes"]):
        with pytest.raises(SystemExit):
            pc.run("open", URL, *extra)
    assert pc.started == [] and mv_connect.settings()["site"] == SITE


def test_the_button_before_connect_explains_itself(pc):
    pc.run("connect", "--remove")
    assert pc.run("open", URL) == 1
    assert "connect" in pc.shown[-1] and pc.started == []


def test_a_running_helper_is_not_started_twice(pc, monkeypatch):
    monkeypatch.setattr(mv_connect, "helper_running", lambda: True)
    assert pc.run("open", URL) == 0
    assert pc.started == []


# ---------------------------------------------------------------- who may ask

READS = ["/api/vault", "/api/job", "/api/model?id=1", "/api/evidence?repo=a/b", "/api/inspect?link=a/b"]


def test_the_helper_only_listens_on_this_computer(helper):
    assert helper.server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path", READS)
def test_only_the_site_gets_answers(helper, path):
    port = helper.port
    for origin in ("https://evil.example", "null", "http://vault.example", SITE + ":444", SITE + ".evil.example",
                   f"http://127.0.0.1:{port}", ""):
        status, headers, _ = helper.raw("GET", path, headers={"Origin": origin})
        assert status == 403 and "Access-Control-Allow-Origin" not in headers
    assert Page.raw(helper, "GET", path, headers={"X-ModelVault-Token": CODE}, token=False)[0] == 403     # no origin


@pytest.mark.parametrize("path", READS)
def test_an_unapproved_browser_is_refused(helper, path):
    assert helper.raw("GET", path, token=False)[0] == 401
    assert helper.raw("GET", path, headers={"X-ModelVault-Token": "b" * 43})[0] == 401
    assert helper.raw("GET", path, headers={"X-ModelVault-Token": helper.server.token})[0] == 401


def test_other_host_names_are_refused(helper):
    assert helper.raw("GET", "/api/vault", headers={"Host": "evil.example"})[0] == 403


def test_the_browser_check_before_a_request(helper):
    ask = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Private-Network": "true"}
    status, headers, _ = helper.raw("OPTIONS", "/api/jobs", headers=ask, token=False)
    assert status == 204
    assert headers["Access-Control-Allow-Origin"] == SITE and headers["Vary"] == "Origin"
    assert headers["Access-Control-Allow-Private-Network"] == "true"
    assert "x-modelvault-token" in headers["Access-Control-Allow-Headers"].lower()
    assert "Access-Control-Allow-Credentials" not in headers
    status, headers, _ = helper.raw("OPTIONS", "/api/jobs", headers={**ask, "Origin": "https://evil.example"})
    assert status == 403 and "Access-Control-Allow-Origin" not in headers


def test_errors_reach_the_site_as_words(helper):
    status, headers, data = helper.raw("GET", "/api/inspect?link=https%3A%2F%2Fevil.example%2Fa%2Fb")
    assert status == 400 and headers["Access-Control-Allow-Origin"] == SITE
    assert "Hugging Face link" in json.loads(data)["error"]


def test_removing_the_site_locks_out_a_running_helper(helper):
    assert helper.get("/api/vault")[0] == 200
    helper.vault.run("connect", "--remove")
    assert helper.raw("GET", "/api/vault")[0] == 403


# ---------------------------------------------------------------- what the site may do

def test_a_pasted_link_ends_up_in_the_channel(helper):
    status, info = helper.get("/api/inspect?link=https%3A%2F%2Fhuggingface.co%2Fowner%2Ftiny-abliterated")
    assert status == 200
    picks = [c["name"] for c in info["choices"] if c["suggested"]]
    body = {"action": "archive", "repo": info["repo"], "commit": info["commit"], "picks": picks}
    assert helper.post("/api/jobs", body)[0] == 200
    assert helper.wait()["state"] == "done"
    assert helper.post("/api/jobs", {"action": "verify", "id": 1})[0] == 200
    assert "Verified" in helper.wait()["message"]
    assert helper.get("/api/vault")[1]["models"][0]["status"] == "verified"


@pytest.mark.parametrize("action", ["export", "repair", "copies", "mirror", "import", "kit", "setup", "", None])
def test_the_site_cannot_run_anything_else(helper, tmp_path, action):
    db = mv.open_db()
    with db:
        db.execute("INSERT INTO models VALUES(1,'a/b',?,NULL,-1,'2026-12-01','stored',NULL,NULL)", ("c" * 40,))
    db.close()
    status, reply = helper.post("/api/jobs", {"action": action, "id": 1, "folder": str(tmp_path), "replace": True})
    assert status == 403 and "website" in reply["error"]
    assert helper.get("/api/job")[1]["job"] is None


def test_the_site_can_sync(helper):
    assert helper.post("/api/jobs", ARCHIVE)[0] == 200
    helper.wait()
    mv.DB_FILE.unlink()
    assert helper.post("/api/jobs", {"action": "sync"})[0] == 200
    assert "Added 1 model" in helper.wait()["message"]
    assert helper.get("/api/vault")[1]["models"][0]["repo"] == "owner/tiny-abliterated"


# ---------------------------------------------------------------- downloading a stored model

@pytest.fixture
def downloads(helper, tmp_path, monkeypatch):
    """The helper with one stored model, and a stand-in for this computer's Downloads folder."""
    folder = tmp_path / "Downloads"
    folder.mkdir()
    monkeypatch.setattr(mv_connect, "downloads_folder", lambda: folder)
    assert helper.post("/api/jobs", ARCHIVE)[0] == 200
    assert helper.wait()["state"] == "done"
    helper.folder = folder
    helper.vault.shown.clear()
    return helper


DOWNLOAD = {"action": "restore", "id": 1}


def test_a_stored_model_is_downloaded_to_this_computer(downloads):
    assert downloads.post("/api/jobs", DOWNLOAD)[0] == 200
    job = downloads.wait()
    target = downloads.folder / "ModelVault" / "owner_tiny-abliterated"
    assert job["state"] == "done" and r"Downloads\ModelVault\owner_tiny-abliterated" in job["message"] and "Downloading" in job["title"]
    files = downloads.vault.hub.repos["owner/tiny-abliterated"].files
    for name in ("config.json", "README.md", "tiny-Q4_K_M.gguf"):
        assert (target / name).read_bytes() == files[name]


def test_the_owner_sees_what_is_downloaded_and_where(downloads):
    downloads.post("/api/jobs", DOWNLOAD)
    [asked] = downloads.vault.shown
    assert "owner/tiny-abliterated" in asked and "8.0 MB" in asked and str(downloads.folder) in asked
    assert "free" in asked
    downloads.wait()
    downloads.post("/api/jobs", DOWNLOAD)
    assert len(downloads.vault.shown) == 2, "every download asks again"


def test_saying_no_downloads_nothing(downloads):
    downloads.vault.answer = False
    status, reply = downloads.post("/api/jobs", DOWNLOAD)
    assert status == 409 and "nothing was downloaded" in reply["error"]
    assert list(downloads.folder.iterdir()) == []


def test_the_site_cannot_choose_the_folder_or_replace_files(downloads, tmp_path):
    evil = tmp_path / "Startup"
    body = {**DOWNLOAD, "folder": str(evil), "replace": True, "from": "original"}
    assert downloads.post("/api/jobs", body)[0] == 200
    assert downloads.wait()["state"] == "done" and not evil.exists()
    mine = downloads.folder / "ModelVault" / "owner_tiny-abliterated" / "config.json"
    mine.write_text("my own changes", "utf-8")
    assert downloads.post("/api/jobs", body)[0] == 200
    job = downloads.wait()
    assert job["state"] == "failed" and "nothing was changed" in job["message"].lower()
    assert mine.read_text("utf-8") == "my own changes"


@pytest.mark.parametrize("number", [99, "1", None, True, "../x"])
def test_only_models_in_the_vault_can_be_downloaded(downloads, number):
    assert downloads.post("/api/jobs", {"action": "restore", "id": number})[0] == 400
    assert downloads.vault.shown == []


def test_an_unfinished_model_is_not_offered(downloads):
    db = mv.open_db()
    with db:
        db.execute("UPDATE models SET status='incomplete'")
    db.close()
    status, reply = downloads.post("/api/jobs", DOWNLOAD)
    assert status == 400 and "finished" in reply["error"] and downloads.vault.shown == []


def test_only_one_question_at_a_time(downloads, monkeypatch):
    asked, answer = threading.Event(), threading.Event()

    def slow(text):
        downloads.vault.shown.append(text)
        asked.set()
        return answer.wait(20)
    monkeypatch.setattr(mv_connect, "ask_owner", slow)
    replies = []
    first = threading.Thread(target=lambda: replies.append(downloads.post("/api/jobs", DOWNLOAD)))
    first.start()
    assert asked.wait(10)
    status, reply = downloads.post("/api/jobs", DOWNLOAD)
    assert status == 409 and "question" in reply["error"]
    assert downloads.get("/api/vault")[0] == 200, "the page keeps working while the question is open"
    monkeypatch.setattr(mv_web, "IDLE_SECONDS", 0)
    time.sleep(0.3)
    assert downloads.thread.is_alive(), "an open question isn't idle"
    monkeypatch.setattr(mv_web, "IDLE_SECONDS", 900)
    answer.set()
    first.join(10)
    assert replies[0][0] == 200 and len(downloads.vault.shown) == 1
    assert downloads.wait()["state"] == "done"


def test_a_download_waits_its_turn_and_is_asked_about_once(downloads, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "2")
    downloads.post("/api/jobs", {**ARCHIVE, "picks": ["tiny-Q8_0.gguf"]})
    assert downloads.post("/api/jobs", DOWNLOAD)[0] == 200
    assert downloads.post("/api/jobs", DOWNLOAD)[0] == 409
    assert len(downloads.vault.shown) == 1
    waiting = [j["state"] for j in downloads.get("/api/queue")[1]["jobs"][:2]]
    assert waiting[1] == "queued" and list(downloads.folder.iterdir()) == []
    downloads.post("/api/job/stop", {})
    downloads.server.jobs.thread.join(40)
    assert (downloads.folder / "ModelVault").exists()


def test_trying_a_download_again_asks_again(downloads):
    downloads.vault.answer = True
    mine = downloads.folder / "ModelVault" / "owner_tiny-abliterated" / "config.json"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine", "utf-8")
    number = downloads.post("/api/jobs", DOWNLOAD)[1]["id"]
    assert downloads.wait()["state"] == "failed"
    downloads.vault.answer = False
    assert downloads.post("/api/queue/retry", {"id": number})[0] == 409
    assert len(downloads.vault.shown) == 2


def test_the_website_never_sees_folders_on_this_computer(downloads):
    downloads.post("/api/jobs", DOWNLOAD)
    job = downloads.wait()
    assert job["message"] == r"Restored to Downloads\ModelVault\owner_tiny-abliterated. Every file matches the original."
    everything = json.dumps([job, downloads.get("/api/queue")[1], downloads.get("/api/queue/job?id=1")[1]])
    assert str(downloads.folder)[3:].replace("\\", "\\\\") not in everything and "Users" not in everything


def test_the_site_can_open_the_local_page_but_never_learns_its_link(helper, monkeypatch):
    started, opened = [], []
    monkeypatch.setattr(mv_web, "start_hidden", lambda *argv: started.append(argv) or SimpleNamespace(poll=lambda: None))
    monkeypatch.setattr(mv_connect.webbrowser, "open", opened.append)
    assert helper.post("/api/open-page", {}) == (200, {})
    (mv.HOME / "web.log").write_text("ModelVault is open at:\n  http://127.0.0.1:8378/#token=abc\n", "utf-8")
    assert helper.post("/api/open-page", {}) == (200, {})
    assert started == [("web", "--idle")] and opened == ["http://127.0.0.1:8378/#token=abc"]


def test_storing_and_checking_in_one_go(helper):
    assert helper.post("/api/jobs", {**ARCHIVE, "then_verify": True})[0] == 200
    helper.server.jobs.thread.join(60)
    jobs = helper.get("/api/queue")[1]["jobs"]
    assert [(j["action"], j["state"], j["model_id"]) for j in jobs] == [("verify", "done", 1), ("archive", "done", 1)]
    assert helper.get("/api/vault")[1]["models"][0]["status"] == "verified"


def test_what_the_site_can_look_up(helper):
    helper.post("/api/jobs", ARCHIVE)
    helper.wait()
    status = helper.get("/api/status")[1]
    assert status["version"] == mv.mc.TOOL_VERSION.split()[-1] and "queue" in status["features"] and status["catalogue"]["ok"]
    [health] = helper.get("/api/health")[1]["models"]
    assert health["level"] == "warn" and health["reasons"][0]["code"] == "never_verified"
    [version] = helper.get("/api/versions?id=1")[1]["versions"]
    assert version["quantizations"] == ["Q4_K_M"]
    assert "Tiny" in helper.get("/api/card?id=1")[1]["text"]
    assert helper.get("/api/compare?from=1&to=1")[1]["added"] == []
    assert helper.get("/api/compare?from=1")[0] == 400
    assert str(mv.HOME) not in json.dumps([status, health, version])


@pytest.mark.parametrize("action", ["repair", "export", "import", "kit"])
def test_the_website_cannot_repeat_what_only_the_pc_may_start(helper, action):
    db = mv.open_db()
    with db:
        db.execute("INSERT INTO jobs(id, action, title, argv, same_as, origin, state, created_at) "
                   "VALUES(5, ?, 'x', '[]', 'x', 'page', 'failed', 'x')", (action,))
    db.close()
    assert helper.post("/api/queue/retry", {"id": 5})[0] == 403


def test_two_versions_of_a_model_get_their_own_folders(downloads):
    db = mv.open_db()
    with db:
        db.execute("INSERT INTO models VALUES(2,'owner/tiny-abliterated',?,NULL,-1,'2026-12-01','stored',NULL,NULL)",
                   ("d" * 40,))
    db.close()
    downloads.post("/api/jobs", DOWNLOAD)
    assert downloads.wait()["state"] == "done"
    assert (downloads.folder / "ModelVault" / "cccccccc" / "owner_tiny-abliterated" / "config.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="asks Windows")
def test_windows_says_where_downloads_go():
    folder = mv_connect.downloads_folder()
    assert folder.is_absolute() and folder.parent.is_dir()


@pytest.mark.parametrize("method, path", [
    ("GET", "/"), ("GET", "/app.js"), ("GET", "/src/app.js"), ("GET", "/src/api.js"),
    ("GET", "/styles/tokens.css"), ("GET", "/styles/app.css"),
    ("GET", "/api/nothing"), ("GET", "/api/local/vault"), ("GET", "/api/local/model?id=1"),
    ("GET", "/api/local/outbox"), ("POST", "/api/mark"), ("POST", "/api/nothing"),
])
def test_nothing_else_is_there(helper, method, path):
    body = {"repo": "a/b", "important": True} if method == "POST" else None
    assert helper.raw(method, path, body)[0] == 404


def test_the_status_for_the_site_names_nothing_private(helper, monkeypatch):
    monkeypatch.setattr(mv_health, "telegram_state", lambda: ("unreadable", f"The settings can't be read. They are in {mv.CONFIG}."))
    status = helper.get("/api/status")[1]
    text = json.dumps(status)
    assert "device" not in status and str(mv.HOME).replace("\\", "\\\\") not in text and "config.json" not in text
    assert status["telegram"]["state"] == "unreadable" and "can't be read" in status["telegram"]["detail"]

    def broken():
        raise sqlite3.DatabaseError(f"file is not a database: {mv.HOME / 'vault.db'}")
    monkeypatch.setattr(mv, "open_db", broken)
    catalogue = helper.get("/api/status")[1]["catalogue"]
    assert catalogue["ok"] is False and "vault.db" not in catalogue["detail"]


def test_connect_bridge_never_inherits_private_desktop_routes():
    for priv in ("/api/local/vault", "/api/local/model", "/api/local/outbox"):
        assert priv not in mv_web.GETS
        assert priv not in mv_connect.SiteHandler.gets
    assert not issubclass(mv_web.LocalDesktopHandler, mv_web.Handler)
    assert not issubclass(mv_connect.SiteHandler, mv_web.LocalDesktopHandler)


def test_the_site_can_open_setup_only_until_telegram_is_connected(helper):
    """The page's Connect Telegram button. Setup itself stays on this computer."""
    before, login = list(helper.vault.started), mv.SESSION.with_name(mv.SESSION.name + ".session")
    login.touch()
    assert helper.get("/api/vault")[1]["connected"] is True
    assert helper.post("/api/setup", {})[0] == 409
    assert helper.vault.started == before
    login.unlink()               # the settings alone can't sign in
    info = helper.get("/api/vault")[1]
    assert not info["connected"] and info["telegram_state"] == "no_login"
    assert helper.post("/api/setup", {})[0] == 200
    before.append(None)
    mv.CONFIG.unlink()
    assert helper.get("/api/vault")[1]["connected"] is False
    assert helper.post("/api/setup", {})[0] == 200
    assert len(helper.vault.started) == len(before) + 1


def test_the_site_sees_copies_without_locations(helper):
    add_second_copies()
    escaped_drive = json.dumps(DRIVE)[1:-1]
    for path, model in (("/api/vault", lambda body: body["models"][0]),
                        ("/api/model?id=1", lambda body: body)):
        status, headers, raw = helper.raw("GET", path)
        assert status == 200 and headers["Access-Control-Allow-Origin"] == SITE
        text = raw.decode()
        assert DRIVE not in text and escaped_drive not in text and MIRROR not in text
        assert '"location"' not in text
        assert model(json.loads(raw))["copies"] == [
            {"kind": "drive", "status": "ready", "label": "External drive copy"},
            {"kind": "mirror", "status": "ready", "label": "Private Hugging Face copy"},
        ]


def test_public_copies_only_returns_safe_allowlisted_fields():
    assert mv_connect.public_copies([
        {"kind": "drive", "status": "ready", "location": DRIVE, "repo": MIRROR},
        {"kind": "mirror", "status": "partial", "location": MIRROR},
        {"kind": DRIVE, "status": "ready", "location": DRIVE},
        {"kind": "drive", "status": MIRROR, "location": DRIVE},
        {"kind": "telegram", "status": "pending"},
    ]) == [
        {"kind": "drive", "status": "ready", "label": "External drive copy"},
        {"kind": "mirror", "status": "partial", "label": "Private Hugging Face copy"},
        {"kind": "other", "status": "ready", "label": "Second copy"},
        {"kind": "drive", "status": "unknown", "label": "External drive copy"},
        {"kind": "other", "status": "pending", "label": "Second copy"},
    ]


def test_the_local_page_keeps_second_copy_locations(vault):
    add_second_copies()
    server = mv_web.make_server(0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        page = Page(server)
        for path, pick in (("/api/vault", lambda body: body["models"][0]),
                           ("/api/model?id=1", lambda body: body)):
            status, answer = page.get(path)
            assert status == 200
            assert [c["location"] for c in pick(answer)["copies"]] == [DRIVE, MIRROR]
    finally:
        server.jobs.close()
        server.shutdown()
        server.server_close()


def test_disconnecting_stops_the_helper(helper):
    assert helper.post("/api/disconnect", {})[0] == 200
    helper.thread.join(5)
    assert not helper.thread.is_alive()


def test_disconnecting_never_cuts_off_a_transfer(helper, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "2")
    helper.post("/api/jobs", ARCHIVE)
    status, reply = helper.post("/api/disconnect", {})
    assert status == 409 and "transfer" in reply["error"]
    helper.post("/api/job/stop", {})
    assert helper.wait()["state"] == "stopped"


def test_the_helper_closes_when_nobody_uses_it(helper, monkeypatch):
    monkeypatch.setattr(mv_web, "IDLE_SECONDS", 0)
    helper.thread.join(5)
    assert not helper.thread.is_alive()


def test_the_helper_stays_open_during_a_transfer(helper, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "0.3")
    helper.post("/api/jobs", ARCHIVE)
    monkeypatch.setattr(mv_web, "IDLE_SECONDS", 0)
    time.sleep(0.5)
    assert helper.thread.is_alive()
    helper.server.jobs.thread.join(40)
    helper.thread.join(5)
    assert not helper.thread.is_alive()


def test_the_page_and_its_host_settings_name_the_same_port():
    web = ROOT.parent / "web"
    address = f"http://127.0.0.1:{mv_connect.PORT}"
    assert address in (web / "app.js").read_text("utf-8")
    [rule] = json.loads((web / "vercel.json").read_text("utf-8"))["headers"]
    policy = {h["key"]: h["value"] for h in rule["headers"]}["Content-Security-Policy"]
    assert f"connect-src {address} " in policy
    assert "default-src 'none'" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy


# ---------------------------------------------------------------- the real pieces, without the fakes above

def test_a_taken_port_is_noticed(helper):
    with pytest.raises(mv.VaultError, match="already in use"):
        mv_connect.make_site_server(helper.port)


@pytest.mark.skipif(os.name != "nt", reason="the button only works on Windows")
def test_a_hidden_helper_starts_and_can_stop_a_transfer(vault, monkeypatch):
    """The real background process: no window, so stopping has to work without one."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    mv_connect.save_settings({"site": SITE, "allowed": [mv_connect.fingerprint(CODE)]})
    for name, value in {"MODELVAULT_HOME": vault.home, "FAKE_PAUSE": 0.5, "FAKE_SITE_PORT": port}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(mv_connect, "PORT", port)
    monkeypatch.setattr(mv_web, "SCRIPT", Path(__file__).parent / "fake_cli.py")
    assert not mv_connect.helper_running()
    process = mv_web.start_hidden("open")
    try:
        end = time.monotonic() + 30
        while not mv_connect.helper_running():
            assert time.monotonic() < end, (vault.home / "open.log").read_text("utf-8")
            time.sleep(0.1)
        page = object.__new__(SitePage)
        page.port = port
        assert page.post("/api/jobs", ARCHIVE)[0] == 200
        while not (page.get("/api/vault")[1]["models"] or [{"parts": []}])[0]["parts"]:
            time.sleep(0.05)
        began = time.monotonic()
        page.post("/api/job/stop", {})
        job = page.wait()
        assert job["state"] == "stopped" and time.monotonic() - began < 8, job
        assert any("Finished parts are kept" in line for line in job["log"]), job     # asked, not killed
        assert page.post("/api/disconnect", {})[0] == 200
        process.wait(10)
    finally:
        process.kill()


# ---------------------------------------------------------------- making a model public

PUBLISH = {"action": "publish", "id": 1}


@pytest.fixture
def publisher(helper):
    mv_publish.save_settings(REPO, KEY)
    assert helper.post("/api/jobs", {**ARCHIVE, "picks": ["tiny-Q4_K_M.gguf"]})[0] == 200
    assert helper.wait()["state"] == "done"
    helper.vault.shown.clear()
    return helper


def public_repo():
    return pickle.loads((mv.HOME / "fake-github.bin").read_bytes())


def test_the_site_can_publish_only_after_a_yes_on_the_pc(publisher):
    publisher.vault.answer = False
    status, reply = publisher.post("/api/jobs", PUBLISH)
    assert status == 409 and "nothing was published" in reply["error"]
    assert not (mv.HOME / "fake-github.bin").exists()
    publisher.vault.answer = True
    assert publisher.post("/api/jobs", PUBLISH)[0] == 200
    assert publisher.wait()["state"] == "done"
    [question] = set(publisher.vault.shown)
    assert "public" in question and REPO in question and "Anyone" in question
    assert [m["repo"] for m in public_repo().listed] == ["owner/tiny-abliterated"]


def test_the_site_can_take_a_model_down_after_a_yes(publisher):
    publisher.post("/api/jobs", PUBLISH)
    publisher.wait()
    publisher.vault.answer = False
    assert publisher.post("/api/jobs", {"action": "unpublish", "id": 1})[0] == 409
    assert len(public_repo().listed) == 1
    publisher.vault.answer = True
    assert publisher.post("/api/jobs", {"action": "unpublish", "id": 1})[0] == 200
    assert publisher.wait()["state"] == "done"
    assert public_repo().listed == [] and not public_repo().releases


def test_a_model_that_may_not_be_public_isnt_even_asked_about(publisher):
    db = mv.open_db()
    with db:
        db.execute("UPDATE models SET license='llama3.1'")
    db.close()
    status, reply = publisher.post("/api/jobs", PUBLISH)
    assert status == 409 and "licence" in reply["error"] and publisher.vault.shown == []


def test_the_site_can_open_the_key_page_only_once(helper):
    before = len(helper.vault.started)
    assert helper.post("/api/github", {})[0] == 200
    assert len(helper.vault.started) == before + 1
    mv_publish.save_settings(REPO, KEY)
    assert helper.post("/api/github", {})[0] == 409


def test_what_is_public_never_includes_the_key(publisher):
    status, now = publisher.get("/api/publishing")
    assert status == 200 and now["ready"] and now["repo"] == REPO and now["public"] == []
    assert KEY not in json.dumps(now)


def test_helper_start_failure_is_visible_on_the_pc(pc, monkeypatch):
    def failed(*args):
        raise OSError("private path")

    monkeypatch.setattr(mv_web, "start_hidden", failed)
    assert pc.run("open", URL) == 1
    assert "couldn't start" in pc.shown[-1] and "private path" not in pc.shown[-1]
    monkeypatch.setattr(mv_web, "start_hidden", lambda *_: SimpleNamespace(wait=lambda timeout: 1))
    assert pc.run("open", URL) == 1
    assert str(mv_connect.PORT) in pc.shown[-1] and CODE not in pc.shown[-1]


def test_two_helper_launches_can_share_the_winning_process(pc, monkeypatch):
    checks = iter([False, True])
    monkeypatch.setattr(mv_connect, "helper_running", lambda: next(checks))
    monkeypatch.setattr(mv_web, "start_hidden", lambda *_: SimpleNamespace(wait=lambda timeout: 1))
    assert pc.run("open", URL) == 0
    assert len(pc.shown) == 1


def test_site_queue_controls_respect_permissions_and_hold(helper):
    queue = helper.server.jobs
    queue.hold("Manual pause.")
    local = queue.add(action="repair", title="Repair", argv=["repair", "1"])
    remote = helper.post("/api/jobs", ARCHIVE)[1]["id"]
    assert helper.post("/api/queue/next", {"id": local})[0] == 403
    assert helper.post("/api/queue/next", {"id": True})[0] == 400
    assert helper.post("/api/queue/next", {"id": remote})[0] == 200
    assert helper.post("/api/queue/pause-upload", {"id": remote})[0] == 409
    q = helper.get("/api/queue")[1]
    assert q["hold"] and [j["id"] for j in q["jobs"]] == [remote, local]
    assert all(j["state"] == "queued" for j in q["jobs"])


# ---------------------------------------------------------------- categories and the storage group

def test_the_site_can_change_a_category(helper):
    assert helper.vault.run("owner/tiny-abliterated", "--yes") == 0
    assert helper.post("/api/category", {"id": 1, "category": "coding", "uncensored": True})[0] == 200
    [m] = helper.get("/api/vault")[1]["models"]
    assert (m["category"], m["uncensored"]) == ("coding", True)
    assert helper.post("/api/category", {"id": 1, "category": "nope"})[0] == 400
    assert helper.get("/api/queue")[1]["jobs"] == [], "without a storage group there is nobody to tell"


def test_the_storage_group_needs_a_yes_on_the_pc_every_time(helper):
    vault = helper.vault
    vault.answer = False
    status, reply = helper.post("/api/jobs", {"action": "group"})
    assert status == 409 and "nothing was made" in reply["error"] and "ModelVault storage" in vault.shown[-1]
    assert helper.get("/api/queue")[1]["jobs"] == []
    vault.run("group", "--yes")
    asked = len(vault.shown)
    status, reply = helper.post("/api/jobs", {"action": "group"})
    assert status == 409 and "invite link" in vault.shown[-1] and len(vault.shown) == asked + 1
    assert helper.get("/api/status")[1]["group"] == {"ready": True}
