"""Offline Chromium checks for the main web UI. Run separately with Playwright installed."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
DATE = "2026-12-01T11:30:00Z"
FACTS = {"architecture": "qwen3", "task": "text-generation", "context": 32768,
         "parameters": 8000000000, "precision": ["BF16", "F32"]}
MODELS = [{"id": n, "repo": f"studio/Atlas-{n}B", "status": ["verified", "stored", "damaged", "incomplete"][n % 4],
           "size": 2000000000, "created": DATE, "commit": "a" * 40, "copies": [], "important": False,
           "original": {"kind": "gone" if n == 3 else "live"}, "weights": ["model.safetensors"],
           "parts": [1000000000] * (1 if n % 4 == 3 else 2), "license": "apache-2.0",
           "formats": ["Safetensors" if n % 2 == 0 else "GGUF"], "family": "Qwen",
           "quantizations": [] if n % 2 == 0 else ["Q4_K_M"], **FACTS} for n in range(1, 33)]
HUB = [{"id": f"studio/{name}", "tags": ["safetensors", "license:mit"], "pipeline_tag": "text-generation",
        "downloads": 34567, "likes": 125, "lastModified": DATE, "gated": name == "Nova"}
       for name in ["Atlas-32B", "Comet", "Nova", "Sky"]]


def check(browser):
    ctx = browser.new_context(service_workers="block", viewport={"width": 1366, "height": 880})
    page = ctx.new_page()
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script("localStorage.setItem('code', 'a'.repeat(43))")
    models = MODELS.copy()
    urls = []

    def intercept(route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname == "vault.example":
            name = url.path.lstrip("/") or "index.html"
            assert name in ("index.html", "app.js", "pages.js", "search.js", "icon.svg", "app.css", "theme.js")
            if name == "app.js":
                script = (WEB / name).read_text("utf-8").replace("modelvault://", "about:blank#")
                return route.fulfill(body=script, content_type="application/javascript")
            return route.fulfill(path=WEB / name)
        headers = {"Access-Control-Allow-Origin": "https://vault.example",
                   "Access-Control-Allow-Headers": "X-ModelVault-Token, Content-Type",
                   "Access-Control-Allow-Private-Network": "true"}
        if req.method == "OPTIONS":
            return route.fulfill(status=204, headers=headers)
        if req.method != "GET":
            errors.append(req.method)
            return route.abort()
        if url.hostname == "huggingface.co":
            urls.append(req.url)
            return route.fulfill(headers=headers, json=HUB if url.path == "/api/models" else
                                 {"safetensors": {"total": 8000000000}, "config": {"model_type": "qwen3"}})
        if url.hostname != "127.0.0.1" or url.port != 8391:
            errors.append("Unexpected request")
            return route.abort()
        answers = {
            "/api/vault": {"connected": True, "features": ["details", "queue", "sync"], "models": models, "marks": {}},
            "/api/job": {"job": None},
            "/api/details": {"facts": FACTS, "formats": ["Safetensors"], "family": "Qwen", "at": DATE},
            "/api/model": {**MODELS[-1], "verified_at": DATE, "timeline": [],
                           "files": [{"path": f"shard-{n}.safetensors", "size": 80000000, "parts": 1,
                                      "needed": 1, "hash": f"{n:064x}"} for n in range(25)]},
            "/api/inspect": {"repo": "studio/Comet", "commit": "b" * 40, "facts": FACTS,
                             "small": {"size": 0, "count": 0}, "choices": [
                                 {"name": "Original weights", "suggested": True, "count": 1,
                                  "size": 2000000000, "formats": ["Safetensors"]}]}}
        if url.path not in answers:
            errors.append(url.path)
            return route.abort()
        return route.fulfill(headers=headers, json=answers[url.path])

    def inspect(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
        if len(sys.argv) > 1:
            page.screenshot(path=Path(sys.argv[1]) / (name + ".png"))

    ctx.route("**/*", intercept)
    page.goto("https://vault.example/#/")
    expect(page.locator(".metric.primary")).to_contain_text("32.0 GB")
    expect(page.locator(".model")).to_have_count(30)
    inspect("dashboard")
    button = lambda text: page.get_by_role("button", name=text, exact=True)
    button("Show more").click()
    expect(page.locator(".model")).to_have_count(32)
    page.locator("#vault-format").select_option("GGUF")
    page.locator("#vault-words").fill("atlas-3b q4")
    expect(page.locator(".model")).to_have_count(1)
    button("Clear filters").click()
    page.locator(".metric").nth(1).click()
    expect(page.locator(".model")).to_have_count(8)
    page.locator(".model h2 a").first.click()
    expect(page.locator(".about")).to_contain_text("BF16, F32")
    inspect("details")
    button("Show more files").click()
    expect(page.locator(".files li")).to_have_count(25)
    page.get_by_label("Filter files").fill("shard-24")
    expect(page.locator(".files li")).to_have_count(1)
    page.locator(".checksum summary").click()
    expect(page.locator(".checksum code")).to_be_visible()
    page.locator('[data-page="find"]').click()
    expect(page.locator(".found")).to_have_count(4)
    page.locator("#format").select_option("safetensors")
    expect(page.locator(".found")).to_have_count(4)
    assert "filter=safetensors" in urls[-1]
    for name in ["Comet", "Sky", "Nova"]:
        button("Compare studio/" + name).click()
    expect(button("Compare studio/Atlas-32B")).to_be_disabled()
    button("Clear comparison").click()
    expect(button("Compare studio/Atlas-32B")).to_be_enabled()
    page.locator("#open").check()
    expect(page.locator(".found")).to_have_count(3)
    page.locator("#unsaved").check()
    expect(page.locator(".found")).to_have_count(2)
    button("Compare studio/Comet").click()
    button("Compare studio/Sky").click()
    expect(page.locator(".comparison")).to_contain_text("8B")
    button("View comparison (2/3) ↑").click()
    inspect("compare")
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#theme-select").select_option("dark")
    button("View comparison (2/3) ↑").click()
    inspect("mobile")
    button("Remove studio/Sky").click()
    page.locator(".comparison th a").first.click()
    expect(page.locator(".choices")).to_contain_text("BF16")
    expect(page.locator(".side")).to_contain_text("4.0 GB")
    page.locator("#then-verify").check()
    expect(page.locator(".side")).to_contain_text("6.0 GB")
    inspect("choose")
    page.locator("#nav-open").click()
    page.locator('[data-page="vault"]').click()
    expect(page.locator(".metric")).to_have_count(4)
    inspect("smallvault")
    models.clear()
    page.reload()
    expect(page.get_by_text("No models are on this PC", exact=False)).to_be_visible()
    assert not errors, errors
    ctx.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            check(browser)
            print("Dashboard, discovery, comparison, details and mobile checks passed")
        finally:
            browser.close()
