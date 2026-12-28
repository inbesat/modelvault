import asyncio
import json
import random
import socket
from types import SimpleNamespace

import isolated

isolated.new_home("tests")      # before modelvault is loaded

import pytest

import modelvault as mv
from fake_github import FakeGitHub
from fakes import FakeHub, FakeTelegram, yield_to_loop

CHANNEL = -1001


def blob(size, seed=1):
    return random.Random(seed).randbytes(size)


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    real = socket.getaddrinfo

    def local_only(host, *args, **kw):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"a test tried to reach {host}")
        return real(host, *args, **kw)
    monkeypatch.setattr(socket, "getaddrinfo", local_only)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """A connected vault with small parts, a fake channel and a fake hub."""
    home, tg, hub, github = tmp_path / "home", FakeTelegram(), FakeHub(), FakeGitHub()
    home.mkdir()
    isolated.check(home)
    monkeypatch.setattr(mv, "HOME", home)
    monkeypatch.setattr(mv, "CONFIG", home / "config.json")
    monkeypatch.setattr(mv, "DB_FILE", home / "vault.db")
    monkeypatch.setattr(mv, "SESSION", home / "telegram")
    monkeypatch.setattr(mv, "PART_SIZE", 3 * mv.BLOCK)
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": CHANNEL}), "utf-8")

    real_open = mv.open_db

    def open_db():
        db = real_open()
        db.execute("PRAGMA synchronous = OFF")     # throwaway databases needn't survive a power cut
        return db
    monkeypatch.setattr(mv, "open_db", open_db)

    async def connect(_cfg):
        return tg.client()
    monkeypatch.setattr(mv, "connect", connect)
    monkeypatch.setattr(mv, "HfApi", lambda: hub)
    monkeypatch.setattr(mv, "get_token", lambda: None)
    real_client = mv.httpx.AsyncClient

    def internet(request):
        return (github if request.url.host.endswith("github.com") else hub).handle(request)
    monkeypatch.setattr(mv.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=mv.httpx.MockTransport(internet), **kw))
    monkeypatch.setattr(asyncio, "sleep", lambda _s: yield_to_loop(0))

    def run(*argv):
        return mv.main([str(a) for a in argv])
    return SimpleNamespace(home=home, tg=tg, hub=hub, github=github, run=run, tmp=tmp_path)


@pytest.fixture
def model(vault):
    """owner/tiny: a 4-part weight file plus small files. Not archived yet."""
    vault.files = {"config.json": b'{"a": 1}', "README.md": b"# tiny\n", "empty.txt": b"",
                   "tiny-Q4_K_M.gguf": blob(10 * mv.BLOCK + 12345)}
    vault.hub.add("owner/tiny", vault.files)
    return vault


@pytest.fixture
def archived(model):
    assert model.run("owner/tiny", "--yes") == 0
    return model
