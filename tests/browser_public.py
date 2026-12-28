"""Clicks through the categories on the public download site, in a real browser and on made-up models.

    python -B tests/browser_public.py [folder for screenshots]
"""
import os
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = "8398"
SITE = f"http://127.0.0.1:{PORT}/"


def walk(page, shot):
    shown = page.locator(".models > li")
    page.goto(SITE + "#/models")
    expect(page.locator(".kinds button")).to_have_text(["All5", "Chat2", "Coding1", "Vision1"])
    shot("list")
    chat = page.get_by_role("button", name="Chat")
    chat.click()
    expect(chat).to_have_attribute("aria-pressed", "true")
    expect(shown).to_have_count(2)
    assert "category=chat" in page.url, "the address keeps the choice"
    page.reload()
    expect(shown).to_have_count(2)
    page.locator(".models a").first.click()
    expect(page.get_by_text("refuse less")).to_be_visible()
    shot("model")
    page.get_by_role("link", name="All models").click()
    expect(shown).to_have_count(2)
    page.get_by_role("button", name="Clear the filters").click()
    expect(shown).to_have_count(5)
    assert "category" not in page.url
    page.get_by_label("Search by name").fill("uncensored")
    expect(shown).to_have_count(3)
    for address in ("#/", "#/models", "#/models?category=chat"):
        page.goto(SITE + address)
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{address} is wider than the screen"


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    demo = subprocess.Popen([ROOT / ".venv/Scripts/python", "-B", "-u", "tests/demo_public.py"], cwd=ROOT,
                            stdout=subprocess.PIPE, text=True, env={**os.environ, "PORT": PORT})
    try:
        demo.stdout.readline()
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for scheme, width in (("light", 1300), ("dark", 1300), ("light", 375)):
                page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=scheme, reduced_motion="reduce")
                page.set_default_timeout(20000)
                page.on("pageerror", lambda e: errors.append(str(e)))
                walk(page, lambda name: folder and page.screenshot(path=folder / f"{scheme}-{width}-{name}.png", full_page=True))
                page.close()
            browser.close()
        assert not errors, errors
        print("Categories work on the public site.")
    finally:
        demo.terminate()
