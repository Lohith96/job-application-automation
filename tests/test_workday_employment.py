from playwright.sync_api import sync_playwright

from backend.apply import employment
from backend.apply.engine import ApplyEngine


TEXT = """PROFESSIONAL EXPERIENCE
Acme | Lead EngineerApr 2024 – Present
Client 1 | Banking, Architect
Built release tools.
Client 2 | Education, Developer
Maintained services.
Former LLC | AnalystJan 2020 – Mar 2024
Tested software.
EDUCATION
College | Engineering"""


def test_employers_are_not_clients():
    jobs = employment.jobs_from_resume(TEXT)
    assert [(j.company, j.title, j.start, j.end) for j in jobs] == [
        ("Acme", "Lead Engineer", "04/2024", ""),
        ("Former LLC", "Analyst", "01/2020", "03/2024"),
    ]
    assert jobs[0].description == "Built release tools.\nMaintained services."
    assert jobs[1].description == "Tested software."
    assert not employment.jobs_from_resume(TEXT.replace("Former LLC |", "Unknown format "))


def test_workday_repeated_employers_and_readback(monkeypatch):
    jobs = employment.jobs_from_resume(TEXT)
    engine = ApplyEngine()
    monkeypatch.setattr(engine, "_employment_history", lambda: jobs)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(2500)
        page.set_content("""<button data-automation-id="applyManually" onclick="document.title='manual'">Manual</button>
            <button data-automation-id="autofillWithResume" onclick="document.title='import'">Upload</button>""")
        engine._workday_start_choice(page)
        assert page.title() == "manual"
        date = """<div data-automation-id="dateInputWrapper">
            <input data-automation-id="dateSectionMonth-input">
            <input data-automation-id="dateSectionYear-input"></div>"""
        page.set_content(f"""<section data-automation-id="workExperienceSection">
            <div data-automation-id="workExperience-0">
            <label>Company<input data-automation-id="company" value="Client 1"></label>
            <label>Job Title<input data-automation-id="jobTitle" value="Architect"></label>
            <textarea data-automation-id="roleDescription">Wrong client</textarea>
            <input type="checkbox" data-automation-id="currentlyWorkHere">
            {date}{date}</div>
            <button onclick="this.before(this.previousElementSibling.cloneNode(true))">Add Another</button>
            </section><label>Other<input required></label>
            <button data-automation-id="pageFooterNextButton">Save and Continue</button>""")
        engine.state.status = "paused"
        engine.state.wall = "manual"
        monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(page))
        monkeypatch.setattr(engine, "_capture_live", lambda page: None)
        reply = engine.chat.ask(engine.state.session_id, "Please fix work experience based on employers")
        assert "verified employer rows" in reply["reply"], reply
        companies = page.locator('[data-automation-id=company]')
        assert companies.evaluate_all("els=>els.map(e=>e.value)") == ["Acme", "Former LLC"]
        assert page.locator("textarea").first.input_value() == jobs[0].description
        assert page.locator("input[type=checkbox]").first.is_checked()
        assert page.locator('[data-automation-id=dateSectionYear-input]').last.input_value() == "2024"
        assert [f['label'] for f in engine._read_easy_apply_fields(page)] == ["Other"]
        companies.first.fill("Former LLC")
        companies.last.fill("Acme")
        assert employment.reconcile(page, jobs) == ""
        assert page.locator("textarea").last.input_value() == jobs[0].description
        page.locator("textarea").last.evaluate("e=>{e.value='';e.onblur=()=>e.value='wrong'}")
        assert "didn't retain" in employment.reconcile(page, jobs)
        page.get_by_text("Add Another").click()
        assert "extra" in employment.reconcile(page, jobs)
        browser.close()


def test_workday_information_repair_and_chat(monkeypatch):
    engine = ApplyEngine()
    engine.state.status = "paused"
    engine.state.wall = "manual"
    engine._answers = {"First Name": "Alex", "Last Name": "Example", "Country": "US",
                       "State": "Arizona", "City": "Chandler", "Postal Code": "85225",
                       "Address Line 1": "123 Example Rd", "Phone Number": "4805550100"}
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(2000)
        monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(page))
        html = """<div data-automation-id="progressBarActiveStep">Current Step 1 of 5 My Information</div>
          <button data-automation-id="pageFooterNextButton" onclick="document.title='advanced'">Save and Continue</button>
          <div data-automation-id="formField-country"><label>Country*</label>
          <button aria-haspopup="listbox" onclick="this.nextElementSibling.hidden=!this.nextElementSibling.hidden">Canada</button>
          <ul hidden><li role="option">United States Minor Outlying Islands</li>
          <li role="option" onclick="this.parentElement.previousElementSibling.innerText=this.innerText;
          this.parentElement.hidden=true;document.querySelector('#state').disabled=false;
          document.querySelector('#city').value=''">United States of America</li></ul></div>
          <div data-automation-id="formField-state"><label>State*</label>
          <button id="state" disabled aria-haspopup="listbox" onclick="this.nextElementSibling.hidden=!this.nextElementSibling.hidden">Select One</button>
          <ul hidden><li role="option" onclick="this.parentElement.previousElementSibling.innerText=this.innerText;this.parentElement.hidden=true">Arizona</li></ul></div>"""
        for label in ("First Name", "Last Name", "City", "Address Line 1", "Postal Code", "Phone Number"):
            name = label.lower().replace(" ", "")
            html += f'<div data-automation-id="formField-{name}"><label for="{name}">{label}*</label><input required name="{name}" id="{name}" value="Wrong"></div>'
        page.set_content(html)
        reply = engine.chat.ask(engine.state.session_id, "Fix my information")
        assert "verified" in reply["reply"], reply
        fields = {f["label"]: f["value"] for f in engine._read_easy_apply_fields(page)}
        assert fields == {**engine._answers, "Country": "United States of America"}
        assert page.title() == ""
        browser.close()


def test_workday_automatic_information_to_review(monkeypatch):
    engine = ApplyEngine()
    engine._answers = {"City": "Chandler"}
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_employment_history", lambda: employment.jobs_from_resume(TEXT))
    monkeypatch.setattr(engine, "_capture_live", lambda page: None)
    monkeypatch.setattr(engine, "_pace", lambda **_: None)

    def unexpected_pause(*args, **kwargs):
        raise AssertionError("Unexpected pause on a known answer")

    monkeypatch.setattr(engine, "_pause_for_manual", unexpected_pause)
    monkeypatch.setattr(engine, "_pause_for_questions", unexpected_pause)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(2000)
        page.set_content("""<div data-automation-id="applyFlowPage">
            <h2 id="step" data-automation-id="progressBarActiveStep">My Information</h2>
            <div id="fields"><label>City<input required name="city" value="Incorrect"></label></div>
            <button data-automation-id="pageFooterNextButton" onclick="advance(this)">Save and Continue</button>
            <script>
            function advance(button) {
              if (step.innerText === "My Information") {
                document.title = fields.querySelector("input").value;
                step.innerText = "My Experience";
                fields.innerHTML = '<section data-automation-id="workExperienceSection">' +
                    '<div data-automation-id="workExperience-0"><label>Job Title<input required></label><label>Company<input required></label><textarea></textarea></div>'.repeat(2) +
                    '</section>';
              } else if (step.innerText === "My Experience") {
                document.title += Array.from(fields.querySelectorAll("input")).map(e=>e.value).join("|");
                fields.innerHTML = "";
                step.innerText = "Review";
                button.innerText = "Submit";
              } else document.title = "Submitted";
            }
            </script></div>""")
        engine._run_workday(page)
        assert page.title() == "ChandlerLead Engineer|Acme|Analyst|Former LLC"
        assert page.locator("#step").inner_text() == "Review"
        assert not engine._review_approved
        browser.close()


def test_remove_only_duplicate_draft_rows():
    jobs = employment.jobs_from_resume(TEXT)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        row = """<section data-automation-id="workExperience-0">
          <button type="button" onclick="this.parentElement.remove()">Delete</button>
          <label>Company<input value="Acme"></label><label>Job Title<input value="Lead Engineer"></label>
          <textarea>Shared description</textarea></section>"""
        page.set_content(row * 2 + row.replace("Acme", "Former LLC"))
        assert employment.reconcile(page, jobs) == ""
        assert page.locator("section").count() == 2
        assert page.locator("textarea").first.input_value() == jobs[0].description
        page.set_content(row + row.replace("Shared", "Distinct") + row.replace("Acme", "Former LLC"))
        assert "extra" in employment.reconcile(page, jobs)
        assert page.locator("section").count() == 3
        browser.close()


def test_workday_contact_group_and_schedule_grid(monkeypatch):
    engine = ApplyEngine()
    engine._answers = {"City": "Chandler", "Phone Number": "4805550100"}
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""<button data-automation-id="pageFooterNextButton">Save and Continue</button>
          <fieldset><legend>Address</legend>
          <div data-automation-id="formField-city"><label for="city">City</label>
            <input name="city" id="city" value="123 Example Road"></div></fieldset>
          <div data-automation-id="formField-phone"><label>Phone Number</label>
            <input name="phoneNumber" value="4805550100"></div>
          <div data-automation-id="formField-extension"><label>Phone Extension</label>
            <input name="extension" value="4805550100"></div>
          <div data-automation-id="formField-schedule"><label>Are you applying for*</label>
            <div role="grid"><label><input type="checkbox">Full-Time</label>
              <label><input type="checkbox" checked>Part-Time</label></div></div>""")
        assert engine._repair_workday_contact(page) == ""
        assert page.locator("#city").input_value() == "Chandler"
        assert page.locator("[name=extension]").input_value() == ""
        fields = engine._read_easy_apply_fields(page)
        grid, = [f for f in fields if f.get("workday") == "grid"]
        assert grid["options"] == ["Full-Time", "Part-Time"]
        assert engine._fill_easy_apply_field_once(page, grid, "Full-Time")
        assert not page.locator("input[type=checkbox]").last.is_checked()
        assert page.locator("input[type=checkbox]").first.is_checked()
        browser.close()
