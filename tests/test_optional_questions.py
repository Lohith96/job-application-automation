"""Every blank question is asked, and each answer lands on its own question.

The markup copies a live questionnaire: unnamed radios, no fieldsets, titles in plain divs, a slider that
always has a value, nothing marked required, and "Please complete all questions." after a blank step.
"""
import pytest
from playwright.sync_api import sync_playwright

from backend.apply import questions
from backend.apply.engine import ApplyEngine
from backend.apply.steps import final_control
from backend.db import init_db

QUESTIONNAIRE = """<style>.r{display:flex}.s input{width:100%}</style><div id=app></div><script>
const YN = ['Yes', 'No'];
const STEPS = [
 ['Employment Information', [
  ['EI-1', 'date', 'What is the earliest date you are available to work?'],
  ['EI-2', 'slider', 'What % of days are you willing to travel?'],
  ['EI-3', 'select', 'Desired Compensation (used only if required)', ['$80K', '$150K', '$200K'], 'Salary questions are only answered when required.'],
  ['EI-4', 'radio', 'Are you willing to relocate?', YN],
  ['EI-7', 'radio', 'Are you willing to relocate at your own expense?', YN],
  ['EI-5', 'text', 'Please list ALL licenses and certifications you currently hold.', null, "If you don't list it here, we can't inform employers."]]],
 ['Eligibility', [
  ['EG-1', 'radio', 'Are you at least 18 years of age?', YN],
  ['EG-2', 'radio', 'May we certify that you are able to perform the essential job functions?', YN]]],
 ['Voluntary Self-Identification', [
  ['SI-1', 'radio', 'What is your gender?', ['Male', 'Female', 'Prefer not to say']],
  ['SI-2', 'check', 'Which groups do you identify with?', ['Group one', 'Group two', 'Prefer not to say']]]]];
const answers = window.answers = {}, app = document.getElementById('app'); let step = 0; window.sent = 0;
function draw() {
  const [title, items] = STEPS[step], last = step === STEPS.length - 1;
  app.innerHTML = `<div class=stepTitle>${title}</div>` + items.map(([id, kind, text, options, help]) => `<div class=questionContainer>` +
    (kind === 'text' ? `<label for=${id} class=questionText>${text}</label><label for=${id} class=questionSubtext>${help}</label>`
      : `<div class=questionText>${text}</div>${help ? `<div class=questionSubtext>${help}</div>` : ''}`) + ({
    date: `<input type=date placeholder="MM/DD/YYYY" id=${id}>`,
    slider: `<div><div class=s><div><input type=range id=${id} min=0 max=100 step=1 value=0 aria-label="Percent value"><div></div></div><div>0%</div></div></div>`,
    select: `<select><option value="" disabled selected>Select one</option>${(options || []).map(o => `<option>${o}</option>`).join('')}</select>`,
    radio: `<div class=r>${(options || []).map(o => `<label data-value="${o}"><input type=radio value="${o}"><span>${o}</span></label>`).join('')}</div>`,
    check: `<div class=c>${(options || []).map((o, n) => `<label><input type=checkbox id=${id}-${n} value="${o}"><span>${o}</span></label>`).join('')}</div>`,
    text: `<textarea id=${id}></textarea>`})[kind] + '</div>').join('') +
    (last ? `<div><label><div><input type=checkbox name=tos></div><div>By clicking “Apply to Job” you confirm that you have read and agree to the Terms</div></label></div>` : '') +
    `<div id=error></div><button>Back</button><button id=go><span>${last ? 'Apply to Job' : 'Save &amp; Go to Next Section'}</span></button>`;
  [...app.querySelectorAll('.questionContainer')].forEach((box, n) => box.querySelectorAll('input,select,textarea').forEach(el => {
    el.addEventListener(el.type === 'range' ? 'input' : 'change', () => {
      const id = items[n][0];
      if (el.type === 'radio') box.querySelectorAll('input').forEach(r => r.checked = r === el);
      answers[id] = el.type === 'checkbox' ? [...box.querySelectorAll('input:checked')].map(b => b.value) : el.value;
    });
  }));
  document.getElementById('go').onclick = () => {
    const tos = document.querySelector('[name=tos]');
    if (items.some(([id]) => !answers[id]?.length) || (tos && !tos.checked)) {
      document.getElementById('error').textContent = 'Please complete all questions.'; return;
    }
    if (last) { window.sent++; app.textContent = 'Ladders is processing your application.'; } else { step++; draw(); }
  };
}
draw();</script>"""
FIRST = ["What is the earliest date you are available to work?", "What % of days are you willing to travel?",
         "Desired Compensation (used only if required)", "Are you willing to relocate?",
         "Are you willing to relocate at your own expense?", "Please list ALL licenses and certifications you currently hold."]
SAID = {FIRST[0]: "2030-06-03", FIRST[1]: "0", FIRST[2]: "$150K", FIRST[3]: "Yes", FIRST[4]: "No", FIRST[5]: "N.A.",
        "Are you at least 18 years of age?": "Yes",
        "May we certify that you are able to perform the essential job functions?": "Yes",
        "What is your gender?": "Prefer not to say", "Which groups do you identify with?": "Group one; Group two"}


@pytest.fixture
def page():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield browser.new_page()
        browser.close()


@pytest.fixture
def engine(monkeypatch):
    init_db()
    engine = ApplyEngine()
    engine._running = True
    engine.asked = []
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "paste")
    monkeypatch.setattr("backend.apply.engine.load_apply_profile", lambda *_: {})
    monkeypatch.setattr("backend.apply.engine.remembered_answer", lambda *_: "")
    monkeypatch.setattr("backend.apply.engine.load_answers", lambda: {})
    return engine


def reply(engine, monkeypatch, answer):
    """Answer each pause through the same call the question panel makes."""
    def drain(page):
        if engine.state.status != "questions":
            return
        fields = [dict(f) for f in engine.state.question_fields]
        engine.asked.append(fields)
        assert len(engine.asked) < 12, "asked in a loop"
        values = {f["question"]: answer(f) for f in fields}
        engine.submit_answers({q: v for q, v in values.items() if v}, [q for q, v in values.items() if not v],
                              question_id=engine.state.question_id, remember=False)
    monkeypatch.setattr(engine, "_drain_user_actions", drain)


def names(fields):
    return [f["question"] for f in fields]


def test_reads_each_question_by_its_title(page, engine):
    page.set_content(QUESTIONNAIRE)
    fields = engine._read_easy_apply_fields(page)
    assert [f["label"] for f in fields] == FIRST
    assert not any(f["value"] for f in fields)
    assert fields[3]["options"] == fields[4]["options"] == ["Yes", "No"]
    assert fields[1]["format"] == "0 to 100"


def test_asks_everything_and_fills_the_right_question(page, engine, monkeypatch):
    page.set_content(QUESTIONNAIRE)
    reply(engine, monkeypatch, lambda f: SAID[f["question"]])
    engine._complete_application_fields(page)
    assert sorted(names(engine.asked[0])) == sorted(FIRST) and len(engine.asked) == 1
    assert page.evaluate("answers") == {"EI-1": "2030-06-03", "EI-2": "0", "EI-3": "$150K", "EI-4": "Yes", "EI-7": "No", "EI-5": "N.A."}


def test_whole_questionnaire_reaches_review_and_submits_only_then(page, engine, monkeypatch):
    page.set_content(QUESTIONNAIRE)
    reply(engine, monkeypatch, lambda f: SAID.get(f["question"], "Yes"))
    engine._complete_application_fields(page)
    for title in ("Eligibility", "Voluntary Self-Identification"):
        assert final_control(page) is None
        assert engine._next_step(page, "Continue.")[0]
        assert page.locator(".stepTitle").inner_text() == title
        engine._complete_application_fields(page)
    asked = [q for fields in engine.asked for q in names(fields)]
    assert set(SAID) < set(asked) and len(asked) == len(set(asked)) == len(SAID) + 1
    assert page.evaluate("answers['SI-2']") == ["Group one", "Group two"]
    assert page.locator("[name=tos]").is_checked()
    assert page.evaluate("sent") == 0 and final_control(page).inner_text() == "Apply to Job"
    engine._review_approved = True
    engine._submit(page)
    assert page.evaluate("sent") == 1 and engine._application_succeeded(page)


def test_skip_is_kept_until_the_site_refuses_the_blank(page, engine, monkeypatch):
    page.set_content(QUESTIONNAIRE)
    travel = FIRST[1]
    reply(engine, monkeypatch, lambda f: "" if f["question"] == travel and not f["required"] else SAID[f["question"]])
    engine._complete_application_fields(page)
    engine._complete_application_fields(page)
    assert len(engine.asked) == 1 and "EI-2" not in page.evaluate("answers")
    advanced, note = engine._next_step(page, "Continue.")
    assert not advanced and travel in note
    engine._pause_for_unanswered_required(page)
    again = engine.asked[-1]
    assert names(again) == [travel] and again[0]["required"] and "did not accept" in again[0]["reason"]
    assert engine._next_step(page, "Continue.")[0]


def test_last_step_is_asked_before_review_and_again_if_refused(page, engine, monkeypatch):
    page.set_content(QUESTIONNAIRE.replace("let step = 0", "let step = 1"))
    monkeypatch.setattr(engine, "_fill_profile", lambda page: None)
    monkeypatch.setattr(engine, "_resume_sent", "resume.docx")
    monkeypatch.setattr(engine, "_review_once", lambda page: setattr(engine, "_review_approved", True))
    reply(engine, monkeypatch, lambda f: "" if "gender" in f["question"] and not f["required"] else SAID.get(f["question"], "Yes"))
    engine._complete_application_fields(page)
    engine._wait_for_review(page)
    assert len(engine.asked) == 2 and len(engine.asked[1]) == 3
    engine._submit(page)
    assert page.evaluate("sent") == 0 and "gender" in engine._note_blank_rejection(page, 0)
    assert [f["label"] for f in engine._unanswered_required_fields(page)] == ["What is your gender?"]
    engine._pause_for_unanswered_required(page)
    engine._review_approved = True
    engine._submit(page)
    assert page.evaluate("sent") == 1


def test_ai_cannot_answer_preferences_or_agreements(page, engine, monkeypatch):
    page.set_content(QUESTIONNAIRE)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_ask_model_for_answers", lambda items: {f["label"]: "Yes" for f in items})
    held = {f["label"] for f in engine._fill_pending_with_model(page, engine._unanswered_easy_apply_fields(page))}
    assert {FIRST[1], FIRST[3], FIRST[4]} <= held
    assert engine._unsupported_model_answer({"label": "I agree to the Terms"}, "Yes")


def test_optional_marked_fields_are_asked_but_site_preferences_are_not(page, engine, monkeypatch):
    page.set_content("""<form><label>Portfolio (optional) <input name=p aria-required=false></label>
      <label><input type=checkbox name=follow> Follow Acme</label>
      <label><input type=checkbox name=news> I agree to receive job news</label></form>""")
    reply(engine, monkeypatch, lambda f: "No" if f["options"] else "")
    engine._complete_application_fields(page)
    assert len(engine.asked) == 1
    assert names(engine.asked[0]) == ["Portfolio (optional)", "I agree to receive job news"]
    assert not page.locator("[name=news]").is_checked()


def test_slider_and_amount_answers():
    assert questions.slider_number("25%", "0 to 100") == "25"
    assert not questions.slider_number("150", "0 to 100") and not questions.slider_number("10 or 20", "0 to 100")
    assert questions.amount_option("$150,000", ["$80K", "$150K"]) == "$150K"


def test_a_step_with_only_questions_is_an_application(page, engine):
    page.set_content(QUESTIONNAIRE)
    assert engine._has_application_form(page)
    page.set_content("<label>Where?<input></label><label>Sort by<select><option>New</option></select></label><button>Next</button>")
    assert not engine._has_application_form(page)


def test_apply_to_job_on_a_posting_is_not_a_submission(page):
    page.set_content("<h1>Engineer</h1><button>Apply to Job</button>")
    assert final_control(page) is None
