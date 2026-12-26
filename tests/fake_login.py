"""A made-up Telegram account to log in to. The right answers are the constants here."""
from types import SimpleNamespace

from telethon import errors, types

import modelvault as mv

API_ID, API_HASH, PHONE = "12345", "0123456789abcdef" * 2, "+10000000000"
CODE, PASSWORD = "24680", "open sesame"


def channel(number, title, **kw):
    return types.Channel(**{"id": number, "title": title, "photo": None, "date": None, "broadcast": True,
                            "creator": True, **kw})


class Account:
    """What Telegram knows. Tests change it."""

    def __init__(self):
        self.password = None
        self.bot = False
        self.chats = [(channel(8, "News"), False), (channel(9, "ModelVault"), True)]
        self.trouble = {}        # method name: the error it raises, once
        self.calls, self.posted = [], []


class FakeLogin:
    account = Account()

    def __init__(self, session, api_id, api_hash, **_kw):
        self.file, self.app = mv.Path(f"{session}.session"), (api_id, api_hash)
        self.connected = False

    def note(self, name):
        self.account.calls.append(name)
        if problem := self.account.trouble.pop(name, None):
            raise problem

    async def connect(self):
        self.note("connect")
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def is_user_authorized(self):
        return self.file.exists() and self.file.read_text("utf-8") == "logged in"

    async def send_code_request(self, phone):
        self.note("send_code_request")
        if self.app != (int(API_ID), API_HASH):
            raise errors.ApiIdInvalidError(None)
        if phone != PHONE:
            raise errors.PhoneNumberInvalidError(None)

    async def sign_in(self, phone=None, code=None, *, password=None):
        self.note("sign_in")
        if password is not None:
            if password != self.account.password:
                raise errors.PasswordHashInvalidError(None)
        elif code != CODE:
            raise errors.PhoneCodeInvalidError(None)
        elif self.account.password:
            raise errors.SessionPasswordNeededError(None)
        self.file.write_text("logged in", "utf-8")

    async def get_me(self):
        return SimpleNamespace(username="owner", first_name="Owner", bot=self.account.bot)

    async def iter_dialogs(self):
        for chat, _ in self.account.chats:
            yield SimpleNamespace(entity=chat)

    async def get_messages(self, chat, limit, search):
        return [m for c, used in self.account.chats if c is chat and used for m in ("found",)][:limit]

    async def __call__(self, request):
        self.note("create")
        new = channel(77, request.title)
        self.account.chats.append((new, False))
        return SimpleNamespace(chats=[new])

    async def send_message(self, chat, text):
        self.note("send_message")
        self.account.posted.append((chat, text))
