"""Race, gender, veteran and disability questions are recognised and answered from what the user already said."""
import pytest

from backend.apply import answers, reuse
from backend.apply import engine as engine_module
from backend.apply.questions import named_by_options, unnamed
from test_assistant import bot  # noqa: F401

RACES = ["Asian", "Black or African American", "Hispanic or Latino", "White", "I do not wish to answer"]
# A menu whose only name is its placeholder, in the shape Paylocity uses.
MENU = """<div>%s<div class=box><input id=i %s role=combobox aria-autocomplete=list aria-expanded=false aria-controls=l
 onclick="l.hidden=false;this.setAttribute('aria-expanded','true')" onkeydown="if(event.key=='Escape'){l.hidden=true;this.setAttribute('aria-expanded','false')}">
<div class="input-select-input-single-value" id=v>Select an Item</div><div id=l role=listbox hidden>""" + "".join(
    f"<div role=option onclick=\"v.innerText=this.innerText;l.hidden=true;i.setAttribute('aria-expanded','false')\">{r}</div>" for r in RACES) + "</div></div></div>"
FORM = "<form><label>City <input value=Boston></label><label>Team <input value=Kestrel></label>%s<button type=button>Next Step</button></form>"
# Copied from Paylocity's own page code: the wording sits inside the group and the name is a code.
SCREENER = """<div class="drag-edit toggle multi-question"><p><span class=type-semibold>%s</span> (required)</p>""" + "".join(
    f'<div class=drag-edit-radios><input id=multiQuestionAnswer1358{{0}}_{i} name=multiQuestionAnswer1358{{0}} type=radio><label for=multiQuestionAnswer1358{{0}}_{i}>{t}</label></div>' for i, t in enumerate(("Yes", "No"))) + "</div>"


@pytest.fixture
def saved(monkeypatch, tmp_path):
    monkeypatch.setattr(answers, "answers_path", lambda: tmp_path / "answers.json")
    return answers


@pytest.mark.parametrize("caption,attrs", [("", 'aria-label="Select an Item"'), ("", 'placeholder="Select an Item"'),
                                           ("<label>Ethnicity</label>", 'aria-label="Select an Item"'), ("<p>Race / Ethnicity</p>", 'placeholder="Select an Item"')])
def test_a_saved_race_is_used_for_a_menu_named_only_by_its_placeholder(bot, saved, caption, attrs):
    engine, page, play, seen = bot
    play()
    saved.remember_answers({"What is your race/ethnicity?": "Asian"})
    page.set_content(FORM % (MENU % (caption, attrs)))
    labels = [f["label"] for f in engine._read_easy_apply_fields(page)]
    assert not any(unnamed(label) for label in labels) and any(reuse.topic(label) == "race" for label in labels), labels
    engine._set(status="filling")
    engine._fill_saved_answers(page)
    assert page.locator("#v").inner_text() == "Asian"
    assert not engine._unanswered_easy_apply_fields(page) and not seen


def test_chat_opens_the_menu_and_chooses(bot, saved):
    engine, page, play, seen = bot
    play()
    page.set_content(FORM % (MENU % ("", 'aria-label="Select an Item"')))
    shown = engine.chat.ask(engine.state.session_id, "open the drop down and show me the options")["reply"]
    assert "Asian" in shown and "White" in shown
    engine.chat.ask(engine.state.session_id, "open the dropdown and select White.")
    assert page.locator("#v").inner_text() == "White" and not seen


def test_an_instruction_typed_as_the_answer_is_understood(bot, saved):
    engine, page, _, _ = bot
    page.set_content(FORM % (MENU % ("", 'aria-label="Select an Item"')))
    field = next(f for f in engine._read_easy_apply_fields(page) if reuse.topic(f["label"]) == "race")
    engine._answers[field["label"]] = "open the dropdown and select White"
    engine._given.add(engine_module.normalize_question(field["label"]))
    assert engine._apply_given_answer(page, field["label"], field, False) == "done"
    assert page.locator("#v").inner_text() == "White"


def test_screening_questions_are_read_by_their_wording(bot):
    engine, page, _, _ = bot
    page.set_content("<form>" + (SCREENER % "Will you require visa sponsorship?").format("080") + (SCREENER % "Are you over 18 years old?").format("081") + "</form>")
    fields = engine._read_easy_apply_fields(page)
    assert [f["label"] for f in fields] == ["Will you require visa sponsorship? (required)", "Are you over 18 years old? (required)"]
    assert engine._fill_easy_apply_field(page, fields[1], "Yes")
    assert page.locator("input:checked").get_attribute("id") == "multiQuestionAnswer1358081_0"


def test_nothing_is_saved_or_reused_under_a_placeholder(saved):
    saved.answers_path().write_text('{"select an item": "White", "multiquestionanswer1358080": "No", "city": "Boston"}')
    assert saved.load_answers() == {"city": "Boston"}
    saved.remember_answers({"Select an Item": "Asian", "Please select one": "x", "Gender": "Male"})
    assert saved.load_answers() == {"city": "Boston", "gender": "Male"}
    assert "select an item" in saved.answers_path().read_text(), "the user's file keeps what it had"


VET = ["I am not a protected veteran", "I identify as one or more of the classifications of a protected veteran", "I don't wish to answer"]
DIS = ["Yes, I have a disability, or have had one in the past", "No, I do not have a disability and have not had one in the past", "I do not want to answer"]


@pytest.mark.parametrize("old,question,options,expected", [
    ({"veteran status": "No", "what is your veteran status": "I am not a veteran"}, "Are you a protected veteran?", VET, VET[0]),
    ({"disability status": "No", "voluntary self-identification of disability": "I don't have a disability"}, "Do you have a disability?", DIS, DIS[1]),
    ({"disability status": "Decline to answer", "voluntary self-identification of disability": "I do not wish to answer"}, "Disability", DIS, DIS[2]),
])
def test_one_answer_in_two_phrasings_is_not_a_conflict(old, question, options, expected):
    match = reuse.saved_match(question, old)
    assert match and reuse.fit(match[1], options) == expected


def test_a_real_conflict_is_settled_by_the_next_answer(saved):
    saved.remember_answers({"Gender": "Male"})
    saved.answers_path().write_text('{"veteran status": "No", "what is your veteran status": "I do not wish to answer", "gender": "Male"}')
    assert reuse.saved_match("Are you a protected veteran?", saved.load_answers()) is None
    saved.remember_answers({"Are you a protected veteran?": "I am not a protected veteran"})
    assert reuse.fit(reuse.saved_match("Protected veteran status", saved.load_answers())[1], VET) == VET[0]
    assert saved.load_answers()["gender"] == "Male"


@pytest.mark.parametrize("options,name", [(RACES, "Race/Ethnicity"), (["Male", "Female", "Non-binary"], "Gender"), (VET, "Veteran status"), (DIS, "Disability status"),
                                          (["Yes", "No"], ""), (["White", "Black", "Silver"], ""), (["Manager", "Woman-owned"], "")])
def test_a_menu_is_named_by_its_options_only_when_clear(options, name):
    assert named_by_options(options) == name


@pytest.mark.parametrize("label,expected", [("Select an Item", True), ("Please select one...", True), ("multiQuestionAnswer1358080", True), ("--", True), ("Select your state", False),
                                            ("Which state will you be working in?", False), ("Race", False), ("Address line 1", False)])
def test_placeholders_and_codes_are_not_questions(label, expected):
    assert unnamed(label) is expected
