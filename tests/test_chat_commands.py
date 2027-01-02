"""Ordinary requests typed to the application assistant."""
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from backend.ai.adapter import AIAdapter
from backend.apply import commands
from backend.apply import engine as engine_module
from backend.apply.engine import ApplyEngine

FORM = """<h2>Eligibility</h2><form onsubmit="return false">
<label>First name <input id=first value="Casey" required></label><label>City <input id=city value="Boston"></label>
<label>Desired salary <input id=salary value="120000"></label><label>LinkedIn URL <input id=link></label>
<label>Phone <input id=phone></label>
<fieldset><legend>Are you willing to relocate?</legend><label><input type=radio name=move value=Yes>Yes</label>
<label><input type=radio name=move value=No checked>No</label></fieldset>
<label>Notice period <select id=notice><option>Select</option><option>Immediately</option><option>2 weeks</option></select></label>
<button type=button onclick="document.title='back';document.querySelector('h2').innerText='Contact'">Back</button>
<button type=button onclick="document.title='next';document.querySelector('h2').innerText='Work'">Save & Continue</button></form>"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def chat(browser, monkeypatch):
    engine, page = ApplyEngine(), browser.new_page()
    page.set_content(FORM)
    engine._page = page
    monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30: fn(page))
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(AIAdapter, "complete_json", lambda self, prompt: pytest.fail("this request does not need the AI"))
    engine._set(status="paused", wall="wizard", job_id="chat", message="The site did not move on.")
    yield engine, page, lambda text: engine.chat.ask(engine.state.session_id, text)
    page.close()


@pytest.mark.parametrize("text,field,value", [
    ("use 150k for salary", "#salary", "150000"), ("set salary to 150k", "#salary", "150000"),
    ("city should be Austin not Boston", "#city", "Austin"), ("change city from Boston to Denver", "#city", "Denver"),
    ("I can start immediately", "#notice", "Immediately"), ("my notice period is two weeks", "#notice", "2 weeks"),
    ("the city is wrong it should be Reno", "#city", "Reno"), ("fill the first name with Casey please", "#first", "Casey"),
    ("my city is incorrect, change it to Reno please", "#city", "Reno"), ("remove the salary", "#salary", ""), ("clear the city field", "#city", ""),
])
def test_edits(chat, text, field, value):
    engine, page, ask = chat
    ask(text)
    assert page.locator(field).input_value() == value
    assert page.locator("#first").input_value() == "Casey"


def test_two_edits_in_one_sentence(chat):
    engine, page, ask = chat
    ask("set relocation to yes and city to Miami")
    assert page.locator("#city").input_value() == "Miami" and page.locator("[value=Yes]").is_checked()


def test_cleared_field_stays_blank_and_required_field_is_kept(chat):
    engine, page, ask = chat
    engine._answers["City"] = "Boston"
    ask("clear the city")
    engine._fill_saved_answers(page)
    assert page.locator("#city").input_value() == ""
    assert "required" in ask("clear first name")["reply"] and page.locator("#first").input_value() == "Casey"


@pytest.mark.parametrize("text", ["my city is wrong", "the city is not correct", "city is missing"])
def test_a_complaint_is_not_a_value(chat, text):
    engine, page, ask = chat
    assert "What should City be?" in ask(text)["reply"]
    assert page.locator("#city").input_value() == "Boston"


def test_saved_value(chat, monkeypatch):
    engine, page, ask = chat
    monkeypatch.setattr(engine, "_known_value_for_label", lambda label, field=None: "4155550133" if label == "Phone" else "")
    ask("use my saved phone")
    assert page.locator("#phone").input_value() == "4155550133"


@pytest.mark.parametrize("text", ["go to previous step", "go back to the previous page", "back", "please go back"])
def test_back_goes_back_and_waits(chat, text):
    engine, page, ask = chat
    ask(text)
    assert page.title() == "back" and engine._hold and not engine._resume_event.is_set()


def test_pause_stays_after_going_back(chat):
    engine, page, _ = chat
    engine._hold = "Went back a step."
    threading.Timer(3.5, engine._resume_event.set).start()
    seen = []
    engine._idle_capture = lambda page: seen.append((engine.state.status, engine.state.wall))
    page.evaluate("document.querySelector('h2').innerText='Contact'")
    started = time.monotonic()
    engine._pause_for_manual(page, "Check", wizard=True)
    assert time.monotonic() - started > 2.8 and seen[-1] == ("paused", "manual")


@pytest.mark.parametrize("text", ["yes", "ok", "move forward", "yes, go ahead"])
def test_plain_yes_continues_only_a_pause(chat, text):
    engine, page, ask = chat
    ask(text)
    assert engine._resume_event.is_set() or page.title() == "next"
    assert not engine._review_approved


def test_yes_never_approves_a_review(chat):
    engine, page, ask = chat
    engine._set(status="review", wall=None)
    assert "Only you can approve" in ask("yes")["reply"]
    assert not engine._resume_event.is_set() and not engine._review_approved


def test_reports_and_stop(chat):
    engine, page, ask = chat
    assert "City = Boston" in ask("what did you fill?")["reply"]
    assert "did not move on" in ask("why did you stop?")["reply"]
    assert "Stopped" in ask("stop the application")["reply"]
    assert engine.state.status == "stopped" and page.title() == ""


def test_ai_cannot_fill_a_field_the_user_did_not_mention(chat, monkeypatch):
    engine, page, ask = chat
    monkeypatch.setattr(AIAdapter, "complete_json", lambda self, prompt: {"index": 0, "value": "purple"})
    assert "Which field" in ask("purple is nice")["reply"]
    assert page.locator("#first").input_value() == "Casey"


def test_fetch_request(chat):
    engine, page, ask = chat
    engine._shared_linkedin = True
    assert "action" not in ask("fetch new jobs")
    engine._set(status="applied")
    assert ask("fetch new jobs")["action"] == "fetch_jobs"
    assert "submitted" in ask("change my city to Denver")["reply"]


@pytest.mark.parametrize("text", ["don't stop", "stop asking me about salary", "my last job was a backend role", "do not go back", "get my job title right"])
def test_similar_sentences_are_not_commands(text):
    assert not (commands.wants_stop(text) or commands.wants_back(text) or commands.wants_fetch(text) or commands.wants_go_on(text))


@pytest.mark.parametrize("text,choice", [("not a veteran", "I am not a veteran"), ("veteran", ""), ("I am not a veteran", "I am not a veteran")])
def test_option_never_drops_a_not(text, choice):
    assert commands.match_option(text, ["I am a veteran", "I am not a veteran"]) == choice
    assert commands.match_option("not a veteran", ["Veteran", "Other"]) == ""


def test_fetch_works_after_an_application(monkeypatch, tmp_path):
    """The run used to hold the LinkedIn window for good after submitting."""
    from backend import linkedin_signed as signed

    session = signed.LinkedInSession()
    monkeypatch.setenv("LINKEDIN_HEADLESS", "1")
    monkeypatch.setattr(signed, "DATA_DIR", tmp_path)
    monkeypatch.setattr(engine_module, "SESSION", session)
    monkeypatch.setattr(engine_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(session, "_cookies_signed_in", lambda: True)
    monkeypatch.setattr(signed, "employment_filter_selected", lambda page, job_type="F": True)
    cards = "".join(f'<div componentkey="job-card-component-ref-450000000{i}">Cloud Engineer {i}\nAcme\nRemote</div>' for i in range(4))

    def serve():
        session._launch()
        session._context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=f"<body>{cards}</body>"))

    session._call(serve)
    engine = ApplyEngine()
    for name in ("_wait_if_wall", "_consult_page", "_advance_resume_start", "_upload_resume", "_fill_profile", "_complete_application_fields",
                 "_verify_filled_fields", "_pause_for_unanswered_required", "_wait_for_review", "_submit", "_wait_for_confirmation", "_pace",
                 "_capture_live", "_save_apply_links"):
        monkeypatch.setattr(engine, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "_resume_start", lambda page: True)
    monkeypatch.setattr(engine, "_still_on_linkedin_job", lambda page: False)
    monkeypatch.setattr(engine, "_application_succeeded", lambda page: True)
    monkeypatch.setattr(engine_module, "increment_daily_apply", lambda: None)
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    gate = threading.Event()

    def employer(page):
        tab = page.context.new_page()
        tab.goto("https://employer.test/thanks")
        page.close()  # Only the confirmation is left open.
        engine._page = session._page = tab
        gate.wait(20)
        return tab

    monkeypatch.setattr(engine, "_open_application", employer)
    try:
        engine.start(job_id="missing", apply_url="https://www.linkedin.com/jobs/view/4500000000", resume_path="r.docx", jd_text="")
        started = time.monotonic()
        with pytest.raises(signed.LinkedInBusy):
            session.search_page1()
        assert time.monotonic() - started < 2, "a busy window must answer at once"
        gate.set()
        assert engine._apply_done.wait(20) and engine.state.status == "applied", engine.state.message
        assert len(session.search_page1()) == 4
        urls = session._call(lambda: [page.url for page in session._context.pages])
        assert "https://employer.test/thanks" in urls, "the confirmation stays open"
    finally:
        gate.set()
        session.close()


@pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")
def test_typed_replies_to_an_open_question(tmp_path):
    module = (Path(__file__).parent.parent / "frontend/src/readAnswer.js").as_uri()
    script = tmp_path / "check.mjs"
    script.write_text(f"import {{readAnswer as r}} from {module!r};" + """
const yn = {options: ["Yes", "No"]}, vet = {options: ["I am a veteran", "I am not a veteran"]};
const many = {kind: "checkboxes", options: ["AWS", "Azure", "GCP"]};
const cases = [["yes I can", yn, "Yes"], ["my answer is no", yn, "No"], ["maybe", yn, "unclear"], ["not a veteran", vet, "unclear"],
  ["two weeks", {options: ["1 week", "2 weeks"]}, "2 weeks"], ["AWS and Azure", many, "AWS; Azure"], ["AWS and Oracle", many, "unclear"],
  ["30%", {input_type: "range"}, "30"], ["1/5/2027", {input_type: "date"}, "2027-01-05"], ["skip the rest", yn, "skip-all"],
  ["go back", yn, "back"], ["set city to Denver", {}, "other"], ["what is this?", {}, "other"], ["Happy to travel", {}, "Happy to travel"]];
for (const [text, field, want] of cases) {
  const got = r(text, field);
  if ((got.value ?? got.type) !== want) { console.error(text, got); process.exitCode = 1; }
}""", encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
