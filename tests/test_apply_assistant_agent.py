from playwright.sync_api import sync_playwright

from backend.apply.engine import ApplyEngine


NOMURA_FORM = """
<html><body>
  <form id="apply-form">
    <div id="host"></div>
    <button type="button" id="next" onclick="document.title='advanced'">Next</button>
    <button type="button" id="submit" onclick="document.title='submitted'">Submit Application</button>
  </form>
  <script>
    const root = document.getElementById('host').attachShadow({mode: 'closed'});
    root.innerHTML = `
      <label>Home Phone<input aria-label="Home Phone"></label>
      <label>Currency*
        <input role="combobox" aria-label="Currency*" aria-haspopup="listbox" value="USD" readonly>
      </label>
      <label>Salary expectations*<input aria-label="Salary expectations*" required aria-required="true"></label>
      <label>Notice Period (in weeks)*<input aria-label="Notice Period (in weeks)*" required aria-required="true"></label>
      <label>Have you worked in any entity / region of Nomura before (as a Perm or CWR)?*
        <input role="combobox" aria-label="Have you worked in any entity / region of Nomura before (as a Perm or CWR)?*"
               aria-haspopup="listbox" value="No" readonly>
      </label>
      <label>Which gender do you most identify with?
        <input role="combobox" aria-label="Which gender do you most identify with?" aria-haspopup="listbox" value="Male" readonly>
      </label>
      <label>What is your race/ethnicity
        <input role="combobox" aria-label="What is your race/ethnicity" aria-haspopup="listbox"
               value="Asian (Not Hispanic or Latino)" readonly>
      </label>
      <label>What is your veteran status?
        <input role="combobox" aria-label="What is your veteran status?" aria-haspopup="listbox"
               value="No Military Service" readonly>
      </label>`;
  </script>
</body></html>
"""


def _fields(engine, page):
    return {str(field.get("label") or ""): field for field in engine._read_easy_apply_fields(page)}


def test_application_assistant_acts_on_nomura_instructions(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "questions"
    engine.state.job_id = "assistant-agent"
    engine._answers = {}
    engine._choice_options = {}
    engine._pace = lambda **_: None
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    session = engine.state.session_id

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(NOMURA_FORM)
        monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30.0: fn(page))

        shown = engine.chat.ask(session, "Show fields")["reply"]
        assert "Salary expectations" in shown
        assert "Notice Period (in weeks)" in shown
        assert "No Military Service" in shown

        missing = engine.chat.ask(session, "What is missing?")["reply"]
        assert "Salary expectations" in missing
        assert "Notice Period (in weeks)" in missing
        assert "veteran" not in missing.casefold()

        veteran = engine.chat.ask(session, "What is your veteran status?")["reply"]
        assert "No Military Service" in veteran
        assert _fields(engine, page)["What is your veteran status?"].get("value") == "No Military Service"

        refused = engine.chat.ask(session, "Next")["reply"]
        assert "Salary expectations" in refused
        assert "Notice Period (in weeks)" in refused
        assert page.title() != "advanced"

        engine.chat.ask(session, "salary 200000")
        engine.chat.ask(session, "and notice period, 2 weeks from the offer date")
        live = _fields(engine, page)
        assert live["Salary expectations"].get("value") == "200000"
        assert live["Notice Period (in weeks)"].get("value") == "2"
        assert live["What is your veteran status?"].get("value") == "No Military Service"

        engine.chat.ask(session, "please use a market salary")
        assert _fields(engine, page)["Salary expectations"].get("value") == "200000"

        engine.chat.ask(session, "change salary to 180000")
        assert _fields(engine, page)["Salary expectations"].get("value") == "180000"

        engine.chat.ask(session, "fill salary with 200000")
        engine.chat.ask(session, "put 3 in notice period")
        live = _fields(engine, page)
        assert live["Salary expectations"].get("value") == "200000"
        assert live["Notice Period (in weeks)"].get("value") == "3"

        page2 = browser.new_page()
        page2.set_content(NOMURA_FORM)
        monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30.0: fn(page2))
        engine.chat.ask(session, "salary 200000 and notice period 2 weeks")
        live = _fields(engine, page2)
        assert live["Salary expectations"].get("value") == "200000"
        assert live["Notice Period (in weeks)"].get("value") == "2"

        submit = engine.chat.ask(session, "submit the application")["reply"]
        assert "approve submission" in submit.lower()
        password = engine.chat.ask(session, "the password is hunter2")["reply"]
        assert "browser" in password.lower()
        assert page2.title() != "submitted"
        assert page2.title() != "advanced"

        page3 = browser.new_page()
        page3.set_content(NOMURA_FORM)
        monkeypatch.setattr(engine, "run_on_page", lambda fn, timeout=30.0: fn(page3))
        engine.state.status = "review"
        blocked = engine.chat.ask(session, "click Next")["reply"]
        assert "required" in blocked.lower() or "Salary expectations" in blocked
        assert page3.title() != "advanced"
        browser.close()
