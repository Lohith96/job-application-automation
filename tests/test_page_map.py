"""The AI gets a map of the page: what is asked, never what was answered."""
import json

import pytest

from backend import db
from backend.ai import privacy
from backend.apply import pagemap
from test_assistant import bot, click  # noqa: F401

PAGE = """<header>Signed in as Zelda Quarrington</header><h1>Welcome back, Zelda Quarrington</h1><p>Step 2 of 4</p>
<p>We found that you live at 12 Fern Court and earn 187500.</p><h2>Contact</h2><label>City <input value=Marana></label><div role=alert>City is not valid</div>
<h2>About you</h2><p>Race on file: Martian</p><fieldset><legend>Do you need sponsorship?</legend><label><input type=radio name=a checked>Yes</label><label><input type=radio name=a>No</label></fieldset>
<button role=combobox aria-haspopup=listbox>Hybrid</button><p>Are you a current employee?</p><button>Save & Continue</button><button disabled>Next</button>
<div style="height:3000px"></div><button>Add another</button>"""


def sent_for(engine, page):
    shot = engine._page_snapshot(page)
    prompt, _ = privacy.guard("Rules\nINPUT:\n" + json.dumps({"task": "decide_apply_action", "page_map": shot["map"], "page_state": shot["states"],
                                                              "controls": shot["controls"], "field_details": shot["field_details"]}))
    return json.loads(prompt.split("\nINPUT:\n")[1])


def test_the_map_keeps_order_and_drops_answers(bot):
    engine, page, _, _ = bot
    page.set_content(PAGE)
    data = sent_for(engine, page)
    lines = [line.split("] ")[-1] for line in data["page_map"]]
    assert lines == ["Heading: Welcome back [private]", "Progress: Step 2 of 4", "Heading: Contact", "Question: City · text · filled", "Error: City is not valid",
                     "Heading: About you", "Question: Do you need sponsorship? · radio · filled", "Button: (a menu)", "Asks: Are you a current employee?",
                     "Button: Save & Continue", "Button: Next · disabled", "Button: Add another (further down)"]
    assert not [word for word in ("Zelda", "Quarrington", "Fern", "187500", "Marana", "Martian", "Hybrid") if word in json.dumps(data)]


def test_running_text_never_passes_even_if_a_caller_sends_it():
    prompt, _ = privacy.guard("Rules\nINPUT:\n" + json.dumps({"task": "decide_apply_page", "page": "Fern Court", "problem": "Fern Court", "page_state": ["Fern Court"],
                                                              "page_map": ["Fern Court", {"kind": "paragraph", "text": "Fern Court"}, {"kind": "progress", "text": "Fern Court"}]}))
    assert "Fern" not in prompt


@pytest.mark.parametrize("text,state", [("This job is no longer accepting applications", "closed"), ("Your application has been received!", "submitted"),
                                        ("Open every section to go on", "all_parts_needed"), ("Your form needs corrections", "needs_correction"), ("Upload your resume", "wants_resume")])
def test_facts_about_the_page_are_worked_out_here(text, state):
    assert state in pagemap.states(text)


def test_a_site_menu_stays_in_its_place(bot):
    from test_menus import SMS_CAPTION, show
    engine, page, _, _ = bot
    show(page, SMS_CAPTION)
    questions = [line for line in sent_for(engine, page)["page_map"]]
    assert next(i for i, line in enumerate(questions) if "SMS" in line) < next(i for i, line in enumerate(questions) if "Next Step" in line)


def test_the_assistant_gets_the_map(bot):
    engine, page, play, seen = bot
    page.set_content(PAGE)
    play(click("Add another"))
    engine.chat.assist(engine.state, "add one more of those")
    assert "page" not in seen[0] and {"kind": "error", "text": "City is not valid", "place": ""} in seen[0]["page_map"]


def test_help_is_counted_per_application(tmp_path):
    path = tmp_path / "count.sqlite"
    db.init_db(path)
    db.log_apply_event("old", "stuck", "", path)
    for job, events in {"a": ["stuck", "correction", "correction", "questions", "submitted"], "b": ["answer_not_accepted"]}.items():
        for event in ["help_counted", *events]:
            db.log_apply_event(job, event, "", path)
    health = db.bot_health(path=path)
    assert [(j["job_id"], j["stuck"], j["corrections"], j["asked"], j["submitted"]) for j in health["jobs"]] == [("b", 1, 0, 0, False), ("a", 1, 2, 1, True)]
    assert health["recent"] == {"stuck": 1.0, "corrections": 1.0, "asked": 0.5} and health["before"] is None


def test_a_correction_is_counted_without_its_words(bot, monkeypatch):
    engine, page, play, _ = bot
    play()
    logged = []
    monkeypatch.setattr(engine, "_safe_log", lambda *event: logged.append(event))
    page.set_content("<label>City <input id=c></label>")
    engine.chat.ask(engine.state.session_id, "set city to Kestrel")
    engine.chat.ask(engine.state.session_id, "what is my city?")
    assert logged.count(("correction",)) == 1 and "Kestrel" not in str(logged)


def test_errors_written_as_plain_text_are_kept_without_what_was_typed(bot):
    engine, page, _, _ = bot
    page.set_content("<h1>Contact</h1><p>Missing entry for required field: Location</p><p>\u201cFern\u201d is not valid, use 85799</p><label>City <input></label>")
    lines = sent_for(engine, page)["page_map"]
    assert "Error: Missing entry for required field: Location" in lines and "Error: [private] is not valid, use [private]" in lines
