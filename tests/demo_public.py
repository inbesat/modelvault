"""The public download site on a made-up list, for looking at the design. The download links lead nowhere.

    .venv\\Scripts\\python tests\\demo_public.py          (add --empty for a site without models)
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE = Path(__file__).parent.parent / "public-site"
PORT = int(os.environ.get("PORT", 8381))
KINDS = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
PART = 1_887_436_800


def model(number, repo, licence, files):
    made = []
    for i, (path, size) in enumerate(files):
        sizes = [min(PART, size - at) for at in range(0, size, PART)]
        name = path.replace("/", "_").lstrip(".")
        made.append({"path": path, "size": size, "sha256": f"{number * 100 + i:x}".rjust(4, "a") * 16, "parts": [
            {"name": name if len(sizes) == 1 else f"{name}.part{n + 1:03d}", "size": s, "sha256": f"{n:x}".rjust(4, "b") * 16}
            for n, s in enumerate(sizes)]})
    slug = repo.replace("/", "-").replace(".", "-")[:60].strip("-")
    about = {5: {"family": "Qwen", "architecture": "qwen3", "parameters": 8_190_735_360, "context": 40960, "task": "text-generation",
                 "base": "demo-lab/Example-8B"}, 3: {"family": "GPT-2", "architecture": "gpt2", "parameters": 137_022_720}}.get(number)
    kind = {5: {"category": "chat", "uncensored": True}, 4: {"category": "coding", "uncensored": True}, 3: {"category": "chat"},
            2: {"category": "vision", "uncensored": True}}.get(number)      # number 1 was never sorted
    about = {**(about or {}), **(kind or {})}
    return {**({"about": about} if about else {}), "id": f"{slug}-{number:012x}", "repo": repo, "commit": f"{number:x}" * 40, "license": licence,
            "size": sum(f[1] for f in files), "files": made, "published": f"2026-12-{10 + number}T10:00:00+00:00",
            "sources": [f"https://github.com/someone/models/releases/download/{slug}/"]}


SMALL = [("README.md", 5_400), ("config.json", 900)]
MODELS = [] if "--empty" in sys.argv else [
    model(5, "demo-lab/Example-8B-abliterated-GGUF", "apache-2.0", [("Example-8B-abliterated-Q4_K_M.gguf", 5_030_000_000), *SMALL]),
    model(4, "demo-lab/Example-1.5B-abliterated-GGUF", "apache-2.0", [
        ("Example-1.5B-abliterated-Q4_K_M.gguf", 986_000_000), ("Example-1.5B-abliterated-Q8_0.gguf", 1_650_000_000), *SMALL]),
    model(3, "openai-community/gpt2", "mit", [("model.safetensors", 548_000_000), ("onnx/decoder_model.onnx", 654_000_000), *SMALL]),
    model(2, "a-long-owner-name/A-model-with-a-really-long-name-to-see-how-the-page-wraps-Instruct-v0.3-uncensored-GGUF", "cc-by-sa-4.0",
          [("A-model-with-a-really-long-name-to-see-how-the-page-wraps-Instruct-v0.3-uncensored.Q5_K_M.gguf", 41_300_000_000), *SMALL]),
    model(1, "demo-lab/tiny-test", "mit", [("tiny.gguf", 88_800_000)])]


class Site(BaseHTTPRequestHandler):
    """Serves public-site/ the way Vercel would, with the headers from vercel.json."""

    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/config.json":
            data, kind = json.dumps({"name": "AI model downloads", "list": "/models.json"}).encode(), "application/json"
        elif path == "/models.json":
            data, kind = json.dumps({"version": 1, "models": MODELS}).encode(), "application/json"
        else:
            file = SITE / ("index.html" if path == "/" else path.lstrip("/"))
            if file.parent != SITE or file.suffix not in KINDS or not file.exists():
                self.send_error(404)
                return
            data, kind = file.read_bytes(), KINDS[file.suffix]
        self.send_response(200)
        for rule in json.loads((SITE / "vercel.json").read_text("utf-8"))["headers"]:
            for h in rule["headers"]:
                self.send_header(h["key"], h["value"])
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    print(f"Open http://127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Site).serve_forever()
