"""LinkedIn shows a Continue popup before it opens an employer's site. It must not cost 30 seconds."""
import time

import pytest
from playwright.sync_api import sync_playwright

from backend.apply import engine as engine_module
from backend.apply.engine import ApplyEngine

JOB = """<h1>Platform Engineer</h1><button id=apply onclick="window.applies=(window.applies||0)+1;
  setTimeout(()=>document.getElementById('cover').hidden=false,%d)">Apply</button>
<div id=cover hidden style="position:fixed;inset:0;background:#0008"><div role=dialog style="background:#fff;margin:200px">
<h2>Share your profile?</h2><button onclick="%s">Continue</button></div></div><style>[hidden]{display:none!important}</style>"""
NEW_TAB = "window.open('https://employer.test/job')"
SAME_TAB = "location.href='https://employer.test/job'"


@pytest.mark.parametrize("target", [NEW_TAB, SAME_TAB], ids=["new-tab", "same-tab"])
@pytest.mark.parametrize("already_open", [True, False])
def test_continue_is_clicked_as_soon_as_it_appears(monkeypatch, target, already_open):
    engine = ApplyEngine()
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_save_apply_links", lambda url: None)
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    engine._apply_url = "https://www.linkedin.com/jobs/view/4500000001"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        context.route("**/*", lambda route: route.fulfill(
            content_type="text/html", body=JOB % (400, target) if "linkedin" in route.request.url else
            "<form><label>First name <input required></label><label>Email <input type=email required></label><button>Submit application</button></form>"))
        page = context.new_page()
        engine._context, engine._page = context, page
        page.goto(engine._apply_url)
        if already_open:
            page.click("#apply")
            page.wait_for_selector("[role=dialog]")
        started = time.monotonic()
        result = engine._open_application(page)
        took = time.monotonic() - started
        assert result.url == "https://employer.test/job"
        assert took < 8, f"opening the employer's page took {took:.1f}s"
        if target is NEW_TAB:
            assert page.evaluate("window.applies") == 1
        assert len(context.pages) == (2 if target is NEW_TAB else 1)
        print(f"took {took:.1f}s")
        browser.close()


def test_a_slow_new_tab_is_awaited(monkeypatch):
    """The address before the click is not proof that the posting opened in the same tab."""
    engine = ApplyEngine()
    monkeypatch.setattr(engine, "_save_apply_links", lambda url: None)
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        body = JOB % (0, "setTimeout(()=>window.open('/posting'),900)")
        context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=body))
        page = context.new_page()
        engine._context, engine._page = context, page
        page.goto("https://board.test/job")
        page.click("#apply")
        page.wait_for_selector("[role=dialog]")
        assert engine._click_continue_handoff(page).url == "https://board.test/posting"
        browser.close()
