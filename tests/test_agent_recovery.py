import json

import pytest
from playwright.sync_api import sync_playwright

from backend.ai.adapter import AIAdapter
from backend.apply.engine import ApplyEngine
from backend.apply.recovery import PortalRecovery


@pytest.fixture
def agent(tmp_path, monkeypatch):
    engine = ApplyEngine()
    engine.recovery = PortalRecovery(tmp_path / "memory.json")
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_ask_model_for_page", lambda *args: {"action":"ask_user"})
    monkeypatch.setattr("backend.apply.engine.load_apply_profile", lambda *args: {"city":"Boston"})
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<main></main>"))
        page.goto("https://careers.example.test/application")
        yield engine, page
        browser.close()


def test_visual_recovery_then_reuse_without_image(agent, monkeypatch):
    engine, page = agent
    calls = []

    def inspect(self, payload):
        assert "Municipality" in [item["text"] for item in payload["visible_text"]]
        calls.append(payload)
        return {"fields":[{"index":0, "label":"City", "value":"Invented"}]}

    monkeypatch.setattr(AIAdapter, "inspect_form", inspect)
    html = """<form><div>Municipality<input required name="unknown42"></div>
    <button type=button disabled onclick="document.body.innerHTML='<button>Submit Application</button>'">Next</button></form>
    <script>document.querySelector('input').oninput=()=>document.querySelector('button').disabled=false</script>"""
    page.set_content(html)
    assert engine.recovery.recover(page, engine, {"city":"Boston"})
    assert page.locator("input").input_value() == "Boston"
    stored = engine.recovery.path.read_text()
    assert "Boston" not in stored and "unknown42" not in stored and "example.test" not in stored
    page.set_content(html)
    engine.recovery = PortalRecovery(engine.recovery.path)
    assert engine.recovery.recover(page, engine, {"city":"Denver"})
    assert page.locator("input").input_value() == "Denver"
    assert len(calls) == 1
    page.goto("https://other.example.test/application")
    page.set_content(html)
    assert engine.recovery.recover(page, engine, {"city":"Atlanta"})
    assert len(calls) == 2


def test_recovery_stops_for_login_and_rejects_changed_fields(agent, monkeypatch):
    engine, page = agent
    def inspect(self, payload):
        page.locator("input").evaluate("e=>e.type='password'")
        return {"fields":[{"index":0, "label":"City"}]}
    monkeypatch.setattr(AIAdapter, "inspect_form", inspect)
    page.set_content('<form><input required name="f"></form>')
    assert not engine.recovery.recover(page, engine, {"city":"Boston"})
    assert page.locator("input").input_value() == ""
    monkeypatch.setattr(AIAdapter, "inspect_form", lambda *a: pytest.fail("request on login"))
    assert not engine.recovery.recover(page, engine, {"city":"Boston"})


def test_delayed_wizard_continues_until_approval(agent, monkeypatch):
    engine, page = agent
    page.set_content("""<h2>Contact</h2>
    <button type=button disabled onclick="document.querySelector('h2').innerText='Details';
    this.innerText='Save and Continue';this.onclick=()=>{this.innerText='Submit Application';
    this.onclick=()=>document.title='submitted'}">Next</button>
    <script>setTimeout(()=>document.querySelector('button').disabled=false,500)</script>""")
    monkeypatch.setattr(engine, "_review_once", lambda p: engine._stop_event.set())
    monkeypatch.setattr(engine, "_pause_for_manual", lambda *a, **k: pytest.fail(str(a)))
    monkeypatch.setattr(engine, "_complete_application_fields", lambda page: None)
    engine._wait_for_review(page)
    assert page.locator("button").inner_text() == "Submit Application"
    assert page.title() != "submitted" and not engine._review_approved


def test_unlabelled_field_request_is_text_only(monkeypatch):
    from backend.ai import adapter
    def post(self, url, headers, json):
        assert all(isinstance(message["content"], str) for message in json["messages"])
        assert "image" not in str(json) and "Municipality" in str(json)
        return adapter.httpx.Response(200, json={"choices":[{"message":{"content":'{"fields":[]}'}}]})
    monkeypatch.setenv("OPENAI_API_KEY","test")
    monkeypatch.setattr(adapter.httpx.Client, "post", post)
    box = {"x":1, "y":1, "width":1, "height":1}
    payload = {"labels":["City"], "fields":[{"index":0, "box":box, "hint":""}], "visible_text":[{"text":"Municipality", "box":box}]}
    assert AIAdapter("openai_api").inspect_form(payload) == {"fields":[]}


def test_agent_recovers_unknown_field_and_proceeds_to_review(agent, monkeypatch):
    engine, page = agent
    page.set_content("""<form><div>Municipality<input required name="q17"></div>
        <button type=button disabled onclick="this.outerHTML='<button>Submit Application</button>'">Continue</button></form>
        <script>document.querySelector("input").oninput=()=>document.querySelector("button").disabled=false</script>""")
    monkeypatch.setattr(AIAdapter, "inspect_form", lambda *args: {"fields":[{"index":0,"label":"City"}]})
    monkeypatch.setattr(engine, "_ask_model_for_answers", lambda *args: {})
    monkeypatch.setattr(engine, "_pause_for_manual", lambda *a, **kw: pytest.fail("manual pause"))
    monkeypatch.setattr(engine, "_review_once", lambda p: engine._stop_event.set())
    def no_questions(**kw):
        if kw.get("status") == "questions":
            pytest.fail("unnecessary question")
    monkeypatch.setattr(engine, "_set", no_questions)
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    engine._wait_for_review(page)
    assert page.locator("input").input_value() == "Boston"
    assert page.locator("button").inner_text() == "Submit Application"
    assert not engine._review_approved


def test_agent_skips_untrusted_and_stale_suggestions(agent, monkeypatch):
    engine, page = agent
    page.set_content('<form><input required id="m1"><input required id="m2"></form>')
    engine._skipped.add("city")
    monkeypatch.setattr(AIAdapter, "inspect_form", lambda *args: {"fields":[
        {"index":0,"label":"City"}, {"index":1,"label":"Password"}, {"index":-1,"label":"Email"}]})
    assert not engine.recovery.recover(page, engine, {"city":"Boston", "email":"a@example.org"})
    assert all(el.input_value() == "" for el in page.locator("input").all())


def test_dropdown_learns_method_only(agent, monkeypatch):
    engine, page = agent
    page.set_content('<form><select aria-label="Office"><option>Select</option><option>Denver</option><option>Boston</option></select></form>')
    field = engine._read_easy_apply_fields(page)[0]
    monkeypatch.setattr(engine, "_resolve_choice_option", lambda *args: "")
    assert engine._fill_easy_apply_field_once(page, field, "Denver")
    assert list(json.loads(engine.recovery.path.read_text()).values()) == ["exact"]
    page.locator("select").select_option(label="Select")
    monkeypatch.setattr(engine, "_resolve_choice_option", lambda *args: pytest.fail("did not reuse method"))
    assert engine._fill_easy_apply_field_once(page, field, "Boston")
    assert page.locator("select").input_value() == "Boston"


def test_verification_clear_resumes_without_resume_click(agent, monkeypatch):
    from backend.apply import engine as module
    engine, page = agent
    monkeypatch.setattr(module, "log_apply_event", lambda *args: None)
    engine.state.job_id = "auto-resume-synthetic"
    page.set_content("""<h1>Sign in</h1><input type=password>
        <script>setTimeout(()=>document.body.innerHTML='<form id="apply-form"><input name=email></form>', 600)</script>""")
    assert engine._visible_wall(page)
    import time
    started = time.monotonic()
    def check_timeout(page):
        assert time.monotonic() - started < 8
    monkeypatch.setattr(engine, "_idle_capture", check_timeout)
    engine._wait_if_wall(page)
    assert engine._has_application_form(page)
    assert engine.state.wall is None


def test_visual_opt_out(agent, monkeypatch):
    from backend.apply import recovery
    engine, page = agent
    monkeypatch.setattr(recovery, "load_config", lambda: {"visual_recovery":False})
    monkeypatch.setattr(AIAdapter, "inspect_form", lambda *a: pytest.fail("vision disabled"))
    page.set_content('<form><input required name="anonymous"></form>')
    assert not engine.recovery.recover(page, engine, {"city":"Boston"})


def test_workday_footer_requires_a_navigation_label(agent):
    from backend.apply import workday
    engine, page = agent
    page.set_content("""<button data-automation-id="pageFooterNextButton"
        onclick="document.title='submitted'">Apply</button>""")
    assert not workday.click_next(page)
    page.locator('button').evaluate("e=>{e.innerText='Continue';e.ariaLabel='Submit application'}")
    assert not workday.click_next(page)
    assert not engine._review_approved and page.title() == ""


def test_single_page_recovers_without_submitting(agent, monkeypatch):
    engine, page = agent
    page.set_content("""<form><div>Municipality<input required name="m1"></div>
        <button onclick="document.title='submitted'">Submit Application</button></form>""")
    monkeypatch.setattr(AIAdapter, "inspect_form", lambda *args: {"fields":[{"index":0,"label":"City"}]})
    assert engine._recover_step(page)
    assert page.locator("input").input_value() == "Boston"
    assert page.title() != "submitted" and not engine._review_approved
