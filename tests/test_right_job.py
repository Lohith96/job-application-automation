"""The application must be for the job the user chose, even when the employer's link opens a list of openings."""
import pytest

from backend.apply import engine as eng, rightjob
from backend.apply.assistant import Assistant, Refused
from test_assistant import bot  # noqa: F401

ROLE = "Senior Infrastructure and Security Engineer"
LIST = """<title>Careers</title><h1>Work with us</h1>
<a href="https://jobs.test/acme/4160dde7-5e7d"><h3>Principal Data Scientist, Credit Risk and ML</h3>Los Angeles</a>
<a href="https://jobs.test/acme/e0248045-bf05"><h3>Senior Full-Stack Engineer</h3>Los Angeles</a>
<a href="https://jobs.test/acme/ed97421c-824a"><h3>Senior Infrastructure and Security Engineer</h3>Remote</a>
<a href="/engineering">Engineering</a>"""


def serve(page, url, body):
    page.route("https://*.test/**", lambda r: r.fulfill(content_type="text/html", body=body if r.request.url == url else "<h1>Job</h1><button>Apply</button>"))
    page.goto(url)


@pytest.fixture
def chosen(bot, monkeypatch):
    monkeypatch.setattr(eng.ApplyEngine, "_chosen_role", lambda self: ROLE)
    return bot[0], bot[1]


@pytest.mark.parametrize("query", ["?ashby_jid=ed97421c-824a", ""])
def test_the_chosen_job_is_opened_from_a_list(chosen, query):
    engine, page = chosen
    serve(page, "https://acme.test/careers" + query, LIST)
    engine._open_listed_job(page)
    assert page.url == "https://jobs.test/acme/ed97421c-824a"


def test_a_list_without_the_job_is_left_alone(chosen):
    engine, page = chosen
    serve(page, "https://acme.test/careers", LIST.replace(ROLE, "Head of Growth"))
    engine._open_listed_job(page)
    assert page.url == "https://acme.test/careers"


def test_a_job_page_does_not_jump_to_a_similar_job(chosen):
    engine, page = chosen
    serve(page, "https://acme.test/job/1", f"<h1>{ROLE}</h1><button>Apply</button><h2>Similar</h2><a href='/job/2'>{ROLE}</a>")
    engine._open_listed_job(page)
    assert page.url == "https://acme.test/job/1"


def test_entries_written_as_headings_still_count_as_a_list(chosen):
    engine, page = chosen
    serve(page, "https://acme.test/careers", f"<title>Jobs</title><h2><a href='/job/1'>Data Scientist</a></h2><h2><a href='/job/2'>{ROLE}</a></h2>")
    engine._open_listed_job(page)
    assert page.url == "https://acme.test/job/2"


def test_two_entries_with_the_same_title_are_not_guessed(chosen):
    engine, page = chosen
    serve(page, "https://acme.test/careers", f"<h1>Jobs</h1><a href='/job/1'>{ROLE}</a><a href='/job/2'>{ROLE}</a>")
    engine._open_listed_job(page)
    assert page.url == "https://acme.test/careers"


def test_the_ai_cannot_open_another_job(chosen):
    engine, page = chosen
    serve(page, "https://acme.test/careers", LIST)
    wrong = {"action": "click", "target": "Principal Data Scientist, Credit Risk and ML"}
    assert not engine._perform_model_action(page, wrong) and not engine._perform_page_decision(page, wrong)
    helper = Assistant(engine)
    items = {item["text"][:20]: item for item in helper.buttons(page, None)}
    with pytest.raises(Refused, match="different job"):
        helper.check_click(page, items["Principal Data Scien"])
    helper.check_click(page, items[ROLE[:20]])


def test_review_says_when_the_form_is_for_another_job(chosen):
    engine, page = chosen
    form = "<h1>{}</h1><form><label>Name <input></label><label>Email <input></label><button>Submit Application</button></form>"
    page.set_content(form.format("Principal Data Scientist, Credit Risk and ML"))
    assert "Principal Data Scientist" in engine._wrong_job_note(page)
    for fine in (ROLE, "Sr. Security Engineer II", "Apply now", "Job application"):
        page.set_content(form.format(fine))
        assert engine._wrong_job_note(page) == "", fine


def test_titles():
    for caption in ("Apply", "Apply for this job", "Apply for Senior Cloud Engineer", "Sr. Cloud Engineer (Remote)", "See Open Roles"):
        assert not rightjob.opens_another(caption, "Senior Cloud Engineer [679]"), caption
    for caption in ("Senior Platform Engineer", "Finance Manager", "Data Scientist"):
        assert rightjob.opens_another(caption, "Senior Cloud Engineer"), caption


def test_phone_country_code_is_recognised_however_it_is_named(bot, monkeypatch):
    engine = bot[0]
    monkeypatch.setattr(eng, "remembered_answer", lambda q: "United States (+1)" if q in ("Country phone code", "Phone country code") else "")
    options = ["Canada (+1)", "United States of America (+1)", "Puerto Rico (+1)"]
    for label in ("Country phone code", "Phone country code", "Country calling code*"):
        field = {"label": label, "kind": "select", "options": options, "value": ""}
        known = engine._known_easy_apply_answer(field, {"phone": "5550100"})
        assert engine._option_for(field, known) == options[1], label


def test_zip_code_asked_in_a_sentence(bot):
    from backend.apply.address import asks_postal
    for text in ("Please provide the zip code of your current, permanent address.", "What is your zip code?", "Enter your home postal code"):
        assert asks_postal(text), text
        assert bot[0]._known_easy_apply_answer({"label": text, "kind": "text"}, {"postal": "00001"}) == "00001"
    for text in ("What is the zip code of your employer?", "Please provide the zip code of the school", "Zip file"):
        assert not asks_postal(text), text


def test_never_employed_here_is_answered_from_the_work_history(bot):
    engine = bot[0]
    question = "Have you previously been employed by Initech in any capacity?"
    options = ["Yes - I am currently employed by Initech", "No - I have never been employed by Initech", "Not Sure"]
    engine._about_job = (engine.state.job_id, engine._resume_path, "Initech", "Engineer at Globex")
    assert engine._known_value_for_label(question, {"label": question, "kind": "checkboxes", "options": options}) == options[1]
    engine._about_job = (engine.state.job_id, engine._resume_path, "Initech", "Engineer at Initech")
    assert engine._known_value_for_label(question, {"label": question, "kind": "checkboxes", "options": options}) == ""


def test_a_gender_written_the_other_way_is_not_asked_again(bot, monkeypatch):
    engine = bot[0]
    monkeypatch.setattr(eng, "remembered_answer", lambda q: "Male" if q == "Gender" else "")
    field = {"label": "Gender", "kind": "select", "value": "Man", "options": []}
    assert not engine._saved_answer_differs(field)
    assert engine._saved_answer_differs({**field, "value": "Woman"})


def test_a_tab_from_an_earlier_application_is_never_followed(bot):
    engine, page = bot[0], bot[1]
    old = page.context.new_page()
    old.set_content("<form id=apply-form><input name=email></form>")
    engine._context, engine._earlier_tabs = page.context, [old]
    assert old not in engine._open_pages(page) and page in engine._open_pages(page)
    fresh = page.context.new_page()
    assert engine._wait_for_handoff_page(page, [page], timeout_ms=500) is fresh


def test_a_closed_job_is_named_as_closed(bot):
    engine, page = bot[0], bot[1]
    url = "https://www.linkedin.com/jobs/view/123/"
    shown = {}
    page.route("https://www.linkedin.com/**", lambda route: route.fulfill(content_type="text/html", body=shown["html"]))
    shown["html"] = "<main><h1>SRE</h1><p>No longer accepting applications</p><h2>About the job</h2><p>Work</p></main>"
    page.goto(url)
    assert engine._closed_job(page)
    shown["html"] = "<main><h1>SRE</h1><button>Apply</button><h2>About the job</h2><p>No longer accepting applications</p></main>"
    page.goto(url)
    assert not engine._closed_job(page)


def test_a_job_shown_in_a_frame_is_opened_itself(bot):
    engine, page = bot[0], bot[1]
    job = "00f45628-ae53-4f95-a414-e3e8fdc7155d"
    page.route("https://jobs.ashbyhq.com/**", lambda route: route.fulfill(content_type="text/html", body="<form><input name=email></form>"))
    page.route("https://acme.test/**", lambda route: route.fulfill(content_type="text/html", body=f"<input placeholder='Ask Carter a question'><iframe src='https://jobs.ashbyhq.com/acme/{job}?embed=js'></iframe>"))
    page.goto("https://acme.test/careers/?ashby_jid=11111111-ae53-4f95-a414-e3e8fdc7155d")
    engine._open_framed_posting(page)
    assert page.url.startswith("https://acme.test/")  # Another opening is never followed.
    page.goto(f"https://acme.test/careers/?ashby_jid={job}")
    engine._open_framed_posting(page)
    assert page.url == f"https://jobs.ashbyhq.com/acme/{job}/application"
