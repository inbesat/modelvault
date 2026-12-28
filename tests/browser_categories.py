"""Categories and the storage group in a real browser, on fake services. Needs Playwright.

    python -B tests/browser_categories.py [folder for screenshots]
"""
import os
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PORT = os.environ.get("PORT", "8453")
SHOTS = Path(sys.argv[1]) if len(sys.argv) > 1 else None


def walk(page, base):
    def shot(name):
        if SHOTS:
            page.screenshot(path=SHOTS / f"{name}.png", full_page=True)

    def shelf(name):
        return page.locator("#shelves a", has_text=name)
    page.goto(base)
    expect(page.get_by_text("2 models have no category yet.")).to_be_visible()
    shot("1-vault")

    page.get_by_role("link", name="Sort them").click()
    expect(page.get_by_role("heading", name="Not sorted yet")).to_be_visible()
    save = page.get_by_role("button", name="Save all of these")
    expect(save).to_be_disabled()
    page.locator(".sorting li", has_text="finished-model").get_by_label("Category").select_option("coding")
    page.locator(".sorting li", has_text="damaged-model").get_by_label("Category").select_option("audio")
    page.locator(".sorting li", has_text="damaged-model").get_by_label("Uncensored").check()
    shot("2-sort")
    save.click()
    expect(page.get_by_role("heading", name="Your vault")).to_be_visible()
    expect(shelf("Not sorted yet")).to_be_hidden()
    shelf("Coding").click()
    expect(page.locator("ul.models > li")).to_have_count(1)
    shelf("Uncensored").click()
    expect(page.locator("ul.models > li")).to_contain_text("demo/damaged-model-GGUF")
    shot("3-uncensored")

    page.goto(base.split("#")[0] + "#/pc")
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Create storage group").click()
    link = page.locator("#job-state a")
    expect(link).to_have_attribute("href", re.compile(r"^https://t\.me/\+invite1$"), timeout=30000)
    shot("4-group")
    page.reload()
    expect(page.get_by_role("button", name="New invite link")).to_be_visible()

    page.goto(base.split("#")[0] + "#/add?link=owner/tiny-abliterated")
    store = page.get_by_role("button", name=re.compile("^Store"))
    expect(store).to_be_disabled()      # nobody says what kind of model this is
    expect(page.get_by_label("Uncensored")).to_be_checked()
    shot("5-store")
    page.get_by_label("Category").select_option("chat")
    expect(store).to_be_enabled()
    store.click()
    expect(page.locator("#job-state")).to_contain_text("Stored as number 3", timeout=60000)
    page.goto(base.split("#")[0] + "#/model?id=3")
    button = page.get_by_role("button", name="Save category")
    expect(button).to_be_disabled()
    page.locator("#category").select_option("vision")
    button.click()
    expect(page.get_by_text("Saved.")).to_be_visible()
    expect(page.locator("main .tags").first).to_contain_text("Vision")
    expect(page.locator("#shelves a", has_text="Vision")).to_be_visible()
    expect(page.locator("#shelves a", has_text="All models")).to_contain_text("3")
    shot("6-model")
    expect(page.locator("#job-state")).to_contain_text("up to date", timeout=30000)
    page.goto(base.split("#")[0] + "#/?category=vision")
    expect(page.locator("ul.models > li")).to_contain_text("owner/tiny-abliterated")

    page.set_viewport_size({"width": 375, "height": 800})
    for address, name in (("#/", "7-phone-vault"), ("#/model?id=3", "8-phone-model"), ("#/?category=chat", "9-phone-empty")):
        page.goto(base.split("#")[0] + address)
        page.wait_for_timeout(400)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{address} is wider than a phone"
        shot(name)


if __name__ == "__main__":
    demo = subprocess.Popen([ROOT / ".venv/Scripts/python", "-B", "-u", "tests/demo_web.py"], cwd=ROOT, stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "PORT": PORT, "FAKE_PAUSE": "0.01"})
    try:
        base = next(line.strip() for line in demo.stdout if "#token=" in line)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page, errors = browser.new_page(viewport={"width": 1366, "height": 900}), []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(12000)
            walk(page, base)
            browser.close()
        assert not errors, errors
        print("Categories and the storage group work in the browser.")
    finally:
        demo.terminate()
