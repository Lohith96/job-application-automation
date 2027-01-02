from concurrent.futures import ThreadPoolExecutor

import pytest
from playwright.sync_api import sync_playwright

from backend.apply.engine import ApplyEngine
from backend.ai.adapter import AIAdapter


def test_chat_preview_and_browser_edit(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "filling"
    engine.state.job_id = "chat-test"
    session = engine.state.session_id
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
          <form onsubmit="document.title='Submitted';return false">
          <label for="first">First name</label><input id="first" name="first" value="Old">
          <label for="city">City</label><input id="city" name="city" required>
          <label for="region">Region</label><select name="region" id="region">
          <option>East</option><option>West</option></select>
          <button type="submit">Submit</button></form>""")
        with ThreadPoolExecutor(1) as pool:
            def conversation():
                try:
                    result = engine.chat.ask(session, "Set first name to Casey")
                    assert result["applied"]["value"] == "Casey"
                    assert engine.state.wall == "chat"
                    assert "City" in engine.chat.ask(session, "What is missing?")["reply"]
                    engine.chat.ask(session, "Select West for Region")
                    engine.chat.ask(session, "Set city to Boston")
                finally:
                    engine.resume_after_user()

            future = pool.submit(conversation)
            assert engine._chat_pause.wait(2)
            engine._chat_checkpoint(page)
            future.result()
        assert page.locator("#first").input_value() == "Casey"
        assert page.locator("#region").input_value() == "West"
        assert page.locator("#city").input_value() == "Boston"
        assert page.title() != "Submitted"
        assert engine.state.status == "filling"
        browser.close()


def test_ai_preview_is_session_bound(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "review"
    session = engine.state.session_id
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(type("Page", (), {"url": "local", "frames": []})()))
    monkeypatch.setattr(engine, "_read_easy_apply_fields", lambda page: [
        {"label": "City", "kind": "text", "value": "PrivateName"},
        {"label": "Password", "kind": "text", "value": "secret"},
    ])
    applied = {}

    def model(self, prompt):
        assert "PrivateName" not in prompt and "Password" not in prompt
        assert "correction assistant" in self._system_prompt(prompt)
        return {"index": 0, "value": "Chicago"}

    def fake_apply(page, proposal, remember):
        applied.update(proposal)
        return {"reply": "Updated and verified City.", "applied": {"label": "City", "value": proposal["value"]}}

    monkeypatch.setattr(AIAdapter, "complete_json", model)
    monkeypatch.setattr(engine.chat, "apply", fake_apply)
    monkeypatch.setattr(engine.chat, "operate", lambda *args: None)  # This stand-in page has nothing to press.
    result = engine.chat.ask(session, "I moved to Chicago, please fix my location")
    assert result["applied"]["value"] == "Chicago"
    with pytest.raises(ValueError, match="application has changed"):
        engine.chat.ask("old-session", "I moved to Chicago, please fix my location")
    refused = engine.chat.ask(session, "please submit")
    assert "approve submission" in refused["reply"].lower()
    with pytest.raises(ValueError, match="exact replacement"):
        engine.chat.ask(session, "please invent a city")


def test_signin_chat_rechecks_visible_prompt_and_uploads(fixture_resume, monkeypatch):
    from backend.db import init_db
    init_db()
    engine = ApplyEngine()
    engine._resume_path = str(fixture_resume)
    engine.state.job_id = "signin-chat"
    engine.state.status = "opening"
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
          <script>const strings = 'Enter the verification code';</script>
          <div hidden>Two-factor verification<input type=password></div>
          <h2>Getting Started</h2>Automatically prefill your application by uploading your resume.
          <input type=file hidden onchange="document.querySelector('button').disabled=false">
          <button disabled onclick="document.querySelector('h2').textContent='Profile Information'">Next</button>
          <div id="otp">Enter the verification code<input autocomplete="one-time-code"></div>
        """)
        assert engine._visible_wall(page) == "2fa"
        with ThreadPoolExecutor(1) as pool:
            def respond():
                try:
                    engine.run_on_page(lambda p: p.locator("#otp").evaluate("e => e.remove()"), timeout=5)
                    return engine.chat.ask(engine.state.session_id, "I signed in, continue")
                except Exception:
                    engine._stop_event.set()
                    raise
            future = pool.submit(respond)
            engine._wait_if_wall(page)
            assert "Rechecking" in future.result()["reply"]
        assert engine._visible_wall(page) is None
        assert engine._has_application_form(page)
        monkeypatch.setattr(engine, "_pause_for_manual", lambda *args: pytest.fail("Unexpected upload pause"))
        engine._advance_resume_start(page)
        assert page.locator("h2").inner_text() == "Profile Information"
        assert page.locator("input[type=file]").evaluate("e => e.files[0].name") == fixture_resume.name
        browser.close()


def test_next_from_stale_review_never_approves(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "review"
    engine.state.job_id = "test-next"
    monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(page))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""<iframe srcdoc="<h2>Getting Started</h2>
            <button type=submit onclick='this.outerHTML=&quot;&lt;button&gt;Submit Application&lt;/button&gt;&quot;'>Next</button>"></iframe>""")
        from backend.apply.steps import final_control, requests_next
        assert not requests_next("Don't click next")
        assert final_control(page) is None
        with pytest.raises(RuntimeError, match="not a verified final"):
            engine.approve_review()
        message = "it is not approval, it is next, can you click on next but this application taking this as approval."
        result = engine.chat.ask(engine.state.session_id, message)
        assert "Clicked Next" in result["reply"]
        assert final_control(page) is not None
        assert not engine._review_approved
        assert engine.state.status == "resuming"
        with pytest.raises(RuntimeError, match="approval"):
            engine._submit(page)
        browser.close()


def test_wizard_requires_fresh_approval_after_next(monkeypatch):
    import time
    from backend.db import init_db
    init_db()
    engine = ApplyEngine()
    engine.state.status = "filling"
    engine.state.job_id = "wizard-review"
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    # Chat drives this step. Continuing without the user is covered in test_saved_answer_steps.
    monkeypatch.setattr(engine, "_next_disabled", lambda *a: False)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
          <h2>1. Getting Started</h2>
          <button type="submit" disabled onclick="this.remove();document.querySelector('#final').hidden=false">Next</button>
          <button id="final" hidden onclick="document.title='Submitted'">Submit Application</button>
        """)
        with ThreadPoolExecutor(1) as pool:
            def wait_for(status):
                deadline = time.monotonic() + 40
                while engine.state.status != status and time.monotonic() < deadline:
                    time.sleep(.05)
                assert engine.state.status == status

            def advance():
                try:
                    wait_for("paused")
                    assert engine.state.wall == "wizard"
                    ask = lambda msg: engine.chat.ask(engine.state.session_id, msg)["reply"]
                    assert "disabled" in ask("Why am I stuck?")
                    assert "disabled" in ask("click next")
                    engine.run_on_page(lambda p: p.locator("button").first.evaluate("el => el.disabled=false"))
                    assert "enabled Next" in ask("What is missing?")
                    assert "Clicked Next" in ask("Can you click on next?")
                    wait_for("review")
                    assert not engine._review_approved
                    assert "couldn't identify" in ask("Next")
                    assert engine.state.status == "review"
                    engine.approve_review()
                except Exception:
                    engine._stop_event.set()
                    raise
            future = pool.submit(advance)
            engine._wait_for_review(page)
            future.result()
        assert page.title() != "Submitted"
        engine._submit(page)
        assert page.title() == "Submitted"
        browser.close()


def test_completed_steps_advance_without_approval(monkeypatch):
    from backend.apply.steps import requests_next
    assert requests_next("I'm asking app to go next but it is unable to click on to, can you proceed by clicking on next?")
    engine = ApplyEngine()
    engine.state.status = "opening"
    engine._resume_path = "Example.docx"
    monkeypatch.setattr(engine, "_ai_provider", lambda: "openai_api")
    monkeypatch.setattr(engine, "_private_values", lambda: {})
    decisions = []
    def model(self, prompt):
        assert '"Next"' in prompt
        decisions.append(prompt)
        return '{"action":"click","target":"Next"}'
    monkeypatch.setattr(AIAdapter, "complete", model)
    monkeypatch.setattr(engine, "_pause_for_manual", lambda *a, **k: pytest.fail(str(a)))
    monkeypatch.setattr(engine, "_review_once", lambda page: engine._stop_event.set())
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
          <h2>Getting Started</h2><main>Automatically prefill your application by uploading your resume. Example.docx</main>
          <ui5-button aria-label="Go to profile information">Next</ui5-button>
          <script>
            const heading = document.querySelector('h2');
            document.querySelector('ui5-button').addEventListener('click', function() {
              heading.textContent = 'Profile Information';
              this.outerHTML = '<button>Next</button>';
              document.querySelector('button').onclick = function() {
                heading.textContent = 'Review';
                this.outerHTML = '<button>Submit Application</button>';
              };
            });
          </script>""")
        engine._advance_resume_start(page)
        assert page.locator("h2").inner_text() == "Profile Information"
        engine._wait_for_review(page)
        assert page.locator("h2").inner_text() == "Review"
        assert len(decisions) == 2 and not engine._review_approved
        browser.close()


def test_next_inside_closed_component():
    from backend.apply.steps import click_next
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
            <h2>Getting Started</h2><div id="footer"></div>
            <script>
              const root = document.querySelector('#footer').attachShadow({mode:'closed'});
              root.innerHTML = '<button>Next</button>';
              root.querySelector('button').onclick = () => {
                document.querySelector('h2').textContent = 'Profile Information';
                root.innerHTML = '';
              };
            </script>
        """)
        assert click_next(page)[0]
        assert page.locator("h2").inner_text() == "Profile Information"
        browser.close()


def test_profile_address_in_closed_component(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "paused"
    engine.state.wall = "wizard"
    engine._answers = {"address": "14 Example Lane", "city": "Springfield", "postal": "01234"}
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(page))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
          <h2>2. Profile Information</h2><div id="profile"></div><button>Next</button>
          <script>document.querySelector('#profile').attachShadow({mode:'closed'}).innerHTML =
            '<label>Address Line 1*<input required></label><label>Address Line 2<input></label>' +
            '<input aria-label="City" aria-required="true"><input aria-label="Zip/Postal Code*" required>';</script>""")
        assert "Address Line 1" in engine._address_blocker(page)
        assert "Address Line 1" in engine.chat.ask(engine.state.session_id, "What is missing?")["reply"]
        result = engine.chat.ask(engine.state.session_id, "fill the address filed, you missed that")
        assert result["applied"]["value"] == "14 Example Lane"
        engine._fill_saved_answers(page)
        values = {f["label"]:f["value"] for f in engine._read_easy_apply_fields(page)}
        assert values == {"Address Line 1":"14 Example Lane", "Address Line 2":"", "City":"Springfield", "Zip/Postal Code":"01234"}
        assert not engine._address_blocker(page)
        page.set_content("<h2>2. Profile Information</h2><button>Next</button>")
        assert "cannot read" in engine.chat.ask(engine.state.session_id, "What is missing?")["reply"]
        assert not engine._next_step(page, "Next")[0]
        browser.close()


def test_company_redirect_signin_pauses_before_form_error(monkeypatch):
    from backend.db import init_db
    init_db()
    engine = ApplyEngine()
    engine.state.job_id = "company-signin"
    engine.state.status = "opening"
    monkeypatch.setattr(engine, "_ask_model_for_action", lambda *args: pytest.fail("No model call on sign-in"))
    monkeypatch.setattr(engine, "_save_apply_links", lambda *args: None)
    monkeypatch.setattr(engine, "_click_apply_button", lambda page: page)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""<iframe srcdoc="<h2>Career Opportunities: Sign In</h2>
          Enter your email address and password
          <input type=email><input type=password><button>Sign In</button>
          <a>Create an account</a>"></iframe>""")
        assert engine._visible_wall(page) == "signin"
        with ThreadPoolExecutor(1) as pool:
            def finish_signin():
                try:
                    engine.run_on_page(lambda p: p.set_content('<form id="apply-form"><input name="city"></form>'), timeout=8)
                    assert engine.state.wall == "signin"
                    assert "employer" in engine.chat.ask(engine.state.session_id, "why is it stuck?")["reply"]
                    engine.chat.ask(engine.state.session_id, "continue")
                except Exception:
                    engine._stop_event.set()
                    raise
            future = pool.submit(finish_signin)
            assert engine._open_application(page) is page
            future.result()
        assert engine._has_application_form(page)
        assert engine.state.wall is None
        browser.close()


def test_dependent_state_dropdown(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "paused"
    engine.state.wall = "wizard"
    engine._answers = {"state": "Colorado"}
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(page))
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        form = """
        <div id="fields"></div>
        <script>
        var root = document.querySelector('#fields').attachShadow({mode:'closed'});
        root.innerHTML = `
          <input role="combobox" aria-label="Country" required value="United States" aria-expanded="true">
          <div role="listbox"><div role="option">United States Minor Outlying Islands</div>
          <div role="option">United States</div></div>
          <select aria-label="State/Province" disabled><option>Not Selected</option><option>Colorado</option></select>`;
        root.querySelectorAll('[role=option]').forEach(o=>o.onclick=()=>{
            root.querySelector('input').value=o.innerText;
            root.querySelector('input').setAttribute('aria-expanded','false');
            root.querySelector('[role=listbox]').remove();
            setTimeout(()=>root.querySelector('select').disabled=false,200);
        });
        </script>"""
        page.set_content(form)
        assert engine._address_blocker(page)
        result = engine.chat.ask(engine.state.session_id, "Set State/Province to Colorado")
        assert result["applied"]["value"] == "Colorado"
        page.set_content(form)
        engine._complete_regions(page, {})
        values = {f['label']:f['value'] for f in engine._read_easy_apply_fields(page)}
        assert values == {"State/Province":"Colorado", "Country":"United States"}
        assert not engine._address_blocker(page)
        browser.close()


@pytest.mark.parametrize("initial", ["", "ted States"])
def test_country_search_commits_exact_match_once(initial, monkeypatch):
    engine = ApplyEngine()
    engine._answers = {"country": "united states", "state": "Colorado"}
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
          <input role="combobox" aria-label="Country" aria-expanded="false" placeholder="Select" required>
          <div role="listbox"></div>
          <select aria-label="State/Province" disabled><option>Not Selected</option><option>Colorado</option></select>
          <script>
          const input=document.querySelector('input'), list=document.querySelector('div');
          input.oninput=()=>{
            document.title+='query';
            if(input.value.toLowerCase()!=='united states') return;
            input.setAttribute('aria-expanded','true');
            setTimeout(()=>{
              list.innerHTML='<div role="option">United States Minor Outlying Islands</div><div role="option"><b>United</b> States</div>';
              for(const item of list.children) item.onpointerdown=e=>{
                e.preventDefault();
                input.value=item.innerText;
                document.title+=input.value;
                list.replaceChildren();
                input.setAttribute('aria-expanded','false');
                setTimeout(()=>document.querySelector('select').disabled=false,250);
              }
            },100);
          };
          </script>""")
        page.locator("input").evaluate("(el,value)=>el.value=value", initial)
        engine._complete_regions(page, {})
        engine._complete_regions(page, {})
        assert page.title() == "queryUnited States"
        assert page.locator("select").input_value() == "Colorado"
        browser.close()


def test_general_dropdown_scope_and_dependent_review_edit(monkeypatch):
    engine = ApplyEngine()
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
        <form>
          <label>Department<input role="combobox" aria-label="Department" aria-expanded="false"
            aria-controls="departments" required></label>
          <label>Office<select aria-label="Office" disabled><option>Select</option>
            <option>London East</option><option>London</option></select></label>
        </form>
        <div role="listbox" id="other"><div role="option" onclick="document.title='wrong'">Engineering</div></div>
        <div role="listbox" id="departments" hidden>
          <div role="option">Engineering Services</div><div role="option">Engineering</div>
        </div>
        <script>
        const input=document.querySelector('input'), menu=document.querySelector('#departments');
        input.onclick=()=>{input.setAttribute('aria-expanded','true');menu.hidden=false};
        menu.onclick=e=>{
          input.value=e.target.innerText;
          input.setAttribute('aria-expanded','false');
          menu.hidden=true;
          setTimeout(()=>document.querySelector('select').disabled=false,600);
        };
        </script>""")
        fields = engine._read_easy_apply_fields(page)
        department = next(f for f in fields if f['label']=='Department')
        assert department.get("managed_choice"), fields
        assert engine._fill_easy_apply_field(page, department, "engineering")
        assert page.title() == ""
        assert page.locator("input").input_value() == "Engineering"
        assert any(f.get("managed_choice") and f["label"]=="Office" for f in fields), [(f["label"],f.get("managed_choice")) for f in fields]
        engine._review_edits = {"Office": "london"}
        engine._apply_review_edits(page)
        assert page.locator("select").input_value() == "London"
        browser.close()


def test_component_dropdown_rejects_partial_and_unrelated_matches():
    engine = ApplyEngine()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""
        <form><div id="widget"></div></form>
        <div role="listbox"><div role="option" onclick="document.title='wrong'">Sales</div></div>
        <script>
        const root=document.querySelector('#widget').attachShadow({mode:'closed'});
        root.innerHTML='<input role="combobox" aria-label="Team" aria-controls="teams" required>' +
          '<div id="teams" role="listbox"><div role="option">Sales Operations</div></div>';
        root.querySelector('[role=option]').onclick=()=>document.title='wrong';
        </script>""")
        field = next(f for f in engine._read_easy_apply_fields(page) if f["label"] == "Team")
        assert not engine._fill_easy_apply_field_once(page, field, "Sales")
        assert page.title() == ""
        current = next(f for f in engine._read_easy_apply_fields(page) if f["label"] == "Team")
        assert not engine._easy_apply_field_answered(current)
        browser.close()


@pytest.mark.parametrize("message", ["What is next?", "Why can't I apply?", "Do not apply", "Next year"])
def test_navigation_requires_a_command(message):
    from backend.apply.chat import wants_apply, wants_continue
    assert not wants_apply(message)
    assert not wants_continue(message)


def test_skip_is_local_and_blocks_repeated_autofill(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "questions"
    engine.state.questions = ["Portfolio"]
    engine.state.question_fields = [{"question": "Portfolio", "required": False}]
    engine._answers = {"Portfolio": "old answer"}
    monkeypatch.setattr("backend.apply.engine.remember_answers", lambda answers: pytest.fail("skip saved"))
    engine.submit_answers({}, ["Portfolio"])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content('<form><label>Portfolio<input aria-label="Portfolio"></label></form>')
        field = engine._read_easy_apply_fields(page)[0]
        assert engine._is_skipped("Portfolio *")
        assert not engine._fill_easy_apply_field_once(page, field, "guessed answer")
        engine._fill_saved_answers(page)
        assert page.locator("input").input_value() == ""
        assert not engine._unanswered_easy_apply_fields(page)
        assert not engine._unanswered_required_fields(page)
        page.locator("input").evaluate("el => el.required=true")
        assert engine._unanswered_required_fields(page)
        browser.close()
    assert not ApplyEngine()._is_skipped("Portfolio")


def test_required_question_cannot_be_skipped():
    engine = ApplyEngine()
    engine.state.status = "questions"
    engine.state.questions = ["City"]
    engine.state.question_fields = [{"question": "City", "required": True}]
    with pytest.raises(RuntimeError, match="employer requires"):
        engine.submit_answers({}, ["City"])
    assert not engine._resume_event.is_set()
