"""An answer the user gave is applied or explained. It is never asked for again and again."""
import pytest
from playwright.sync_api import sync_playwright

from backend.apply import engine as engine_module
from backend.apply.engine import ApplyEngine

# Copied from a live Paylocity form: captions are not linked to their boxes, and clicking the middle of an option does nothing.
OPTION = """<label aria-labelledby="{0}-l" onclick="if(event.target===this||event.target.id==='gap')event.preventDefault()">
<div style="display:flex;width:500px"><div><input type=radio name="info.how" value="{0}" label="{0}" onchange="rebuild(this)"></div><div id="{0}-l">{0}</div><div id=gap style="flex:1;height:20px"></div></div></label>"""
# The site replaces an option with a new copy once it is selected.
REBUILD = """<script>function rebuild(e){window.picks=(window.picks||0)+1;const n=e.cloneNode();n.removeAttribute('data-studio-key');e.replaceWith(n);n.checked=true}</script>"""
FORM = REBUILD + """<p>Step 1 of 4</p><div><label for=x1><span>First Name <em>(required)</em></span></label><div><input id=first required value=Casey></div></div>
<div><label for=x2><span>Middle Name</span></label><div><input id=middle></div></div>
<label for="info.how"><span>How did you hear about us?<em>(optional)</em></span><div role=radiogroup aria-required=false>""" + "".join(
    OPTION.format(name) for name in ("Indeed", "Glassdoor", "Company Website")) + "</div></label><button>Next Step</button>"
HEAR = "How did you hear about us?(optional)"


@pytest.fixture
def form(monkeypatch):
    engine = ApplyEngine()
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "paste")
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    monkeypatch.setattr(engine_module, "remembered_answer", lambda label: "")
    monkeypatch.setattr(engine_module, "load_apply_profile", lambda path="": {})
    monkeypatch.setattr(engine, "_related_saved_answer", lambda label: "")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content(FORM)
        engine._context, engine._page = page.context, page
        engine._set(status="questions", job_id="stick", message="")
        monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30: fn(page))
        yield engine, page, monkeypatch
        browser.close()


def field(engine, page, label):
    return next(f for f in engine._read_easy_apply_fields(page) if f["label"] == label)


def give(engine, **answers):
    engine._answers.update(answers)
    engine._given.update(engine_module.normalize_question(key) for key in answers)


@pytest.mark.parametrize("choice", ["Indeed", "Glassdoor", "Company Website"])
def test_the_choice_is_really_selected(form, choice):
    engine, page, _ = form
    assert engine._fill_easy_apply_field(page, field(engine, page, HEAR), choice)
    assert page.locator("input[type=radio]:checked").get_attribute("value") == choice
    assert page.evaluate("window.picks") == 1, "only the chosen option may be pressed"


def test_boxes_are_ticked_exactly_when_the_page_rebuilds_them(form):
    engine, page, _ = form
    page.set_content(REBUILD + "<fieldset><legend>Which clouds do you use?</legend>" + "".join(
        f"<label><input type=checkbox name=cloud value={name} onchange=\"if(this.checked)rebuild(this)\">{name}</label>" for name in ("AWS", "Azure", "GCP", "Oracle")) + "</fieldset>")
    assert engine._fill_easy_apply_field(page, field(engine, page, "Which clouds do you use?"), "AWS; GCP")
    assert [box.get_attribute("value") for box in page.locator("input:checked").all()] == ["AWS", "GCP"]


def test_a_refused_optional_answer_is_not_asked_again(form):
    engine, page, monkeypatch = form
    give(engine, **{HEAR: "Glassdoor"})
    monkeypatch.setattr(engine, "_fill_easy_apply_field", lambda *args: False)
    engine._set(status="filling")
    engine._pause_for_questions(page, [HEAR], [field(engine, page, HEAR)])
    assert engine.state.status == "filling" and "did not accept “Glassdoor”" in engine.state.message
    assert engine._unapplied == {HEAR: "Glassdoor"}


def test_a_refused_required_answer_says_so(form):
    engine, page, monkeypatch = form
    page.evaluate("document.querySelector('[role=radiogroup]').setAttribute('aria-required','true')")
    give(engine, **{HEAR: "Glassdoor"})
    monkeypatch.setattr(engine, "_fill_easy_apply_field", lambda *args: False)
    monkeypatch.setattr(engine, "_field_must_be_answered", lambda field: True)
    said = []
    monkeypatch.setattr(engine, "_pause_for_manual", lambda page, message, **kwargs: said.append(message))
    engine._pause_for_questions(page, [HEAR], [field(engine, page, HEAR)])
    assert len(said) == 1 and "did not accept it" in said[0] and "How did you hear" in said[0]


def test_an_answer_that_is_not_listed_is_still_asked(form):
    engine, page, _ = form
    give(engine, **{HEAR: "Billboard"})
    assert engine._apply_given_answer(page, HEAR, field(engine, page, HEAR), False) == "ask"


def test_chat_clears_a_box_whose_caption_is_not_linked(form):
    engine, page, _ = form
    page.fill("#middle", "Quinn")
    reply = engine.chat.ask(engine.state.session_id, "clear the value from middle name field")["reply"]
    assert page.locator("#middle").input_value() == "" and "Cleared Middle Name" in reply
    assert page.locator("#first").input_value() == "Casey"
    engine._fill_saved_answers(page)
    assert page.locator("#middle").input_value() == ""


@pytest.mark.parametrize("saved,typed", [("N/A", ""), ("none", ""), ("Quinn", "Quinn")])
def test_no_middle_name_leaves_an_optional_box_blank(form, saved, typed):
    engine, page, _ = form
    engine._answers["Middle Name"] = saved
    engine._fill_saved_answers(page)
    assert page.locator("#middle").input_value() == typed
    assert "Middle Name" not in [f["label"] for f in engine._unanswered_easy_apply_fields(page)]
