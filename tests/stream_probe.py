"""Archives and verifies a large made-up model in its own process, and prints what it cost.

Run by test_limits.py. The content is generated on the fly, so the only memory
and disk use measured is ModelVault's own (plus Python and its libraries).
"""
import hashlib
import json
import sys
from pathlib import Path

import psutil

import modelvault as mv
from fakes import FakeHub, FakeTelegram

SIZE, PART = int(sys.argv[1]) * 1_000_000, 200 * mv.BLOCK


def main():
    source = mv.dummy_source(7)
    whole = hashlib.sha256()

    async def digest():
        async for data in source(0, SIZE):
            whole.update(data)
    mv.asyncio.run(digest())

    tg, hub = FakeTelegram(), FakeHub()

    async def replay(message, offset):
        part = int(message.caption.rsplit("part ", 1)[1].split()[0]) - 1
        async for data in source(part * PART + offset, message.document.size - offset):
            yield data
    tg.replay = replay

    def serve(request):
        first, last = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
        return mv.httpx.Response(206, content=source(first, last - first + 1),
                                 headers={"content-range": f"bytes {first}-{last}/{SIZE}"})

    async def connect(_cfg):
        return tg.client()

    info = {"repo": "owner/big", "commit": "c" * 40, "gated": False, "license": "mit",
            "files": [{"path": "big.gguf", "size": SIZE, "sha256": whole.hexdigest(), "git_sha1": None}]}
    real_client = mv.httpx.AsyncClient
    mv.httpx.AsyncClient = lambda **kw: real_client(transport=mv.httpx.MockTransport(serve), **kw)
    mv.connect, mv.get_token, mv.inspect_repo = connect, lambda: None, lambda *_: info
    mv.PART_SIZE = PART
    mv.HOME.mkdir(parents=True, exist_ok=True)
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": -1001}), "utf-8")

    process = psutil.Process()
    written = process.io_counters().write_bytes
    codes = [mv.main(["owner/big", "--yes"]), mv.main(["verify", "1"])]
    memory = process.memory_info()
    peak = getattr(memory, "peak_wset", None)
    if peak is None:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    Path(sys.argv[2]).write_text(json.dumps({
        "codes": codes, "parts": len(tg.messages) - 1, "peak": peak,
        "written": process.io_counters().write_bytes - written}), "utf-8")


main()
