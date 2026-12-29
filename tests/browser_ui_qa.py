"""Redesign QA: real Chromium over isolated fake services, with screenshots.

    .venv\\Scripts\\python -B tests/browser_ui_qa.py [output folder]

Starts three disposable demo servers (private desktop UI, classic web UI, public download
site), walks every redesigned surface at desktop (1440x900) and phone (390x844) sizes in
dark and light themes, saves PNG screenshots, and writes qa-report.json with console and
page errors, horizontal overflow, and WCAG text-contrast checks. Never touches a real
vault, Telegram, GitHub or the internet.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv/Scripts/python"
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "qa-screenshots"
OUT.mkdir(parents=True, exist_ok=True)

WEB_PORT = os.environ.get("QA_WEB_PORT", "8461")
PUBLIC_PORT = os.environ.get("QA_PUBLIC_PORT", "8462")

HUB = [
    {"id": "studio/Atlas-8B-GGUF", "downloads": 190000, "likes": 420, "pipeline_tag": "text-generation",
     "tags": ["gguf", "license:apache-2.0"], "createdAt": "2026-10-01T00:00:00Z", "lastModified": "2026-11-20T00:00:00Z", "gated": False},
    {"id": "studio/Nova-7B-abliterated-GGUF", "downloads": 88000, "likes": 310, "pipeline_tag": "text-generation",
     "tags": ["gguf", "license:mit", "abliterated"], "createdAt": "2026-09-12T00:00:00Z", "lastModified": "2026-11-02T00:00:00Z", "gated": False},
    {"id": "studio/Comet-3B-Safetensors", "downloads": 41000, "likes": 155, "pipeline_tag": "text-generation",
     "tags": ["safetensors", "license:apache-2.0"], "createdAt": "2026-08-04T00:00:00Z", "lastModified": "2026-10-15T00:00:00Z", "gated": True},
    {"id": "studio/Sky-Vision-11B", "downloads": 12600, "likes": 84, "pipeline_tag": "image-text-to-text",
     "tags": ["safetensors", "license:openrail"], "createdAt": "2026-07-18T00:00:00Z", "lastModified": "2026-09-30T00:00:00Z", "gated": False},
]
HUB_DETAIL = {"safetensors": {"total": 8_000_000_000, "parameters": {"BF16": 8_000_000_000}},
              "config": {"model_type": "qwen3", "max_position_embeddings": 32768},
              "pipeline_tag": "text-generation", "tags": ["license:apache-2.0"]}

CONTRAST_JS = r"""
() => {
  const parse = (s) => {
    const m = s && s.match(/rgba?\(([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?\)/);
    return m ? [+m[1], +m[2], +m[3], m[4] === undefined ? 1 : +m[4]] : null;
  };
  const lum = ([r, g, b]) => {
    const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const ratio = (a, b) => {
    const la = lum(a), lb = lum(b), hi = Math.max(la, lb), lo = Math.min(la, lb);
    return (hi + 0.05) / (lo + 0.05);
  };
  const bgOf = (el) => {
    let node = el;
    while (node && node.nodeType === 1) {
      const cs = getComputedStyle(node);
      if (cs.backgroundImage && cs.backgroundImage !== "none") return null;
      const c = parse(cs.backgroundColor);
      if (c && c[3] >= 0.9) return c;
      node = node.parentElement;
    }
    return [255, 255, 255, 1];
  };
  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "OPTION", "SELECT", "TEXTAREA"]);
  const bad = [];
  let checked = 0;
  for (const el of document.querySelectorAll("body *")) {
    if (skip.has(el.tagName)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || Number(cs.opacity) === 0) continue;
    const direct = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 1);
    if (!direct) continue;
    const fg = parse(cs.color);
    if (!fg || fg[3] < 0.5) continue;
    const bg = bgOf(el);
    if (!bg) continue;
    const size = parseFloat(cs.fontSize);
    const weight = parseInt(cs.fontWeight, 10) || 400;
    const large = size >= 24 || (size >= 18.66 && weight >= 700);
    const min = large ? 3.0 : 4.5;
    const got = ratio(fg, bg);
    checked++;
    if (got < min - 0.05) {
      bad.push({ tag: el.tagName, cls: String(el.className).slice(0, 60), text: el.textContent.trim().slice(0, 42),
                 ratio: +got.toFixed(2), min });
    }
  }
  return { checked, badCount: bad.length, examples: bad.slice(0, 8) };
}
"""


def api(port, token, path, body=None):
    headers = {"X-ModelVault-Token": token}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        headers["Origin"] = f"http://127.0.0.1:{port}"
        data = json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=20) as reply:
        return json.loads(reply.read())


def wait_queue(port, token, predicate, timeout=20.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = api(port, token, "/api/queue")
        if predicate(last):
            return last
        time.sleep(0.2)
    return last


def add_hub_route(ctx):
    def handle(route):
        url = urlsplit(route.request.url)
        headers = {"Access-Control-Allow-Origin": "*", "Content-Type": "application/json"}
        if url.path == "/api/models":
            route.fulfill(status=200, headers=headers, body=json.dumps(HUB))
        elif url.path.startswith("/api/models/"):
            route.fulfill(status=200, headers=headers, body=json.dumps(HUB_DETAIL))
        else:
            route.fulfill(status=404, headers=headers, body="{}")
    ctx.route("https://huggingface.co/**", handle)


class Audit:
    def __init__(self):
        self.screens = []
        self.failures = []
        self.console = []
        self.current = None

    def attach(self, page, name_prefix):
        def on_console(msg):
            if msg.type == "error":
                loc = msg.location or {}
                url = loc.get("url", "") if isinstance(loc, dict) else ""
                text = msg.text[:200]
                # The demo server's fake hub has no evidence records for the mocked search repos,
                # so /api/evidence answers 400 for those rows; that is fake-service behaviour, not a UI fault.
                expected = "/api/evidence" in url and "400" in text
                self.console.append({"screen": self.current or name_prefix, "text": text, "url": url,
                                     "expectedDemoService": expected})
        page.on("console", on_console)
        page.on("pageerror", lambda e: self.console.append({"screen": self.current or name_prefix,
                                                             "text": f"pageerror: {e}", "url": "", "expectedDemoService": False}))

    def shoot(self, page, name, audit_contrast=True):
        self.current = name
        page.wait_for_timeout(300)
        page.screenshot(path=OUT / f"{name}.png", full_page=True)
        stray = re.findall(r"^\s*(?:false|null|undefined|NaN)\s*$|\[object [^\]]*\]", page.inner_text("body"), re.M)
        assert not stray, (name, stray)
        scroll_width, inner_width = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
        contrast = page.evaluate(CONTRAST_JS) if audit_contrast else {"checked": 0, "badCount": 0, "examples": []}
        self.screens.append({
            "name": name,
            "overflow": scroll_width > inner_width + 1,
            "scrollWidth": scroll_width,
            "innerWidth": inner_width,
            "contrastChecked": contrast["checked"],
            "contrastFailures": contrast["badCount"],
            "contrastExamples": contrast["examples"],
        })
        self.current = None


def settle(page, timeout=15000):
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass
    page.wait_for_timeout(250)


def main():
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    local = subprocess.Popen([str(PY), "-B", "-u", "tests/local_web_demo_server.py"], cwd=ROOT,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, encoding="utf-8", env={**env, "FAKE_PAUSE": "4.0"})
    web = subprocess.Popen([str(PY), "-B", "-u", "tests/demo_web.py"], cwd=ROOT,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                           env={**env, "PORT": WEB_PORT, "FAKE_PAUSE": "0.5"})
    public = subprocess.Popen([str(PY), "-B", "-u", "tests/demo_public.py"], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                              env={**env, "PORT": PUBLIC_PORT})
    audit = Audit()
    try:
        local_info = None
        for line in local.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    found = json.loads(line)
                except ValueError:
                    continue
                if "url" in found:
                    local_info = found
                    break
        assert local_info, "local demo server did not report its address"
        local_url = local_info["url"]
        local_port = urlsplit(local_url).port
        local_token = local_url.rsplit("#token=", 1)[1]
        local_base = f"http://127.0.0.1:{local_port}/"

        web_url = next(line.strip() for line in web.stdout if "#token=" in line)
        web_port = urlsplit(web_url).port
        web_token = web_url.rsplit("#token=", 1)[1]
        web_base = f"http://127.0.0.1:{web_port}/"

        public_line = public.stdout.readline().strip()
        public_base = re.search(r"http://127\.0\.0\.1:\d+", public_line)[0] + "/"
        with urllib.request.urlopen(public_base + "models.json", timeout=10) as reply:
            public_models = json.loads(reply.read())["models"]
        public_model = public_models[0]["id"]

        with sync_playwright() as p:
            browser = p.chromium.launch()

            def open_ctx(viewport, theme, hub=False):
                ctx = browser.new_context(viewport=viewport, color_scheme=theme, reduced_motion="no-preference")
                if hub:
                    add_hub_route(ctx)
                return ctx

            # ------------------------------------------------ private desktop UI
            def local_page(ctx, theme):
                page = ctx.new_page()
                audit.attach(page, "local")
                page.set_default_timeout(15000)
                page.goto(f"{local_base}#token={local_token}")
                settle(page)
                page.evaluate("(v) => localStorage.setItem('mv.theme', v)", theme)
                page.reload()
                page.wait_for_selector("main h1")
                settle(page)
                return page

            for theme in ("dark", "light"):
                ctx = open_ctx({"width": 1440, "height": 900}, theme, hub=True)
                page = local_page(ctx, theme)
                audit.shoot(page, f"local-dashboard-{theme}")

                page.goto(f"{local_base}#/vault?category=none")
                settle(page)
                audit.shoot(page, f"local-categories-telegram-{theme}")

                page.goto(f"{local_base}#/find")
                page.wait_for_selector("#main-content ul.model-list li", timeout=15000)
                settle(page)
                audit.shoot(page, f"local-find-results-{theme}")
                if theme == "dark":
                    cmp_buttons = page.locator("button[data-compare]")
                    cmp_buttons.nth(0).click()
                    cmp_buttons.nth(1).click()
                    page.wait_for_selector(".compare-dock:not([hidden]) table", timeout=10000)
                    audit.shoot(page, f"local-find-compare-{theme}")

                page.goto(f"{local_base}#/model?id=1")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"local-model-details-{theme}")
                page.get_by_role("button", name="Read saved model card").click()
                page.locator("pre.card-box").wait_for(timeout=8000)
                audit.shoot(page, f"local-model-card-{theme}")

                if theme == "dark":
                    page.goto(f"{local_base}#/model?id=3")
                    page.wait_for_selector("main h1")
                    settle(page)
                    audit.shoot(page, f"local-model-resumable-{theme}")

                page.goto(f"{local_base}#/health")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"local-archive-health-{theme}")

                page.goto(f"{local_base}#/pc")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"local-setup-settings-{theme}")

                page.goto(f"{local_base}#/transfers")
                page.wait_for_selector("main h1")
                settle(page)
                if theme == "dark":
                    # Hold the queue, add a real verify job, then use the page's own Carry on and Stop controls.
                    api(local_port, local_token, "/api/queue/pause", {})
                    api(local_port, local_token, "/api/jobs", {"action": "verify", "id": 1})
                    page.reload()
                    page.wait_for_selector("main h1")
                    settle(page)
                    page.wait_for_selector("text=Queue held", timeout=8000)
                    audit.shoot(page, "local-transfers-hold-dark")

                    page.get_by_role("button", name="Carry on").click()
                    try:
                        page.wait_for_selector("text=1 running", timeout=6000)
                    except Exception:
                        pass
                    audit.shoot(page, "local-transfers-running-dark")

                    try:
                        page.get_by_role("button", name=re.compile(r"^Stop:")).first.click(timeout=3000)
                        page.locator(".badge", has_text=re.compile("Stopped|Interrupted|Finished")).first.wait_for(timeout=9000)
                    except Exception:
                        pass
                    settle(page)
                    audit.shoot(page, "local-transfers-stopped-dark")
                else:
                    audit.shoot(page, f"local-transfers-{theme}")
                ctx.close()

            # Phone 390x844: dark walk + light key screens.
            for theme in ("dark", "light"):
                ctx = open_ctx({"width": 390, "height": 844}, theme, hub=True)
                page = local_page(ctx, theme)
                audit.shoot(page, f"mobile-local-dashboard-{theme}")

                if theme == "dark":
                    page.locator("#nav-open").click()
                    page.wait_for_selector(".sidebar.open")
                    page.wait_for_timeout(250)
                    audit.shoot(page, f"mobile-local-nav-{theme}")
                    page.locator("#nav-close").click()

                    page.goto(f"{local_base}#/find")
                    page.wait_for_selector("#main-content ul.model-list li", timeout=15000)
                    settle(page)
                    audit.shoot(page, f"mobile-local-find-results-{theme}")

                    page.goto(f"{local_base}#/transfers")
                    page.wait_for_selector("main h1")
                    settle(page)
                    audit.shoot(page, f"mobile-local-transfers-{theme}")

                    page.goto(f"{local_base}#/health")
                    page.wait_for_selector("main h1")
                    settle(page)
                    audit.shoot(page, f"mobile-local-archive-health-{theme}")

                    page.goto(f"{local_base}#/pc")
                    page.wait_for_selector("main h1")
                    settle(page)
                    audit.shoot(page, f"mobile-local-setup-settings-{theme}")

                page.goto(f"{local_base}#/model?id=1")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"mobile-local-model-details-{theme}")
                ctx.close()

            # ------------------------------------------------ classic web UI
            for theme in ("dark", "light"):
                ctx = open_ctx({"width": 1440, "height": 900}, theme, hub=True)
                page = ctx.new_page()
                audit.attach(page, "web")
                page.set_default_timeout(15000)
                page.goto(f"{web_base}#token={web_token}")
                settle(page)
                page.evaluate("(v) => localStorage.setItem('theme', v)", theme)
                page.reload()
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"web-dashboard-{theme}")

                page.goto(f"{web_base}#/find")
                page.wait_for_selector(".found", timeout=15000)
                settle(page)
                audit.shoot(page, f"web-find-results-{theme}")

                page.goto(f"{web_base}#/model?id=1")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"web-model-details-{theme}")

                page.goto(f"{web_base}#/health")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"web-archive-health-{theme}")

                page.goto(f"{web_base}#/pc")
                page.wait_for_selector("main h1")
                settle(page)
                audit.shoot(page, f"web-setup-settings-{theme}")
                ctx.close()

            ctx = open_ctx({"width": 390, "height": 844}, "dark", hub=True)
            page = ctx.new_page()
            audit.attach(page, "web-mobile")
            page.set_default_timeout(15000)
            page.goto(f"{web_base}#token={web_token}")
            settle(page)
            page.evaluate("() => localStorage.setItem('theme', 'dark')")
            page.reload()
            page.wait_for_selector("main h1")
            settle(page)
            audit.shoot(page, "mobile-web-dashboard-dark")
            page.locator("#nav-open").click()
            page.wait_for_selector("#app-nav.open")
            page.wait_for_timeout(250)
            audit.shoot(page, "mobile-web-nav-dark")
            ctx.close()

            # ------------------------------------------------ public download catalogue
            for theme in ("dark", "light"):
                spot = {"width": 1440, "height": 900}
                ctx = open_ctx(spot, theme, hub=True)
                page = ctx.new_page()
                audit.attach(page, "public")
                page.set_default_timeout(15000)
                page.goto(public_base)
                page.evaluate("(v) => localStorage.setItem('site.theme', v)", theme)
                page.reload()
                page.wait_for_selector("main h1", timeout=15000)
                settle(page)
                audit.shoot(page, f"public-home-{theme}")
                page.goto(f"{public_base}#/models")
                settle(page)
                audit.shoot(page, f"public-models-{theme}")
                page.goto(f"{public_base}#/model/{public_model}")
                settle(page)
                audit.shoot(page, f"public-model-details-{theme}")
                ctx.close()

            ctx = open_ctx({"width": 390, "height": 844}, "dark", hub=True)
            page = ctx.new_page()
            audit.attach(page, "public-mobile")
            page.set_default_timeout(15000)
            page.goto(public_base)
            page.evaluate("() => localStorage.setItem('site.theme', 'dark')")
            page.reload()
            page.wait_for_selector("main h1", timeout=15000)
            settle(page)
            audit.shoot(page, "mobile-public-home-dark")
            page.goto(f"{public_base}#/models")
            settle(page)
            audit.shoot(page, "mobile-public-models-dark")
            ctx.close()

            browser.close()

        unresolved = [c for c in audit.console if not c["expectedDemoService"]]
        report = {
            "generated": datetime.now(timezone.utc).isoformat(),
            "screens": audit.screens,
            "consoleErrors": unresolved,
            "expectedDemoServiceConsoleErrors": [c for c in audit.console if c["expectedDemoService"]],
            "failures": audit.failures,
            "summary": {
                "screenshots": len(audit.screens),
                "consoleErrors": len(unresolved),
                "expectedDemoServiceConsoleErrors": len(audit.console) - len(unresolved),
                "overflowScreens": [s["name"] for s in audit.screens if s["overflow"]],
                "contrastFailures": sum(s["contrastFailures"] for s in audit.screens),
                "contrastChecked": sum(s["contrastChecked"] for s in audit.screens),
                "contrastScreensWithFailures": [s["name"] for s in audit.screens if s["contrastFailures"]],
            },
        }
        (OUT / "qa-report.json").write_text(json.dumps(report, indent=2), "utf-8")
        print(json.dumps(report["summary"], indent=2))
        bad = report["summary"]["consoleErrors"] or report["summary"]["overflowScreens"] or report["summary"]["contrastFailures"]
        return 1 if bad else 0
    finally:
        for proc in (local, web, public):
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
