"""A phone number's dialling code is not the address Country, and a chosen chip is an answer."""
import pytest

from backend.apply import engine as module
from backend.apply.commands import wants_accept
from test_assistant import bot  # noqa: F401

# Shaped like a Greenhouse form: a React menu inside the phone box, a list search inside the number box, and a typed Country.
FORM = """<form><fieldset class=phone-input><legend style="position:absolute;width:1px;height:1px;overflow:hidden">Phone</legend>
<div><div><label id=cl for=country>Country</label><div class=select__control><div class=select__value-container><div id=code></div>
<input id=country role=combobox aria-autocomplete=list aria-expanded=false aria-labelledby=cl aria-required=false></div></div><div id=menu></div></div></div>
<div><label for=phone>Phone</label><div class=iti><div class=iti__country-container><button type=button>v</button><div role=dialog class=iti__dropdown-content style="display:none">
<input type=search role=combobox aria-label=Search aria-autocomplete=list placeholder=Search></div></div><input id=phone type=tel></div></div></fieldset>
<div class=field-wrapper><label for=q1>Country<span>*</span></label><input id=q1 type=text aria-label=Country aria-required=true></div>
<div class=field-wrapper><label id=wl for=worked>Have you ever worked for Initech?<span>*</span></label><div class=select__control>
<div class="select__value-container select__value-container--is-multi"><div id=chips></div><input id=worked role=combobox aria-autocomplete=list aria-expanded=false aria-labelledby=wl aria-required=true></div></div><div id=menu2></div></div>
<div class=field-wrapper><label for=w>Website</label><input id=w></div><button type=button>Submit application</button></form>
<script>
function menu(input, host, options, pick){const close=()=>{host.innerHTML='';input.setAttribute('aria-expanded','false');input.removeAttribute('aria-controls')};
 const open=()=>{if(host.innerHTML)return;host.innerHTML='<div role=listbox id='+host.id+'-l>'+options.map(o=>'<div role=option>'+o+'</div>').join('')+'</div>';
  input.setAttribute('aria-expanded','true');input.setAttribute('aria-controls',host.id+'-l');
  host.querySelectorAll('[role=option]').forEach(o=>o.onclick=()=>{pick(o.innerText);input.value='';close()})};
 input.addEventListener('mousedown',open);input.addEventListener('keydown',e=>{if(e.key==='Escape')close()});input.addEventListener('blur',()=>setTimeout(close,150))}
menu(country,document.getElementById('menu'),['United States +1','Afghanistan +93','Canada +1','India +91'],t=>code.innerHTML='<div class=select__single-value>'+t.match(/\+\d+/)[0]+'</div>');
menu(worked,menu2,['No','Initech West'],t=>{const c=document.createElement('div');c.className='select__multi-value';c.innerHTML='<div class=select__multi-value__label>'+t+'</div><div class=select__multi-value__remove>x</div>';
 c.lastChild.onclick=()=>c.remove();chips.append(c)});
</script>"""


@pytest.fixture
def form(bot, monkeypatch):
    engine, page, play, _ = bot
    play()
    monkeypatch.setattr(module, "remembered_answer", lambda q, *a, **k: {"country": "United States"}.get(str(q).strip(" *").casefold(), ""))
    page.set_content(FORM)
    return engine, page


def fields(engine, page):
    return {f["label"]: f for f in engine._read_easy_apply_fields(page)}


def test_each_box_is_its_own_question(form):
    engine, page = form
    labels = [f["label"] for f in engine._read_easy_apply_fields(page)]
    assert labels == ["Country phone code", "Phone", "Country", "Have you ever worked for Initech?", "Website"]
    country = fields(engine, page)["Country"]
    assert country["kind"] == "text" and country["required"]


def test_country_and_phone_code_are_filled_and_not_asked(form):
    engine, page = form
    engine._fill_saved_answers(page)
    assert page.locator("#q1").input_value() == "United States" and page.locator("#code").inner_text() == "+1"
    pending = [f["label"] for f in engine._unanswered_easy_apply_fields(page)]
    assert "Country" not in pending and "Country phone code" not in pending


def test_a_code_from_another_country_is_corrected(form):
    engine, page = form
    page.evaluate("code.innerHTML='<div class=select__single-value>+91</div>'")
    field = fields(engine, page)["Country phone code"]
    profile = {"phone": "+1 415 014 8821"}
    assert engine._phone_code_answer(field, profile) == "United States"
    assert engine._phone_code_answer({**field, "value": "+1"}, profile) == "+1"


def test_a_chip_is_an_answer_and_can_be_changed(form):
    engine, page = form
    name = "Have you ever worked for Initech?"
    for value in ("Initech West", "No"):
        assert engine._fill_easy_apply_field(page, fields(engine, page)[name], value)
        assert fields(engine, page)[name]["value"] == value
    assert name not in [f["label"] for f in engine._unanswered_easy_apply_fields(page)]


def ask(engine, *questions, required=()):
    engine._set(status="questions", question_id="q", questions=list(questions), question_fields=[{"question": q, "required": q in required} for q in questions])


WORKED = "Have you ever worked for Initech?"


def test_you_answered_this_correctly_goes_on(form):
    engine, page = form
    engine._fill_easy_apply_field(page, fields(engine, page)[WORKED], "No")
    ask(engine, WORKED, "Website", required=(WORKED,))
    reply = engine.chat.ask(engine.state.session_id, "you answered this question correct, proceed furthur")["reply"]
    assert reply.startswith("Kept what the page shows for Have you ever worked") and "Website" in reply
    assert engine._resume_event.is_set() and engine._answers[WORKED] == "No" and engine.state.status == "resuming"
    assert engine._is_skipped("Website")


def test_go_on_never_passes_a_blank_required_question(form):
    engine, page = form
    ask(engine, WORKED, "Website", required=(WORKED,))
    engine._resume_event.clear()
    reply = engine.chat.ask(engine.state.session_id, "proceed further")["reply"]
    assert "employer requires it" in reply and not engine._resume_event.is_set() and engine.state.status == "questions"


def test_correct_without_go_on_keeps_the_blank_questions(form):
    engine, page = form
    engine._fill_easy_apply_field(page, fields(engine, page)[WORKED], "No")
    ask(engine, WORKED, "Website")
    engine._resume_event.clear()
    assert "Still blank: Website" in engine.chat.ask(engine.state.session_id, "that is correct")["reply"]
    assert engine.state.questions == ["Website"] and not engine._resume_event.is_set()


@pytest.mark.parametrize("text,wanted", [("you already answered it", True), ("this is right", True), ("it's already selected", True), ("that is not correct", False),
                                         ("you filled it wrong", False), ("is that correct?", False), ("No", False), ("set city to Kestrel", False)])
def test_what_counts_as_accepting(text, wanted):
    assert wants_accept(text) is wanted


def test_answering_on_the_site_ends_the_question(form, monkeypatch):
    engine, page = form
    monkeypatch.setattr(engine, "_recover_step", lambda page: False)
    monkeypatch.setattr(engine, "_typing", lambda page: False)
    turns = []

    def user_acts(page):
        turns.append(1)
        if len(turns) == 1:
            page.evaluate("w.value = 'example.test'")
        if len(turns) > 40:
            engine._stop_event.set()
    monkeypatch.setattr(engine, "_drain_user_actions", user_acts)
    engine._pause_for_questions(page, ["Website"])
    assert not engine._stop_event.is_set() and engine._answers["Website"] == "example.test"


def let_ai(engine, monkeypatch, answer):
    from backend.ai.adapter import AIAdapter
    monkeypatch.setattr(AIAdapter, "complete_json", lambda self, prompt: answer)
    engine._resume_event.clear()


def test_the_ai_can_go_on_while_a_question_is_open(form, monkeypatch):
    engine, page = form
    engine._fill_easy_apply_field(page, fields(engine, page)[WORKED], "No")
    ask(engine, WORKED, "Website", required=(WORKED,))
    let_ai(engine, monkeypatch, {"action": "continue"})
    engine.chat.ask(engine.state.session_id, "no need to hang around here any longer")
    assert engine._resume_event.is_set() and engine._is_skipped("Website")


def test_the_ai_cannot_pass_a_blank_required_question(form, monkeypatch):
    engine, page = form
    ask(engine, WORKED, required=(WORKED,))
    let_ai(engine, monkeypatch, {"action": "continue"})
    assert "employer requires it" in engine.chat.ask(engine.state.session_id, "no need to hang around here any longer")["reply"]
    assert not engine._resume_event.is_set() and engine.state.status == "questions"


@pytest.mark.parametrize("text", ["go to the next question", "lets move on to the following one"])
def test_next_question_keeps_the_others(form, monkeypatch, text):
    engine, page = form
    engine._fill_easy_apply_field(page, fields(engine, page)[WORKED], "No")
    ask(engine, WORKED, "Website")
    let_ai(engine, monkeypatch, {"action": "continue"})
    engine.chat.ask(engine.state.session_id, text)
    assert engine.state.questions == ["Website"] and not engine._resume_event.is_set()


@pytest.mark.parametrize("text", ["why are you asking me this again?", "hold on i am thinking", "that is wrong, dont continue", "wait a second", "do you need anything else from me?", "whats left?"])
def test_questions_and_waiting_never_move_the_application(form, monkeypatch, text):
    engine, page = form
    engine._fill_easy_apply_field(page, fields(engine, page)[WORKED], "No")
    ask(engine, WORKED, "Website")
    let_ai(engine, monkeypatch, {"action": "continue"})
    reply = engine.chat.ask(engine.state.session_id, text)["reply"]
    assert not engine._resume_event.is_set() and engine.state.questions == [WORKED, "Website"]
    assert "already shows an answer for Have you ever worked" in reply and "Still blank: Website" in reply


def test_do_not_wait_means_go_on():
    from backend.apply.commands import wants_wait
    assert not wants_wait("the page has it, dont wait for me") and not wants_wait("stop asking me and go on") and wants_wait("not yet")
