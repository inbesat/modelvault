import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from telethon import errors, functions, types

import modelvault as mv

API_ID, API_HASH, TOKEN = "12345", "0123456789abcdef" * 2, "987654:" + "A-b_" * 8 + "xyz"


def channel(**kw):
    return types.Channel(**({"id": 1, "title": "Vault", "photo": None, "date": None, "broadcast": True} | kw))


class SetupClient:
    """Answers the setup flow. The owner posts the code in each of `posts`, in order."""
    posts = [channel()]
    refuse = None
    logged_in = False
    bot = True
    logins = []
    created = []

    def __init__(self, *_args, **_kw):
        self.sent = []

    async def connect(self):
        pass

    async def is_user_authorized(self):
        return self.logged_in

    async def start(self, **kw):
        if self.refuse:
            raise self.refuse
        self.logins.append(sorted(kw))
        type(self).bot = "bot_token" in kw
        mv.HOME.joinpath("telegram.session").write_text("fake", "utf-8")

    async def get_me(self):
        return SimpleNamespace(username="my_bot", first_name="Owner", bot=self.bot)

    async def __call__(self, request):
        assert isinstance(request, functions.channels.CreateChannelRequest)
        assert request.broadcast and not request.megagroup
        self.created.append(request.title)
        return SimpleNamespace(chats=[channel(id=77, title=request.title)])

    def on(self, _event):
        def register(handler):
            async def post():
                for chat in self.posts:
                    async def get_chat(chat=chat):
                        return chat
                    await handler(SimpleNamespace(raw_text="vault-abc123", chat_id=-1001, get_chat=get_chat))
            self.task = asyncio.get_running_loop().create_task(post())
            return handler
        return register

    async def send_message(self, chat, text):
        self.sent.append((chat, text))

    async def disconnect(self):
        pass


@pytest.fixture
def setup(vault, monkeypatch):
    mv.CONFIG.unlink()
    for name, value in {"logins": [], "created": [], "bot": True}.items():
        monkeypatch.setattr(SetupClient, name, value)
    monkeypatch.setattr(mv, "TelegramClient", SetupClient)
    monkeypatch.setattr(mv.secrets, "token_hex", lambda _n: "abc123")
    vault.typed, vault.pasted = [API_ID], [API_HASH, TOKEN]
    monkeypatch.setattr("builtins.input", lambda _p: vault.typed.pop(0))
    monkeypatch.setattr(mv.getpass, "getpass", lambda _p: vault.pasted.pop(0))
    return vault


def test_setup_saves_the_channel_and_never_prints_secrets(setup, capsys):
    assert setup.run("setup") == 0
    assert json.loads(mv.CONFIG.read_text("utf-8"))["channel"] == -1001
    printed = "".join(capsys.readouterr())
    assert "Connected to 'Vault'" in printed
    assert not any(s in printed for s in (API_HASH, TOKEN))


@pytest.mark.parametrize("wrong, reason", [
    (channel(username="open"), "public"),
    (channel(broadcast=False, megagroup=True), "not a channel"),
    (types.Chat(id=5, title="Friends", photo=None, participants_count=2, date=None, version=1), "not a channel"),
    (types.User(id=5, first_name="Me"), "not a channel"),
])
def test_a_code_posted_in_the_wrong_place_is_explained_and_waiting_goes_on(setup, monkeypatch, capsys, wrong, reason):
    monkeypatch.setattr(SetupClient, "posts", [wrong, channel()])
    assert setup.run("setup") == 0
    printed = capsys.readouterr().out
    assert reason in printed and "Connected to 'Vault'" in printed


def test_wrong_places_are_never_saved(setup, monkeypatch, capsys):
    async def gives_up(future, _seconds):
        for _ in range(5):
            await asyncio.sleep(0)
        assert not future.done()
        raise asyncio.TimeoutError
    monkeypatch.setattr(SetupClient, "posts", [channel(username="open")])
    monkeypatch.setattr(mv.asyncio, "wait_for", gives_up)
    assert setup.run("setup") == 1
    assert "channel" not in json.loads(mv.CONFIG.read_text("utf-8"))
    assert setup.run("selftest") == 1
    assert "modelvault.py setup" in capsys.readouterr().err


def test_a_finished_login_is_reused_instead_of_asking_again(setup, monkeypatch):
    mv.CONFIG.write_text(json.dumps({"api_id": 12345, "api_hash": API_HASH}), "utf-8")
    (mv.HOME / "telegram.session").write_text("fake", "utf-8")
    monkeypatch.setattr(SetupClient, "logged_in", True)
    setup.typed, setup.pasted = [""], []
    assert setup.run("setup") == 0
    assert SetupClient.logins == []
    assert json.loads(mv.CONFIG.read_text("utf-8"))["channel"] == -1001


def test_an_existing_login_can_be_changed(setup, monkeypatch):
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "old"}), "utf-8")
    (mv.HOME / "telegram.session").write_text("old login", "utf-8")
    monkeypatch.setattr(SetupClient, "logged_in", True)
    setup.typed = ["n", API_ID]
    assert setup.run("setup") == 0
    assert SetupClient.logins == [["bot_token"]]


def test_a_personal_account_can_have_the_channel_made_for_it(setup):
    setup.typed, setup.pasted = [API_ID, "yes", ""], [API_HASH, ""]
    assert setup.run("setup") == 0
    assert SetupClient.created == ["ModelVault"]
    assert json.loads(mv.CONFIG.read_text("utf-8"))["channel"] == -1000000000077


def test_no_channel_is_made_without_agreement(setup):
    setup.typed, setup.pasted = [API_ID, "yes", "n"], [API_HASH, ""]
    assert setup.run("setup") == 0
    assert SetupClient.created == []


def test_setup_explains_a_refused_login(setup, monkeypatch, capsys):
    monkeypatch.setattr(SetupClient, "refuse", errors.AccessTokenInvalidError(None))
    assert setup.run("setup") == 1
    assert "Telegram refused the login" in capsys.readouterr().err
    assert not mv.CONFIG.exists()


def test_commands_before_setup_say_what_to_do(vault, capsys):
    mv.CONFIG.unlink()
    assert vault.run("selftest") == 1
    assert "modelvault.py setup" in capsys.readouterr().err


@pytest.mark.parametrize("problem, message", [("locked", "another window"), ("expired", "Run setup again")])
def test_connect_explains_problems(tmp_path, monkeypatch, problem, message):
    class Client(SetupClient):
        async def connect(self):
            if problem == "locked":
                raise sqlite3.OperationalError("database is locked")

        async def is_user_authorized(self):
            return False
    monkeypatch.setattr(mv, "TelegramClient", Client)
    with pytest.raises(mv.VaultError, match=message):
        asyncio.run(mv.connect({"api_id": 1, "api_hash": "x"}))


def test_a_failed_paste_is_noticed_and_asked_again(setup, capsys):
    setup.typed = ["", "my app", API_ID]
    setup.pasted = ["", "\x16", API_HASH[:20], API_HASH, "not a token", TOKEN]
    assert setup.run("setup") == 0
    assert json.loads(mv.CONFIG.read_text("utf-8"))["api_hash"] == API_HASH
    printed = "".join(capsys.readouterr())
    assert "got 0 characters" in printed and "got 20 characters" in printed
    assert API_HASH[:20] not in printed and "not a token" not in printed


def test_invisible_paste_characters_are_ignored(setup):
    setup.pasted = [f"\x1b[200~{API_HASH}\x1b[201~", f" {TOKEN}\x16"]
    assert setup.run("setup") == 0
    assert json.loads(mv.CONFIG.read_text("utf-8"))["api_hash"] == API_HASH


def test_an_empty_token_never_switches_to_the_personal_account_by_accident(setup):
    setup.typed, setup.pasted = [API_ID, ""], [API_HASH, "", TOKEN]
    assert setup.run("setup") == 0
    assert SetupClient.logins == [["bot_token"]]


def test_the_personal_account_is_used_when_confirmed(setup):
    setup.typed, setup.pasted = [API_ID, "yes", "n"], [API_HASH, ""]
    assert setup.run("setup") == 0
    assert SetupClient.logins == [["phone"]]
