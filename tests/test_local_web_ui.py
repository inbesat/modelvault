"""Node-backed unit and hygiene tests for the private `local-web/` and shared frontend modules."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LOCAL_WEB = ROOT / "local-web"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node to verify local-web ES modules")


def run_node_module(js_body: str) -> str:
    done = subprocess.run(
        ["node", "--input-type=module", "-e", js_body],
        cwd=str(LOCAL_WEB),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_local_web_modules_pass_syntax_check():
    for js_file in sorted(LOCAL_WEB.rglob("*.js")):
        rel = "./" + js_file.relative_to(LOCAL_WEB).as_posix()
        res = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                f"await import({rel!r}).catch(e => {{ if (e instanceof SyntaxError) throw e; }})",
            ],
            cwd=str(LOCAL_WEB),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert res.returncode == 0, f"{rel}: {res.stderr}"


def test_local_web_contains_no_synthetic_prototype_fixtures_or_unsafe_sinks():
    all_text = "\n".join(f.read_text("utf-8") for f in sorted(LOCAL_WEB.rglob("*")) if f.is_file())
    for forbidden in ("BASE_LOCAL_MODELS", "BASE_SHARED_MODELS", "SIMULATED LOCAL PROTOTYPE", "sim-scenario"):
        assert forbidden not in all_text, f"Leftover prototype symbol found: {forbidden}"
    for folder in (LOCAL_WEB, ROOT / "web", ROOT / "setup-page", ROOT / "public-site"):
        for js_file in sorted(folder.rglob("*.js")):
            if folder.name == "public-site" and js_file.name == "three.js":
                continue
            text = js_file.read_text("utf-8")
            assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", text), js_file


def test_ui_formatting_category_and_progress_helpers():
    out = run_node_module("""
      import assert from "node:assert/strict";
      const {
        humanBytes,
        inferFormatFromFiles,
        formatProgressNumbers,
        shortHash,
        categoryLabel,
        retryButtonLabel,
        CATEGORY_KINDS,
      } = await import("./src/components/ui.js");
      assert.equal(humanBytes(0), "0 B");
      assert.equal(humanBytes(1500), "1.5 KB");
      assert.equal(humanBytes(null), "Unknown");
      assert.equal(shortHash(null, 8), "Unknown");
      assert.equal(shortHash("abcdef012345", 6), "abcdef…");
      assert.equal(inferFormatFromFiles([{ path: "qwen.gguf" }, { path: "config.json" }]), "GGUF");
      assert.equal(inferFormatFromFiles([{ path: "model.safetensors" }, { path: "m.gguf" }]), "GGUF, safetensors");
      assert.equal(inferFormatFromFiles([{ path: "config.json" }]), "Unknown");
      assert.equal(categoryLabel("coding"), "Coding");
      assert.equal(categoryLabel("none"), "Not sorted yet");
      assert.ok(CATEGORY_KINDS.some(([k]) => k === "uncensored"));
      assert.equal(retryButtonLabel("archive", "interrupted"), "Resume Upload");
      assert.equal(retryButtonLabel("verify", "failed"), "Try again");
      const prog = formatProgressNumbers({ done: 50_000_000, total: 100_000_000, speed: 1_000_000, left: 60 });
      assert.ok(prog.includes("50.0%") && prog.includes("50.0 MB of 100.0 MB") && prog.includes("about 1 min left"));
      const itemsProg = formatProgressNumbers({ done: 3, total: 5, unit: "items", label: "Scanning" });
      assert.ok(itemsProg.includes("Scanning") && itemsProg.includes("3 of 5 items"));
      console.log("OK");
    """)
    assert out == "OK"


def test_desktop_page_says_nothing_about_a_cloud_that_is_not_being_built():
    import mv_web
    text = "\n".join(f.read_text("utf-8") for f in sorted(LOCAL_WEB.rglob("*")) if f.is_file())
    for word in ("E1–E6", "Cloud", "Supabase", "Shared Catalogue", "utbox"):
        assert word not in text, word
    assert all((ROOT / folder / name).is_file() for folder, name, _ in mv_web.LOCAL_FILES.values())
