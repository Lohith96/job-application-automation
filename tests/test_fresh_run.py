"""Problems found while applying to real jobs."""
from types import SimpleNamespace

from backend import tailor
from test_assistant import bot  # noqa: F401


def test_workday_account_step_is_a_sign_in_even_without_a_password_box(bot):
    engine, page = bot[0], bot[1]
    page.route("https://x.wd1.myworkdayjobs.com/**", lambda r: r.fulfill(content_type="text/html", body="""<div data-automation-id=progressBarActiveStep>current step 1 of 6 Create Account/Sign In</div>
      <button>Sign in with email</button><button>Skip to main content</button>"""))
    page.goto("https://x.wd1.myworkdayjobs.com/en-US/careers/job/a/apply/applyManually")
    assert engine._visible_wall(page) == "signin"
    page.evaluate("document.querySelector('div').textContent='current step 2 of 6 My Information'")
    assert engine._visible_wall(page) is None


def test_tailoring_cannot_add_a_skill_the_resume_lacks(monkeypatch, tmp_path):
    slots = [SimpleNamespace(id="summary", text="Engineer with AWS."), SimpleNamespace(id="bullet_1", text="Ran Jenkins on AWS.")]
    parsed = SimpleNamespace(slots=slots, full_text="Engineer with AWS. Ran Jenkins on AWS.", paragraphs=[], payload_slots=lambda: {}, slot_map=lambda: {s.id: s for s in slots})
    used = {}
    monkeypatch.setattr(tailor, "parse_resume", lambda p: parsed)
    monkeypatch.setattr(tailor, "build_tailor_payload", lambda *a, **k: {})
    monkeypatch.setattr(tailor, "prompt_for_payload", lambda p: "")
    monkeypatch.setattr(tailor, "build_diff", lambda a, b: {})
    monkeypatch.setattr(tailor, "_working_docx", lambda j: tmp_path / "x.docx")
    monkeypatch.setattr(tailor, "enforce_one_page", lambda a, b, r, job_id: used.update(r) or {"parsed": parsed, "pdf_path": "", "pages": 1, "replacements": r, "history": []})
    reply = {"summary": "Engineer with AWS and Linux.", "bullets": [{"id": "bullet_1", "text": "Operated Jenkins on AWS."}]}
    tailor.tailor_resume(base_docx=tmp_path, job_id="1", jd_text="Requirements: Linux, AWS, Jenkins experience required.", adapter=None, pasted_json=reply)
    assert used == {"summary": "Engineer with AWS.", "bullet_1": "Operated Jenkins on AWS."}


def test_scrolling_goes_the_way_the_user_says(bot):
    engine, page = bot[0], bot[1]
    page.set_content("<div style='height:6000px'>Long form</div>")
    engine._set(status="paused", wall="manual")
    engine.run_on_page = lambda fn, timeout=30: fn(page)
    for words, check in (("scroll to the bottom", "scrollY > 4000"), ("Scroll up", "scrollY > 3000 && scrollY < 5200"), ("go to the top", "scrollY === 0"), ("please scroll down", "scrollY > 100")):
        engine.chat.ask(engine.state.session_id, words)
        assert page.evaluate(check), words


def test_a_question_that_left_the_page_is_settled(bot):
    engine, page = bot[0], bot[1]
    page.set_content("<label>LinkedIn <input value=x></label>")
    engine._set(status="questions", questions=["Company"], question_fields=[{"question": "Company", "required": True}])
    engine.run_on_page = lambda fn, timeout=30: fn(page)
    assert "Continuing" in engine.chat.accept(engine.state, "already answered, go ahead")["reply"]


def test_a_bare_from_date_is_never_reused(monkeypatch, tmp_path):
    from backend.apply import answers
    path = tmp_path / "a.json"
    path.write_text('{"from": "03/2011", "to (actual or expected)": "08/2014", "degree": "Bachelor"}')
    monkeypatch.setattr(answers, "answers_path", lambda: path)
    assert answers.load_answers() == {"degree": "Bachelor"}


SKILLS = """<div data-wd-key=wd0><input id=s><div data-automation-id=selectedItemList></div></div><div id=menu></div><script>
const all=['Kubernetes','Google Kubernetes Engine','GARCH','Grafana']; s.onkeydown=e=>{ if(e.key=='Tab') menu.innerHTML=''; if(e.key!='Enter')return; setTimeout(()=>{menu.innerHTML='';
for(const o of all){const d=document.createElement('p');d.dataset.automationId='promptOption';d.textContent=o;d.onclick=()=>{const c=document.createElement('div');c.dataset.automationId='selectedItem';c.textContent=o;document.querySelector('[data-automation-id=selectedItemList]').append(c)};menu.append(d)}},400)}</script>"""


def test_workday_skills_go_in_one_by_one(bot):
    from backend.apply import workday
    page = bot[1]
    page.set_content(SKILLS)
    field = {"label": "Type to Add Skills", "wd_key": "wd0"}
    assert workday.fill_multiselect(page, field, "Kubernetes, Made Up Tool, Grafana")
    assert page.locator("[data-automation-id=selectedItem]").all_inner_texts() == ["Kubernetes", "Grafana"] and page.locator("#menu p").count() == 0


MENUS = """<div id=q></div><script>for(const [i,[name,opts]] of [['a',['Yes','No']],['b',['I agree','I disagree']],['c',['Yes','No']]].entries()){
 const b=document.createElement('button'),m=document.createElement('div');b.dataset.wdKey='wd'+i;b.textContent='Select One';b.setAttribute('aria-haspopup','listbox');m.id='m'+i;m.setAttribute('role','listbox');m.hidden=true;
 const set=o=>{m.hidden=!o;b.setAttribute('aria-expanded',o);o?b.setAttribute('aria-controls','m'+i):0};
 b.onclick=()=>set(m.hidden);for(const o of ['Select One',...opts]){const d=document.createElement('div');d.setAttribute('role','option');d.textContent=o;d.onclick=()=>{b.textContent=o;b.setAttribute('aria-expanded','false')/* the menu itself stays open, as on Workday */};m.append(d)}
 q.append(b,m)}</script>"""


def test_each_workday_menu_uses_only_its_own_options(bot):
    from backend.apply import workday
    page = bot[1]
    page.set_content(MENUS)
    assert workday.dropdown_options(page, "wd1") == ["I agree", "I disagree"]
    for key, value in (("wd0", "Yes"), ("wd1", "I agree"), ("wd2", "No")):
        assert workday.fill_dropdown(page, {"wd_key": key, "label": "Question", "options": []}, value), key
    assert page.locator("button").all_inner_texts() == ["Yes", "I agree", "No"]


def test_a_middle_name_of_na_stays_blank(bot, monkeypatch):
    from backend.apply import engine as module
    engine = bot[0]
    monkeypatch.setattr(module, "remembered_answer", lambda q: {"Middle Name": "n/a", "Middle Initial": "K"}.get(q, ""))
    monkeypatch.setattr(engine, "_reworded_answer", lambda q: "")
    assert engine._is_skipped("Middle Name") and not engine._is_skipped("Middle Initial") and not engine._is_skipped("First Name")


def test_school_years_and_grade_come_from_the_resume(bot):
    from backend.apply import employment
    text = """EXPERIENCE
Acme | Engineer Jan 2020 – Present
EDUCATION
Master’s in Testing, Example State University, Springfield (CGPA 3.9/4)Aug 2011 – May 2013
B.Tech in Examples, Sample College of EngineeringJun 2006 – Apr 2009
TECHNICAL SKILLS
Python 2020"""
    schools = employment.schools_from_resume(text)
    assert [(s.name, s.start, s.end, s.gpa) for s in schools] == [
        ("Example State University", "2011", "2013", "3.9"), ("Sample College of Engineering", "2006", "2009", "")]
    page = bot[1]
    page.set_content("""<div role=group aria-labelledby="Education-section"><h4 id="Education-section">Education</h4>
      <input type=text name=schoolName><input name=gradeAverage value="3.5">
      <input data-automation-id="dateSectionYear-input"><input data-automation-id="dateSectionYear-input"></div>""")
    employment.fill_school(page, schools)
    assert page.locator("input").evaluate_all("es=>es.map(e=>e.value)") == ["Example State University", "3.5", "2011", "2013"]


def test_a_skill_list_written_with_quotes_and_site_suffixes_is_matched(bot):
    from backend.apply import workday
    page = bot[1]
    page.set_content("""<div data-wd-key=w><input><div id=chips></div></div><div id=menu></div><script>
      const all=['Docker (Software)','Docker Swarm','Python (Programming Language)'],i=document.querySelector('input');
      i.onkeydown=e=>{if(e.key!='Enter')return;menu.innerHTML='';for(const t of all.filter(t=>t.toLowerCase().includes(i.value.toLowerCase()))){
        const d=document.createElement('div');d.dataset.automationId='promptOption';d.textContent=t;
        d.onclick=()=>{const c=document.createElement('div');c.dataset.automationId='selectedItem';c.textContent=t;chips.append(c)};menu.append(d)}}</script>""")
    assert workday.fill_multiselect(page, {"wd_key": "w", "label": "Type to Add Skills"}, "['Docker', 'Python']")
    assert page.locator("#chips > div").all_inner_texts() == ["Docker (Software)", "Python (Programming Language)"]
    # Entered once is enough, though the site words the skills differently.
    field = {"kind": "select", "label": "Type to Add Skills", "value": "Docker (Software), Python (Programming Language)",
             "settled": page.locator("[data-wd-key]").get_attribute("data-studio-entered")}
    assert bot[0]._field_holds_intended_value(field, "['Docker', 'Python']")
    assert not bot[0]._field_holds_intended_value(field, "['Docker', 'Java']")


def test_a_social_security_number_is_typed_on_the_page_and_never_kept(bot, monkeypatch):
    from backend.apply import answers
    engine, page = bot[0], bot[1]
    asked = "BlueCross requests the last four digits of your Social Security Number."
    assert answers.private_number(asked) and not answers.private_number("convicted under Title XX of the Social Security Act")
    answers.remember_answers({asked: "0000", "Favourite test tool": "pytest"})
    assert "0000" not in answers.answers_path().read_text() and answers.remembered_answer("Favourite test tool") == "pytest"
    page.set_content("<form><label for=s>Last four digits of your Social Security Number *</label><input id=s required></form>")
    label = "Last four digits of your Social Security Number"
    seen = []
    def user_types(seconds):
        seen.append((engine.state.status, engine.state.question_fields, engine.state.message))
        page.fill("#s", "0000")
        page.locator("#s").blur()
    monkeypatch.setattr(engine, "_idle_capture", lambda page: user_types(0))
    monkeypatch.setattr(engine, "_read_easy_apply_fields", lambda p: [{"label": label, "required": True, "kind": "text", "value": page.input_value("#s")}])
    engine._pause_for_questions(page, [label], [{"label": label, "required": True, "kind": "text", "value": ""}])
    assert seen[0][0] == "paused" and seen[0][1] == [] and "not here" in seen[0][2]
    assert engine.state.status == "filling" and "0000" not in str(engine._answers) + engine.state.message


def test_the_workday_disability_form_is_one_question(bot, monkeypatch):
    import time
    from backend.apply import answers, workday
    page = bot[1]
    texts = ["Yes, I have a disability, or have had one in the past", "No, I do not have a disability and have not had one in the past", "I do not want to answer"]
    rows = "".join(f'<div role=row><input type=checkbox id="{i}-disabilityStatus"><label for="{i}-disabilityStatus">{t}</label></div>' for i, t in enumerate(texts))
    page.set_content(f"""<fieldset data-automation-id="formField-disabilityStatus"><legend>Please check one of the boxes below:*</legend><div role=grid>{rows}</div></fieldset>
      <div data-automation-id="formField-dateSignedOn"><label>Date*</label><div data-automation-id=dateInputWrapper>
      <input data-automation-id=dateSectionMonth-input><input data-automation-id=dateSectionDay-input><input data-automation-id=dateSectionYear-input></div></div>""")
    fields = {f["label"]: f for f in workday.read_fields(page)}
    choice = fields["Voluntary Self-Identification of Disability"]
    assert choice["options"] == texts and workday.fill_field(page, choice, texts[1].upper())
    assert page.locator("input[type=checkbox]").evaluate_all("es=>es.map(e=>e.checked)") == [False, True, False]
    answers.remember_answers({"Disability date": "2020-01-01"})
    assert bot[0]._known_easy_apply_answer(fields["Date signed"], {}) == time.strftime("%m/%d/%Y")
    monkeypatch.setattr(workday, "is_workday_page", lambda page: True)
    labels = [f["label"] for f in bot[0]._read_easy_apply_fields(page)]
    assert labels.count("Voluntary Self-Identification of Disability") == 1 and not any("check one" in label for label in labels)


def test_permanent_authorization_is_never_assumed(bot, monkeypatch):
    from backend.apply import answers
    saved = {"are you legally authorized to work in the united states": "Yes", "will you require visa sponsorship": "Yes"}
    for question in ("Do you have authorization to work permanently in the United States?", "Are you authorized to work in the US for any employer?", "Are you a permanent resident?"):
        assert answers.question_caution(question, saved), question
    assert not answers.question_caution("Are you legally authorized to work in the United States?", saved)
    assert not answers.question_caution("Are you authorized to work in the US for any employer?", {"will you require visa sponsorship": "No"})
    assert not answers.question_caution("Is this a permanent position you want to work in?", saved)
    answers.remember_answers(saved)
    field = {"label": "Do you have authorization to work permanently in the United States?", "kind": "select", "options": ["Yes", "No"]}
    assert bot[0]._known_easy_apply_answer(field, {"work_authorization": "Authorized to work in the United States"}) == ""


def test_an_application_the_user_submits_is_recorded_and_not_sent_twice(bot, monkeypatch):
    engine, page = bot[0], bot[1]
    page.set_content("<form><button type=submit>Submit application</button></form>")
    engine._text_before_submit = ""
    monkeypatch.setattr(engine, "_idle_capture", lambda p: p.set_content("<h1>Application Submitted</h1>"))
    engine._review_once(page)
    assert engine._sent_by_user and engine._review_approved
    engine._submit(page)  # Presses nothing.
    assert engine._submit_attempted and engine._application_succeeded(page)


def test_a_two_level_list_is_read_and_picked_from_its_own_menu(bot):
    from backend.apply import workday
    page = bot[1]
    page.set_content("""<div role=listbox><div data-automation-id=promptOption>Albania</div></div>
      <div id=src data-wd-key=w><input><div id=chips></div></div><div id=pop data-associated-widget=src hidden></div><script>
      const tree={Email:null,'Job Sites':['Indeed'],'Social Media':['Facebook','LinkedIn']},i=document.querySelector('input');
      const show=(names,top)=>{pop.hidden=false;pop.innerHTML='';for(const n of names){const r=document.createElement('div'),o=document.createElement('div');
        r.dataset.uxiMultiselectlistitemHassidecharm=String(!!(top&&tree[n]));o.dataset.automationId='promptOption';o.textContent=n;
        o.onclick=()=>{if(top&&tree[n])return show(tree[n]);chips.innerHTML='<div data-automation-id=selectedItem>'+n+'</div>';pop.hidden=true};r.append(o);pop.append(r)}};
      i.onclick=()=>show(Object.keys(tree),true);i.onblur=()=>pop.hidden=true;pop.onmousedown=e=>e.preventDefault()</script>""")
    assert workday.multiselect_options(page, "w") == ["Email", "Job Sites: Indeed", "Social Media: Facebook", "Social Media: LinkedIn"]
    field = {"workday": "multiselect", "wd_key": "w", "label": "How Did You Hear About Us?"}
    assert workday.fill_field(page, field, "Social Media: LinkedIn")
    assert page.locator("#chips").inner_text().strip() == "LinkedIn"


def test_a_menu_that_ignores_escape_is_closed_by_choosing_the_same_value(bot):
    from backend.apply import workday
    page = bot[1]
    page.set_content("""<button id=b aria-haspopup=listbox aria-expanded=true aria-controls=m>Colorado</button>
      <div id=m role=listbox><div role=option>Alaska</div><div role=option>Colorado</div></div><script>
      for(const o of document.querySelectorAll('[role=option]'))o.onclick=()=>{b.textContent=o.textContent;m.hidden=true;b.setAttribute('aria-expanded','false')}</script>""")
    workday.close_open_menus(page)
    assert page.locator("#m").is_hidden() and page.locator("#b").inner_text() == "Colorado"


def test_a_salary_lands_in_its_range():
    from backend.apply.reuse import fit
    ranges = ["0 to 24,999", "140,000 to 150,000", "150,000 to 170,000", "170,000 to 190,000", "210,000 and up"]
    assert fit("160000", ranges) == fit("$160,000.00", ranges) == "150,000 to 170,000"
    assert fit("250,000", ranges) == "210,000 and up"
    assert fit("150000", ranges) == ""  # Two ranges fit, so the user chooses.


def test_a_saved_ethnicity_is_used_under_a_long_legal_text(bot):
    from backend.apply import answers
    answers.remember_answers({"Race/Ethnicity": "Asian (Not Hispanic or Latino)"})
    groups = ["American Indian or Alaska Native", "Asian", "Black or African American", "Hispanic or Latino", "I do not wish to answer.",
              "Native Hawaiian or Other Pacific Islander", "Two or More Races", "White"]
    field = {"label": "We are a federal contractor and must collect demographic information. We invite you to provide your race/ethnicity and sex below. This is optional.",
             "kind": "select", "options": [f"{name} (United States of America)" for name in groups]}
    assert bot[0]._known_easy_apply_answer(field, {}) == "Asian (United States of America)"
    assert bot[0]._known_easy_apply_answer({"label": "Do you have any relatives here?", "kind": "select", "options": ["Yes", "No"]}, {}) == ""


def test_a_vanished_frame_does_not_stop_the_search_for_buttons(bot, monkeypatch):
    from playwright.sync_api import Error
    from backend.apply import steps
    page = bot[1]
    page.set_content("<button>Apply</button><iframe srcdoc='<button>Advert</button>'></iframe>")
    real = steps._frame_controls
    def flaky(frame, pattern):
        if frame != page.main_frame:
            raise Error("Frame was detached")
        return real(frame, pattern)
    monkeypatch.setattr(steps, "_frame_controls", flaky)
    assert len(steps.controls(page, __import__("re").compile("^apply$", 2))) == 1


def test_the_cursor_leaves_the_boxes_before_review(bot, monkeypatch):
    from backend.apply import engine as module
    engine, page = bot[0], bot[1]
    monkeypatch.setattr(module, "get_job", lambda job: {})
    page.set_content("<form><label>City<input id=c value=Springfield></label><button type=submit>Submit application</button></form>")
    page.focus("#c")
    seen = []
    def idle(p):
        seen.append(p.evaluate("() => document.activeElement.id"))
        engine._resume_event.set()
    monkeypatch.setattr(engine, "_idle_capture", idle)
    engine._review_once(page)
    assert seen == [""]


# The box shows the answer, but the site drops it on leaving unless it was typed key by key.
FORGETS = """<form><label for=c>Preferred city *</label><input id=c required aria-describedby=e><p id=e></p><button>Submit application</button></form>
<script>let keys=0; c.onkeydown=()=>keys++; c.onblur=()=>{const ok=keys>3; if(!ok) c.value=''; c.setAttribute('aria-invalid',!ok); e.textContent=ok?'':'Please enter your city'}; document.forms[0].onsubmit=x=>{x.preventDefault(); window.sent=c.value}</script>"""


def test_a_dropped_answer_is_put_back_before_submitting_and_remembered(bot):
    engine, page = bot[0], bot[1]
    page.route("https://forms.example/**", lambda r: r.fulfill(content_type="text/html", body=FORGETS))
    page.goto("https://forms.example/a")
    page.evaluate("() => { c.focus(); c.value='Springfield' }")
    engine._reviewed, engine._review_approved = {"Preferred city": "Springfield"}, True
    engine._submit(page)
    assert page.evaluate("window.sent") == "Springfield"
    kept = engine.lessons.path.read_text()
    assert "Please enter your city" in kept and "Springfield" not in kept
    assert any("looked filled" in row["text"] for row in engine.lessons.shown())
    # The next form on that system gets it right while filling.
    page.goto("https://forms.example/b")
    field = next(f for f in engine._read_easy_apply_fields(page) if "city" in f["label"].lower())
    assert engine._fill_easy_apply_field(page, field, "Shelbyville")
    page.evaluate("c.blur()")
    assert page.evaluate("[c.value, c.getAttribute('aria-invalid')]") == ["Shelbyville", "false"]


def test_an_answer_the_site_never_takes_is_not_submitted(bot):
    import pytest
    engine, page = bot[0], bot[1]
    page.set_content(FORGETS.replace("keys>3", "false"))
    page.evaluate("() => { c.focus(); c.value='Springfield' }")
    engine._reviewed, engine._review_approved = {"Preferred city": "Springfield"}, True
    with pytest.raises(RuntimeError, match="Nothing was sent.*Preferred city"):
        engine._submit(page)
    assert not page.evaluate("window.sent")


def test_facts_that_follow_from_saved_details_are_not_asked():
    from backend.apply.reuse import plain_fact
    saved = {"race": "Asian (Not Hispanic or Latino)", "city": "Reno", "state": "Nevada", "country": "United States"}
    fact = lambda q, **k: plain_fact(q, k.get("saved", saved), "Acme Cloud, Inc.", k.get("resume", "Engineer at Globex"), "LinkedIn")
    assert fact("Are you Hispanic/Latino?") == "No" and fact("Are you Hispanic/Latino?", saved={"race": "Asian"}) == ""
    assert fact("Location (City)") == "Reno, Nevada, United States" and fact("Location (City)", saved={"city": "Reno"}) == ""
    assert fact("How did you hear about opportunities at Acme?") == "LinkedIn"
    assert fact("Are you a current Acme employee? If so, apply internally.") == "No"
    assert fact("Are you a current Acme employee?", resume="Engineer at Acme") == ""
    for other in ("Are you a current employee of an Acme client?", "Do you have relatives who are current Acme employees?", "Are you an Acme customer?",
                  "How did you hear that we changed?", "Have you ever worked with Kubernetes?"):
        assert fact(other) == ""


def test_a_menu_that_opens_only_when_clicked_is_filled(bot):
    engine, page = bot[0], bot[1]
    page.set_content("""<form><label for=v>Veteran Status</label><div class=select__control><div id=val></div><input id=v role=combobox aria-expanded=false><div id=m></div></div></form>
    <script>const all=['I am not a protected veteran','I am a veteran'];v.onclick=()=>{v.setAttribute('aria-expanded','true');
    m.innerHTML=all.filter(o=>o.includes(v.value)).map(o=>'<div role=option>'+o+'</div>').join('');
    [...m.children].forEach(o=>o.onclick=()=>{val.innerHTML='<span class=select__single-value>'+o.innerText+'</span>';v.value='';m.innerHTML='';v.setAttribute('aria-expanded','false')})}</script>""")
    assert engine._fill_searchable(page, {"label": "Veteran Status", "kind": "select", "node_key": ""}, "I am not a protected veteran")
    assert page.locator("#val").inner_text() == "I am not a protected veteran"


def test_an_unread_menu_is_read_before_the_saved_answer_is_matched(bot, monkeypatch):
    engine, page = bot[0], bot[1]
    monkeypatch.setattr(engine, "_read_page_choice_options", lambda p, f: ["I am not a protected veteran", "I identify as a protected veteran", "I don't wish to answer"])
    used = []
    monkeypatch.setattr(engine, "_fill_with_lessons", lambda p, f, value: bool(used.append(value)) or True)
    assert engine._fill_easy_apply_field(page, {"label": "Veteran Status", "kind": "select", "searchable": True, "value": ""}, "I am not a veteran")
    assert used == ["I am not a protected veteran"]


def test_a_job_page_with_a_log_in_link_is_not_a_sign_in_page(bot):
    engine, page = bot[0], bot[1]
    page.set_content("""<nav><button>Log in</button></nav><h1>Platform Engineer</h1><p>You will own password and secret rotation. Sign in to our tools with SSO.</p>
    <a href=#a>Apply for this role<span> (opens in a new tab)</span></a>""")
    assert engine._visible_wall(page) is None
    assert engine._visible_apply_button(page) is not None
    page.set_content("<h1>Sign in</h1><p>Enter your email and password</p><input type=password>")
    assert engine._visible_wall(page) == "signin"


def test_citizenship_is_never_taken_from_the_home_address():
    from backend.apply.easy_apply import profile_value_for_field
    from backend.apply.reuse import plain_fact
    home = {"country": "United States", "location": "Reno, Nevada", "city": "Reno"}
    mine, other = "Please select the country you hold citizenship in", "Do you hold citizenship in any country other than your primary country of citizenship?"
    for question in (mine, other, "Country of birth", "Nationality / country", "Country that issued your passport"):
        assert profile_value_for_field(question, home) == ""
    assert profile_value_for_field("Country", home) == "United States"
    assert plain_fact(mine, {"country of citizenship": "Peru"}) == "Peru" and plain_fact(mine, {"country": "United States"}) == ""
    assert plain_fact(other, {"country of citizenship": "Peru"}) == ""


def test_the_salary_is_not_written_into_equity_or_bonus(bot):
    engine, pay = bot[0], {"salary_expectation": "150000"}
    assert engine._profile_answer("Please share your base compensation expectations in USD:", pay) == "150000"
    for question in ("What is your expected total equity compensation for this role over four years?", "What bonus compensation do you expect?", "What is your current salary?"):
        assert engine._profile_answer(question, pay) == ""


def test_education_comes_from_the_resume_and_a_masters_is_not_an_mba():
    from backend.apply.easy_apply import choose_option
    from backend.apply.employment import school_answers, schools_from_resume
    levels = ["Associate's Degree", "Bachelor's Degree", "Doctor of Philosophy (Ph.D.)", "Master of Business Administration (M.B.A.)", "Master's Degree", "Other"]
    for said in ("Master", "Master’s", "Masters degree", "M.S."):
        assert choose_option(said, levels) == "Master's Degree"
    assert choose_option("B.Tech", levels) == "Bachelor's Degree"
    assert choose_option("Master of Business Administration", levels) == levels[3]
    assert choose_option("Master", ["Bachelor of Arts Degree", "Master of Business Administration (M.B.A.)"]) == ""
    schools = schools_from_resume("EDUCATION\nMaster’s in Robotics, Example State University, Reno (CGPA 3.9/4)Aug 2015 – May 2017\nB.Tech in Physics, Old College of ArtsJun 2010 – Apr 2014\nSKILLS")
    labels = ["First Name", "School", "Degree", "Discipline", "Start date month", "Start date year", "End date month", "End date year"]
    assert school_answers(labels, schools) == {"School": "Example State University", "Degree": "Master’s", "Discipline": "Robotics", "Start date month": "August",
                                               "Start date year": "2015", "End date month": "May", "End date year": "2017"}
    assert school_answers(["Start date month", "Start date year"], schools) == {} and school_answers(labels + ["School"], schools) == {}


def test_a_long_explanation_does_not_hide_a_sponsorship_question():
    from backend.apply.reuse import core, saved_match
    saved = {"do you now, or will you in the future, require visa sponsorship to work in the united states": "Yes"}
    plain = "Will you now or in the future require sponsorship for employment visa status (e.g., H-1B, TN, etc.)?"
    assert saved_match(plain + " Responding “Yes” to this question will not preclude you from consideration.", saved)[1] == "Yes"
    for twist in (" Answer No if you hold an H-1B today.", " Are you also willing to relocate?", " Leave blank unless you are on F-1."):
        assert core(plain + twist) == plain + twist


def test_numbered_salary_ranges_are_read_by_their_amounts():
    from backend.apply.reuse import fit
    ranges = ["6 - $150,000 - $175,000 USD", "7 - $175,000 - $200,000 USD", "8 - $200,000+ USD"]
    assert fit("185,000.00", ranges) == ranges[1] and fit("210000", ranges) == ranges[2] and fit("120000", ranges) == ""
    assert fit("190000", ["$150k - $175k", "$175k - $200k", "$200k+"]) == "$175k - $200k"


def test_being_located_elsewhere_follows_from_the_home_address():
    from backend.apply.reuse import plain_fact
    home = {"city": "Reno", "state": "Nevada", "country": "United States"}
    assert plain_fact("Are you currently located in the Greater Austin area?", home) == "No"
    for question in ("Are you currently located in the Reno area?", "Are you based in Austin or willing to move?",
                     "Are you located in the Pacific time zone?", "Are you currently located in the West Coast area?"):
        assert plain_fact(question, home) == ""
    for question in ("Are you located in the United States?", "Are you located in the US?"):
        assert plain_fact(question, home) == "Yes"  # The home address says so.
    assert plain_fact("Choose how you heard about us", home, source="LinkedIn") == "LinkedIn"


def test_a_job_alert_box_is_not_an_application_form(bot):
    engine, page = bot[0], bot[1]
    page.set_content("<h1>Engineer</h1><a href=#x role=button title='Apply Now'>Apply Now</a><form><label>Get notified<input id=jobEmail type=email></label><button>Sign me up</button></form>")
    assert not engine._has_application_form(page)
    page.set_content("<form><label>Email<input id=email type=email></label><label>First name<input id=first_name></label><button>Submit application</button></form>")
    assert engine._has_application_form(page)


def test_linkedins_finished_question_is_not_an_error_and_is_answered_before_apply(bot):
    engine, page = bot[0], bot[1]
    page.route("https://www.linkedin.com/**", lambda r: r.fulfill(content_type="text/html", body="""<p>Did you finish applying?</p>
      <button aria-label="Did you finish applying? Yes" onclick="window.said='yes'">Yes</button><button aria-label="Did you finish applying? No" onclick="window.said='no'">No</button>
      <button onclick="window.applied=window.said">Apply</button>"""))
    page.goto("https://www.linkedin.com/jobs/view/123/")
    assert engine._page_problem(page) == ""
    engine._click_apply_button(page)
    assert page.evaluate("window.applied") == "no"


def test_the_employer_link_is_opened_when_linkedins_button_does_nothing(bot):
    engine, page = bot[0], bot[1]
    page.route("https://www.linkedin.com/jobs/**", lambda r: r.fulfill(content_type="text/html", body="""<a href="https://www.linkedin.com/safety/go/?url=x" target=_blank
      aria-label="Apply on company website" onclick="event.preventDefault()">Apply</a>"""))
    page.context.route("https://www.linkedin.com/safety/**", lambda r: r.fulfill(content_type="text/html", body="<script>location='https://jobs.example/1'</script>"))
    page.context.route("https://jobs.example/**", lambda r: r.fulfill(content_type="text/html", body="<h1>Engineer</h1>"))
    page.goto("https://www.linkedin.com/jobs/view/123/")
    assert engine._click_apply_button(page).url == "https://jobs.example/1"


def test_a_yes_or_no_is_not_typed_as_a_name(bot, monkeypatch):
    engine = bot[0]
    monkeypatch.setattr(engine, "_known_answer", lambda label, profile: "No")
    assert engine._known_easy_apply_answer({"label": "Preferred Name", "kind": "text"}, {}) == ""
    assert engine._known_easy_apply_answer({"label": "Have you worked here before?", "kind": "text"}, {}) == "No"


def test_a_typed_signature_is_left_to_the_user(bot):
    from backend.apply.easy_apply import profile_value_for_field
    from backend.apply.questions import agreement
    engine, page = bot[0], bot[1]
    me = {"full_name": "Casey Jordan"}
    for label in ("Type Your Full Name Here", "Electronic signature", "Please type your full legal name"):
        assert profile_value_for_field(label, me) == ""
    assert agreement("Type Your Full Name Here") and profile_value_for_field("Full Name", me) == "Casey Jordan"


def test_choices_named_by_their_own_captions_are_read_as_text(bot):
    engine, page = bot[0], bot[1]
    page.set_content("""<form><table><tr><td><input type=radio name=v id=a value=vetyes><label for=a>I identify as a protected veteran</label></td></tr>
      <tr><td><input type=radio name=v id=b value=vetno><label for=b>I am not a protected veteran</label></td></tr><tr><td><input type=radio name=v id=c value=vetdec><label for=c>I decline self-identification</label></td></tr></table></form>""")
    (field,) = [f for f in engine._read_easy_apply_fields(page) if f["kind"] == "radio"]
    assert field["options"] == ["I identify as a protected veteran", "I am not a protected veteran", "I decline self-identification"]
    assert engine._fill_easy_apply_field(page, field, "I am not a protected veteran") and page.locator("#b").is_checked()


def test_the_resume_reaches_a_form_inside_a_frame(bot):
    engine, page = bot[0], bot[1]
    form = """<form><label>First name<input id=first_name></label><label for=resume>Resume/CV*</label><input type=file id=resume>
      <label for=cover_letter>Cover letter</label><input type=file id=cover_letter><button>Submit application</button></form>"""
    page.route("https://jobs.example/**", lambda r: r.fulfill(content_type="text/html", body=form if "embed" in r.request.url else
      "<h1>Engineer</h1><script>setTimeout(()=>{const f=document.createElement('iframe');f.src='/embed';f.width=800;f.height=400;document.body.append(f)},900)</script>"))
    page.goto("https://jobs.example/1")
    engine._upload_resume(page, engine._resume_path)
    frame = next(f for f in page.frames if "embed" in f.url)
    assert frame.evaluate("[resume.files[0]?.name, cover_letter.files.length]") == ["Casey_resume.docx", 0]
    frame.evaluate("document.querySelector('#resume').value = ''")
    assert engine._ensure_resume(page) == "" and frame.evaluate("resume.files.length") == 1


def test_a_thank_you_inside_a_frame_counts_as_sent(bot):
    engine, page = bot[0], bot[1]
    pages = {"/1": "<nav>Careers</nav><iframe src=/form width=600 height=300></iframe>", "/form": "<form><button>Submit application</button></form>",
             "/done": "<p>Your application has been received!</p>"}
    page.route("https://jobs.example/**", lambda r: r.fulfill(content_type="text/html", body=pages["/" + r.request.url.split("/")[-1]]))
    page.goto("https://jobs.example/1")
    engine._text_before_submit = engine._all_text(page).lower()
    assert not engine._application_succeeded(page)
    next(f for f in page.frames if f.url.endswith("/form")).goto("https://jobs.example/done")
    assert engine._application_succeeded(page) and engine._confirmation(page) == "Your application has been received!"


def test_a_slow_site_gets_time_to_show_its_form(bot):
    engine, page = bot[0], bot[1]
    form = "<form><label>First name<input id=first_name></label><label>Email<input id=email></label><button>Submit application</button></form>"
    page.route("https://jobs.example/**", lambda r: r.fulfill(content_type="text/html", body=f"<script>setTimeout(()=>document.body.innerHTML=`{form}`,1500)</script><body>Loading</body>"
               if r.request.url.endswith("/apply") else "<h1>Engineer</h1><a href=/apply onclick='event.preventDefault()'>Apply Now</a>"))
    page.goto("https://jobs.example/1")
    assert engine._await_form(page).url == "https://jobs.example/apply" and engine._has_application_form(page)


def test_the_phone_number_is_not_an_extension(bot):
    from backend.apply.easy_apply import profile_value_for_field
    assert profile_value_for_field("phoneExtension Phone Extension", {"phone": "+12025550123"}) == ""
    assert profile_value_for_field("Phone Number", {"phone": "+12025550123"})


def test_total_years_are_not_given_for_one_skill(bot):
    engine, me = bot[0], {"years_of_experience": 9}
    for total in ("How many years of experience do you have?", "How many years of professional experience do you have in total?", "Total years of experience"):
        assert engine._profile_answer(total, me) == "9"
    for part in ("How many years of experience do you have leading engineers?", "How many years of professional experience do you have in DevOps?", "How many years of work experience do you have with Kubernetes?"):
        assert engine._profile_answer(part, me) == ""


def test_home_and_work_facts_answer_plain_questions():
    from backend.apply import reuse
    saved = {"city": "Madison", "state": "Wisconsin", "country": "United States", "do you require visa sponsorship now or in the future": "Yes"}
    resume = "Experience\nAcme Corp | EngineerApr 2024 – Present\nOld Shop | EngineerJul 2020 – Mar 2024\nEducation"
    fact = lambda question: reuse.plain_fact(question, saved, "Zed", resume)
    assert fact("Where are you currently physically located? (City, State/Province, & Country)") == "Madison, Wisconsin, United States"
    assert fact("Do you currently reside in one of the following states: CO, WI, TX?") == "Yes" and fact("Do you currently reside in one of the following states: CO, or TX?") == "No"
    assert fact("Do you currently reside in one of the following states: CO or TX or nearby?") == ""
    assert fact("Current company") == "Acme Corp" and fact("Where will you work from?") == "" and fact("Where are you located in relation to our office?") == ""
    for words in ("(for example, H-1B status, OPT extension via STEM, TN etc)", "(e.g., H-1B)", ""):
        assert reuse.saved_match(f"Will you now or in the future require sponsorship for employment visa status {words}?", saved)[1] == "Yes"


def test_a_reworded_veteran_answer_is_picked_and_no_menu_stays_open(bot):
    engine, page = bot[0], bot[1]
    page.set_content("""<form><div><label id=vl>Veteran Status</label><div id=v role=combobox tabindex=0 aria-haspopup=listbox aria-expanded=false aria-labelledby=vl>Select...</div></div>
      <button>Submit application</button></form><script>
      const v=document.getElementById('v'); const shut=()=>{document.getElementById('l')?.remove(); v.setAttribute('aria-expanded','false'); v.removeAttribute('aria-controls')};
      v.onclick=()=>{ if(document.getElementById('l')) return shut(); const l=document.createElement('ul'); l.id='l'; l.setAttribute('role','listbox');
        for(const t of (window.CHOICES||['I am not a protected veteran','I identify as one or more of the classifications of a protected veteran','Choose not to disclose'])){const o=document.createElement('li');o.setAttribute('role','option');o.innerText=t;o.onclick=()=>{v.innerText=t;shut()};l.append(o)}
        v.after(l); v.setAttribute('aria-expanded','true'); v.setAttribute('aria-controls','l') };
      v.onkeydown=e=>{if(e.key==='Escape')shut()}</script>""")
    field = next(f for f in engine._read_easy_apply_fields(page) if f["label"] == "Veteran Status")
    assert engine._fill_easy_apply_field(page, field, "I am not a veteran") and page.locator("#v").inner_text() == "I am not a protected veteran"
    page.evaluate("()=>{window.CHOICES=['Alpha team','Beta team'];document.getElementById('v').innerText='Select...'}")
    field = next(f for f in engine._read_easy_apply_fields(page) if f["label"] == "Veteran Status")
    assert not engine._fill_easy_apply_field(page, field, "I am not a veteran") and page.locator("#v").get_attribute("aria-expanded") == "false"


def test_a_drawn_consent_choice_is_read_and_left_to_the_user(bot):
    engine, page = bot[0], bot[1]
    page.set_content("""<form><label>Email<input id=email value=a@b.test></label><div><p>Check Yes or No to indicate your agreement to receive text message updates.</p>
      <div role=radiogroup>""" + "".join(f"""<div role=radio tabindex=0 aria-checked=false aria-labelledby=l{i} onclick="document.querySelectorAll('[role=radio]').forEach(r=>r.setAttribute('aria-checked',r===this));document.querySelector('button').disabled=false">
      <input type=radio name=sms aria-hidden=true tabindex=-1 style="opacity:0;position:absolute" value={i}><div id=l{i}>{t}</div></div>""" for i, t in enumerate(("Yes - I consent", "No - I do not consent"))) + "</div></div><button disabled>Apply</button></form>")
    field = next(f for f in engine._read_easy_apply_fields(page) if f["kind"] == "radio")
    assert field["options"] == ["Yes - I consent", "No - I do not consent"] and engine._question_caution(field["label"]) and "greyed out" in engine._send_is_off(page)
    assert engine._fill_easy_apply_field(page, field, "No - I do not consent")
    assert page.locator("[aria-checked=true]").inner_text().strip() == "No - I do not consent" and not engine._send_is_off(page)


def test_circles_named_after_the_question_are_still_pressed(bot):
    engine, page = bot[0], bot[1]
    asks = ["Do you live in one of these states: CO, TX?", "Do you build pipelines?"]
    page.set_content("<form>" + "".join(f"<p>{q}</p><fieldset role=radiogroup>" + "".join(
        f"<div><div><input type=radio id=r{i}{t} name=g{i} aria-label='{q}'><label for=r{i}{t}></label></div><div><p>{t}</p></div></div>" for t in ("Yes", "No")) + "</fieldset>" for i, q in enumerate(asks)) + "</form>")
    for question, answer in zip(asks, ("Yes", "No")):
        field = next(f for f in engine._read_easy_apply_fields(page) if f["label"] == question)
        assert field["options"] == ["Yes", "No"] and engine._fill_easy_apply_field(page, field, answer)
    assert page.evaluate("()=>[...document.querySelectorAll(':checked')].map(e=>e.id)") == ["r0Yes", "r1No"]


def test_a_how_many_years_box_gets_a_plain_number(bot):
    ask = lambda label, value: bot[0]._typed_answer({"label": label, "kind": "text"}, value)
    assert ask("How many years of experience do you have in DevOps?", "6+ years") == "6" and ask("How many years of Java?", "1.5 years") == "1.5"
    assert ask("Describe your experience", "6+ years") == "6+ years" and ask("How many years of Java?", "2 years, mostly part time") == "2 years, mostly part time"


def test_a_carousel_arrow_does_not_hide_the_review(bot):
    from backend.apply import steps
    page = bot[1]
    page.set_content("<h2>Review your application</h2><button>Submit application</button><button aria-label=Next><svg width=9 height=9></svg></button>")
    assert steps.final_control(page).inner_text() == "Submit application" and "Next" not in steps.navigation_status(page)
    page.set_content("<button>Submit application</button><button>Next</button>")
    assert steps.final_control(page) is None


def test_an_open_invitation_to_write_is_left_to_the_user(bot):
    refused = lambda label: bot[0]._unsupported_model_answer({"label": label, "kind": "textarea"}, "I bring ten years of everything.")
    assert refused("Anything else we should know?") and refused("Additional information") and not refused("Describe your Terraform experience")


def test_an_optional_box_cleared_at_review_stays_empty(bot):
    engine, page = bot[0], bot[1]
    page.set_content("<form><div><label>City *<input id=c required></label></div><div><label for=n>Notes</label><textarea id=n></textarea></div><button>Submit application</button></form>")
    city = next(f["label"] for f in engine._read_easy_apply_fields(page) if "City" in f["label"])
    engine._reviewed = {city: "Madison", "Notes": "Old note"}
    engine._restore_answers(page)
    assert page.locator("#n").input_value() == "" and page.locator("#c").input_value() == "Madison"
