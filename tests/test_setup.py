import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from telethon import errors, types

import modelvault as mv

API_ID, API_HASH, TOKEN = "12345", "0123456789abcdef" * 2, "987654:" + "A-b_" * 8 + "xyz"


class SetupClient:
    """Answers the setup flow: the owner posts the code in `chat`."""
    chat = types.Channel(id=1, title="Vault", photo=None, date=None, broadcast=True)
    refuse = None

    def __init__(self, *_args, **_kw):
        self.sent = []

    async def start(self, **_kw):
        if self.refuse:
            raise self.refuse

    async def get_me(self):
        return SimpleNamespace(username="my_bot")

    def on(self, _event):
        def register(handler):
            async def chat():
                return self.chat
            event = SimpleNamespace(raw_text="vault-abc123", chat_id=-1001, get_chat=chat)
            asyncio.get_running_loop().create_task(handler(event))
            return handler
        return register

    async def send_message(self, chat, text):
        self.sent.append((chat, text))

    async def disconnect(self):
        pass


@pytest.fixture
def setup(vault, monkeypatch):
    mv.CONFIG.unlink()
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


@pytest.mark.parametrize("chat, reason", [
    (types.Channel(id=1, title="V", photo=None, date=None, broadcast=True, username="open"), "public"),
    (types.Channel(id=1, title="V", photo=None, date=None, megagroup=True), "group"),
])
def test_setup_refuses_public_channels_and_groups(setup, monkeypatch, capsys, chat, reason):
    monkeypatch.setattr(SetupClient, "chat", chat)
    assert setup.run("setup") == 1
    assert reason in capsys.readouterr().err
    assert not mv.CONFIG.exists()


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


def test_an_empty_token_never_switches_to_the_personal_account_by_accident(setup, monkeypatch):
    logins = []

    async def start(self, **kw):
        logins.append(sorted(kw))
    monkeypatch.setattr(SetupClient, "start", start)
    setup.typed, setup.pasted = [API_ID, ""], [API_HASH, "", TOKEN]
    assert setup.run("setup") == 0
    assert logins == [["bot_token"]]


def test_the_personal_account_is_used_when_confirmed(setup, monkeypatch):
    logins = []

    async def start(self, **kw):
        logins.append(sorted(kw))
    monkeypatch.setattr(SetupClient, "start", start)
    setup.typed, setup.pasted = [API_ID, "yes"], [API_HASH, ""]
    assert setup.run("setup") == 0
    assert logins == [["phone"]]
