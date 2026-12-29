"""Connects Telegram from a page on this computer, so nobody has to use the terminal for it.

What is typed goes from the page to this program on 127.0.0.1, and from here to Telegram.
It never passes through the website, and the answers sent back to the page contain none of it.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import threading
import time
import webbrowser

from telethon import errors, utils

import modelvault as mv
import mv_connect
import mv_web
from mv_web import Refused, need

PORT = 8392
IDLE_SECONDS = 30 * 60           # finding the api_hash takes some people a while
FINISHED_SECONDS = 60
PAGE = "../setup-page"           # not in web/, so login boxes can't end up on the public website
FILES = {"/": (f"{PAGE}/setup.html", "text/html"), "/setup.js": (f"{PAGE}/setup.js", "text/javascript"),
         "/app.css": mv_web.FILES["/app.css"], "/icon.svg": mv_web.FILES["/icon.svg"],
         "/theme.js": mv_web.FILES["/theme.js"]}
REFUSED = {
    errors.ApiIdInvalidError: "Telegram doesn't know that api_id and api_hash. Copy both again.",
    errors.PhoneNumberInvalidError: "Telegram doesn't know that phone number. Start with the country code, like +91.",
    errors.PhoneNumberUnoccupiedError: "There is no Telegram account with that phone number.",
    errors.PhoneCodeInvalidError: "That code isn't right. Use the newest code from Telegram.",
    errors.PhoneCodeExpiredError: "That code has expired. Ask for a new one below.",
    errors.PasswordHashInvalidError: "That password isn't right.",
}


def typed(body: dict, name: str) -> str:
    """An answer without the invisible characters and spaces that come along when pasting."""
    text = body.get(name)
    return re.sub(r"[\x00-\x20\u00a0\u200b-\u200f\u2060\ufeff]", "", text) if isinstance(text, str) else ""


class Setup:
    """The steps of one login: known or login, code, password if there is one, channel, done."""

    def __init__(self):
        self.step, self.app, self.client, self.looked = "login", mv.saved_app(), None, False
        self.phone = self.name = self.title = ""
        self.bot, self.channels = False, {}
        self.busy = threading.Lock()
        self.loop = asyncio.new_event_loop()      # Telethon needs the same one for the whole login
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, work, *args) -> dict:
        if not self.busy.acquire(timeout=30):
            raise Refused(409, "The last step is still running. Try again in a moment.")
        try:
            asyncio.run_coroutine_threadsafe(work(*args), self.loop).result()
            return self.view()
        except errors.FloodWaitError as e:
            wait = f"{math.ceil(e.seconds / 60)} minutes" if e.seconds < 5400 else f"{math.ceil(e.seconds / 3600)} hours"
            raise mv.VaultError(f"Telegram asks you to wait {wait} before trying again.")
        except errors.RPCError as e:
            if isinstance(e, errors.PhoneCodeExpiredError):
                self.step = "login"
            raise mv.VaultError(REFUSED.get(type(e), f"Telegram refused that: {e}"))
        except (ConnectionError, TimeoutError):
            raise mv.VaultError("Couldn't reach Telegram. Check your internet connection, then try again.")
        finally:
            self.busy.release()

    @property
    def finished(self) -> bool:
        return self.step == "done"

    def view(self) -> dict:
        return {"step": self.step, "saved": self.app is not None, "name": self.name, "bot": self.bot,
                "channels": [{"id": str(i), "title": title} for i, title in self.channels.items()],
                "title": self.title, "site": mv_connect.settings()["site"]}

    def at(self, *steps: str) -> None:
        if self.step not in steps:
            raise Refused(409, "That step isn't next. Reload the page.")

    async def leave(self) -> None:
        if self.client:
            await self.client.disconnect()
            self.client = None

    async def state(self) -> None:
        if not self.app or self.looked:
            return
        if found := await mv.earlier_login(self.app):
            self.client, me = found
            self.name, self.bot = mv.account_name(me), bool(me.bot)
            if self.bot:             # Telegram doesn't let bots list channels, so this page can't use one
                await self.leave()
            else:
                self.step = "known"
        self.looked = True

    async def use(self, _body: dict) -> None:
        self.at("known")
        await self.find_channels()

    async def login(self, body: dict) -> None:
        self.at("known", "login", "code", "password")
        api_id, api_hash, phone = typed(body, "api_id"), typed(body, "api_hash"), typed(body, "phone")
        app = self.app
        if api_id or api_hash or not app:
            need(re.fullmatch(r"[0-9]{1,12}", api_id), "The api_id is a number.")
            need(re.fullmatch(r"[0-9a-fA-F]{32}", api_hash), "The api_hash has 32 letters and numbers.")
            app = {"api_id": int(api_id), "api_hash": api_hash}
        phone = re.sub(r"[()\-.]", "", phone)
        need(re.fullmatch(r"\+?[0-9]{7,15}", phone), "Type the phone number with its country code, like +91 and then the number.")
        await self.leave()
        self.step, self.looked = "login", True
        client = mv.fresh_client(app)
        try:
            await client.connect()
            await client.send_code_request(phone)
        except BaseException:
            await client.disconnect()
            raise
        self.client, self.app, self.phone, self.step = client, app, phone, "code"

    async def code(self, body: dict) -> None:
        self.at("code")
        code = re.sub(r"\D", "", typed(body, "code"))
        need(code, "Type the code from Telegram.")
        try:
            await self.client.sign_in(self.phone, code)
        except errors.SessionPasswordNeededError:
            self.step = "password"
            return
        await self.logged_in()

    async def password(self, body: dict) -> None:
        self.at("password")
        password = body.get("password")
        need(isinstance(password, str) and password, "Type the password.")
        await self.client.sign_in(password=password)
        await self.logged_in()

    async def logged_in(self) -> None:
        mv.save_config(self.app)     # so a later problem doesn't cost another login
        self.name, self.bot = mv.account_name(await self.client.get_me()), False
        await self.find_channels()

    async def find_channels(self) -> None:
        self.step = "channel"
        self.channels = {utils.get_peer_id(c): mv.shown(c.title) async for c in mv.existing_channels(self.client)}

    async def look(self, _body: dict) -> None:
        self.at("channel")
        await self.find_channels()

    async def channel(self, body: dict) -> None:
        self.at("channel")
        chosen = {str(i): i for i in self.channels}.get(str(body.get("id")))
        need(chosen is not None, "Choose one of the listed channels.")
        await self.finish(chosen, self.channels[chosen])

    async def create(self, _body: dict) -> None:
        self.at("channel")
        number, title = await mv.create_channel(self.client)
        self.channels[number] = mv.shown(title)      # so a problem below doesn't lead to a second one
        await self.finish(number, self.channels[number])

    async def finish(self, number: int, title: str) -> None:
        await mv.use_channel(self.client, self.app, number)
        self.title, self.step = title, "done"
        await self.leave()

    def close(self) -> None:
        asyncio.run_coroutine_threadsafe(self.leave(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)


class SetupHandler(mv_web.Handler):
    files = FILES
    steps = ("use", "login", "code", "password", "look", "channel", "create")
    expired = "This page is from an earlier session. Open the ModelVault setup again."

    @property
    def gets(self) -> dict:
        setup = self.server.setup
        return {"/api/state": lambda _query: setup.run(setup.state)}

    def check_token(self) -> None:
        super().check_token()
        self.server.last_used = time.monotonic()

    def act(self, body: dict) -> dict:
        step = self.path.removeprefix("/api/")
        if step not in self.steps:
            raise Refused(404, "Nothing here.")
        return self.server.setup.run(getattr(self.server.setup, step), body)


class SetupServer(mv_web.Server):
    def __init__(self, port: int, handler=SetupHandler, setup=None):
        super().__init__(port, handler)
        self.setup, self.last_used, self.closing = setup or Setup(), time.monotonic(), False

    def service_actions(self) -> None:
        limit = FINISHED_SECONDS if self.setup.finished else IDLE_SECONDS
        if not self.closing and time.monotonic() - self.last_used >= limit:
            self.closing = True      # shutdown() waits for this loop, so it can't be called from it
            threading.Thread(target=self.shutdown, daemon=True).start()


# ---------------------------------------------------------------- starting it

def address(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/#token={server.token}"


def note(port: int):
    return mv.HOME / f"setup-page-{port}.json"


def remember(server) -> None:
    """So that opening the setup twice shows the same page instead of starting a second login."""
    port = server.server_address[1]
    note(port).write_text(json.dumps({"port": port, "address": address(server)}), "utf-8")


def already_open(port: int) -> str | None:
    try:
        saved = json.loads(note(port).read_text("utf-8"))
        return saved["address"] if saved["port"] == port else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def show(page: str) -> None:
    if webbrowser.open(page):
        print("The setup page is open in your browser.", flush=True)
    else:
        print(f"Open this in your browser:\n  {page}", flush=True)


def cmd_setup_page(_args) -> None:
    serve_page(PORT, SetupServer)


def serve_page(port: int, make_server) -> None:
    """Show a setup page until it is finished or nobody has used it for a while."""
    try:
        server = make_server(port)
    except OSError:
        if page := already_open(port):
            show(page)
            return
        problem = f"Port {port} is already in use by another program, so the setup page can't open."
        if sys.stdout is None:       # started from the Start menu, where there is no window to print in
            mv_connect.tell_owner(problem)
        raise mv.VaultError(problem)
    remember(server)
    try:
        show(address(server))
        server.serve_forever()
    finally:
        note(server.server_address[1]).unlink(missing_ok=True)
        server.setup.close()
        server.server_close()
