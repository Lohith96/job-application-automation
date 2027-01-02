"""An employer page whose Apply link ignores clicks, with an optional sign-in and a “Save” that submits."""
import pytest
from playwright.sync_api import sync_playwright

from backend.apply import engine as engine_module
from backend.apply.chat import wants_apply
from backend.apply.engine import GUEST, ApplyEngine
from backend.apply.steps import final_control, mentioned_button, named_button

SITE = "https://jobs.employer.test"
COOKIES = """<div id=banner style="position:fixed;bottom:0">We use cookies for marketing.<button onclick="choose('all')">Accept all</button>%s</div>
<script>function choose(v){document.title=v;document.getElementById('banner').remove()}</script>"""
JOB = """<h1>Platform Engineer</h1><a href="/ApplicationMethods?jobId=1">Apply</a><a href="/other" aria-label="Apply for Another Role">Apply</a>
<script>window.clicks=0;document.addEventListener('click',e=>{if(e.target.closest('a')){window.clicks++;e.preventDefault()}},true)</script>"""
METHODS = """<h2>Already registered? Login</h2><form><input name=username><input type=password><button>Log in</button></form>
<p>First time here? Choose a method</p><a role=button>Copy &amp; Paste</a><a role=button href="/Register?jobId=1">Without Resume</a><a role=button>From Device</a>"""
REGISTER = """<p>Personal info, step 2 of 2</p><form onsubmit="window.sent=1;return false"><label>First Name * <input required></label>
<label>Email * <input type=email required></label><label>Resume File * <input type=file required></label>
<button type=submit>Save</button><button type=reset>Cancel</button></form>"""


@pytest.fixture
def site(monkeypatch):
    engine, seen = ApplyEngine(), []
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_save_apply_links", lambda url: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine, "_ask_model_for_action", lambda *args: pytest.fail("opening this page needs no AI"))
    monkeypatch.setattr(engine_module, "log_apply_event", lambda *args: None)
    pages = {"/job": JOB + COOKIES % "<button onclick=\"choose('none')\">Reject all</button>", "/ApplicationMethods": METHODS, "/Register": REGISTER}

    def serve(route):
        path = route.request.url.removeprefix(SITE).split("?")[0]
        seen.append(path)
        route.fulfill(content_type="text/html", body=pages.get(path, "<h1>Wrong page</h1>"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        context.route("**/*", serve)
        page = context.new_page()
        engine._context, engine._page, engine._apply_url = context, page, SITE + "/job"
        page.goto(engine._apply_url)
        yield engine, page, seen, monkeypatch
        browser.close()


def test_dead_apply_link_and_optional_signin_reach_the_form(site):
    engine, page, seen, _ = site
    result = engine._open_application(page)
    assert result.url == SITE + "/Register?jobId=1"
    assert seen == ["/job", "/ApplicationMethods", "/Register"]


def test_a_reload_that_swallows_the_guest_route_is_retried(site):
    engine, page, seen, _ = site
    page.goto(SITE + "/ApplicationMethods?jobId=1")
    failures = []

    def interrupted(route):
        failures.append(1)
        route.abort("aborted") if len(failures) == 1 else route.fallback()

    page.context.route("**/Register*", interrupted)
    engine._wait_if_wall(page)
    assert page.url == SITE + "/Register?jobId=1" and len(failures) == 2


def test_cookies_are_declined_when_possible(site):
    engine, page, *_ = site
    engine._dismiss_cookie_banner(page)
    assert page.title() == "none"


def test_a_button_outside_the_banner_is_never_a_cookie_answer(site):
    engine, page, *_ = site
    page.set_content("<p>This site uses cookies.</p><div><p>Terms of employment</p><button onclick=\"document.title='agreed'\">I agree</button></div>")
    engine._dismiss_cookie_banner(page)
    assert page.title() == ""


@pytest.mark.parametrize("text", ["click on apply there", "continue"])
def test_asking_for_apply_opens_the_form_from_the_pause(site, text):
    engine, page, seen, monkeypatch = site
    monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30: fn(page))
    replies = []

    def pause(page, message, wizard=False):
        engine._set(status="paused", wall="wizard", job_id="x", message=message)
        replies.append(engine.chat.ask(engine.state.session_id, text)["reply"])
        assert engine._resume_event.is_set(), replies
        engine._resume_event.clear()

    monkeypatch.setattr(engine, "_pause_for_manual", pause)
    assert engine._wait_for_form(page).url == SITE + "/Register?jobId=1"
    assert len(replies) == 1 and ("Clicking Apply" in replies[0]) == ("apply" in text)


def test_a_save_that_submits_is_only_the_users_to_approve(site):
    engine, page, *_ = site
    page.goto(SITE + "/Register?jobId=1")
    assert final_control(page).inner_text() == "Save"
    assert named_button(page, "Save") is None and not mentioned_button(page, "click save")
    assert not engine._click_named_control(page, "Save")
    with pytest.raises(RuntimeError):
        engine._unanswered_required_fields = lambda page: []
        engine._submit(page)
    assert page.evaluate("window.sent") is None


def test_an_ordinary_save_is_not_a_submission(site):
    _, page, *_ = site
    page.set_content("<p>Step 1 of 3</p><form><input><button type=submit>Save</button></form>")
    assert final_control(page) is None and named_button(page, "Save") is not None


@pytest.mark.parametrize("text", ["click on apply there", "click apply", "please click the apply button", "press apply on this page", "click on that apply now"])
def test_ways_to_ask_for_apply(text):
    assert wants_apply(text)


@pytest.mark.parametrize("text", ["don't click apply", "click apply and submit it", "did you click apply to all jobs"])
def test_other_sentences_do_not_click_apply(text):
    assert not wants_apply(text)


@pytest.mark.parametrize("caption,guest", [("Without Resume", True), ("Continue as guest", True), ("Apply without an account", True),
                                           ("Create an account", False), ("Register", False), ("Sign in with Google", False)])
def test_guest_routes_never_create_accounts(caption, guest):
    assert bool(GUEST.fullmatch(caption)) == guest
