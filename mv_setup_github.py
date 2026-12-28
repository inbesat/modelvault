"""The page on this computer where the owner names the public GitHub repo and pastes its key.

The key goes from the page to this program on 127.0.0.1, and from here only to GitHub.
"""
from __future__ import annotations

import asyncio
import re
import threading

import modelvault as mv
import mv_publish
import mv_setup
from mv_web import Refused, need

PORT = 8393
FILES = {**mv_setup.FILES, "/": (f"{mv_setup.PAGE}/github.html", "text/html"),
         "/github.js": (f"{mv_setup.PAGE}/github.js", "text/javascript")}
del FILES["/setup.js"]


def repo_name(text: str) -> str:
    """owner/name from what was typed, which is usually the address of the repo."""
    name = re.sub(r"^(https?://)?(www\.)?github\.com/", "", text.strip(), flags=re.IGNORECASE).removesuffix("/").removesuffix(".git")
    need(mv_publish.REPO_NAME.fullmatch(name) and name.split("/")[1] not in (".", ".."),
         "Paste the address of the repo, like https://github.com/name/models")
    return name


class GitHubSetup:
    finished = False             # the owner may come back to it with a new key, so only idling closes it

    def __init__(self):
        self.busy, self.expires = threading.Lock(), None

    @property
    def step(self) -> str:
        return "done" if mv_publish.settings_file().exists() else "key"

    def run(self, work, *args) -> dict:
        if not self.busy.acquire(timeout=30):
            raise Refused(409, "The last step is still running. Try again in a moment.")
        try:
            work(*args)
            return self.view()
        finally:
            self.busy.release()

    def view(self) -> dict:
        try:
            repo = mv_publish.load_settings()["repo"]
        except mv.VaultError:
            repo = None
        return {"step": self.step, "repo": repo, "expires": self.expires}

    def state(self) -> None:
        pass

    def save(self, body: dict) -> None:
        typed = body.get("repo")
        repo, key = repo_name(typed if isinstance(typed, str) else ""), mv_setup.typed(body, "key")
        if not key and self.step == "done":
            key = mv_publish.load_settings()["key"]
        need(not re.match(r"gh[a-z]_", key), "That key opens your whole account. Make a fine-grained one, "
             "which starts with github_pat_ and only opens one repo.")
        need(mv_publish.KEY_SHAPE.fullmatch(key), "Paste the whole key. It starts with github_pat_")

        async def check():
            async with mv_publish.GitHub({"repo": repo, "key": key}) as github:
                found = await github.check_repo()
                await github.check_writing()
                return found
        found = asyncio.run(check())
        mv_publish.save_settings(found["repo"], key)
        self.expires = (found["expires"] or "")[:10] or None

    def remove(self, _body: dict) -> None:
        mv_publish.settings_file().unlink(missing_ok=True)
        self.expires = None

    def close(self) -> None:
        pass


class GitHubHandler(mv_setup.SetupHandler):
    files, steps = FILES, ("save", "remove")


def make_server(port: int) -> mv_setup.SetupServer:
    return mv_setup.SetupServer(port, GitHubHandler, GitHubSetup())


def cmd_github_page(_args) -> None:
    mv_setup.serve_page(PORT, make_server)
