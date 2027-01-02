"""Steps a returning applicant sees: saved answers as plain text, with no headings and no inputs."""
import pytest
from playwright.sync_api import sync_playwright

from backend.apply.engine import ApplyEngine
from backend.apply.steps import click_next, final_control, step_signature
from backend.db import init_db

PAGE = """<div class=menu><div>Resume</div><div>Contact Information</div><div>Employment Information</div><div>Eligibility</div></div>
<div id=step></div><div class=foot><button>Back</button><button id=go onclick="setTimeout(go, 400)"><span>Save &amp; Go to Next Section</span></button></div>
<script>
const row = (q, a) => `<div class=questionContainer><div class=questionText>${q}</div><div class=questionAnswer>${a}</div></div>`;
const STEPS = ['<div>Your resume</div><div>Casey_resume.docx</div><div>Cover Letter (Optional)</div>',
  row('First Name', 'Casey') + row('Personal Email', 'casey@apply.test') + row('Mobile Phone', '415-014-8821') + row('Home Zip Code', '94105'),
  row('Are you willing to relocate?', 'Yes') + row('Desired Compensation', '$150K')];
let at = 0; const draw = () => { step.innerHTML = STEPS[at]; if (at === 2) document.querySelector('#go span').textContent = 'Apply to Job'; };
function go() { MOVE } draw();</script>"""


@pytest.fixture
def page():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield browser.new_page()
        browser.close()


def test_text_only_steps_advance_with_one_click_each(page):
    page.set_content(PAGE.replace("MOVE", "at += 1; draw()"))
    for wanted in ("Home Zip Code", "Desired Compensation"):
        assert final_control(page) is None
        advanced, note = click_next(page)
        assert advanced, note
        assert wanted in page.locator("#step").inner_text()
    assert page.evaluate("at") == 2
    assert final_control(page).inner_text() == "Apply to Job"


@pytest.mark.parametrize("move", [
    "",
    "step.insertAdjacentHTML('beforeend', '<div>Please complete all questions.</div><div>Check the form again.</div>')",
    "step.children[1].textContent = 'Uploading resume now'",
    "step.insertAdjacentHTML('beforeend', '<div role=alert>Something failed. <b>Try again</b></div>')",
])
def test_messages_and_status_changes_are_not_a_new_step(page, move):
    page.set_content(PAGE.replace("MOVE", move))
    before = step_signature(page)
    page.locator("#go").click()
    page.wait_for_timeout(600)
    assert step_signature(page) == before


def test_posting_with_a_separate_back_button_is_not_final(page):
    page.set_content("<div><div><div><button>Back</button></div></div></div><h1>Engineer</h1><main><div><button>Apply to Job</button></div></main>")
    assert final_control(page) is None


@pytest.fixture
def engine(monkeypatch):
    init_db()
    engine = ApplyEngine()
    engine._running = True
    engine._resume_sent = "Casey_resume.docx"
    engine.paused, engine.asked = [], []
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "paste")
    monkeypatch.setattr(engine, "_fill_profile", lambda page: None)
    monkeypatch.setattr("backend.apply.engine.load_apply_profile", lambda *_: {})
    monkeypatch.setattr("backend.apply.engine.load_answers", lambda: {})
    monkeypatch.setattr("backend.apply.engine.remembered_answer", lambda *_: "")
    monkeypatch.setattr(engine, "_review_once", lambda page: setattr(engine, "_review_approved", True))

    def drain(page):
        if engine.state.status == "questions":
            engine.asked.append(list(engine.state.questions))
            engine.submit_answers({q: "94105" for q in engine.state.questions}, question_id=engine.state.question_id, remember=False)
        elif engine.state.status == "paused":
            engine.paused.append(engine.state.message)
            engine.on_pause(page)
    engine.on_pause = lambda page: engine._stop_event.set()
    monkeypatch.setattr(engine, "_drain_user_actions", drain)
    return engine


def test_saved_steps_run_to_review_without_the_user(page, engine):
    page.set_content(PAGE.replace("MOVE", "at += 1; draw()"))
    engine._wait_for_review(page)
    assert not engine.paused and not engine.asked and engine._review_approved
    assert page.evaluate("at") == 2


def test_ignored_click_is_retried_without_the_user(page, engine):
    page.set_content(PAGE.replace("MOVE", "window.n = (window.n || 0) + 1; if (n === 2) return; at += 1; draw()"))
    engine._wait_for_review(page)
    assert not engine.paused and page.evaluate("at") == 2


def test_refused_answer_becomes_a_question(page, engine):
    page.set_content("""<div class=field><label>Badge code <input name=badge value=1></label><div class=error id=e></div></div>
      <button onclick="if (document.querySelector('input').value === '94105') document.body.innerHTML =
        '<h2>Review</h2><button>Submit application</button>'; else e.textContent = 'Enter five digits'">Next</button>""")
    engine._wait_for_review(page)
    assert engine.asked == [["Badge code"]] and not engine.paused and engine._review_approved


def test_pause_ends_by_itself_when_the_page_moves(page, engine):
    page.set_content(PAGE.replace("MOVE", ""))
    engine.on_pause = lambda p: p.evaluate("at = 1; draw()")
    engine._pause_for_manual(page, "Stuck", wizard=True)
    assert engine.state.status == "filling" and engine.paused


def test_pause_ends_when_next_becomes_available(page, engine):
    page.set_content("<h2>Details</h2><button disabled>Next</button>")
    engine.on_pause = lambda p: p.locator("button").evaluate("el => el.disabled = false")
    engine._pause_for_manual(page, "Next is disabled.", wizard=True)
    assert engine.state.status == "filling" and engine.paused
