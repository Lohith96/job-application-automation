"""Ashby's education entry, and personal questions asked as yes or no, as seen on a real form."""
from backend.apply.employment import School
from backend.apply.reuse import plain_fact, yes_or_no
from test_fresh_run import bot  # noqa: F401

CHOICES = ["Yes", "No", "I don't wish to answer"]


def _menus(title):
    months = "<option value='' disabled hidden selected>Month...</option>" + "".join(f"<option>{m}</option>" for m in ("January", "May", "August"))
    years = "<option value='' disabled hidden selected>Year...</option>" + "".join(f"<option>{y}</option>" for y in ("2027", "2017", "2015"))
    return f"<div><label>{title}</label><div><select class=m>{months}</select><select class=y>{years}</select></div></div>"


PAGE = f"""<form><label>Email<input type=email></label><div class="ashby-application-form-field-entry"><label>Education History</label>
<div class="ashby-application-form-input-education-entry"><span>Education</span><button type=button>Delete</button>
<div><div><label for=x>School</label><div><input placeholder="School name"></div></div>
<div><div><label for=d>Degree</label><input id=d placeholder="e.g. Bachelor of Science"></div><div><label for=m>Field of Study</label><input id=m placeholder="e.g. Computer Science"></div></div>
<div>{_menus("Start Date")}<div>{_menus("End Date")}<label><input type=checkbox>Still Student?</label></div></div></div></div></div>
<button>Submit application</button></form>
<script>document.querySelectorAll('.m').forEach(m => m.onchange = () => document.querySelectorAll('.y').forEach(y => {{ if (!y.selectedIndex) y.selectedIndex = 1 }}))</script>"""


def test_the_education_entry_is_filled_from_the_resume(bot, monkeypatch):
    engine, page = bot[0], bot[1]
    monkeypatch.setattr(engine, "_skipped", set())
    monkeypatch.setattr(type(engine), "_schools", lambda self: [School("Example State University", "2015", "2017", "", "Bachelor’s", "Robotics", "August", "May")])
    page.set_content(PAGE)
    engine._fill_education(page)
    shown = {f["label"]: f.get("value") for f in engine._read_easy_apply_fields(page)}
    assert shown["School"] == "Example State University" and shown["Degree"] == "Bachelor’s" and shown["Field of Study"] == "Robotics"
    assert [shown[k] for k in ("Start date month", "Start date year", "End date month", "End date year")] == ["August", "2015", "May", "2017"]
    assert engine._is_skipped("Still Student?")


def test_a_veteran_status_answers_a_yes_or_no_question():
    asked = "Do you identify as a military veteran or service member?"
    assert yes_or_no(asked, "I identify as a veteran", CHOICES) == "Yes"
    assert yes_or_no(asked, "I don't wish to answer", CHOICES) == ""
    assert yes_or_no("Are you not a veteran?", "I identify as a veteran", CHOICES) == ""
    assert yes_or_no("Are you the spouse of a veteran?", "I identify as a veteran", CHOICES) == ""
    assert yes_or_no("Are you willing to relocate?", "I identify as a veteran", CHOICES) == ""


def test_a_saved_orientation_answers_the_same_thing_asked_as_membership():
    asked = "Do you consider yourself a member of the Lesbian, Gay or Bisexual (LGB) community?"
    assert plain_fact(asked, {"sexual orientation": "Heterosexual"}) == "No"
    assert plain_fact(asked, {"sexual orientation": "Prefer not to say"}) == "" and plain_fact(asked, {}) == ""
    assert plain_fact(asked.replace("(LGB)", "or Transgender (LGBT)"), {"sexual orientation": "Heterosexual"}) == ""


def test_a_hint_inside_the_box_is_not_the_question(bot):
    """Lever writes “Type your response” in every box, so two questions looked like one."""
    engine, page = bot[0], bot[1]
    row = lambda text, name: f"""<li class="application-question"><div><div class="application-label"><div class="text">{text}</div></div>
      <div class="application-field"><input type=text placeholder="Type your response" name="cards[a1b2c3d4][{name}]"></div></div></li>"""
    page.set_content(f"<form><label>Email<input type=email></label><ul>{row('What would you like us to call you?', 'field1')}{row('How do you pronounce your name?', 'field2')}</ul><button>Submit application</button></form>")
    fields = [f for f in engine._read_easy_apply_fields(page) if f["label"] != "Email"]
    assert [f["label"] for f in fields] == ["What would you like us to call you?", "How do you pronounce your name?"]
    assert engine._fill_easy_apply_field(page, fields[1], "RAY") and [f.get("value") for f in engine._read_easy_apply_fields(page)][1:] == ["", "RAY"]
