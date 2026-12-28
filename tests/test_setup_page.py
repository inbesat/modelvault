import http.client
import json
import re
import threading
from pathlib import Path

import pytest
from telethon import errors

import modelvault as mv
import mv_connect
import mv_setup
import mv_web
from fake_login import API_HASH, API_ID, CODE, PASSWORD, PHONE, Account, FakeLogin, channel

LOGIN = {"api_id": API_ID, "api_hash": API_HASH, "phone": PHONE}


@pytest.fixture
def account(vault, monkeypatch):
    mv.CONFIG.unlink()
    monkeypatch.setattr(FakeLogin, "account", Account())
    monkeypatch.setattr(mv, "TelegramClient", FakeLogin)
    return FakeLogin.account


@pytest.fixture
def page(account):
    """Sends one request to a running setup page and returns (status, answer)."""
    server = mv_setup.SetupServer(0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    port = server.server_address[1]

    def send(path, body=None, token=server.token, raw=False, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        headers = {"X-ModelVault-Token": token, **{k.replace("_", "-"): v for k, v in headers.items()}}
        if body is not None:
            headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json", **headers}
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        reply = c.getresponse()
        data = reply.read()
        c.close()
        return reply.status, data.decode() if raw else json.loads(data)

    def do(step, **body):
        return send(f"/api/{step}", body)
    do.send, do.server = send, server
    yield do
    server.shutdown()
    server.server_close()


def test_the_whole_setup(page, account):
    assert page.send("/api/state") == (200, {"step": "login", "saved": False, "name": "", "channels": [],
                                             "title": "", "site": None, "bot": False})
    assert page("login", **LOGIN)[1]["step"] == "code"
    status, now = page("code", code=CODE)
    assert (status, now["step"], now["name"]) == (200, "channel", "@owner")
    assert now["channels"] == [{"id": "-1000000000009", "title": "ModelVault"}]
    assert account.posted == [] and "channel" not in mv.read_config()      # nothing is chosen for the owner
    status, now = page("channel", id="-1000000000009")
    assert (status, now["step"], now["title"]) == (200, "done", "ModelVault")
    assert account.posted == [(-1000000000009, mv.CONNECTED)]
    assert mv.load_config() == {"api_id": 12345, "api_hash": API_HASH, "channel": -1000000000009}
    assert "create" not in account.calls


def test_nothing_secret_is_ever_sent_back(page, account, capsys):
    account.password = PASSWORD
    answers = [page("login", **LOGIN), page("code", code=CODE), page("password", password="wrong"),
               page("password", password=PASSWORD), page("channel", id="-1000000000009"), page.send("/api/state")]
    assert answers[-1][1]["step"] == "done"
    everything = json.dumps(answers) + "".join(capsys.readouterr())
    assert not any(secret in everything for secret in (API_HASH, CODE, PASSWORD, PHONE, "wrong\""))


def test_a_second_password_is_asked_for(page, account):
    account.password = PASSWORD
    page("login", **LOGIN)
    assert page("code", code=CODE)[1]["step"] == "password"
    status, now = page("password", password="nope")
    assert status == 400 and "password isn't right" in now["error"]
    assert page.send("/api/state")[1]["step"] == "password"
    assert page("password", password=PASSWORD)[1]["step"] == "channel"


@pytest.mark.parametrize("change, reason", [
    ({"api_id": "my app"}, "api_id is a number"), ({"api_id": ""}, "api_id is a number"),
    ({"api_hash": API_HASH[:20]}, "32 letters and numbers"), ({"api_hash": 5}, "32 letters and numbers"),
    ({"phone": "hello"}, "country code"), ({"phone": ""}, "country code"),
])
def test_wrong_shapes_are_explained_before_asking_telegram(page, account, change, reason):
    status, answer = page("login", **{**LOGIN, **change})
    assert status == 400 and reason in answer["error"]
    assert account.calls == []


def test_spaces_in_pasted_answers_are_fine(page):
    assert page("login", api_id=f" {API_ID}\n", api_hash=f"\u200b{API_HASH} ", phone="+1 (000) 000-0000")[0] == 200
    assert page("code", code=" 24 680 ")[1]["step"] == "channel"


@pytest.mark.parametrize("change, reason", [
    ({"api_hash": "f" * 32}, "Copy both again"), ({"phone": "+19999999999"}, "country code"),
])
def test_what_telegram_refuses_is_explained_and_can_be_corrected(page, change, reason):
    status, answer = page("login", **{**LOGIN, **change})
    assert status == 400 and reason in answer["error"]
    assert page.send("/api/state")[1]["step"] == "login"
    assert not mv.CONFIG.exists()
    assert page("login", **LOGIN)[1]["step"] == "code"


def test_a_wrong_code_can_be_typed_again(page):
    page("login", **LOGIN)
    status, answer = page("code", code="11111")
    assert status == 400 and "code isn't right" in answer["error"]
    assert page("code", code=CODE)[1]["step"] == "channel"


def test_an_expired_code_goes_back_to_ask_for_another(page, account):
    page("login", **LOGIN)
    account.trouble["sign_in"] = errors.PhoneCodeExpiredError(None)
    status, answer = page("code", code=CODE)
    assert status == 400 and "expired" in answer["error"]
    now = page.send("/api/state")[1]
    assert (now["step"], now["saved"]) == ("login", True)
    assert page("login", api_id="", api_hash="", phone=PHONE)[1]["step"] == "code"      # they needn't be typed twice


def test_a_break_telegram_asks_for_is_passed_on(page, account):
    account.trouble["send_code_request"] = errors.FloodWaitError(None, capture=7200)
    status, answer = page("login", **LOGIN)
    assert status == 400 and "wait 2 hours" in answer["error"]


@pytest.mark.parametrize("trouble", [ConnectionError("no route"), TimeoutError()])
def test_no_internet_is_explained(page, account, trouble):
    account.trouble["connect"] = trouble
    status, answer = page("login", **LOGIN)
    assert status == 400 and "internet" in answer["error"]


@pytest.mark.parametrize("step, body", [("code", {"code": CODE}), ("password", {"password": "x"}),
                                        ("channel", {"id": "-1000000000009"}), ("look", {}), ("use", {})])
def test_steps_cannot_be_skipped(page, step, body):
    assert page(step, **body)[0] == 409


def test_only_a_listed_channel_can_be_chosen(page):
    page("login", **LOGIN)
    page("code", code=CODE)
    for wrong in ("-1000000000008", 9, None):      # 8 is "News", which ModelVault never used
        assert page("channel", id=wrong)[0] == 400
    assert "channel" not in mv.read_config()


def test_a_channel_that_is_missing_can_be_looked_for_again(page, account):
    account.chats = [(channel(9, "Our models"), False)]
    page("login", **LOGIN)
    assert page("code", code=CODE)[1]["channels"] == []
    account.chats = [(channel(9, "Our models"), True)]
    assert page("look")[1]["channels"] == [{"id": "-1000000000009", "title": "Our models"}]


def test_a_new_channel_is_only_made_when_asked(page, account):
    account.chats = []
    page("login", **LOGIN)
    page("code", code=CODE)
    assert "create" not in account.calls
    status, now = page("create")
    assert (status, now["step"]) == (200, "done")
    assert mv.load_config()["channel"] == -1000000000077


def test_a_channel_that_cannot_be_posted_in_is_not_saved(page, account):
    page("login", **LOGIN)
    page("code", code=CODE)
    account.trouble["send_message"] = errors.ChatWriteForbiddenError(None)
    status, answer = page("channel", id="-1000000000009")
    assert status == 400 and "Can't post" in answer["error"]
    assert "channel" not in mv.read_config()
    assert page("channel", id="-1000000000009")[0] == 200


def saved_login():
    mv.save_config({"api_id": 12345, "api_hash": API_HASH})
    (mv.HOME / "telegram.session").write_text("logged in", "utf-8")


def test_an_earlier_login_can_be_kept(page, account):
    saved_login()
    page.server.setup.app = mv.saved_app()
    now = page.send("/api/state")[1]
    assert (now["step"], now["name"]) == ("known", "@owner")
    assert page("use")[1]["step"] == "channel"
    assert "sign_in" not in account.calls


def test_an_earlier_login_can_be_replaced(page, account):
    saved_login()
    page.server.setup.app = mv.saved_app()
    page.send("/api/state")
    assert page("login", **LOGIN)[1]["step"] == "code"
    assert not (mv.HOME / "telegram.session").exists()


def test_a_bot_login_is_mentioned_before_it_is_replaced(page, account):
    saved_login()
    account.bot, page.server.setup.app = True, mv.saved_app()
    now = page.send("/api/state")[1]
    assert (now["step"], now["bot"]) == ("login", True)
    assert (mv.HOME / "telegram.session").exists()


def test_a_login_in_use_elsewhere_is_explained(page, monkeypatch):
    def locked(_self):
        raise PermissionError
    (mv.HOME / "telegram.session").write_text("logged in", "utf-8")
    monkeypatch.setattr(Path, "unlink", lambda self, **_kw: locked(self))
    status, answer = page("login", **LOGIN)
    assert status == 400 and "another window" in answer["error"]


@pytest.mark.parametrize("headers, status", [
    ({"token": "x" * 43}, 401), ({"Origin": "https://evil.example"}, 403), ({"Host": "evil.example"}, 403),
    ({"Sec_Fetch_Site": "cross-site"}, 403), ({"Content_Type": "text/plain"}, 415),
])
def test_other_pages_cannot_reach_it(page, account, headers, status):
    token = headers.pop("token", page.server.token)
    assert page.send("/api/login", LOGIN, token=token, **headers)[0] == status
    assert account.calls == []


@pytest.mark.parametrize("path", ["/api/vault", "/api/jobs", "/api/mark", "/api/model?id=1", "/setup.py", "/api/nope"])
def test_it_offers_nothing_but_setup(page, path):
    assert page.send(path)[0] == 404
    assert page.send(path, {"action": "verify", "id": 1})[0] == 404


def test_the_page_files(page):
    for path, part in (("/", "<h1"), ("/setup.js", "X-ModelVault-Token"), ("/app.css", "--ground"), ("/icon.svg", "<svg")):
        status, text = page.send(path, token="", raw=True)
        assert status == 200 and part in text


def test_login_boxes_never_go_on_the_public_website():
    for file in (Path(mv.__file__).parent / "web").iterdir():
        if file.suffix in (".html", ".js"):
            assert not re.search(r'api_hash|type="password"', file.read_text("utf-8")), file.name


def test_it_closes_when_finished_or_forgotten(page, monkeypatch):
    server = page.server
    assert not server.closing
    monkeypatch.setattr(mv_setup, "FINISHED_SECONDS", 0)
    server.service_actions()
    assert not server.closing
    server.setup.step = "done"
    server.service_actions()
    assert server.closing


# ---------------------------------------------------------------- starting it

@pytest.fixture
def opened(monkeypatch):
    pages = []
    monkeypatch.setattr(mv_setup.webbrowser, "open", lambda address: pages.append(address) or True)
    monkeypatch.setattr(mv_setup, "PORT", 0)
    return pages


def test_the_command_opens_the_page_and_keeps_its_key_off_the_screen(account, opened, monkeypatch, capsys):
    monkeypatch.setattr(mv_setup.SetupServer, "serve_forever", lambda self: None)
    assert mv.main(["setup", "--web"]) == 0
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/#token=[\w-]{43}", opened[0])
    assert "token" not in "".join(capsys.readouterr())
    assert not list(mv.HOME.glob("setup-page*.json"))


def test_a_second_start_shows_the_page_that_is_already_open(account, opened, monkeypatch):
    first = mv_setup.SetupServer(0)
    mv_setup.remember(first)
    monkeypatch.setattr(mv_setup, "PORT", first.server_address[1])
    assert mv.main(["setup", "--web"]) == 0
    assert opened == [mv_setup.address(first)]
    first.server_close()


def test_a_port_used_by_something_else_is_explained(account, opened, monkeypatch, capsys):
    other = mv_web.Server(0)
    monkeypatch.setattr(mv_setup, "PORT", other.server_address[1])
    assert mv.main(["setup", "--web"]) == 1
    assert "already in use" in capsys.readouterr().err
    other.server_close()


def test_the_website_cannot_open_setup_once_telegram_is_connected(vault, monkeypatch):
    started = []
    monkeypatch.setattr(mv_web, "start_hidden", lambda *argv: started.append(argv))
    local = object.__new__(mv_web.Handler)
    local.path = "/api/setup"
    assert local.act({}) == {}
    assert started == [("setup", "--web")]

    started.clear()
    mv.SESSION.with_name(mv.SESSION.name + ".session").touch()
    site = object.__new__(mv_connect.SiteHandler)
    site.path = "/api/setup"
    with pytest.raises(mv_web.Refused) as refused:
        site.act({})
    assert refused.value.status == 409
    assert started == []
