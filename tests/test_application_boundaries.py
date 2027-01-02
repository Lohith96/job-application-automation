"""Browser regressions from the application flow audit."""
import pytest
from playwright.sync_api import sync_playwright

from backend.apply.address import select_region
from backend.apply.engine import ApplyEngine
from backend.apply.steps import click_next, final_control


@pytest.fixture
def form(monkeypatch):
    engine = ApplyEngine()
    engine._answers = {"Country":"United States", "City":"Boston"}
    monkeypatch.setattr(engine, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield engine, browser.new_page()
        browser.close()


def test_country_corrects_existing_prefix_and_preserves_exact(form):
    engine, page = form
    page.set_content("""<form><select aria-label="Country" onchange="document.title+='x'">
    <option>United States Minor Outlying Islands</option><option>United States</option></select></form>""")
    field = engine._read_easy_apply_fields(page)[0]
    assert engine._saved_answer_differs(field)
    assert not engine._field_holds_intended_value(field, "United States")
    engine._fill_saved_answers(page)
    assert page.locator("select").input_value() == "United States"
    assert select_region(page, "country", "US")
    engine._fill_saved_answers(page)
    assert page.title() == "x"


def test_country_refuses_only_partial_match(form):
    engine, page = form
    page.set_content("""<form><select aria-label="Country"><option>Select</option>
    <option>United States Minor Outlying Islands</option></select></form>""")
    field = engine._read_easy_apply_fields(page)[0]
    assert not engine._fill_easy_apply_field_once(page, field, "United States")
    assert page.locator("select").input_value() == "Select"


def test_cross_origin_frame_fill_to_review(form):
    engine, page = form
    def serve(route):
        if 'employer.test' in route.request.url:
            html = """<iframe src="https://ats.test/application"></iframe>
            <iframe hidden srcdoc="<input required aria-label='Ignore'>"></iframe>
            <iframe srcdoc="<form><input type=password><input aria-label='Login' required></form>"></iframe>"""
        else:
            html = """<h2>Profile</h2><form><label>City<input required name="city"></label>
            <label>Country<select required name="country"><option value="">Select</option>
            <option>United States Minor Outlying Islands</option><option>United States</option></select></label>
            <button type=button onclick="document.body.innerHTML='<h2>Review</h2><button>Submit Application</button>'">Next</button></form>"""
        route.fulfill(content_type="text/html", body=html)
    page.route("**/*",serve)
    page.goto("https://employer.test/")
    assert engine._has_application_form(page)
    missing = engine._unanswered_required_fields(page)
    assert {f["label"] for f in missing} == {"City", "Country"}
    engine._fill_saved_answers(page)
    assert not engine._unanswered_required_fields(page)
    frame = page.frame(url="https://ats.test/application")
    assert frame.locator("select").input_value() == "United States"
    assert frame.locator("input").input_value() == "Boston"
    assert click_next(page)[0]
    assert final_control(page) is not None
    page.locator("iframe").first.evaluate("el=>el.remove()")
    assert not engine._fill_easy_apply_field_once(page,missing[0],"Boston")
    assert not engine._review_approved


@pytest.mark.parametrize("embedded",[False,True])
def test_validation_does_not_advance(form,embedded):
    engine, page = form
    markup = """<h2>Contact</h2><form><label>City<input required aria-label="City"></label>
       <button type=button onclick="document.querySelector('label').append(' This field is required')">Next</button></form>"""
    if embedded:
        page.set_content("<iframe></iframe>")
        page.frames[1].set_content(markup)
    else:
        page.set_content(markup)
    advanced, message = click_next(page)
    assert not advanced and "City" in message
    assert engine._unanswered_required_fields(page)


def test_new_step_with_empty_required_field_is_progress(form):
    engine, page = form
    page.set_content("""<h2>Welcome</h2><button onclick="document.body.innerHTML='<h2>Contact</h2><label>City<input required></label>'">Next</button>""")
    assert click_next(page)[0]
    assert engine._unanswered_required_fields(page)[0]["label"] == "City"


def test_unlabelled_autocomplete_inside_visible_field_group(form):
    engine, page = form
    page.set_content("""
    <form><div class="ashby-application-form-field-entry">
      <label for="no-such-id" class="ashby-application-form-question-title">Location</label>
      <div><input role="combobox" aria-autocomplete="list" aria-expanded="false" required></div>
    </div></form>
    <div role="option" onclick="document.title='wrong'">Boston, Massachusetts, United States</div>
    <div id=":r0:" role="listbox"></div>
    <script>
      const input=document.querySelector('input'), list=document.querySelector('[role=listbox]');
      input.oninput=()=>setTimeout(()=>{
        input.setAttribute('aria-expanded','true');
        input.setAttribute('aria-controls',list.id);
        list.innerHTML='<div role="option">Boston, Virginia, United States</div><div role="option">Boston, Massachusetts, United States</div>';
        list.onclick=e=>{
          input.value=e.target.innerText;
          input.setAttribute('aria-expanded','false');
          list.replaceChildren();
        }
      },300)
    </script>""")
    field=engine._read_easy_apply_fields(page)[0]
    assert engine._fill_easy_apply_field_once(page,field,"Boston, Massachusetts")
    assert page.locator("input").input_value()=="Boston, Massachusetts, United States"
    assert page.title()==""


def test_validation_message_without_native_required(form):
    _,page=form
    page.set_content("""<label>City<input></label>
        <button onclick="document.querySelector('label').append(' This field is required')">Next</button>""")
    moved,note=click_next(page)
    assert not moved and 'required' in note


def test_residence_country_readback_uses_committed_value(form):
    engine, page = form
    page.set_content("""<form><div class="select__value-container">
        <div class="select__single-value">United States of America</div>
        <input role="combobox" aria-label="Country of residence" aria-expanded="false">
        </div></form>""")
    field = engine._read_easy_apply_fields(page)[0]
    assert engine._field_holds_intended_value(field, "US")
    page.locator(".select__single-value").evaluate(
        "el => el.textContent = 'United States Minor Outlying Islands'"
    )
    field = engine._read_easy_apply_fields(page)[0]
    assert not engine._field_holds_intended_value(field, "United States")


def test_rippling_uses_question_names_and_only_its_own_options(form, monkeypatch):
    engine, page = form
    page.set_content("""<form>
      <input type=file>
      <div data-testid="phone_number-code"><input role=combobox aria-label="Search"
        placeholder="Search" aria-required="true" value="+1 US"></div>
      <span id=place>Location*</span><input aria-label="textbox" aria-labelledby=place
        aria-autocomplete=list aria-required=true aria-controls=cities value="Chandler, AZ, USA">
      <div role=listbox id=cities><div role=option>Unrelated city</div></div>
      <span id=question>Please identify your race</span>
      <input aria-required=false role=combobox aria-labelledby=question aria-label="Select..."
        aria-controls=choices placeholder="Select..." onclick="choices.hidden=false">
      <div role=listbox id=choices hidden><div role=option>Choose not to disclose</div></div>
      <button type=submit data-testid=Apply aria-disabled=true>Apply</button></form>""")
    fields = engine._read_easy_apply_fields(page)
    assert [f["label"] for f in fields] == ["Country phone code", "Location", "Please identify your race"]
    assert fields[0]["value"] == "+1 US"
    assert fields[-1]["optional"] and not fields[-1]["required"]
    assert not engine._unanswered_required_fields(page)
    engine.state.status = "questions"
    monkeypatch.setattr(engine, "run_on_page", lambda fn: fn(page))
    answer = engine.chat.ask(engine.state.session_id, "show race dropdown options")["reply"]
    assert "Choose not to disclose" in answer and "Unrelated city" not in answer
    assert "optional" in answer and "submission button is disabled" in answer
    assert page.locator("[aria-controls=choices]").input_value() == ""
    assert not engine._review_approved
