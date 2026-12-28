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
    script = "".join((SITE / f).read_text("utf-8") for f in ("catalogue.js", "site.js"))
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)
    [rule] = json.loads((SITE / "vercel.json").read_text("utf-8"))["headers"]
    policy = {h["key"]: h["value"] for h in rule["headers"]}["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy
    assert re.search(r"connect-src ([^;]+);", policy)[1].split() == ["'self'", "https://raw.githubusercontent.com", "https://huggingface.co"]
