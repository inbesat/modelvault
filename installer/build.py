"""Builds the Windows setup file: ModelVault, its packages and Python in one .exe.

    .venv\\Scripts\\python installer\\build.py https://name.vercel.app

Needs Inno Setup 6 (winget install JRSoftware.InnoSetup). The result is dist\\ModelVault-Setup.exe.
Everything downloaded is checked against a hash kept in this folder.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

import mv_connect

VERSION = "1.6.0"
PYTHON = "3.14.2"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip"
PYTHON_HASH = "f05e28d161c6b15af64a7cb7f08b4a22b3a6b03eee71baee24ea557b3bdd5798"
BUILD, DIST = ROOT / "build", ROOT / "dist"
STAGE = BUILD / "stage"
PAGES = {
    "web": (".html", ".js", ".css", ".svg"),
    "setup-page": (".html", ".js"),
    "local-web": (".html", ".js", ".css", ".svg"),
}


def get_python() -> Path:
    saved = BUILD / "downloads" / PYTHON_URL.rsplit("/", 1)[1]
    if not saved.exists():
        saved.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(PYTHON_URL, timeout=60) as reply:
            saved.write_bytes(reply.read())
    if hashlib.sha256(saved.read_bytes()).hexdigest() != PYTHON_HASH:
        saved.unlink()
        raise SystemExit("The Python download doesn't match its known hash, so nothing was built.")
    return saved


def app_files() -> list[Path]:
    """Only what ModelVault needs to run, by name, so nothing private or left over can slip in."""
    files = [ROOT / "modelvault.py", *sorted(ROOT.glob("mv_*.py"))]
    for folder, kinds in PAGES.items():
        files += sorted(f for f in (ROOT / folder).rglob("*") if f.is_file() and f.suffix in kinds)
    return files


def make_stage() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    with zipfile.ZipFile(get_python()) as z:
        z.extractall(STAGE / "python")
    # With this file Python looks only here, whatever else is installed or set on that computer.
    [paths] = (STAGE / "python").glob("python*._pth")
    paths.write_text("\n".join([f"{paths.stem}.zip", ".", "..\\app", "..\\app\\packages", ""]), "utf-8")
    for file in app_files():
        target = STAGE / "app" / file.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
    shutil.copyfile(HERE / "modelvault.ico", STAGE / "app" / "modelvault.ico")
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    "--target", str(STAGE / "app" / "packages"), "--require-hashes", "--no-deps", "--no-compile",
                    "--only-binary", ":all:", "--no-binary", "pyaes", "-r", str(HERE / "packages.txt")], check=True)
    shutil.rmtree(STAGE / "app" / "packages" / "bin", ignore_errors=True)      # commands nobody can reach


def find_inno() -> Path:
    for folder in (os.environ.get("LOCALAPPDATA", "") + r"\Programs", os.environ.get("ProgramFiles(x86)", "")):
        compiler = Path(folder) / "Inno Setup 6" / "ISCC.exe"
        if compiler.exists():
            return compiler
    raise SystemExit("Inno Setup 6 isn't installed. Run: winget install JRSoftware.InnoSetup")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("site", type=mv_connect.site_address, help="the website this copy will answer")
    site = p.parse_args().site
    if sys.version_info[:2] != tuple(map(int, PYTHON.split(".")[:2])):
        raise SystemExit(f"Build with Python {PYTHON}, because the packages have to match it.")
    compiler = find_inno()
    make_stage()
    subprocess.run([str(compiler), "/Qp", f"/DVersion={VERSION}", f"/DSite={site}", f"/DStage={STAGE}",
                    f"/O{DIST}", str(HERE / "modelvault.iss")], check=True)
    made = DIST / "ModelVault-Setup.exe"
    print(f"{made}\n{made.stat().st_size / 1e6:.1f} MB, SHA-256 {hashlib.sha256(made.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
