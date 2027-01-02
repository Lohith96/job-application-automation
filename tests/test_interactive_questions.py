import socket
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from backend import main
from backend.db import init_db
from backend.apply.engine import ApplyEngine
from backend.apply.answers import question_caution, load_answers
from backend.paths import FRONTEND_DIST


def test_cautious_answers_and_stale_batches(monkeypatch):
    engine = ApplyEngine()
    q = "Will you need sponsorship?"
    saved = {"work authorization": "Need Sponsorship", "will you need sponsorship": "No"}
    assert "disagree" in question_caution(q, saved)
    monkeypatch.setattr("backend.apply.engine.load_answers", lambda: saved)
    assert engine._known_easy_apply_answer({"label": q}, {}) == ""
    assert question_caution("Can you work without employer sponsorship?", {})
    assert not question_caution("First name", {})
    written = []
    monkeypatch.setattr("backend.apply.engine.remember_answers", written.append)
    engine._set(status="questions", questions=[q], question_id="new",
                question_fields=[dict(question=q, required=True, options=["Yes", "No"])])
    with pytest.raises(RuntimeError):
        engine.submit_answers({q: "Yes"}, question_id="old")
    with pytest.raises(RuntimeError):
        engine.submit_answers({q: "maybe"}, question_id="new")
    engine.submit_answers({q: "Yes"}, question_id="new", remember=False)
    assert engine._known_easy_apply_answer({"label": q}, {}) == "Yes"
    assert not written
    engine._set(status="questions", questions=[q], question_id="again")
    engine.submit_answers({q: "Yes"}, question_id="again", remember=True)
    assert written == [{q: "Yes"}]


@pytest.mark.skipif(not (FRONTEND_DIST / "index.html").exists(), reason="Build the React app before browser tests")
def test_assistant_ui_to_browser_follow_up(monkeypatch):
    init_db()
    engine = ApplyEngine()
    monkeypatch.setattr(main, "ENGINE", engine)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    engine._set(status="filling", job_id="local-assistant-test")
    saved = load_answers()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(main.app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(.05)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            form = browser.new_page()
            form.set_content("""<h2 data-automation-id="progressBarActiveStep">Application Questions</h2>
                <div data-automation-id="formField-travel"><label>Are you willing to travel?*</label>
                <div role="grid"><label><input type="checkbox" onchange="follow.hidden=!this.checked">Yes</label>
                <label><input type="checkbox">No</label></div></div>
                <label hidden id="follow">What percentage are you willing to travel?<input required name="percent"></label>
                <button data-automation-id="pageFooterNextButton" onclick="document.title='Submitted'">Submit</button>""")
            ui = browser.new_page(viewport={"width": 390, "height": 780})
            ui.set_default_timeout(6000)
            errors = []
            ui.on("pageerror", lambda exc: errors.append(str(exc)))
            ui.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
            def click(name):
                ui.get_by_role("button", name=name, exact=True).click()
            for i, answer in enumerate(("Yes", "25%")):
                field = next(f for f in engine._read_easy_apply_fields(form) if not f["value"])
                label = field["label"]
                def respond():
                    if not i:
                        click("No")
                        click("Review answers")
                        ui.locator(".answer-summary button").click()
                        ui.get_by_label("Correction request").fill("why")
                        click("Send")
                        ui.get_by_role("log").get_by_text("This depends on your circumstances", exact=False).wait_for()
                        ui.get_by_label("Correction request").fill("Yes")
                        click("Send")
                    else:
                        ui.locator(".answer-steps textarea").fill(answer)
                        click("Review answers")
                    click("Apply answers and continue")
                # Drive the UI while the browser worker is waiting for an answer.
                def process(page):
                    if not engine._resume_event.is_set():
                        respond()
                        ui.wait_for_function("!document.querySelector('.answer-steps')")
                monkeypatch.setattr(engine, "_idle_capture", process)
                engine._pause_for_questions(form, [label], [field])
                assert engine._answers[label] == answer
                assert engine._fill_easy_apply_field_once(form, field, answer)
            engine._set(status="review", message="Ready for review")
            assert form.locator("[name=percent]").input_value() == "25%"
            assert not errors
            assert form.title() != "Submitted"
            # Answers are kept for later applications unless the user unticks the box.
            kept = {key: value for key, value in load_answers().items() if saved.get(key) != value}
            assert kept == {"are you willing to travel": "Yes", "what percentage are you willing to travel": "25%"}
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=4)
        sock.close()
