"""A popup in front of the form must be answered first, whatever site shows it."""
import threading
import time

import pytest
from playwright.sync_api import sync_playwright

from backend.ai.adapter import AIAdapter
from backend.apply import engine as engine_module, popups
from backend.apply.engine import ApplyEngine

# The nested dialog, hidden input and second upload are copied from a live Paylocity application.
PAGE = """<style>.modal{position:fixed;inset:0;z-index:9;background:#0008}</style><p>Step 1 of 4</p>
<input type=file id=second style="display:none"><button>Select Resume to Upload</button>
<form><label>First Name (required) <input id=first></label><label>Last Name (required) <input id=last></label>
<label>Email Address (required) <input id=mail type=email></label></form><button>Next Step</button>
<div class=modal role=dialog id=outer><div role=dialog aria-hidden=true style="margin:250px auto;width:400px;height:220px;background:#fff">%s</div></div>"""
RESUME = """<h2>Apply with resume</h2><p>Upload your resume and we'll automatically fill out your application</p>
<input type=file accept=".doc,.docx,.pdf" style="display:none" onchange="window.sent=(window.sent||0)+1;
 setTimeout(()=>{document.getElementById('outer').remove();document.getElementById('first').value='Casey'},600)"><button>Upload Resume</button>"""


@pytest.fixture
def app(monkeypatch, tmp_path):
    engine = ApplyEngine()
    resume = tmp_path / "Casey_resume.docx"
    resume.write_bytes(b"resume")
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    monkeypatch.setattr(engine_module, "load_apply_profile", lambda path="": {"full_name": "Casey Applicant", "email": "casey@apply.test"})
    monkeypatch.setattr(AIAdapter, "complete", lambda self, prompt: pytest.fail("this popup needs no AI"))
    engine._resume_path = str(resume)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        engine._limit_waits(context)
        context.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<p>empty</p>"))
        page = context.new_page()
        page.goto("https://jobs.employer.test/apply")
        engine._context, engine._page = context, page
        engine._set(status="filling", job_id="popup", message="")
        yield engine, page, monkeypatch
        browser.close()


def show(page, inner):
    page.set_content(PAGE % inner)


def test_resume_popup_gets_the_resume_before_any_typing(app):
    engine, page, _ = app
    show(page, RESUME)
    started = time.monotonic()
    engine._upload_resume(page, engine._resume_path)
    engine._fill_profile(page)
    assert time.monotonic() - started < 10
    assert page.evaluate("window.sent") == 1 and page.locator("#second").evaluate("e => e.files.length") == 0
    assert page.locator("#mail").input_value() == "casey@apply.test"


def test_asking_the_bot_to_upload_works_behind_a_popup(app):
    engine, page, _ = app
    show(page, RESUME)
    engine._set(status="paused", wall="chat")
    done, reply = engine.upload_from_chat(page)
    assert done and "Uploaded Casey_resume.docx" in reply


def test_the_bot_is_heard_while_fields_are_being_filled(app):
    """A request used to wait behind 30 seconds per covered field, then time out."""
    engine, page, _ = app
    show(page, RESUME)
    replies = []
    asked = threading.Thread(target=lambda: replies.append(
        engine.chat.ask(engine.state.session_id, "it is asking to upload the resume, first upload the resume")["reply"]))
    asked.start()
    time.sleep(0.3)
    engine._fill_profile(page)
    asked.join(20)
    assert replies and "Casey_resume.docx" in replies[0] and "uploaded" in replies[0].lower(), replies
    assert page.evaluate("window.sent") == 1


@pytest.mark.parametrize("caption", ["Close", "No thanks", "×"])
def test_a_plain_popup_is_closed(app, caption):
    engine, page, _ = app
    show(page, f"<p>Get job alerts by text</p><button onclick=\"document.getElementById('outer').remove()\">{caption}</button>")
    assert engine._clear_popup(page) and popups.find(page) is None


def test_the_ai_chooses_when_no_button_is_obvious(app):
    engine, page, monkeypatch = app
    show(page, "<p>You have a saved draft</p><button onclick=\"document.title='fresh';document.getElementById('outer').remove()\">Start fresh</button>"
               "<button onclick=\"document.title='bad'\">Cancel application</button>")
    asked = []
    monkeypatch.setattr(AIAdapter, "complete", lambda self, prompt: asked.append(prompt) or '{"action":"click","target":"Start fresh"}')
    assert engine._clear_popup(page) and page.title() == "fresh"
    assert "Cancel application" not in asked[0].split("INPUT:")[1].split('"controls"')[1].split("]")[0]


@pytest.mark.parametrize("inner", [
    "<p>By continuing you agree to the Terms</p><button onclick=\"document.title='bad'\">Close</button>",
    "<p>You have already applied to this job</p><button onclick=\"document.title='bad'\">Close</button>",
    "<p>Upload your resume</p><label><input type=checkbox>I agree to the terms</label><input type=file onchange=\"document.title='bad'\">",
])
def test_personal_decisions_are_left_to_the_user(app, inner):
    engine, page, monkeypatch = app
    show(page, inner)
    paused = []
    monkeypatch.setattr(engine, "_pause_for_manual", lambda page, message, wizard=False, assist=True: paused.append(message) if not assist else pytest.fail("the AI may not decide this"))
    assert not engine._clear_popup(page)
    assert len(paused) == 1 and "popup" in paused[0] and page.title() == ""


def test_forms_and_spinners_are_not_popups(app):
    _, page, _ = app
    for inner in ("<label>First name <input></label><button>Next</button>", "<p>Loading</p>", "<label>Password <input type=password></label><button>Log in</button>"):
        show(page, inner)
        assert popups.find(page) is None
