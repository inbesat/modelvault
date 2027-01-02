import http.client
import json
import pickle
import re
import socket
import threading
import time
from pathlib import Path

import pytest

import modelvault as mv
import mv_publish
import mv_web
from fake_github import KEY, REPO

ROOT = Path(__file__).parent
WEIGHTS = "tiny-Q4_K_M.gguf"


class Page:
    """Talks to the server the way the page does, or the way an attacker might."""

    def __init__(self, server):
        self.server, self.port = server, server.server_address[1]

    def raw(self, method, path, body=None, headers=None, token=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        sent = {"X-ModelVault-Token": self.server.token} if token else {}
        if body is not None:
            sent["Content-Type"] = "application/json"
        if method == "POST":
            sent["Origin"] = f"http://127.0.0.1:{self.port}"
        c.request(method, path, None if body is None else json.dumps(body), {**sent, **(headers or {})})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r.headers, data

    def get(self, path):
        status, _, data = self.raw("GET", path)
        return status, json.loads(data)

    def post(self, path, body):
        status, _, data = self.raw("POST", path, body)
        return status, json.loads(data)

    def wait(self, seconds=40):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            _, job = self.get("/api/job")
            if job["job"] and job["job"]["state"] != "running":
                return job["job"]
            time.sleep(0.05)
        raise AssertionError("the job never finished")


@pytest.fixture
def page(vault, monkeypatch):
    monkeypatch.setattr(mv_web, "SCRIPT", ROOT / "fake_cli.py")
    monkeypatch.setenv("MODELVAULT_HOME", str(vault.home))
    from fake_cli import make_hub
    vault.hub.repos.update(make_hub().repos)
    server = mv_web.make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    p = Page(server)
    p.vault = vault
    yield p
    server.jobs.close()
    server.shutdown()
    server.server_close()


@pytest.fixture
def desktop_page(vault, monkeypatch):
    monkeypatch.setattr(mv_web, "SCRIPT", ROOT / "fake_cli.py")
    monkeypatch.setenv("MODELVAULT_HOME", str(vault.home))
    from fake_cli import make_hub
    vault.hub.repos.update(make_hub().repos)
    server = mv_web.make_local_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    p = Page(server)
    p.vault = vault
    yield p
    server.jobs.close()
    server.shutdown()
    server.server_close()


ARCHIVE = {"action": "archive", "repo": "owner/tiny-abliterated", "commit": "c" * 40, "picks": [WEIGHTS]}


@pytest.fixture
def desktop_stored(desktop_page):
    assert desktop_page.post("/api/jobs", ARCHIVE)[0] == 200
    assert desktop_page.wait()["state"] == "done"
    return desktop_page


@pytest.fixture
def stored(page):
    assert page.post("/api/jobs", ARCHIVE)[0] == 200
    assert page.wait()["state"] == "done"
    return page


# ---------------------------------------------------------------- who may ask

def test_only_listens_on_this_computer(page):
    assert page.server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path", ["/api/vault", "/api/job", "/api/model?id=1", "/api/evidence", "/api/nothing"])
def test_everything_needs_the_session_token(page, path):
    assert page.raw("GET", path, token=False)[0] == 401
    assert page.raw("GET", path, headers={"X-ModelVault-Token": "wrong"})[0] == 401
    assert page.raw("GET", path, headers={"X-ModelVault-Token": "\xe9"})[0] == 401


@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "127.0.0.1", "127.0.0.1.evil.example", ""])
def test_other_host_names_are_refused(page, host):
    for path in ("/", "/api/vault"):
        assert page.raw("GET", path, headers={"Host": host})[0] == 403


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:1"},
    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}])
def test_other_websites_cannot_start_anything(page, headers):
    assert page.raw("POST", "/api/jobs", ARCHIVE, headers=headers)[0] == 403
    assert page.get("/api/job")[1]["job"] is None


def test_a_refusal_arrives_even_when_the_body_comes_late(page):
    """Windows drops the answer if ModelVault hangs up with part of the request unread."""
    body = b"x" * 50_000
    with socket.create_connection(("127.0.0.1", page.port), timeout=10) as s:
        s.sendall(f"POST /api/jobs HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nOrigin: https://evil.example\r\n"
                  f"Content-Length: {len(body)}\r\n\r\n".encode())
        time.sleep(0.2)
        s.sendall(body)
        time.sleep(0.2)
        assert s.recv(100).startswith(b"HTTP/1.1 403")


def test_a_post_without_an_origin_is_refused(page):
    c = http.client.HTTPConnection("127.0.0.1", page.port)
    c.request("POST", "/api/jobs", json.dumps(ARCHIVE),
              {"X-ModelVault-Token": page.server.token, "Content-Type": "application/json"})
    assert c.getresponse().status == 403


def test_form_posts_and_large_bodies_are_refused(page):
    assert page.raw("POST", "/api/jobs", ARCHIVE, headers={"Content-Type": "text/plain"})[0] == 415
    assert page.raw("POST", "/api/jobs", {"x": "y" * 200_000})[0] == 413
    assert page.raw("POST", "/api/jobs", [1])[0] == 400


def test_the_page_locks_itself_down(page):
    status, headers, body = page.raw("GET", "/", token=False)
    assert status == 200
    policy = headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert "Access-Control-Allow-Origin" not in headers
    assert page.server.token.encode() not in body


@pytest.mark.parametrize("path", ["/../modelvault.py", "/%2e%2e/modelvault.py", "/config.json", "/web/app.js", "/local-web/index.html", "//x"])
def test_only_the_page_files_are_served(page, path):
    assert page.raw("GET", path)[0] == 404


def test_the_script_never_inserts_html():
    public_script = "".join((ROOT.parent / "web" / f).read_text("utf-8") for f in ("app.js", "pages.js", "search.js"))
    local_scripts = "".join(f.read_text("utf-8") for f in (ROOT.parent / "local-web").rglob("*.js"))
    for script in (public_script, local_scripts):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)


def test_private_desktop_handler_is_strictly_isolated_from_connect_and_legacy_handler(page, desktop_page):
    assert not issubclass(mv_web.LocalDesktopHandler, mv_web.Handler)
    assert not hasattr(mv_web.LocalDesktopHandler, "act")
    assert mv_web.Handler.gets is mv_web.GETS and mv_web.Handler.files is mv_web.FILES
    for priv in ("/api/local/vault", "/api/local/model", "/api/local/outbox"):
        assert priv not in mv_web.GETS
        assert page.raw("GET", priv)[0] == 404
    for asset in ("/src/app.js", "/styles/app.css"):
        assert page.raw("GET", asset, token=False)[0] == 404
    # Legacy web app entrypoint/files and Connect disconnect route are not exposed on LocalDesktopHandler.
    for blocked_get in ("/app.js", "/app.css", "/web/app.js", "/local-web/index.html", "/api/vault", "/api/model?id=1"):
        assert desktop_page.raw("GET", blocked_get)[0] == 404
    for blocked_post in ("/api/disconnect", "/api/connect", "/api/unknown"):
        assert desktop_page.raw("POST", blocked_post, {})[0] == 404


def test_private_local_ui_assets_are_served_without_leaking_paths(desktop_page):
    for path, fragment in (
        ("/", b"id=\"main-content\""),
        ("/styles/tokens.css", b"--bg-app"),
        ("/styles/app.css", b".shell"),
        ("/search.js", b"HubSearch"),
        ("/src/app.js", b"renderVaultView"),
        ("/src/api.js", b"/api/local/vault"),
        ("/icon.svg", b"<svg"),
    ):
        status, headers, body = desktop_page.raw("GET", path, token=False)
        assert status == 200, path
        assert fragment in body, path
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert "unsafe" not in headers["Content-Security-Policy"]


def test_tokens_differ_between_sessions():
    a, b = mv_web.make_server(0), mv_web.make_server(0)
    a.server_close(), b.server_close()
    assert a.token != b.token and len(a.token) >= 32


# ---------------------------------------------------------------- what it may run

@pytest.mark.parametrize("body", [
    {}, {"action": "setup"}, {"action": "mirror"}, {"action": "verify"}, {"action": "verify", "id": "--help"},
    {"action": "verify", "id": 99}, {"action": "verify", "id": True},
    {**ARCHIVE, "repo": "--all"}, {**ARCHIVE, "repo": "https://evil.example/a/b"}, {**ARCHIVE, "commit": "main"},
    {**ARCHIVE, "picks": "all"}, {**ARCHIVE, "picks": [1]},
    {"action": "restore", "id": 1, "folder": "--replace"}, {"action": "restore", "id": 1, "folder": "relative"},
    {"action": "restore", "id": 1, "folder": ""}, {"action": "restore", "id": 1},
])
def test_requests_that_make_no_sense_are_refused(page, body):
    db = mv.open_db()
    with db:
        db.execute("INSERT INTO models VALUES(1,'a/b',?,NULL,-1,'2026-12-01','stored',NULL,NULL)", ("c" * 40,))
    db.close()
    assert page.post("/api/jobs", body)[0] == 400
    assert page.get("/api/job")[1]["job"] is None


def test_a_file_name_that_looks_like_an_option_stays_a_name(page):
    argv = mv_web.job_command(mv.open_db(), {**ARCHIVE, "picks": ["--all"]})["argv"]
    assert "--pick=--all" in argv and "--all" not in argv


# ---------------------------------------------------------------- the page and the command line agree

def test_archive_verify_and_restore_from_the_page(stored, tmp_path, capsys):
    [m] = stored.get("/api/vault")[1]["models"]
    assert (m["repo"], m["status"]) == ("owner/tiny-abliterated", "stored")
    stored.vault.run("list")
    line = capsys.readouterr().out.splitlines()[0]
    assert m["repo"] in line and mv.human(m["size"]) in line and m["status"] in line

    assert stored.post("/api/jobs", {"action": "verify", "id": 1})[0] == 200
    job = stored.wait()
    assert job["state"] == "done" and "Verified" in job["message"]
    assert stored.get("/api/vault")[1]["models"][0]["status"] == "verified"

    out = tmp_path / "out"
    assert stored.post("/api/jobs", {"action": "restore", "id": 1, "folder": str(out)})[0] == 200
    assert stored.wait()["state"] == "done"
    from fake_cli import make_hub
    original = make_hub().repos["owner/tiny-abliterated"].files
    assert (out / "owner_tiny-abliterated" / WEIGHTS).read_bytes() == original[WEIGHTS]
    assert not (out / "owner_tiny-abliterated" / "tiny-Q8_0.gguf").exists()

    page = stored.get("/api/model?id=1")[1]
    stored.vault.run("history", 1)
    shown = capsys.readouterr().out
    assert [e["word"] for e in page["timeline"]] == ["archived", "verified"]
    assert all(e["word"] in shown for e in page["timeline"])


def test_progress_is_live_and_a_closed_browser_changes_nothing(page, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "0.05")
    page.post("/api/jobs", ARCHIVE)
    seen = []
    while len(seen) < 2:
        job = page.get("/api/job")[1]["job"]
        assert job["state"] == "running", job
        if job["progress"] and job["progress"]["done"] not in seen:
            seen.append(job["progress"]["done"])
        time.sleep(0.05)
    # No requests at all for a while, like a closed browser.
    page.server.jobs.thread.join(40)
    assert page.wait()["state"] == "done"


def test_only_one_job_runs_at_a_time(page, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "2")
    page.post("/api/jobs", ARCHIVE)
    status, reply = page.post("/api/jobs", ARCHIVE)
    assert status == 409 and "running" in reply["error"]
    page.post("/api/job/stop", {})
    assert page.wait()["state"] == "stopped"


def test_archive_can_chain_publish_and_verify_after_it(page):
    page.post("/api/queue/pause", {})
    status, body = page.post("/api/jobs", {**ARCHIVE, "then_verify": True, "then_publish": True})
    assert status == 200
    jobs = page.get("/api/queue")[1]["jobs"]
    archive = next(j for j in jobs if j["action"] == "archive")
    verify = next(j for j in jobs if j["action"] == "verify")
    publish = next(j for j in jobs if j["action"] == "publish")
    assert verify["after_job"] == archive["id"]
    assert publish["after_job"] == verify["id"]
    assert publish["action"] == "publish"
    assert "public" in publish["title"].lower()


def test_archive_can_chain_publish_after_it(page):
    page.post("/api/queue/pause", {})
    status, _ = page.post("/api/jobs", {**ARCHIVE, "then_publish": True})
    assert status == 200
    jobs = page.get("/api/queue")[1]["jobs"]
    archive = next(j for j in jobs if j["action"] == "archive")
    publish = next(j for j in jobs if j["action"] == "publish")
    assert publish["after_job"] == archive["id"]
    assert publish["action"] == "publish"


def test_a_stopped_archive_can_be_continued(page, monkeypatch):
    monkeypatch.setenv("FAKE_PAUSE", "0.1")
    page.post("/api/jobs", ARCHIVE)
    while not (page.get("/api/vault")[1]["models"] or [{"parts": []}])[0]["parts"]:
        time.sleep(0.05)
    page.post("/api/job/stop", {})
    page.wait()
    [m] = page.get("/api/vault")[1]["models"]
    assert m["status"] == "incomplete"
    monkeypatch.setenv("FAKE_PAUSE", "0")
    assert page.post("/api/jobs", {"action": "continue", "id": m["id"]})[0] == 200
    assert page.wait()["state"] == "done"


def test_a_failure_shows_the_same_words_as_the_terminal(stored):
    (stored.vault.home / "fake-channel.bin").unlink()
    stored.post("/api/jobs", {"action": "verify", "id": 1})
    job = stored.wait()
    assert job["state"] == "failed" and "missing or damaged" in job["message"]
    assert stored.get("/api/vault")[1]["models"][0]["status"] == "damaged"


def test_restoring_over_different_files_explains_what_to_do(stored, tmp_path):
    target = tmp_path / "owner_tiny-abliterated" / "config.json"
    target.parent.mkdir()
    target.write_bytes(b"mine")
    stored.post("/api/jobs", {"action": "restore", "id": 1, "folder": str(tmp_path)})
    job = stored.wait()
    assert job["state"] == "failed" and target.read_bytes() == b"mine"
    assert any("config.json" in line for line in job["log"])
    stored.post("/api/jobs", {"action": "restore", "id": 1, "folder": str(tmp_path), "replace": True})
    assert stored.wait()["state"] == "done"


# ---------------------------------------------------------------- looking things up

def test_looking_up_a_link_lists_the_versions(page):
    status, info = page.get("/api/inspect?link=https%3A%2F%2Fhuggingface.co%2Fowner%2Ftiny-abliterated")
    assert status == 200
    assert [(c["name"], c["suggested"]) for c in info["choices"]] == [(WEIGHTS, True), ("tiny-Q8_0.gguf", False)]
    assert info["small"]["count"] == 2 and info["commit"] == "c" * 40
    assert info["choices"][0]["formats"] == ["GGUF"]
    assert info["choices"][0]["quantizations"] == ["Q4_K_M"]
    status, reply = page.get("/api/inspect?link=https%3A%2F%2Fevil.example%2Fa%2Fb")
    assert status == 400 and "Hugging Face link" in reply["error"]


def test_a_link_to_one_file_suggests_that_file(page):
    link = "https%3A%2F%2Fhuggingface.co%2Fowner%2Ftiny-abliterated%2Fblob%2Fmain%2Ftiny-Q8_0.gguf"
    info = page.get(f"/api/inspect?link={link}")[1]
    assert [c["name"] for c in info["choices"] if c["suggested"]] == ["tiny-Q8_0.gguf"]


def test_search_and_marks_match_the_command_line(page, capsys):
    repo = "owner/tiny-abliterated"
    status, r = page.get(f"/api/evidence?repo={repo}")
    assert status == 200 and r["label"] == "documented" and "abliteration" in r["evidence"][0]
    page.vault.run("search", "tiny")
    assert r["evidence"][0] in capsys.readouterr().out
    assert page.post("/api/mark", {"repo": repo, "important": True})[0] == 200
    page.vault.run("marks")
    assert repo in capsys.readouterr().out
    assert repo in page.get("/api/vault")[1]["marks"]


def test_evidence_uses_the_tags_too(page):
    page.vault.hub.add("a/plain-name", {"README.md": b"A model."}, tags=["abliterated"])
    r = page.get("/api/evidence?repo=a/plain-name")[1]
    assert r["label"] == "claimed" and "tagged abliterated" in r["evidence"]


@pytest.mark.parametrize("repo", ["", "https://evil.example/a/b", "a/none"])
def test_evidence_for_something_that_is_not_a_model(page, repo):
    assert page.get(f"/api/evidence?repo={repo}")[0] == 400


def test_a_model_card_is_sent_as_text(page):
    status, card = page.get("/api/card?repo=owner%2Ftiny-abliterated")
    assert status == 200 and "created with abliteration" in card["text"]
    assert page.get("/api/card?repo=owner%2Fnone")[1]["text"] is None


def test_without_setup_the_page_says_so(page):
    assert page.get("/api/vault")[1]["connected"] is True
    mv.CONFIG.unlink()
    assert page.get("/api/vault")[1]["connected"] is False


def test_an_unexpected_error_keeps_its_details_out_of_the_reply(page, monkeypatch, capsys):
    monkeypatch.setattr(mv, "summaries", lambda _db: 1 / 0)
    status, reply = page.get("/api/vault")
    assert status == 500 and "ZeroDivision" not in reply["error"]
    assert "ZeroDivisionError" in capsys.readouterr().err


def test_a_taken_port_is_explained(page, desktop_page):
    with pytest.raises(mv.VaultError, match="--port"):
        mv_web.make_server(page.port)
    with pytest.raises(mv.VaultError, match="--port"):
        mv_web.make_local_server(desktop_page.port)


@pytest.mark.parametrize("desktop, opened", [(False, "make_server"), (True, "make_local_server")])
def test_web_opens_the_usual_page_or_the_desktop_layout(monkeypatch, desktop, opened):
    launched = []

    class DummyServer:
        server_address = ("127.0.0.1", 8377)
        token = "t" * 43

        class Jobs:
            def busy(self): return False
            def close(self): pass

        jobs = Jobs()

        def serve_forever(self): raise KeyboardInterrupt()
        def server_close(self): pass

    for name in ("make_server", "make_local_server"):
        monkeypatch.setattr(mv_web, name, lambda port, name=name: launched.append((name, port)) or DummyServer())
    mv_web.cmd_web(type("Args", (), {"port": 8377, "no_browser": True, "desktop": desktop})())
    assert launched == [(opened, 8377)]


def test_the_result_is_shown_without_terminal_instructions(stored):
    message = stored.get("/api/job")[1]["job"]["message"]
    assert message.startswith("Stored as number 1") and "modelvault.py" not in message


def test_a_model_can_be_made_public_and_taken_down(stored):
    assert stored.get("/api/publishing")[1] == {"ready": False, "repo": None, "public": [], "blocked": {}, "problem": None}
    mv_publish.save_settings(REPO, KEY)
    assert stored.post("/api/jobs", {"action": "publish", "id": 1})[0] == 200
    assert stored.wait()["state"] == "done"
    [public] = pickle.loads((mv.HOME / "fake-github.bin").read_bytes()).listed
    assert public["repo"] == "owner/tiny-abliterated"
    assert "made public" in [e["word"] for e in stored.get("/api/model?id=1")[1]["timeline"]]
    assert stored.post("/api/jobs", {"action": "unpublish", "id": 1})[0] == 200
    assert stored.wait()["state"] == "done"


# ---------------------------------------------------------------- what only this computer may do

def test_a_recovery_kit_can_be_saved_and_read_back_from_the_page(stored, tmp_path):
    assert stored.post("/api/jobs", {"action": "kit", "folder": str(tmp_path / "usb")})[0] == 200
    assert "Saved the lists of 1" in stored.wait()["message"]
    [kit] = (tmp_path / "usb").iterdir()
    assert stored.post("/api/jobs", {"action": "import", "folder": str(kit)})[0] == 200
    assert "Added 0 of 1" in stored.wait()["message"]


def test_the_next_free_port_is_used(vault, monkeypatch):
    first = mv_web.make_server(0)
    monkeypatch.setattr(mv_web, "PORTS", (first.server_address[1], 0))
    second = mv_web.make_server()
    assert second.server_address[1] != first.server_address[1]
    with pytest.raises(mv.VaultError, match="already in use"):
        mv_web.make_server(first.server_address[1])
    first.server_close()
    second.server_close()


def test_an_unused_page_closes_itself_only_when_asked_to(vault, monkeypatch):
    monkeypatch.setattr(mv_web, "IDLE_SECONDS", 0)
    for idle in (True, False):
        server = mv_web.make_server(0)
        server.idle = idle
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        thread.join(2)
        assert thread.is_alive() is not idle
        server.shutdown()
        server.server_close()


def test_local_endpoints_return_real_snapshot_verification_and_outbox_data(desktop_stored):
    status, vault_data = desktop_stored.get("/api/local/vault")
    assert status == 200
    assert vault_data["connected"] is True
    assert vault_data["local_device_id"]
    assert vault_data["outbox_summary"]["pending"] == 1
    [model] = vault_data["models"]
    assert model["manifest_version"] == 2
    assert model["archive_id"] and model["inventory_sha256"]
    assert model["outbox_state"] == "pending"

    assert desktop_stored.post("/api/jobs", {"action": "verify", "id": 1})[0] == 200
    assert desktop_stored.wait()["state"] == "done"

    status, detail = desktop_stored.get("/api/local/model?id=1")
    assert status == 200
    assert detail["status"] == "verified"
    assert len(detail["verification_runs"]) == 1
    assert detail["verification_runs"][0]["result"] == "passed"
    assert len(detail["outbox_rows"]) == 2
    assert detail["files"][0]["sha256"]

    status, outbox = desktop_stored.get("/api/local/outbox")
    assert status == 200
    assert outbox["local_device_id"] == vault_data["local_device_id"]
    assert outbox["cloud_sync"]["available"] is False
    assert outbox["cloud_sync"]["enabled"] is False
    assert outbox["counts"]["pending"] == 2
    assert len(outbox["rows"]) == 2
    assert all(r["local_model_id"] == 1 and r["repo"] == "owner/tiny-abliterated" for r in outbox["rows"])


def test_local_endpoints_keep_second_copy_paths_and_tolerate_rows_without_snapshots(desktop_page):
    db = mv.open_db()
    with db:
        db.execute("INSERT INTO models VALUES(1,'demo/legacy-row',?, 'mit', -1, '2026-12-01', 'stored', NULL, NULL)", ("a" * 40,))
        db.execute("INSERT INTO copies(model_id, kind, location, commit_id, status, created) VALUES(1, 'drive', 'D:\\Backups', ?, 'ready', '2026-12-01')", ("a" * 40,))
    db.close()
    status, vault_data = desktop_page.get("/api/local/vault")
    assert status == 200 and vault_data["models"][0]["archive_id"] is None
    status, detail = desktop_page.get("/api/local/model?id=1")
    assert status == 200 and detail["copies"][0]["location"] == "D:\\Backups"
    assert detail["verification_runs"] == [] and detail["outbox_rows"] == []


@pytest.mark.parametrize("path", ["/api/local/vault", "/api/local/model?id=1", "/api/local/outbox"])
def test_local_endpoints_also_require_session_token(desktop_page, path):
    assert desktop_page.raw("GET", path, token=False)[0] == 401
    assert desktop_page.raw("GET", path, headers={"Host": "evil.example"})[0] == 403


def test_local_desktop_handler_supports_queue_health_versions_status_and_categories(desktop_stored):
    # Queue + job detail
    assert desktop_stored.get("/api/queue")[0] == 200
    assert desktop_stored.get("/api/queue/job?id=1")[0] == 200
    assert desktop_stored.get("/api/queue/unknown")[0] == 404
    assert desktop_stored.post("/api/queue/pause", {})[0] == 200
    assert desktop_stored.get("/api/queue")[1]["hold"]
    assert desktop_stored.post("/api/queue/resume", {})[0] == 200
    assert desktop_stored.get("/api/queue")[1]["hold"] is None

    # Health, status, details, versions, and categories
    assert desktop_stored.get("/api/status")[1]["telegram"]["state"] == "no_login"
    mv.SESSION.with_name(mv.SESSION.name + ".session").touch()
    assert desktop_stored.get("/api/status")[1]["telegram"]["state"] == "ready"
    assert desktop_stored.get("/api/health")[1]["counts"]["all"] == 1
    assert desktop_stored.get("/api/details?id=1")[0] == 200
    assert len(desktop_stored.get("/api/versions?id=1")[1]["versions"]) == 1
    assert desktop_stored.post("/api/category", {"id": 1, "category": "coding", "uncensored": True})[0] == 200
    [m] = desktop_stored.get("/api/local/vault")[1]["models"]
    assert (m["category"], m["uncensored"]) == ("coding", True)


def test_theme_bootstrap_is_external_and_runs_before_stylesheets():
    import mv_setup
    root = ROOT.parent
    assert mv_web.FILES["/theme.js"] == ("theme.js", "text/javascript")
    assert mv_web.LOCAL_FILES["/theme.js"] == ("local-web", "theme.js", "text/javascript")
    assert mv_setup.FILES["/theme.js"] is mv_web.FILES["/theme.js"]
    cases = [
        (root / "web" / "index.html", "theme", "/app.css"),
        (root / "local-web" / "index.html", "mv.theme", "/styles/tokens.css"),
        (root / "setup-page" / "setup.html", "theme", "/app.css"),
        (root / "setup-page" / "github.html", "theme", "/app.css"),
        (root / "public-site" / "index.html", "site.theme", "/site.css"),
    ]
    scripts = {"theme": root / "web" / "theme.js",
               "mv.theme": root / "local-web" / "theme.js",
               "site.theme": root / "public-site" / "theme.js"}
    for page_path, key, css_href in cases:
        html = page_path.read_text("utf-8")
        head = html.split("</head>")[0].lower()
        script_at = head.index('<script src="/theme.js"></script>')
        css_at = head.index(f'<link rel="stylesheet" href="{css_href}">')
        assert script_at < css_at, page_path
        assert "<style" not in head and " style=" not in html.lower(), page_path
        assert "unsafe-inline" not in html, page_path
    for key, key_file in scripts.items():
        text = key_file.read_text("utf-8")
        assert f'localStorage.getItem("{key}")' in text, key_file
        assert "data-theme" in text and "innerHTML" not in text and "eval(" not in text, key_file
