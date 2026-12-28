"""The website and its Connect button on fake data, for trying them before anything is online.

    .venv\\Scripts\\python tests\\demo_site.py

Windows doesn't learn the modelvault:// link here, so this stands in for it: each time the page
asks for the link, /demo/open does what clicking it would do, and answers yes to ModelVault's question.
Add --new to start without Telegram and try the setup page. tests/fake_login.py has the right answers.
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).parent
os.environ["MODELVAULT_HOME"] = tempfile.mkdtemp(prefix="modelvault-site-demo-")
os.environ["FAKE_SITE_PORT"] = HELPER = "8491"      # not 8391, where the real ModelVault may be running
os.environ.setdefault("FAKE_PAUSE", "0.4")
sys.path[:0] = [str(HERE), str(HERE.parent)]

import modelvault as mv
import mv_connect
import mv_web

PORT = int(os.environ.get("PORT", 8380))
SITE = f"http://site.localhost:{PORT}"      # browsers send any .localhost name to this computer
WEB = HERE.parent / "web"
KINDS = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}


class Site(BaseHTTPRequestHandler):
    """Serves web/ the way Vercel would, with the headers from vercel.json."""

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.startswith("/demo/open?"):
            link = "modelvault://connect?" + self.path.partition("?")[2]
            threading.Thread(target=mv.main, args=(["open", link],), daemon=True).start()
            data, kind = b"{}", "application/json"
        else:
            file = WEB / ("index.html" if self.path == "/" else self.path.lstrip("/"))
            if file.parent != WEB or file.suffix not in KINDS or not file.exists():
                self.send_error(404)
                return
            data, kind = file.read_bytes(), KINDS[file.suffix]
            if file.name == "app.js":
                data = data.replace(b"location.href = `modelvault://connect?code=${token}`;",
                                    b"fetch(`/demo/open?code=${token}`);")
                assert b"/demo/open" in data
        data = data.replace(b"127.0.0.1:8391", b"127.0.0.1:" + HELPER.encode())
        self.send_response(200)
        for rule in json.loads((WEB / "vercel.json").read_text("utf-8"))["headers"]:
            for h in rule["headers"]:
                self.send_header(h["key"], h["value"].replace("127.0.0.1:8391", f"127.0.0.1:{HELPER}").replace("connect-src", "connect-src 'self'"))
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# A demo writes made-up settings, so it must never run on a real vault.
if mv.HOME != Path(os.environ["MODELVAULT_HOME"]):
    sys.exit(f"Stopped: ModelVault was loaded before the demo's own folder was set, and would have used {mv.HOME}.")

if __name__ == "__main__":
    if "--new" not in sys.argv:
        mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "fake", "channel": -1001}), "utf-8")
    mv_connect.save_settings({"site": SITE, "allowed": []})
    mv_connect.PORT = int(HELPER)
    mv_web.SCRIPT = HERE / "fake_cli.py"
    mv_connect.ask_owner = lambda text: print(f"[ModelVault would ask]\n{text}\n[answered yes]", flush=True) or True
    print(f"Open {SITE}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Site).serve_forever()
