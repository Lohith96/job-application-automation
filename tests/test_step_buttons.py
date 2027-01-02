"""Buttons that move an application on, whatever the site calls them."""
import pytest
from playwright.sync_api import sync_playwright

from backend.apply import engine as engine_module
from backend.apply.chat import wants_click
from backend.apply.engine import ApplyEngine
from backend.apply.steps import FINAL, NEXT, click_next, controls, mentioned_button, named_button, navigation_status

STEP = """<div class=side><button>Employment Information</button></div>
<h2>Contact Information</h2><label>Home Zip Code <input name=zip value="VALUE"></label>
<button>Back</button><button onclick="document.querySelector('h2').textContent='Employment'; window.clicked='CAPTION'">
<span>CAPTION</span> <svg width=20 height=20></svg></button>
<button onclick="window.clicked='submit'">Save &amp; Submit now</button>"""


@pytest.fixture
def page():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield browser.new_page()
        browser.close()


@pytest.fixture
def engine(monkeypatch):
    engine = ApplyEngine()
    engine._running = True
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    return engine


def show(page, caption="Save &amp; Go to Next Section", value="94105"):
    page.set_content(STEP.replace("CAPTION", caption).replace("VALUE", value))


def test_captions():
    for text in ("Next", "Next →", "Save & Go to Next Section", "Save and Continue", "Continue to next step", "Go to the next page",
                 "Save & Next", "Proceed", "Review your application", "Continue to review"):
        assert NEXT.fullmatch(text), text
        assert not FINAL.fullmatch(text), text
    for text in ("Submit", "Submit application →", "Save & Submit", "Complete application", "Finish and submit my application"):
        assert FINAL.fullmatch(text), text
        assert not NEXT.fullmatch(text), text
    for text in ("Next job", "Back", "Continue with Google", "Continue to payment", "Save for later", "Save"):
        assert not NEXT.fullmatch(text) and not FINAL.fullmatch(text), text


def test_real_ladders_caption_advances(page):
    show(page)
    assert len(controls(page, NEXT)) == 1
    assert "enabled Next" in navigation_status(page)
    assert click_next(page)[0]
    assert page.locator("h2").inner_text() == "Employment"


@pytest.mark.parametrize("message", ["go to next section", "there is a button save & go to next section", "next"])
def test_chat_uses_the_real_caption(page, engine, monkeypatch, message):
    show(page)
    engine.state.status, engine.state.wall = "paused", "wizard"
    monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30: fn(page))
    assert "new application step" in engine.chat.ask(engine.state.session_id, message)["reply"]
    assert engine.state.status == "resuming"


def test_chat_clicks_an_unfamiliar_button_the_user_names(page, engine, monkeypatch):
    show(page, "Onward to questions")
    engine.state.status, engine.state.wall = "paused", "wizard"
    monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30: fn(page))
    say = lambda text: engine.chat.ask(engine.state.session_id, text)["reply"]
    # When stuck, it says what it can see.
    assert "“Onward to questions”" in say("next")
    say("don't click onward to questions")
    say("click save & submit now")
    say("click back")
    assert page.evaluate("window.clicked") is None
    assert "new application step" in say("please click the Onward to Questions button")
    assert page.evaluate("window.clicked") == "Onward to questions"


def test_ai_choice_is_used_only_for_a_safe_visible_button(page, engine, monkeypatch):
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine, "_recover_step", lambda *a, **k: False)
    answer = {}
    monkeypatch.setattr(engine, "_ask_model_for_page", lambda page, goal: answer)
    for target in ("Save & Submit now", "Back", "Not on the page", ""):
        show(page, "Onward to questions")
        answer.update(action="click", target=target)
        assert not engine._next_step(page, "Continue.")[0], target
        assert page.evaluate("window.clicked") is None
    answer.update(target="Onward to questions")
    assert engine._next_step(page, "Continue.")[0]
    assert page.evaluate("window.clicked") == "Onward to questions"


def test_duplicate_or_unsafe_captions_are_refused(page):
    page.set_content("<button>Add</button><button>Add</button><button>Accept terms</button><button disabled>Go</button>")
    for caption in ("Add", "Accept terms", "Go"):
        assert named_button(page, caption) is None
    page.set_content("<button>Add</button><button>Add education</button>")
    assert mentioned_button(page, "click add education please") == "Add education"


def test_click_requests():
    assert wants_click("press Add education")
    for text in ("don't click add", "why didn't you click next?", "Show fields"):
        assert not wants_click(text), text


def test_home_zip_code_uses_the_saved_postal_code(page, engine, monkeypatch):
    show(page, value="")
    monkeypatch.setattr(engine_module, "load_apply_profile", lambda path="": {})
    monkeypatch.setattr(engine_module, "remembered_answer", lambda label: "94105" if label == "postal" else "")
    engine._complete_application_fields(page)
    assert page.locator("input").input_value() == "94105"
