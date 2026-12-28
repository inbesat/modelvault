"""Keeps tests and demos away from the real ModelVault on this computer.

A demo once wrote its made-up settings over the owner's real ones, because ModelVault was loaded before the
demo had chosen its own folder. Every demo and stand-in now starts here, and stops if anything looks real.
"""
import os
import sys
import tempfile
from pathlib import Path

MARK = "made-up-vault.txt"      # a folder without this file is never treated as a test folder


def real_homes() -> set:
    """Folders that may hold a real vault, whatever MODELVAULT_HOME says now."""
    found = {Path.home() / ".modelvault"}
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                found.add(Path(winreg.QueryValueEx(key, "MODELVAULT_HOME")[0]))
        except OSError:
            pass
    return {f.resolve() for f in found}


def is_real(folder) -> bool:
    folder = Path(folder).resolve()
    return any(folder == real or real in folder.parents or folder in real.parents for real in real_homes())


def new_home(name: str) -> Path:
    """Make a fresh folder and use it as MODELVAULT_HOME. Call this before importing modelvault."""
    if "modelvault" in sys.modules:
        sys.exit("Stopped: ModelVault was loaded before the demo's own folder was set.")
    home = Path(tempfile.mkdtemp(prefix=f"modelvault-{name}-"))
    (home / MARK).write_text("Made-up data. Not a real vault.", "utf-8")
    os.environ["MODELVAULT_HOME"] = str(home)
    return home


def check(home) -> None:
    """Stop the program unless `home` is a folder made for tests."""
    home = Path(home)
    if is_real(home):
        sys.exit(f"Stopped: this would have used the real vault in {home}.")
    if home.exists() and not (home / MARK).exists() and any(
            (home / name).exists() for name in ("telegram.session", "config.json", "vault.db")):
        sys.exit(f"Stopped: {home} already holds a vault that wasn't made for tests.")
    home.mkdir(parents=True, exist_ok=True)
    (home / MARK).write_text("Made-up data. Not a real vault.", "utf-8")
