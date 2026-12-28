"""The page where the owner pastes the GitHub key for publishing."""
import http.client
import json
import re
import threading

import pytest

import mv_publish
import mv_setup
import mv_setup_github
from fake_github import KEY, REPO


@pytest.fixture
def page(vault):
    server = mv_setup_github.make_server(0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    port = server.server_address[1]

    def send(path, body=None, token=server.token, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        headers = {"X-ModelVault-Token": token, **headers}
        if body is not None:
            headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json", **headers}
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        reply = c.getresponse()
        data = reply.read().decode()
        c.close()
        return reply.status, json.loads(data) if path.startswith("/api/") else data
    send.vault = vault
    yield send
    server.shutdown()
    server.server_close()


def test_saving_the_repo_and_key(page):
    assert page("/api/state")[1] == {"step": "key", "repo": None, "expires": None}
    status, now = page("/api/save", {"repo": f" https://github.com/{REPO}/ ", "key": f"\u200b{KEY} "})
    assert (status, now) == (200, {"step": "done", "repo": REPO, "expires": "2027-03-28"})
    assert mv_publish.load_settings() == {"repo": REPO, "key": KEY}
    assert page.vault.github.files == {} and page.vault.github.releases == {}      # checking the key made nothing


def test_the_key_is_never_sent_back(page, capsys):
    answers = [page("/api/save", {"repo": REPO, "key": KEY}), page("/api/state"),
               page("/api/save", {"repo": "someone/missing", "key": KEY})]
    assert KEY not in json.dumps(answers) + "".join(capsys.readouterr())


@pytest.mark.parametrize("repo", ["", "models", "https://gitlab.com/a/b", "a/b/c/d", "https://github.com/a", "a/../b", "a/b?x=1"])
def test_only_a_github_repo_is_accepted(page, repo):
    assert page("/api/save", {"repo": repo, "key": KEY})[0] == 400


def test_a_key_that_opens_the_whole_account_is_refused(page):
    status, answer = page("/api/save", {"repo": REPO, "key": "ghp_" + "a" * 36})
    assert status == 400 and "whole account" in answer["error"]


@pytest.mark.parametrize("change, words", [({"key": "another"}, "expired"), ({"private": True}, "private"),
                                           ({"can_write": False}, "read and write"), ({"offline": True}, "reach GitHub")])
def test_a_key_that_wont_work_isnt_saved(page, change, words):
    for name, value in change.items():
        setattr(page.vault.github, name, value)
    status, answer = page("/api/save", {"repo": REPO, "key": KEY})
    assert status == 400 and words in answer["error"]
    assert not mv_publish.settings_file().exists()


def test_the_key_can_be_kept_or_removed(page):
    page("/api/save", {"repo": REPO, "key": KEY})
    assert page("/api/state")[1]["step"] == "done"
    assert page("/api/save", {"repo": REPO, "key": ""})[0] == 200          # empty keeps the saved one
    assert page("/api/remove", {})[1]["step"] == "key"
    assert not mv_publish.settings_file().exists()
    assert page("/api/save", {"repo": REPO, "key": ""})[0] == 400


def test_other_websites_cant_use_it(page):
    assert page("/api/save", {"repo": REPO, "key": KEY}, token="wrong")[0] == 401
    assert page("/api/save", {"repo": REPO, "key": KEY}, Origin="https://evil.example")[0] == 403
    assert page("/api/login", {})[0] == 404


def test_the_page_itself(page):
    status, text = page("/")
    assert status == 200 and 'type="password" id="key"' in text
    assert "github.com/settings/personal-access-tokens/new" in page("/github.js")[1] + text


def test_boxes_for_the_key_are_never_on_the_public_website():
    web = mv_publish.mv.Path(mv_setup.__file__).parent / "web"
    for name in ("index.html", "app.js", "search.js"):
        assert not re.search(r'type="password"|github_pat', (web / name).read_text("utf-8")), name


def test_the_command_opens_the_page(vault, monkeypatch):
    opened = []
    monkeypatch.setattr(mv_setup, "serve_page", lambda port, make: opened.append((port, make)))
    assert vault.run("setup", "--github") == 0
    assert opened == [(mv_setup_github.PORT, mv_setup_github.make_server)] and mv_setup_github.PORT != mv_setup.PORT
