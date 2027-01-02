"""Sites that parse the resume: keep what they got right, correct only what is wrong."""
import json

import pytest
from playwright.sync_api import sync_playwright

from backend.apply import engine as engine_module
from backend.apply.engine import ApplyEngine
from backend.apply.prefill import contact_key, same_value

PROFILE = {"full_name": "Jordan Rivera", "email": "jordan.rivera@mail.test", "phone": "+1 (617) 555-0142",
           "linkedin_url": "https://www.linkedin.com/in/jordan-rivera", "city": "Boston", "state": "Massachusetts",
           "postal": "02110", "location": "Boston, MA"}

# Values a parser writes after the upload, and every field changed afterwards by the app.
FORM = """<form id="apply-form">
<label>Resume <input type="file" name="resume"></label><p id="note"></p>
<h2>Contact</h2>
<label>First name* <input name="first_name" required></label>
<label>Last name* <input name="last_name" required></label>
<label>Email* <input name="email" type="email" required></label>
<label>Phone <input name="phone"></label>
<label>LinkedIn profile <input name="linkedin"></label>
<label>City <input name="city"></label>
<label>State <input name="state"></label>
<label>Zip code <input name="zip"></label>
<h2>Work experience</h2>
<label>Company <input name="company"></label>
<label>Location <input name="job_location"></label>
<label>Supervisor email <input name="supervisor_email"></label>
<button type="submit">Submit application</button></form>
<script>
const parsed = PARSED; let parsing = false; window.written = [];
document.addEventListener('input', e => { if (!parsing && e.target.type !== 'file') written.push(e.target.name); });
document.querySelector('[type=file]').onchange = () => {
  if (BUSY) note.textContent = 'Parsing your resume...';
  setTimeout(() => {
    parsing = true;
    for (const [name, value] of Object.entries(parsed)) document.querySelector(`[name=${name}]`).value = value;
    parsing = false; note.textContent = '';
  }, DELAY);
};
</script>"""

CORRECT = {"first_name": "JORDAN", "last_name": "Rivera", "email": "Jordan.Rivera@mail.test", "phone": "617.555.0142",
           "linkedin": "linkedin.com/in/jordan-rivera/", "city": "Boston, MA", "state": "MA", "zip": "02110-1234",
           "company": "Acme", "job_location": "Denver, CO", "supervisor_email": "boss@acme.test"}


@pytest.fixture
def apply_to(monkeypatch, fixture_resume):
    engine = ApplyEngine()
    engine._resume_path = str(fixture_resume)
    engine._headed = False
    monkeypatch.setattr(engine_module, "load_apply_profile", lambda path="": dict(PROFILE))
    monkeypatch.setattr(engine_module, "remembered_answer", lambda label: "")
    monkeypatch.setattr(engine, "_ai_provider", lambda: "paste")
    monkeypatch.setattr(engine, "_pace", lambda **_: None)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        def go(parsed, delay=300, busy=False):
            page = browser.new_page()
            page.set_content(FORM.replace("PARSED", json.dumps(parsed)).replace("BUSY", str(busy).lower()).replace("DELAY", str(delay)))
            engine._upload_resume(page, engine._resume_path)
            engine._fill_profile(page)
            engine._complete_application_fields(page)
            engine._verify_filled_fields(page)
            values = page.evaluate("() => Object.fromEntries([...document.querySelectorAll('input:not([type=file])')].map(e => [e.name, e.value]))")
            return values, set(page.evaluate("() => written"))

        go.engine = engine
        go.browser = browser
        yield go
        browser.close()


def test_correct_values_are_never_rewritten(apply_to):
    values, written = apply_to(CORRECT)
    assert values == CORRECT
    assert written == set()
    assert any("filled 11 fields from the resume" in e["message"] for e in apply_to.engine.state.events)


@pytest.mark.parametrize("delay,busy", [(1800, False), (4500, True)])
def test_slow_parser_is_awaited(apply_to, delay, busy):
    assert apply_to(CORRECT, delay, busy)[1] == set()


def test_only_wrong_values_are_corrected(apply_to):
    wrong = {**CORRECT, "first_name": "Jordan Rivera", "email": "jordan@old.test", "phone": "617 555 9999", "city": "Denver", "zip": ""}
    values, written = apply_to(wrong)
    assert written == {"first_name", "email", "phone", "city", "zip"}
    assert values == {**CORRECT, "first_name": "Jordan", "email": "jordan.rivera@mail.test", "phone": "6175550142",
                      "city": "Boston", "zip": "02110"}


def test_fields_outside_the_main_form_loop_are_checked_too(apply_to):
    """Embedded forms are only reachable through the field reader."""
    page = apply_to.browser.new_page()
    page.set_content("""<iframe width=600 height=400 srcdoc="<form><label>Email* <input name=email required value='bad@old.test'></label>
      <label>Phone* <input name=phone required value='(617) 555-0142'></label><button>Next</button></form>"></iframe>""")
    page.frames[1].wait_for_selector("input")
    apply_to.engine._complete_application_fields(page)
    assert page.frames[1].locator("[name=email]").input_value() == PROFILE["email"]
    assert page.frames[1].locator("[name=phone]").input_value() == "(617) 555-0142"


def test_correct_value_is_reformatted_when_the_site_rejects_it(apply_to):
    page = apply_to.browser.new_page()
    page.set_content("<form><label>Phone <input name=phone aria-invalid=true value='+1 (617) 555-0142'></label></form>")
    apply_to.engine._fill_profile(page)
    assert page.locator("input").input_value() == "6175550142"


def test_user_correction_beats_the_profile(apply_to):
    page = apply_to.browser.new_page()
    page.set_content("<form><label>Email <input name=email value='new@mail.test'></label></form>")
    apply_to.engine._answers = {"Email": "new@mail.test"}
    apply_to.engine._fill_profile(page)
    assert page.locator("input").input_value() == "new@mail.test"


def test_value_comparison():
    same = [("phone", "+1 617-555-0142", "6175550142"), ("phone", "9876543210", "+91 98765 43210"), ("state", "MA", "Massachusetts"),
            ("location", "Boston, Massachusetts, United States", "Boston, MA"), ("full_name", "José  Núñez", "Jose Nunez"),
            ("linkedin", "HTTP://LinkedIn.com/in/a/", "https://www.linkedin.com/in/a")]
    different = [("phone", "+44 6175550142", "6175550142"), ("state", "ME", "Massachusetts"), ("location", "Boston, GA", "Boston, MA"),
                 ("full_name", "Jordan", "Jordan Rivera"), ("last_name", "Jordan Rivera", "Rivera"),
                 ("email", "a@b.co", "a@b.com"), ("linkedin", "linkedin.com/in/ab", "linkedin.com/in/a"), ("city", "", "Boston")]
    for item in same:
        assert same_value(*item), item
    for item in different:
        assert not same_value(*item), item


def test_only_the_applicants_own_fields_are_recognised():
    assert contact_key("Email address *") == "email"
    assert contact_key("", "", "_systemfield_name") == "full_name"
    assert contact_key("Mobile number (required)") == "phone"
    for label in ("Reference email", "Company name", "Preferred first name", "School city", "How did you hear about us? LinkedIn"):
        assert contact_key(label, "email") == "" or label.startswith("How"), label
    assert contact_key("How did you hear about us? LinkedIn") == ""
