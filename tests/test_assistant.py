"""The assistant looks, acts, checks and tries another way, inside fixed limits."""
import json

import pytest
from playwright.sync_api import sync_playwright

from backend.ai.adapter import AIAdapter
from backend.apply import engine as engine_module
from backend.apply.assistant import Assistant, report
from backend.apply.engine import ApplyEngine

FORM = "<form><label>First name <input required></label><label>Email <input type=email required></label><button type=submit onclick=\"window.sent=1\">%s</button></form>"


@pytest.fixture
def bot(monkeypatch, tmp_path):
    engine = ApplyEngine()
    resume = tmp_path / "Casey_resume.docx"
    resume.write_bytes(b"resume")
    engine._resume_path = str(resume)
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    seen = []

    def play(*moves):
        """Answer each AI request with the next move. A caption stands for the id the page gave it."""
        queue = list(moves)

        def reply(self, prompt):
            data = json.loads(prompt.split("\nINPUT:\n")[1])
            seen.append(data)
            move = dict(queue.pop(0) if queue else {"action": "ask_user", "reason": "What next?"})
            for item in data.get("buttons", []) + [{"id": f.get("id"), "text": f["label"]} for f in data["fields"]]:
                if item["text"].strip(" *") == move.get("id"):
                    move["id"] = item["id"]
                    break
            return move
        monkeypatch.setattr(AIAdapter, "complete_json", reply)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        engine._limit_waits(context)
        context.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<p>empty</p>"))
        page = context.new_page()
        page.goto("https://jobs.employer.test/apply")
        engine._context, engine._page = context, page
        engine._set(status="paused", wall="wizard", job_id="bot", message="Stuck")
        monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30: fn(page))
        yield engine, page, play, seen
        browser.close()


def click(caption):
    return {"action": "click", "id": caption, "reason": "try it"}


def test_it_tries_another_way_when_the_first_changes_nothing(bot):
    engine, page, play, seen = bot
    page.set_content("<button>Start</button><button onclick=\"document.body.innerHTML='<label>First name <input></label>'\">Begin here</button>")
    play(click("Start"), click("Start"), click("Begin here"), {"action": "done"})
    result = Assistant(engine).run(page, "Open the form")
    assert result["done"] and result["did"] == ["Clicked “Begin here”"]
    assert "nothing changed" in seen[1]["history"][0] and "already changed nothing" in seen[2]["history"][1]


def test_done_is_only_believed_when_the_goal_is_reached(bot):
    engine, page, play, _ = bot
    page.set_content("<button onclick=\"document.title='open';this.after('Opened')\">Open</button>")
    play({"action": "done"}, click("Open"))
    result = Assistant(engine).run(page, "Open it", met=lambda page: page.title() == "open")
    assert result["done"] and result["did"]


@pytest.mark.parametrize("caption", ["Submit application", "Send application", "I agree", "Accept terms", "Create account", "Sign in", "Pay now", "Delete my data",
                                     "Withdraw", "Done", "Apply", "Save"])
def test_it_never_presses_what_only_the_user_may(bot, caption):
    engine, page, play, _ = bot
    page.set_content(FORM % caption)
    play(click(caption))
    result = Assistant(engine).run(page, "Go on", "click " + caption)
    assert not result["changed"] and page.evaluate("window.sent") is None


def test_it_does_not_press_next_with_required_fields_empty(bot):
    engine, page, play, seen = bot
    page.set_content(FORM % "Next")
    play(click("Next"))
    Assistant(engine).run(page, "Go on")
    assert page.evaluate("window.sent") is None and "required fields are still empty" in seen[1]["history"][0]


def test_invented_answers_and_agreements_are_refused(bot):
    engine, page, play, seen = bot
    page.set_content("<label>Desired salary <input id=pay></label><label><input type=checkbox id=ok>I agree to the terms</label>")
    play({"action": "type", "id": "Desired salary", "value": "200000"}, {"action": "type", "id": "I agree to the terms", "value": "Yes"})
    Assistant(engine).run(page, "Go on")
    assert page.locator("#pay").input_value() == "" and not page.locator("#ok").is_checked()


def test_a_field_the_user_did_not_name_is_never_typed_in(bot):
    engine, page, play, seen = bot
    page.set_content("<label>City <input id=city></label><label>Team <input id=team></label>")
    request = "get rid of that app message, and set team to Kestrel"
    play({"action": "type", "id": "City", "value": "app message"}, {"action": "type", "id": "City", "value": "Kestrel"}, {"action": "type", "id": "Team", "value": "Kestrel"})
    Assistant(engine).run(page, "Do what the user asks", request)
    assert page.locator("#city").input_value() == "" and page.locator("#team").input_value() == "Kestrel"


def test_only_the_resume_is_uploaded(bot):
    engine, page, play, _ = bot
    page.set_content("""<div><p>Your resume</p><button onclick="this.nextElementSibling.click()">Pick a document</button><input type=file id=cv style="display:none" onchange="this.after('ok')"></div>
      <section><p>Add a cover letter</p><button onclick="this.nextElementSibling.click()">Cover letter</button><input type=file id=letter style="display:none"></section>""")
    play(click("Pick a document"), click("Cover letter"))
    Assistant(engine).run(page, "Go on")
    count = "e => e.files.length"
    assert page.locator("#cv").evaluate(count) == 1 and page.locator("#letter").evaluate(count) == 0


def test_a_stuck_step_is_worked_on_before_the_user_is_asked(bot):
    engine, page, play, _ = bot
    page.set_content("<h2>One</h2><button onclick=\"document.body.innerHTML='<h2>Two</h2><label>City <input></label><button>Next</button>'\">Use the short form</button>")
    engine._set(status="filling", wall=None)
    play(click("Use the short form"))
    engine._pause_for_manual(page, "The step did not advance.", wizard=True)
    assert "Two" in page.inner_text("body") and engine.state.status == "filling"


def test_the_same_problem_is_not_worked_on_twice(bot):
    engine, page, play, seen = bot
    page.set_content("<p>Nothing here</p>")
    play({"action": "ask_user", "reason": "What next?"})
    assert not engine._assist_when_stuck(page, "Stuck")
    count = len(seen)
    assert not engine._assist_when_stuck(page, "Stuck") and len(seen) == count


def test_chat_requests_the_bot_does_not_know_reach_the_assistant(bot, monkeypatch):
    engine, page, play, seen = bot
    page.set_content("<p>Pick a way</p><button onclick=\"document.title='typed';document.body.append('Opened')\">Enter it myself</button><label>City <input></label>")
    play(click("Enter it myself"), {"action": "done"})
    step = AIAdapter.complete_json
    monkeypatch.setattr(AIAdapter, "complete_json", lambda self, prompt: {"action": "act"} if "application_chat" in prompt else step(self, prompt))
    reply = engine.chat.ask(engine.state.session_id, "choose the option where I type everything by hand")["reply"]
    assert page.title() == "typed" and "Clicked “Enter it myself”" in reply


def test_the_reply_reports_only_what_happened():
    nothing = {"did": [], "ask": "", "done": False}
    assert "nothing changed" in report(nothing)
    assert report({**nothing, "did": ["Clicked “A”"], "ask": "Which visa?"}) == "Clicked “A”. Which visa?"


@pytest.mark.parametrize("request_text,count", [("I need one more job entry here", 1), ("add two more jobs", 2)])
def test_add_is_pressed_only_as_often_as_asked(bot, request_text, count):
    engine, page, play, _ = bot
    page.set_content("""<h2>Work history</h2><button onclick="this.after('Job added');window.n=(window.n||0)+1">+ Add position</button><label>City <input></label>""")
    play(*[click("+ Add position")] * 6)
    engine.chat.assist(engine.state, request_text)
    assert page.evaluate("window.n") == count
