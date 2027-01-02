"""An answer given once is recognised when another employer words the question differently."""
import json

import pytest
from playwright.sync_api import sync_playwright

from backend.apply import engine as engine_module, reuse
from backend.apply.engine import ApplyEngine
from backend.db import init_db

SPONSOR = "do you now, or will you in the future, require visa sponsorship to work in the united states"


@pytest.mark.parametrize("new,old", [
    ("Will you now or in the future require visa sponsorship?", SPONSOR),
    ("Do you now or in the future require visa sponsorship to continue working in the United States?", SPONSOR),
    ("Are you legally authorized to work in the U.S.?", "are you authorized to work in the united states"),
    ("Veteran status", "what is your veteran status"),
    ("Race/Ethnicity", "what is your race/ethnicity"),
    ("Which gender do you most identify with?", "gender"),
    ("What are your salary expectations?", "salary expectation"),
    ("Desired salary", "salary expectations"),
    ("How many years of work experience do you have with Python?", "years of experience in python"),
    ("Your field of study", "field of study"),
])
def test_same_question(new, old):
    assert reuse.same_question(new, old, "No")


@pytest.mark.parametrize("new,old", [
    ("Are you authorized to work in the United States for any employer?", "are you authorized to work in the united states"),
    ("Are you authorized to work in Canada?", "are you authorized to work in the united states"),
    ("Can you work without visa sponsorship now or in the future?", SPONSOR),
    ("Are you authorized to work in the United States?", SPONSOR),
    ("How many years of experience do you have with Kubernetes?", "years of experience in python"),
    ("Do you have at least 8 years of Python experience?", "do you have at least 6 years of python experience"),
    ("What is your current salary?", "salary expectations"),
    ("Are you willing to relocate to Austin?", "are you willing to relocate"),
    ("Have you previously been employed by Acme?", "have you previously been employed by wash"),
    ("Are you open to hybrid work in Boston?", "are you open for hybrid work in fremont"),
    ("Disability date", "voluntary self-identification of disability"),
    ("I agree to the terms", "i agree to the terms of use"),
])
def test_different_question(new, old):
    assert not reuse.compatible(new, old, "Yes")


def test_sponsorship_now_only_follows_a_no():
    assert reuse.same_question("Do you require sponsorship?", SPONSOR, "No")
    assert not reuse.same_question("Do you require sponsorship?", SPONSOR, "Yes")
    assert not reuse.same_question(SPONSOR, "do you require sponsorship", "No")


def test_disagreeing_answers_are_not_reused():
    saved = {"gender": "Male", "which gender do you most identify with": "Man"}
    assert reuse.saved_match("What is your gender?", saved)
    assert not reuse.saved_match("What is your gender?", {**saved, "sex": "Female"})


def test_answer_moves_to_the_new_options():
    assert reuse.fit("Male", ["Man", "Woman", "Non-binary"]) == "Man"
    assert reuse.fit("I don't wish to answer", ["Yes", "No", "Prefer not to say"]) == "Prefer not to say"
    assert reuse.fit("No, I don't have a disability, or a history", ["Yes, I have a disability", "No, I do not have a disability"]) == "No, I do not have a disability"
    assert reuse.fit("Asian", ["White", "Black"]) == ""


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
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "paste")
    monkeypatch.setattr(engine_module, "load_apply_profile", lambda *_: {})
    monkeypatch.setattr(engine_module, "remembered_answer", lambda *_: "")
    return engine


FORM = """<form><fieldset><legend>Will you now or in the future require visa sponsorship?</legend>
  <label><input type=radio name=v value=Yes>Yes</label><label><input type=radio name=v value=No>No</label></fieldset>
  <label>Which gender do you most identify with? <select name=g><option value="">Select</option><option>Man</option><option>Woman</option></select></label>
  <label>What did you major in? <input name=m></label><label>Favourite cloud <input name=c></label></form>"""
SAVED = {SPONSOR: "No", "gender": "Male", "field of study": "Computer Science"}


def test_form_is_filled_from_reworded_answers(page, engine, monkeypatch):
    page.set_content(FORM)
    monkeypatch.setattr(engine_module, "load_answers", lambda: SAVED)
    asked = []

    def drain(_):
        asked.extend(engine.state.questions)
        engine.submit_answers({}, engine.state.questions, question_id=engine.state.question_id)
    monkeypatch.setattr(engine, "_drain_user_actions", drain)
    engine._complete_application_fields(page)
    assert page.locator("[value=No]").is_checked() and page.locator("[name=g]").input_value() == "Man"
    assert asked == ["What did you major in?", "Favourite cloud"]


def test_ai_only_pairs_questions_and_unsafe_pairs_are_dropped(page, engine, monkeypatch):
    page.set_content(FORM)
    saved = {**SAVED, "years of experience in python": "7"}
    monkeypatch.setattr(engine_module, "load_answers", lambda: saved)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    prompts = []

    class Adapter:
        def __init__(self, provider):
            pass

        def complete(self, prompt):
            prompts.append(prompt)
            return json.dumps({"matches": [
                {"question": "What did you major in?", "saved_question": "field of study", "answer": "Law"},
                {"question": "Favourite cloud", "saved_question": "years of experience in python"}]})
    monkeypatch.setattr(engine_module, "AIAdapter", Adapter)
    fields = [f for f in engine._read_easy_apply_fields(page) if f["name"] in {"m", "c"}]
    left = engine._fill_reworded(page, fields)
    assert page.locator("[name=m]").input_value() == "Computer Science"
    assert [f["label"] for f in left] == ["Favourite cloud"]
    assert "Computer Science" not in prompts[0]
    engine._fill_reworded(page, left)
    assert len(prompts) == 1
