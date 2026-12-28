"""Node-backed unit and hygiene tests for the private `local-web/` frontend modules."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

LOCAL_WEB = Path(__file__).resolve().parent.parent / "local-web"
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
    js_text = "\n".join(f.read_text("utf-8") for f in sorted(LOCAL_WEB.rglob("*.js")))
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", js_text)


def test_ui_formatting_and_format_detection_helpers():
    out = run_node_module("""
      import assert from "node:assert/strict";
      const { humanBytes, inferFormatFromFiles, formatProgressNumbers, shortHash } = await import("./src/components/ui.js");
      assert.equal(humanBytes(0), "0 B");
      assert.equal(humanBytes(1500), "1.5 KB");
      assert.equal(humanBytes(null), "Unknown");
      assert.equal(shortHash(null, 8), "Unknown");
      assert.equal(shortHash("abcdef012345", 6), "abcdef…");
      assert.equal(inferFormatFromFiles([{ path: "qwen.gguf" }, { path: "config.json" }]), "GGUF");
      assert.equal(inferFormatFromFiles([{ path: "model.safetensors" }, { path: "m.gguf" }]), "GGUF, safetensors");
      assert.equal(inferFormatFromFiles([{ path: "config.json" }]), "Unknown");
      const prog = formatProgressNumbers({ done: 50_000_000, total: 100_000_000, speed: 1_000_000, left: 60 });
      assert.ok(prog.includes("50.0%") && prog.includes("50.0 MB of 100.0 MB") && prog.includes("about 1 min left"));
      console.log("OK");
    """)
    assert out == "OK"
