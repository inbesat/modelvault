"""The public download site: what it accepts from the list, and whether its commands really rebuild the files."""
import json
import os
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import mv_publish
from fake_github import KEY, REPO

SITE = Path(__file__).parent.parent / "public-site"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node to run the page's script")


def js(expression: str, given):
    script = (SITE / "catalogue.js").read_text("utf-8") + """
    const given = JSON.parse(require("fs").readFileSync(0, "utf8"));
    console.log(JSON.stringify(""" + expression + "));"
    done = subprocess.run(["node", "-e", script], input=json.dumps(given), capture_output=True, text=True,
                          encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.fixture
def published(archived):
    mv_publish.save_settings(REPO, KEY)
    assert archived.run("publish", "1", "--yes") == 0
    return archived


@pytest.fixture
def entry(published):
    [entry] = published.github.listed
    return entry


def test_what_publish_writes_is_what_the_site_reads(published, entry):
    [shown] = js("readList(given)", json.loads(published.github.files["models.json"]))
    assert shown == entry


@pytest.mark.parametrize("change", [
    {"id": "../x"}, {"id": "a'b"}, {"repo": "a/b;c"}, {"repo": "a/b/c"}, {"commit": "main"}, {"license": None}, {"files": []},
    {"sources": []}, {"sources": ["http://github.com/a/"]}, {"sources": ["javascript:alert(1)/"]},
    {"sources": ["https://github.com/a'; rm -rf ~/"]}, {"sources": ["https://github.com/a/b.zip?x=/"]}, {"sources": [["https://github.com/a/"]]}])
def test_odd_entries_are_left_out(entry, change):
    assert js("readList(given)", {"version": 1, "models": [{**entry, **change}, None, 5, entry]}) == [entry]


@pytest.mark.parametrize("path", ["../a", "a/../b", "/a", "a//b", "a'b", "a\u2019b", "a$(x)", "a`b", 'a"b', "-a", "a\nb", "a;b", "a ", "a.", ".", ""])
def test_file_names_that_could_change_a_command_are_left_out(entry, path):
    files = [{**entry["files"][0], "path": path}]
    assert js("readList(given)", {"version": 1, "models": [{**entry, "files": files}]}) == []
    with pytest.raises((mv_publish.mv.VaultError, IndexError)):       # and publishing refuses the same ones
        mv_publish.asset_names([path])


@pytest.mark.parametrize("path", [".gitattributes", "onnx/model v2.onnx", "Q4_K_M (1).gguf", "a-b+c=d,e@f.bin"])
def test_ordinary_file_names_are_kept(entry, path):
    mv_publish.asset_names([path])
    files = [{**entry["files"][0], "path": path}]
    assert len(js("readList(given)", {"version": 1, "models": [{**entry, "files": files}]})) == 1


@pytest.mark.parametrize("doc", [None, [], {}, {"version": 2, "models": []}, {"version": 1}])
def test_a_list_from_another_version_is_reported(doc):
    assert js("(() => { try { return readList(given); } catch (e) { return e.message; } })()", doc) == "The list of models can't be read."


# ---------------------------------------------------------------- the commands, run for real

@pytest.fixture
def downloads(published, entry):
    """A server with the published files, and the entry pointing at it after one address that doesn't work."""
    files, asked = published.github.public(entry["id"]), []

    class Files(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            data = files.get(self.path.removeprefix("/good/")) if self.path.startswith("/good/") else None
            asked.append((self.path, self.headers.get("Range")))
            if data is None:
                self.send_error(404)
                return
            start = int(re.match(r"bytes=(\d+)-", self.headers.get("Range") or "bytes=0-")[1])
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            self.wfile.write(data[start:])
    server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_address[1]}"
    yield {**entry, "sources": [f"{root}/broken/", f"{root}/good/"]}, files, asked
    server.shutdown()
    server.server_close()


def git_bash():
    """Git's bash and not the one from Windows' Linux subsystem, which has other folders."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    found = [Path(git).parents[n] / "bin" / "bash.exe" for n in (1, 2)] if git else []
    return next((str(f) for f in found if f.exists()), None)


def run_command(kind, entry, home):
    command = js(f"{kind}Command(given, given.files)", entry)
    if kind == "windows":
        env = {**os.environ, "HOMEDRIVE": home.drive, "HOMEPATH": str(home)[len(home.drive):], "USERPROFILE": str(home)}
        argv = [shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-Command", "-"]
    else:
        env, argv = {**os.environ, "HOME": home.as_posix()}, [git_bash(), "-s"]
    done = subprocess.run(argv, input=command + "\n\n", env=env, capture_output=True, text=True, timeout=120)
    return done.stdout + done.stderr


SHELLS = [pytest.param("windows", marks=pytest.mark.skipif(not shutil.which("powershell"), reason="needs PowerShell")),
          pytest.param("unix", marks=pytest.mark.skipif(not git_bash(), reason="needs bash"))]


@pytest.mark.parametrize("kind", SHELLS)
def test_the_command_rebuilds_every_file(downloads, published, tmp_path, kind):
    entry, files, asked = downloads
    folder = tmp_path / "Downloads" / "owner_tiny"
    folder.mkdir(parents=True)
    first = "tiny-Q4_K_M.gguf.part001"
    (folder / f"{first}.download").write_bytes(files[first][:700_000])          # an earlier run was interrupted
    said = run_command(kind, entry, tmp_path)
    assert {f.relative_to(folder).as_posix(): f.read_bytes() for f in folder.rglob("*") if f.is_file()} == published.files, said
    assert (f"/good/{first}", "bytes=700000-") in asked
    asked.clear()
    assert "already complete" in run_command(kind, entry, tmp_path) and asked == []


@pytest.mark.parametrize("kind", SHELLS)
def test_the_command_never_keeps_a_damaged_file(downloads, tmp_path, kind):
    entry, files, _ = downloads
    name = "tiny-Q4_K_M.gguf.part002"
    files[name] = b"x" + files[name][1:]
    said = run_command(kind, entry, tmp_path)
    assert "incomplete" in said
    assert not (tmp_path / "Downloads" / "owner_tiny" / "tiny-Q4_K_M.gguf").exists()


# ---------------------------------------------------------------- the site's files

def test_the_site_never_names_the_private_project_or_the_accounts():
    for file in SITE.iterdir():
        if file.name in ("config.json", ".vercel", ".gitignore"):       # config.json is made on the owner's PC and isn't in Git
            continue
        text = file.read_text("utf-8").lower()
        assert not re.search(r"modelvault|model-vault|inbesat|telegram|127\.0\.0\.1", text), file.name


def test_no_file_in_git_names_the_account_with_the_public_models():
    root, config = SITE.parent, SITE / "config.json"
    if not (root / ".git").exists() or not config.exists():
        pytest.skip("the account is only named on the owner's PC")
    owner = re.search(r"githubusercontent\.com/([\w-]+)/", config.read_text("utf-8"))[1].lower().encode()
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                            capture_output=True, check=True).stdout.decode().split("\0")
    # Checks every file that could be committed. The handoff file is never committed.
    files = [root / name for name in listed if name and name != "modelvault-handoff.json"]
    assert [f.name for f in files if f.is_file() and owner in f.read_bytes().lower()] == []


def test_the_settings_with_the_repo_stay_out_of_git():
    root = SITE.parent
    if not (root / ".git").exists():
        pytest.skip("not a Git checkout")
    assert subprocess.run(["git", "check-ignore", "-q", "public-site/config.json"], cwd=root).returncode == 0


def test_the_script_never_inserts_html_and_the_page_is_locked_down():
    script = "".join((SITE / f).read_text("utf-8") for f in ("catalogue.js", "site.js", "home.js", "scene.js"))
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)
    [rule] = json.loads((SITE / "vercel.json").read_text("utf-8"))["headers"]
    policy = {h["key"]: h["value"] for h in rule["headers"]}["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy
    assert re.search(r"connect-src ([^;]+);", policy)[1].split() == ["'self'", "https://raw.githubusercontent.com", "https://huggingface.co"]


# ---------------------------------------------------------------- the home page

def test_the_picture_of_a_checksum_shows_its_bits_in_order():
    assert js("bitsOf(given)", "a1" + "0" * 62)[:9] == [1, 0, 1, 0, 0, 0, 0, 1, 0]
    assert js("patternPath(given)", "8" + "0" * 62 + "1") == "M0 0h1v1h-1zM15 15h1v1h-1z"


@pytest.mark.parametrize("size", [1, 5_000, 88_202_080, 4_563_402_752, 41_300_000_000])
def test_any_file_becomes_a_number_of_cubes_a_browser_can_draw(size):
    made = js("cubesFor(given)", size)
    assert 256 <= made["cubes"] <= 1400 and made["unit"] * made["cubes"] >= size


PAGE = """
class Node {
  constructor(tag) { if (!/^[a-z]\\w*$/i.test(String(tag))) throw new Error(`bad tag ${tag}`);
    Object.assign(this, { tag, attrs: {}, kids: [], value: "", classList: { add() {}, remove() {}, toggle() {} } }); }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "value") this.value = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener() {}
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = kids; }
  set textContent(t) { this.kids = [String(t)]; }
  get textContent() { return this.kids.map((k) => (k instanceof Node ? k.textContent : String(k))).join(""); }
  all() { return [this, ...this.kids.filter((k) => k instanceof Node).flatMap((k) => k.all())]; }
}
const spots = {};
const document = { createElement: (t) => new Node(t), createElementNS: (_, t) => new Node(t), getElementById: (id) => (spots[id] ??= new Node("div")) };
spots.view = Object.assign(new Node("main"), { querySelector: () => spots.view.all().find((n) => n.tag === "h1") });
const location = { hash: "" }, matchMedia = () => ({ matches: true });
Object.defineProperty(globalThis, "navigator", { value: { platform: "Win32" }, configurable: true });
globalThis.window = { addEventListener() {}, scrollTo() {}, innerHeight: 900 };
"""


def pages(models):
    """Every page as [title, text, links], built by the site's own scripts on a small stand-in for a browser."""
    scripts = "\n".join((SITE / f).read_text("utf-8").replace('"use strict";', "") for f in ("catalogue.js", "home.js", "site.js"))
    script = PAGE + """
    const given = JSON.parse(require("fs").readFileSync(0, "utf8"));
    const fetch = async (address) => ({ ok: true, status: 200, json: async () => (address === "/config.json"
      ? { name: "Site", list: "/models.json" } : { version: 1, models: given }) });
    """ + scripts + """
    (async () => {
      const seen = {};
      for (const hash of ["", "#/", "#/models", given.length ? `#/model/${given[0].id}` : "#/model/none"]) {
        location.hash = hash;
        await render(false);
        seen[hash] = [document.title, view.textContent, view.all().map((n) => n.attrs.href).filter(Boolean)];
      }
      console.log(JSON.stringify(Object.values(seen)));
    })();"""
    done = subprocess.run(["node", "-e", script], input=json.dumps(models), capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_every_page_is_built_and_leads_to_the_others(entry):
    first, home, everything, model = pages([entry])
    assert first == home and home[0] == "Site" and "#/models" in home[2]
    for page in (home, everything):
        assert f"#/model/{entry['id']}" in page[2] and entry["repo"] in page[1]
    big = max(entry["files"], key=lambda f: f["size"])
    assert big["sha256"] in home[1] and big["sha256"] in model[1]
    assert everything[0] != home[0] and model[0].startswith(entry["repo"]) and "#/models" in model[2]


def test_an_empty_site_says_so_on_every_page():
    _, home, everything, model = pages([])
    assert "No models have been published yet" in home[1] and "No models have been published yet" in everything[1]
    assert "isn't here" in model[1]
