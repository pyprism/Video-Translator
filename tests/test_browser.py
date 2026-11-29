"""The htmx interface in a real browser: Brave if installed, otherwise Playwright's Chromium.

BROWSER_PATH selects another Chromium-based browser; BROWSER=firefox uses Playwright's Firefox.
"""
import os
import re
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from app import pipeline
from app.main import app
from tests import sql
from tests.conftest import wait

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

BRAVE = ["/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", "/usr/bin/brave-browser"]


@pytest.fixture(scope="module")
def server():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    instance = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=instance.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not instance.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    instance.should_exit = True
    thread.join(10)
    sock.close()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            if os.environ.get("BROWSER") == "firefox":
                instance = p.firefox.launch()
            else:
                path = os.environ.get("BROWSER_PATH") or next((b for b in BRAVE if Path(b).exists()), None)
                instance = p.chromium.launch(executable_path=path)
        except sync_api.Error as e:
            if os.environ.get("REQUIRE_BROWSER"):
                raise
            pytest.skip(f"no browser: {str(e).splitlines()[0]}")
        yield instance
        instance.close()


@pytest.fixture
def page(browser, server):
    context = browser.new_context(base_url=server)
    page = context.new_page()
    page.set_default_timeout(15000)
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: m.type == "error" and "Content Security Policy" in m.text
            and problems.append(m.text))
    page.on("dialog", lambda d: d.accept())
    page.goto("/login")
    page.get_by_label("Password").fill("test-password")
    page.get_by_role("button", name="Log in").click()
    expect(page.get_by_role("heading", name="Upload")).to_be_visible()
    yield page
    context.close()
    assert not problems


def choose(page, *files):
    page.get_by_label("Translate to").select_option("")       # upload only
    page.locator("input[type=file]").set_input_files(
        [{"name": name, "mimeType": "application/octet-stream", "buffer": data} for name, data in files])
    page.get_by_role("button", name="Upload").click()


def test_upload_translate_share_rename_delete(page, browser, png, fake_models):
    choose(page, ("pic.png", png.read_bytes()))
    page.locator(".tile .name", has_text="pic").click()
    page.get_by_label("Translate to").select_option("en")
    page.get_by_role("button", name="Translate", exact=True).click()
    expect(page.get_by_alt_text("Translated picture")).to_be_visible()      # polled until done

    original = page.locator("section.card").first
    original.get_by_role("button", name="Create public link").click()
    link = original.get_by_label("Public link").input_value()
    visitor = browser.new_context().new_page()
    visitor.goto(link)
    expect(visitor.get_by_role("link", name="Download")).to_be_visible()

    original.get_by_text("Edit title").click()
    original.get_by_label("Title").fill("নতুন নাম")
    original.get_by_role("button", name="Save").click()
    expect(page.get_by_role("heading", name="নতুন নাম")).to_be_visible()

    original.get_by_role("button", name="Revoke").click()
    expect(original.get_by_role("button", name="Create public link")).to_be_visible()
    visitor.reload()
    expect(visitor.get_by_role("heading", name="Link not found")).to_be_visible()
    visitor.context.close()

    original.get_by_role("button", name="Delete", exact=True).click()
    expect(page.get_by_text("Nothing here yet.")).to_be_visible()


def test_partial_upload_shows_saved_files_and_the_error(page, png):
    choose(page, ("good.png", png.read_bytes()), ("bad.txt", b"x"))
    expect(page.locator(".tile .name", has_text="good")).to_be_visible()
    expect(page.get_by_role("alert")).to_contain_text("bad.txt: unsupported file type")
    page.reload()
    expect(page.get_by_role("alert")).to_be_hidden()
    choose(page, ("bad.txt", b"x"))
    expect(page.get_by_role("alert")).to_contain_text("unsupported file type")


def test_search_and_cancel(page, png, fake_models, monkeypatch):
    def slow(prompt, audio=None):
        pipeline.CANCEL.wait(60)
        raise pipeline.Cancelled("Cancelled")

    monkeypatch.setattr(pipeline, "ollama_chat", slow)
    choose(page, ("apple.png", png.read_bytes()), ("banana.png", png.read_bytes()))
    expect(page.locator(".tile")).to_have_count(2)
    page.get_by_label("Search titles").fill("banana")
    page.get_by_role("button", name="Search").click()
    expect(page.locator(".tile")).to_have_count(1)
    page.locator(".tile .name").click()
    page.get_by_role("button", name="Translate", exact=True).click()
    page.get_by_role("button", name="Cancel", exact=True).click()
    expect(page.locator("p.err", has_text=re.compile("^Cancelled$"))).to_be_visible()
    assert wait(sql.one("SELECT id FROM translations")["id"])["stage"] == "Cancelled"


def test_deleted_translation_leaves_the_page_and_failed_upload_hides_progress(page, png, fake_models, monkeypatch):
    def slow(prompt, audio=None):
        pipeline.CANCEL.wait(60)
        raise pipeline.Cancelled("Cancelled")

    monkeypatch.setattr(pipeline, "ollama_chat", slow)
    choose(page, ("bad.txt", b"x" * 200_000))
    expect(page.get_by_role("alert")).to_contain_text("unsupported file type")
    expect(page.locator("#upload-progress")).to_be_hidden()

    choose(page, ("pic.png", png.read_bytes()))
    page.locator(".tile .name", has_text="pic").click()
    page.get_by_role("button", name="Translate", exact=True).click()
    cancel = page.get_by_role("button", name="Cancel", exact=True)
    expect(cancel).to_be_visible()
    sql.execute("DELETE FROM translations")        # as if deleted from another tab
    expect(cancel).to_be_hidden()                  # the next poll removes the card
    expect(page.get_by_role("alert")).to_be_hidden()
    pipeline.CANCEL.set()                          # let the orphaned job end
