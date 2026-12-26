"""ModelVault's real command line on top of the fakes, in its own process.

The web page starts commands as separate processes, so its tests need one that can't
reach the real services. The fake channel is kept in a file between runs.
"""
import asyncio
import functools
import os
import pickle
import random
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

import modelvault as mv
from fakes import FakeHub, FakeTelegram, yield_to_loop

STORE = mv.HOME / "fake-channel.bin"
MB = 1_000_000


@functools.cache
def weights(seed: int, size: int) -> bytes:
    return random.Random(seed).randbytes(size)


def make_hub() -> FakeHub:
    hub = FakeHub()
    card = ("---\nlicense: apache-2.0\n---\n# Tiny\nThis model was created with abliteration.\n"
            "<script>alert('from a model card')</script>\n")
    hub.add("owner/tiny-abliterated", {
        "config.json": b'{"a": 1}', "README.md": card.encode(),
        "tiny-Q4_K_M.gguf": weights(1, 8 * MB),
        "tiny-Q8_0.gguf": weights(2, 12 * MB)},
        tags=["abliterated", "license:apache-2.0"], downloads=5)
    hub.add("owner/plain-uncensored-abliterated-long-name-to-test-how-the-page-wraps", {
        "README.md": b"An uncensored model.", "model.safetensors": weights(3, 3 * MB)},
        tags=["license:mit"], downloads=2)
    return hub


def install() -> None:
    """Point ModelVault at the fakes for the rest of this process."""
    hub, tg = make_hub(), FakeTelegram()
    if STORE.exists():
        tg.messages = pickle.loads(STORE.read_bytes())
    pause = float(os.environ.get("FAKE_PAUSE", 0))

    class Client(type(tg.client())):
        async def __call__(self, request):
            await real_sleep(pause)
            return await super().__call__(request)

        async def disconnect(self):
            STORE.write_bytes(pickle.dumps(tg.messages))

    async def connect(_cfg):
        return Client(tg)
    real_sleep, real_client = asyncio.sleep, mv.httpx.AsyncClient
    mv.PART_SIZE = 3 * mv.BLOCK
    mv.connect, mv.HfApi, mv.get_token = connect, lambda: hub, lambda: None
    mv.httpx.AsyncClient = lambda **kw: real_client(transport=mv.httpx.MockTransport(hub.handle), **kw)
    asyncio.sleep = lambda _s: yield_to_loop(0)


if __name__ == "__main__":
    install()
    if "FAKE_SITE_PORT" in os.environ:
        import mv_connect
        import mv_web
        mv_connect.PORT = int(os.environ["FAKE_SITE_PORT"])
        mv_connect.SCRIPT = mv_web.SCRIPT = Path(__file__)
    mv.stop_on_break()
    sys.exit(mv.main())
