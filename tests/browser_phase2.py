"""Standalone browser smoke test. All requests are intercepted, including the app launch."""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"


def check(browser):
    context = browser.new_context(service_workers="block", viewport={"width": 1200, "height": 840})
    page = context.new_page()
    page.set_default_timeout(15000)
    page.set_default_navigation_timeout(30000)
    errors, actions = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    mode = "approval"
    active = {"id": 1, "title": "Storing owner/test", "action": "archive", "model_id": 1,
              "state": "running", "started_at": "2026-12-01T10:10:00Z", "log": [],
              "progress": {"done": 1500000, "total": 3000000, "speed": 50000, "left": 30,
                           "stage": "Part 2 of 3", "label": "Upload"}}
    waiting = [{"id": i, "title": f"Upload {i}", "action": "archive", "state": "queued",
                "created_at": "2026-12-01T10:10:00Z"} for i in [2, 3]]
    hold = None
    features = ["queue", "queue-controls", "status"]
    telegram = "no_login"

    def intercept(route):
        nonlocal mode, hold
        request = route.request
        url = urlsplit(request.url)
        if url.hostname == "vault.example":
            name = url.path.lstrip("/") or "index.html"
            assert name in ("index.html", "search.js", "pages.js", "app.js", "app.css", "icon.svg", "theme.js")
            if name == "app.js":
                script = (WEB / name).read_text("utf-8")
                launch = 'location.href = `modelvault://connect?code=${token}`;'
                assert script.count(launch) == 1
                script = script.replace(launch, "window.launchRequested = true;")
                assert "modelvault://" not in script
                return route.fulfill(body=script, content_type="application/javascript")
            return route.fulfill(path=WEB / name)
        if url.hostname != "127.0.0.1" or url.port != 8391:
            errors.append("Unexpected request")
            return route.abort()
        headers = {"Access-Control-Allow-Origin": "https://vault.example",
                   "Access-Control-Allow-Headers": "X-ModelVault-Token, Content-Type",
                   "Access-Control-Allow-Methods": "GET, POST", "Access-Control-Allow-Private-Network": "true"}
        if request.method == "OPTIONS":
            return route.fulfill(status=204, headers=headers)
        if mode == "approval":
            return route.fulfill(status=401, headers=headers, json={"error": "Approval required"})
        if mode == "unreachable":
            return route.abort()
        if mode == "once" and url.path == "/api/job":
            mode = "ok"
            return route.abort()
        if request.method == "POST":
            actions.append((url.path, request.post_data_json))
            if url.path.endswith("/pause-upload"):
                hold = "Completed parts are saved."
                active.update(state="queued", created_at=active["started_at"])
            elif url.path.endswith("/resume"):
                hold = None
                active.update(state="running")
            elif url.path.endswith("/next"):
                waiting.reverse()
            return route.fulfill(headers=headers, json={})
        answers = {"/api/status": {"telegram": {"state": telegram}},
                   "/api/vault": {"features": features, "models": [], "connected": True, "marks": []},
                   "/api/job": {"job": active if not hold else None},
                   "/api/queue": {"jobs": [active, *waiting], "hold": hold}}
        return route.fulfill(headers=headers, json=answers[url.path])

    context.route("**/*", intercept)
    page.goto("https://vault.example/#/transfers")
    button = lambda name: page.get_by_role("button", name=name, exact=True)
    button("Connect to PC").click()
    expect(page.get_by_text("Waiting for browser approval")).to_be_visible()
    button("Stop waiting").click()
    mode = "ok"
    page.wait_for_timeout(1200)
    button("Connect to PC").click()
    expect(page.get_by_text("This PC is connected")).to_be_visible()
    expect(page.locator(".numbers").first).to_contain_text("Part 2 of 3")
    expect(page.locator(".numbers").first).to_contain_text("50.0%")
    button("Run next: Upload 3").click()
    expect(page.locator(".transfer h3").nth(1)).to_have_text("Upload 3")
    button("Pause upload: Storing owner/test").click()
    expect(page.get_by_text("Transfers are on hold.")).to_be_visible()
    button("Carry on").click()
    expect(button("Pause upload: Storing owner/test")).to_be_visible()
    assert actions == [("/api/queue/next", {"id": 3}), ("/api/queue/pause-upload", {"id": 1}), ("/api/queue/resume", {})]
    mode = "once"
    active["progress"] = {"done": 3, "total": 5, "unit": "items", "label": "Scanning"}
    expect(page.locator(".numbers").first).to_contain_text("3 of 5 items")
    assert "NaN" not in page.locator("#view").inner_text()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    mode = "unreachable"
    expect(button("Try connecting again")).to_be_visible(timeout=8500)
    mode = "ok"
    features.remove("queue-controls")
    button("Try connecting again").click()
    expect(page.get_by_text("This PC is connected")).to_be_visible()
    expect(page.locator(".transfer").first).to_be_visible()
    assert page.get_by_text("Pause upload").count() == 0 and page.get_by_text("Run next").count() == 0
    page.goto("https://vault.example/#/add?link=owner%2Ftest")
    expect(page.get_by_text("Finish Telegram setup")).to_be_visible()
    expect(button("Connect Telegram")).to_be_visible()
    assert "owner%2Ftest" in page.url
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            check(browser)
            print("Browser checks passed")
        finally:
            browser.close()
