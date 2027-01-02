"""The bot keeps what worked, starts with it next time, and never keeps an answer."""
import json

import pytest

from backend.ai import privacy
from backend.apply import engine as module, lessons
from backend.apply.assistant import Assistant
from test_assistant import bot, click  # noqa: F401

# A menu with no roles at all: only a mouse press opens it, and its options are plain text.
ODD = """<form><label for=m>Work style</label><div><button type=button id=m aria-haspopup=listbox>Select</button><div id=list></div></div><label>Team <input></label></form>
<script>m.onclick=()=>{list.innerHTML=['Hybrid','On site'].map(t=>'<div style="cursor:pointer">'+t+'</div>').join('');[...list.children].forEach(o=>o.onclick=()=>{m.innerText=o.innerText;list.innerHTML='';window.picks=(window.picks||0)+1})}</script>"""
FIELD = {"kind": "select", "label": "Work style", "value": "", "options": [], "required": True}


@pytest.fixture
def odd(bot, monkeypatch):
    engine, page, play, seen = bot
    play()
    page.set_content(ODD)
    usual = []
    monkeypatch.setattr(engine, "_fill_easy_apply_field_once", lambda *a: bool(usual.append(1)))
    return engine, page, usual


def test_it_finds_another_way_and_starts_with_it_next_time(odd):
    engine, page, usual = odd
    assert engine._fill_with_lessons(page, dict(FIELD), "Hybrid") and page.locator("#m").inner_text() == "Hybrid"
    assert len(usual) == 1
    page.set_content(ODD)
    other = module.ApplyEngine()  # A later application.
    other._context, other._page = page.context, page
    other._fill_easy_apply_field_once = engine._fill_easy_apply_field_once
    assert other._fill_with_lessons(page, dict(FIELD), "On site") and page.locator("#m").inner_text() == "On site"
    assert len(usual) == 1  # The way that failed was not tried again.
    saved = engine.lessons.path.read_text()
    assert "Hybrid" not in saved and "On site" not in saved and engine.lessons.all()[0]["worked"] == 2


def test_a_lesson_that_stops_working_is_dropped(odd):
    engine, page, _ = odd
    engine.lessons.box("employer.test", FIELD, "open", True)
    page.set_content("<form><label for=m>Work style</label><button type=button id=m aria-haspopup=listbox>Select</button><label>Team <input></label></form>")
    for value in ("Hybrid", "On site"):
        assert not engine._fill_with_lessons(page, dict(FIELD), value)
    assert not engine.lessons.method("employer.test", FIELD)


def test_an_answer_the_site_does_not_offer_is_not_clicked_around(odd):
    engine, page, _ = odd
    assert not engine._fill_with_lessons(page, {**FIELD, "options": ["Hybrid", "On site"]}, "Remote")
    assert not page.evaluate("window.picks") and not engine.lessons.all()


def test_a_method_is_shared_by_boxes_of_the_same_kind_on_one_form_system():
    store = lessons.Lessons()
    store.box("Greenhouse", FIELD, "type", True)
    assert store.method("Greenhouse", {**FIELD, "label": "Office"}) == "type"
    assert not store.method("Lever", FIELD) and not store.method("Greenhouse", {**FIELD, "kind": "text"})


@pytest.mark.parametrize("url,name", [("https://job-boards.greenhouse.io/x/jobs/1", "Greenhouse"), ("https://x.wd5.myworkdayjobs.com/a", "Workday"), ("https://careers.initech.test/jobs", "initech.test")])
def test_form_systems(url, name):
    class Page:
        main_frame, frames = None, []
    Page.url = url
    assert lessons.system(Page) == name


def test_the_button_that_got_past_a_step_is_offered_to_the_ai_next_time(bot):
    engine, page, play, seen = bot
    html = "<h2>One</h2><button>Overview</button><button onclick=\"document.querySelector('h2').innerText='Two'\">Open section</button><label>City <input></label>"
    page.set_content(html)
    done = lambda p: p.locator("h2").inner_text() == "Two"
    play(click("Overview"), click("Open section"))
    engine.learn_steps(lessons.system(page), "next", Assistant(engine).run(page, "Go on", met=done, topic="next"))
    page.set_content(html)
    play(click("Open section"))
    Assistant(engine).run(page, "Go on", met=done, topic="next")
    assert {"caption": "Open section", "helped": True} in seen[-1]["lessons"] and {"caption": "Overview", "helped": False} in seen[-1]["lessons"]
    prompt, _ = privacy.guard("Rules\nINPUT:\n" + json.dumps(seen[-1]))
    assert "Pressing Open section: helped before" in prompt


@pytest.mark.parametrize("caption", ["Submit application", "I agree", "Sign in", "Next", "Call 4155550133", "x" * 80])
def test_captions_that_are_never_kept(caption):
    store = lessons.Lessons()
    store.step("Greenhouse", "next", caption, True)
    assert not store.all()


def test_a_caption_with_the_users_details_is_not_kept(monkeypatch):
    vault = privacy.Vault()
    vault.add("PERSON", "Zelda")
    monkeypatch.setattr(privacy, "build_vault", lambda: vault)
    store = lessons.Lessons()
    store.step("Greenhouse", "next", "Continue as Zelda", True)
    store.step("Greenhouse", "next", "Open section", True)
    assert [row["caption"] for row in store.all()] == ["Open section"]


QUESTION = "How many days can you work in the office?"


def test_a_corrected_answer_is_confirmed_once(bot, monkeypatch):
    engine, page, play, _ = bot
    play()
    monkeypatch.setattr(module, "remembered_answer", lambda q, *a, **k: "Five" if q == QUESTION else "")
    page.set_content(f"<label>{QUESTION} <input value=Five></label>")
    engine.chat.ask(engine.state.session_id, "change office days to Three")
    assert page.locator("input").input_value() == "Three" and "Three" not in engine.lessons.path.read_text()
    later = module.ApplyEngine()
    assert "confirm it once" in later._question_caution(QUESTION)
    later._set(status="questions", question_id="q", questions=[QUESTION], question_fields=[{"question": QUESTION, "required": False}])
    monkeypatch.setattr(module, "remember_answers", lambda answers: None)
    later.submit_answers({QUESTION: "Three"}, question_id="q")
    assert not module.ApplyEngine()._question_caution(QUESTION)


def test_contact_details_are_never_doubted(bot, monkeypatch):
    engine = bot[0]
    monkeypatch.setattr(module, "remembered_answer", lambda q, *a, **k: "Old")
    for label in ("City", "Email", "Phone", "Country phone code"):
        engine.note_correction({"label": label, "value": "Old"}, "New")
    assert not engine.lessons.all()


@pytest.mark.parametrize("says_continue", [False, True])
def test_the_button_the_user_presses_on_the_site_is_learned(bot, monkeypatch, says_continue):
    engine, page, play, _ = bot
    play()
    page.set_content("<h2>One</h2><p>Step 1 of 2</p><button onclick=\"document.querySelector('h2').innerText='Two';document.querySelector('p').innerText='Step 2 of 2'\">Skip this part</button><label>City <input></label><button>Next</button>")
    turns = []

    def user(page):
        turns.append(1)
        if len(turns) == 2:
            page.get_by_role("button", name="Skip this part").click()
        if says_continue and len(turns) == 4:
            engine._resume_event.set()
        if len(turns) > 30:
            engine._stop_event.set()
    monkeypatch.setattr(engine, "_drain_user_actions", user)
    engine._pause_for_manual(page, "Stuck here", wizard=not says_continue, assist=False)
    assert [row["caption"] for row in engine.lessons.all()] == ["Skip this part"]


def test_lessons_can_be_seen_and_forgotten():
    from fastapi.testclient import TestClient

    from backend.main import app
    store, client = lessons.Lessons(), TestClient(app)
    store.box("Greenhouse", FIELD, "type", True)
    store.step("Lever", "next", "Open section", True)
    rows = client.get("/api/apply/lessons").json()["lessons"]
    assert [row["where"] for row in rows] == ["Lever", "Greenhouse"] and "type the option" in rows[1]["text"]
    assert len(client.delete(f"/api/apply/lessons/{rows[0]['id']}").json()["lessons"]) == 1
    assert client.delete(f"/api/apply/lessons/{rows[0]['id']}").status_code == 404
    assert client.delete("/api/apply/lessons").json()["lessons"] == [] and not store.all()


def test_a_damaged_file_never_stops_an_application():
    store = lessons.Lessons()
    store.path.write_text("{not json")
    assert store.all() == [] and store.method("Lever", FIELD) == ""
    store.box("Lever", FIELD, "open", True)
    assert store.method("Lever", FIELD) == "open"


def test_going_back_to_the_saved_answer_settles_it(bot, monkeypatch):
    engine = bot[0]
    monkeypatch.setattr(module, "remembered_answer", lambda q, *a, **k: "No")
    box = {"label": QUESTION, "kind": "select", "options": ["Yes", "No"]}
    engine.note_correction({**box, "value": "No"}, "Yes")
    assert engine.lessons.doubts(QUESTION)
    engine.note_correction({**box, "value": "Yes"}, "No")
    assert not engine.lessons.doubts(QUESTION)


def test_changing_your_mind_in_one_application_is_not_a_lesson(bot, monkeypatch):
    engine = bot[0]
    monkeypatch.setattr(module, "remembered_answer", lambda q, *a, **k: "")
    monkeypatch.setattr(module, "load_answers", lambda: {})
    engine._answers[QUESTION] = "No"
    engine.note_correction({"label": QUESTION, "kind": "select", "options": ["Yes", "No"], "value": "No"}, "Yes")
    assert not engine.lessons.all()


def test_the_ai_is_taught_what_real_applications_showed():
    from backend.ai import payload, playbook
    from backend.ai.adapter import AIAdapter
    from backend.apply import assistant

    for rule, where in playbook.LESSONS:
        prompts = {playbook.ANSWER: payload.APPLY_QUESTIONS_PROMPT, playbook.MATCH: payload.SAVED_QUESTION_PROMPT, playbook.STUCK: payload.APPLY_ERROR_PROMPT,
                   playbook.OPEN: payload.APPLY_ACTION_PROMPT, playbook.FORM: payload.APPLY_PAGE_PROMPT}
        assert where and all(rule in prompts[step] for step in where)
        assert (rule in assistant.PROMPT) == bool(where & {playbook.OPEN, playbook.FORM, playbook.STUCK})
    for task, prompt in (("decide_apply_page", payload.APPLY_PAGE_PROMPT), ("answer_application_questions", payload.APPLY_QUESTIONS_PROMPT)):
        assert AIAdapter("mock")._system_prompt(f'{{"task": "{task}"}}') == prompt and "JSON shape:" in prompt
