"""What goes into the Windows setup file. Building and installing it is checked by hand: see README.md."""
import ast
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("installer_build", ROOT / "installer" / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def names():
    return {f.relative_to(ROOT).as_posix() for f in build.app_files()}


def test_everything_modelvault_imports_is_included():
    own = {f.stem for f in ROOT.glob("*.py")}
    for file in build.app_files():
        if file.suffix == ".py":
            text = file.read_text("utf-8")
            used = {n for n in own if re.search(rf"\b{n}\b", text)}
            assert {f"{n}.py" for n in used} <= names(), file.name


def test_every_page_file_is_included():
    import mv_setup
    import mv_setup_github
    import mv_web
    all_names = names()
    for name, _ in (*mv_web.FILES.values(), *mv_setup.FILES.values(), *mv_setup_github.FILES.values()):
        assert (ROOT / "web" / name).resolve().relative_to(ROOT).as_posix() in all_names
    for entry in mv_web.LOCAL_FILES.values():
        folder, name, _ = entry
        assert (ROOT / folder / name).resolve().relative_to(ROOT).as_posix() in all_names


def test_nothing_private_or_unneeded_is_included():
    for name in names():
        assert re.fullmatch(
            r"(modelvault|mv_\w+)\.py|(web|setup-page)/[\w-]+\.(html|js|css|svg)|local-web/(?:[\w-]+/)*[\w-]+\.(html|js|css|svg)",
            name,
        ), name


def test_the_website_links_to_the_file_that_gets_built():
    link = re.search(r'DOWNLOAD = "(.+)"', (ROOT / "web" / "app.js").read_text("utf-8"))[1]
    assert re.fullmatch(r"https://github\.com/[\w-]+/modelvault/releases/latest/download/ModelVault-Setup\.exe", link)
    assert "OutputBaseFilename=ModelVault-Setup\n" in (ROOT / "installer" / "modelvault.iss").read_text("utf-8")


def test_the_packages_match_the_requirements_and_all_have_hashes():
    pinned = {}
    for line in (ROOT / "installer" / "packages.txt").read_text("utf-8").splitlines():
        if not line.startswith("#"):
            name, version = re.fullmatch(r"([\w.-]+)==(\S+) --hash=sha256:[0-9a-f]{64}", line).groups()
            pinned[name.lower()] = version
    for line in (ROOT / "requirements.txt").read_text("utf-8").splitlines():
        if line and not line.startswith("#"):
            name, version = line.split("==")
            assert pinned[name.lower()] == version


def test_other_packages_are_only_ones_the_setup_file_has():
    allowed = {"huggingface_hub", "telethon", "httpx2", "psutil"} | {f.stem for f in ROOT.glob("*.py")}
    for file in build.app_files():
        if file.suffix == ".py":
            for node in ast.walk(ast.parse(file.read_text("utf-8"))):
                found = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) else []
                for name in found:
                    top = name.split(".")[0]
                    assert top in allowed or top in sys.stdlib_module_names, f"{file.name}: {name}"


def test_records_name_the_version_that_wrote_them():
    import mv_catalogue
    assert mv_catalogue.TOOL_VERSION == f"modelvault {build.VERSION}"
