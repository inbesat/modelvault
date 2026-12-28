"""Archives and publishes a large made-up model in its own process, and prints what it cost.

Run by test_publish.py. GitHub is a small web server in another process here, so the upload really goes
through a socket: that shows whether it is streamed, and that its size is announced first.
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

SERVER = '''
import hashlib, json, re, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
S = {"list": None, "assets": [], "received": 0, "chunked": False, "draft": True}
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def give(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def small(self): return json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/stats": self.give(200, {k: S[k] for k in ("received", "chunked")})
        elif path.endswith("/contents/models.json"):
            self.give(200, {"sha": "1", "encoding": "base64", "content": S["list"]}) if S["list"] else self.give(404, {})
        elif path.endswith("/assets"): self.give(200, S["assets"])
        elif path.endswith("/releases"): self.give(200, [])
        else: self.give(200, {"full_name": "someone/models", "private": False})
    def do_PUT(self):
        S["list"] = self.small()["content"]; self.give(200, {})
    def do_PATCH(self):
        self.small(); self.give(200, {})
    def do_POST(self):
        if "/assets?name=" not in self.path:
            self.small(); self.give(201, {"id": 1, "draft": True, "tag_name": "x"}); return
        S["chunked"] = S["chunked"] or "Transfer-Encoding" in self.headers
        size = left = int(self.headers["Content-Length"]); sha = hashlib.sha256()
        while left:
            data = self.rfile.read(min(left, 1 << 20)); left -= len(data); sha.update(data)
        S["received"] += size
        S["assets"].append({"id": len(S["assets"]) + 5, "name": self.path.split("name=")[1], "size": size, "state": "uploaded",
                            "digest": "sha256:" + sha.hexdigest()})
        self.give(201, S["assets"][-1])
s = HTTPServer(("127.0.0.1", 0), H); print(s.server_address[1], flush=True); s.serve_forever()
'''

import psutil

import modelvault as mv
import mv_publish
from fakes import FakeHub, FakeTelegram

SIZE, PART = int(sys.argv[1]) * 1_000_000, 200 * mv.BLOCK


def main():
    source, whole = mv.dummy_source(7), hashlib.sha256()

    async def digest():
        async for data in source(0, SIZE):
            whole.update(data)
    mv.asyncio.run(digest())
    tg, hub = FakeTelegram(), FakeHub()
    hub.add("owner/big", {}, licence="mit")

    async def replay(message, offset):
        part = int(message.caption.rsplit("part ", 1)[1].split()[0]) - 1
        async for data in mv.blocks(source(part * PART + offset, message.document.size - offset), mv.BLOCK):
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
    mv.connect, mv.get_token, mv.inspect_repo, mv.HfApi = connect, lambda: None, lambda *_: info, lambda: hub
    mv.PART_SIZE = PART
    mv.HOME.mkdir(parents=True, exist_ok=True)
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": -1001}), "utf-8")

    with subprocess.Popen([sys.executable, "-c", SERVER], stdout=subprocess.PIPE, text=True) as server:
        try:
            address = f"http://127.0.0.1:{int(server.stdout.readline())}"
            mv_publish.API = mv_publish.UPLOADS = address
            process = psutil.Process()
            written = process.io_counters().write_bytes
            codes = [mv.main(["owner/big", "--yes"])]
            mv.httpx.AsyncClient = real_client
            mv_publish.save_settings("someone/models", "github_pat_" + "FAKE" * 10)
            codes.append(mv.main(["publish", "1", "--yes"]))
            memory = process.memory_info()
            peak = getattr(memory, "peak_wset", None)
            if peak is None:
                import resource
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
            with real_client_get(f"{address}/stats") as reply:
                stats = json.load(reply)
            Path(sys.argv[2]).write_text(json.dumps({"codes": codes, "peak": peak, **stats,
                                                     "written": process.io_counters().write_bytes - written}), "utf-8")
        finally:
            server.kill()


def real_client_get(url):
    import urllib.request
    return urllib.request.urlopen(url, timeout=10)


main()
