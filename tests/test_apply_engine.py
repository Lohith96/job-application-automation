from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import uvicorn

from backend.apply.answers import answers_path, load_answers
from backend.apply.easy_apply import choose_option, is_date_control, is_linkedin_easy_apply_url, national_phone, option_matches, profile_value_for_field
from backend.apply.engine import ENGINE, detect_wall, linkedin_job_id, uses_shared_linkedin_browser
from backend.profile_contact import usable_apply_profile
from backend.linkedin_signed import SESSION, is_linkedin_url
from backend.db import get_job, init_db, update_job, upsert_job
from backend.paths import DATA_DIR
from backend.mock_ats import create_mock_ats
from backend.settings_store import save_config, save_profile


def json_load(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))


def answer_open_questions(default_text: str) -> None:
    snapshot = ENGINE.snapshot()
    details = {
        str(item.get("question") or ""): item
        for item in (snapshot.get("question_fields") or [])
    }
    answers = {}
    for question in snapshot.get("questions") or []:
        options = [str(option) for option in (details.get(question) or {}).get("options") or [] if str(option).strip()]
        lowered = question.lower()
        if options:
            if "sponsor" in lowered and "No" in options:
                answers[question] = "No"
            elif "Yes" in options:
                answers[question] = "Yes"
            else:
                answers[question] = options[0]
        else:
            answers[question] = default_text
    ENGINE.submit_answers(answers)


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_easy_apply_url_and_contact_mapping():
    assert is_linkedin_easy_apply_url(
        "https://www.linkedin.com/jobs/view/4505591886/apply/?companyName=Aspect+Software"
    )
    assert not is_linkedin_easy_apply_url("https://www.linkedin.com/jobs/view/4505591886/")
    profile = {
        "email": "casey.applicant@apply.test",
        "phone": "+1 (415) 014-8821",
        "location": "United States",
        "full_name": "Casey Applicant",
    }
    assert national_phone(profile["phone"]) == "4150148821"
    assert profile_value_for_field("Email address", profile) == ""
    assert profile_value_for_field("Mobile phone number", profile) == ""
    assert profile_value_for_field("Full name", profile) == ""
    assert profile_value_for_field("LinkedIn", {"linkedin_url": "https://www.linkedin.com/in/casey-applicant"}) == ""
    sample = {
        "email": "alex.example@email.com",
        "phone": "+1 (555) 010-0100",
        "location": "United States",
        "full_name": "Alex Example",
        "linkedin_url": "https://www.linkedin.com/in/example",
    }
    cleaned = usable_apply_profile(sample)
    assert cleaned["full_name"] == ""
    assert cleaned["email"] == ""
    assert cleaned["phone"] == ""
    assert cleaned["linkedin_url"] == ""
    assert profile_value_for_field("Email address", sample) == ""
    assert profile_value_for_field("Mobile phone number", sample) == ""
    assert profile_value_for_field("Full name", sample) == ""
    assert profile_value_for_field("LinkedIn", sample) == ""
    from backend.profile_contact import apply_profile_from_resume, contact_from_resume

    resume_contact = contact_from_resume(str(Path(__file__).resolve().parent.parent / "fixtures" / "sample_resume.docx"))
    assert resume_contact.get("full_name")
    assert resume_contact.get("email")
    assert resume_contact.get("phone")
    filled = apply_profile_from_resume(profile, str(Path(__file__).resolve().parent.parent / "fixtures" / "sample_resume.docx"))
    assert filled["full_name"] == resume_contact["full_name"]
    assert filled["email"] == resume_contact["email"]
    assert filled["phone"] == resume_contact["phone"]
    assert profile_value_for_field("Email address", filled) == resume_contact["email"]
    assert profile_value_for_field("Full name", filled) == resume_contact["full_name"]
    years_question = (
        "Do you have at least 6+ years of experience in software development, "
        "DevOps, cloud operations, systems administration, or a related technical role?"
    )
    assert ENGINE._profile_answer(years_question, {"years_of_experience": "6"}) == ""
    assert choose_option("yes", ["Yes", "No"]) == "Yes"
    radar_relocation = [
        "Yes, I currently live within commuting distance of New York City.",
        "Yes, I am planning to relocate to New York.",
        "No, I am not willing to relocate to New York.",
    ]
    assert choose_option("Yes", radar_relocation) == ""
    assert choose_option("No", radar_relocation) == "No, I am not willing to relocate to New York."
    assert choose_option("Yes, I am planning to relocate to New York.", radar_relocation) == (
        "Yes, I am planning to relocate to New York."
    )
    assert option_matches("Yes, I am planning to relocate to New York.", "Yes, I am planning to relocate to New York.")
    citizen_question = "This role is not open for C2C or Visa Transfer. Are you a U.S. Citizen or Green Card Holder?"
    assert not option_matches(citizen_question, "No")
    assert option_matches("No", "no")
    assert ENGINE._profile_answer(
        "How many years of work experience do you have with Amazon Web Services (AWS)?",
        {"years_of_experience": "8"},
    ) == ""
    example_profile = {
        "work_authorization": "Authorized to work in the United States",
        "requires_sponsorship": False,
        "location": "United States",
    }
    assert ENGINE._profile_answer(
        "Are you authorized to work in the United States for any employer?",
        example_profile,
    ) == ""
    assert ENGINE._profile_answer(
        "Will you now or in the future require visa sponsorship?",
        example_profile,
    ) == ""
    assert ENGINE._profile_answer(
        "Are you able to work from Radar's New York HQ 4x a week (Mon-Thurs)?",
        example_profile,
    ) == ""
    auth_question = "Are you authorized to work in the United States for any employer?"
    ENGINE._answers[auth_question] = "Yes"
    assert ENGINE._known_easy_apply_answer(
        {"label": auth_question, "options": ["Yes", "No"], "yesno": True},
        example_profile,
    ) == "Yes"
    ENGINE._answers.pop(auth_question, None)
    ENGINE._answers[years_question] = "yes"
    mapped = ENGINE._known_easy_apply_answer(
        {"label": years_question, "options": ["Yes", "No"]},
        {},
    )
    assert mapped == "Yes"
    kept = ENGINE._known_easy_apply_answer(
        {"label": years_question, "options": ["urn:yes", "urn:no"]},
        {},
    )
    assert kept == "yes"
    ENGINE._answers.pop(years_question, None)
    optional_box = {
        "kind": "checkbox",
        "label": "Mark job as a top choice",
        "value": "",
        "options": ["Yes", "No"],
        "required": False,
        "optional": True,
    }
    assert ENGINE._optional_choice_can_stay(optional_box)
    ENGINE._answers["Mark job as a top choice"] = "no"
    assert ENGINE._optional_choice_can_stay(optional_box)
    ENGINE._answers["Mark job as a top choice"] = "yes"
    assert not ENGINE._optional_choice_can_stay(optional_box)
    ENGINE._answers.pop("Mark job as a top choice", None)
    required_box = {**optional_box, "required": True, "optional": False}
    assert not ENGINE._optional_choice_can_stay(required_box)
    assert ENGINE._resume_choice_field({"label": "Lohith Resume.docx", "options": []})
    assert not ENGINE._resume_choice_field({"label": "Are you a U.S. Citizen or Green Card Holder?", "options": ["Yes", "No"]})
    ENGINE._answers[citizen_question] = "no"
    assert ENGINE._saved_answer_differs(
        {"label": citizen_question, "value": "Yes", "options": ["Yes", "No"]}
    )
    assert not ENGINE._saved_answer_differs(
        {"label": citizen_question, "value": "No", "options": ["Yes", "No"]}
    )
    ENGINE._answers.pop(citizen_question, None)


def test_ashby_apply_for_this_job_control_is_recognized():
    from playwright.sync_api import sync_playwright

    html = """
    <html><body>
      <a role="tab" href="/application">Application</a>
      <a href="/application">Apply for this Job</a>
      <button type="button">Apply for this Job</button>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        button = ENGINE._visible_apply_button(page)
        assert button is not None
        assert "apply for this job" in ((button.inner_text() or "").lower())
        page.set_content(
            """
            <html><body>
              <input id="_systemfield_name" />
              <input id="_systemfield_email" type="email" />
              <input id="_systemfield_resume" type="file" />
            </body></html>
            """
        )
        assert ENGINE._has_application_form(page)
        browser.close()


def test_hidden_job_form_asks_ai_to_click_apply_now():
    from playwright.sync_api import sync_playwright
    from backend.settings_store import save_config
    from backend.db import init_db

    init_db()
    save_config({"ai_provider": "mock"})
    html = """
    <html><body>
      <a href="/jobs">Back to Jobs</a>
      <h1>Sr Platform Engineer</h1>
      <p>About the job</p>
      <a href="#" onclick="document.getElementById('apply-form').hidden=false; return false;">Apply Now</a>
      <form id="apply-form" action="/apply/jobs/details/example" hidden>
        <label>Email <input name="email" type="email" /></label>
        <label>Resume <input name="resume" type="file" /></label>
      </form>
    </body></html>
    """
    previous_job = ENGINE.state.job_id
    ENGINE.state.job_id = "hidden-apply-now"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            assert not ENGINE._has_application_form(page)
            page = ENGINE._follow_model_actions(
                page,
                "Open the application form for this job. Do not leave this job posting. Do not submit an application.",
            )
            assert ENGINE._has_application_form(page)
            assert page.locator("input[name='email']").is_visible()
            browser.close()
    finally:
        ENGINE.state.job_id = previous_job


def test_form_correction_is_not_treated_as_submitted():
    from playwright.sync_api import sync_playwright
    from backend.ai.adapter import AIAdapter
    from backend.settings_store import save_config, save_profile

    save_config({"ai_provider": "mock"})
    save_profile({"location": "United States"})
    html = """
    <html><body>
      <h1>Your form needs corrections</h1>
      <p>Missing entry for required field: Location</p>
      <button type="submit">Submit Application</button>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        assert not ENGINE._application_succeeded(page)
        problem = ENGINE._page_problem(page)
        assert "Missing entry for required field: Location" in problem
        decision = ENGINE._ask_model_for_error(page, problem)
        assert decision["decision"] == "fix_field"
        assert decision["field"] == "Location"
        assert decision["value"] == "United States"
        browser.close()
    mock = AIAdapter("mock").complete(
        'INPUT:\n{"task":"decide_apply_error","page":"Did you finish applying? Your form needs corrections.","profile":{"location":"United States"}}'
    )
    assert '"click": "No"' in mock


def test_headed_mac_browser_uses_retina_scale():
    from backend.paths import headed_context_options

    assert headed_context_options(False) == {}
    if __import__("sys").platform == "darwin":
        assert headed_context_options(True) == {"device_scale_factor": 2}
    else:
        assert headed_context_options(True) == {}


def test_live_preview_screenshot_keeps_the_viewport():
    from PIL import Image
    from playwright.sync_api import sync_playwright

    previous_job = ENGINE.state.job_id
    previous_stamp = ENGINE.state.live_stamp
    previous_digest = getattr(ENGINE, "_live_digest", "")
    ENGINE.state.job_id = "live-preview-viewport"
    ENGINE.state.live_stamp = 0
    ENGINE._live_digest = ""
    html = """
    <html><body>
      <form style="min-height: 1800px">
        <h1>Application form</h1>
        <button type="button">Submit Application</button>
      </form>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_content(html)
        ENGINE._capture_live(page)
        browser.close()
    shot = DATA_DIR / "screenshots" / "live-preview-viewport_live.png"
    try:
        assert shot.exists()
        with Image.open(shot) as image:
            assert image.size == (1280, 900)
    finally:
        ENGINE.state.job_id = previous_job
        ENGINE.state.live_stamp = previous_stamp
        ENGINE._live_digest = previous_digest


def test_linkedin_apply_reuses_fetch_browser():
    assert is_linkedin_url("https://www.linkedin.com/jobs/view/4505529725")
    assert uses_shared_linkedin_browser("https://www.linkedin.com/jobs/view/4505529725")
    assert linkedin_job_id("https://www.linkedin.com/jobs/view/4496149302/") == "4496149302"
    assert linkedin_job_id("https://www.linkedin.com/jobs/search-results/?currentJobId=4500163856") == "4500163856"
    assert uses_shared_linkedin_browser("https://linkedin.com/checkpoint/challenge")
    assert not uses_shared_linkedin_browser("http://127.0.0.1:8765/apply")
    assert not uses_shared_linkedin_browser("https://boards.greenhouse.io/example/jobs/1")


def test_linkedin_apply_start_does_not_launch_unsigned_browser(fixture_resume, tmp_path, monkeypatch):
    init_db()
    launched = {"apply_profile": False, "queued": False}

    def fail_launch(headless):
        launched["apply_profile"] = True
        raise AssertionError("LinkedIn apply launched a separate unsigned browser")

    def fake_enqueue(fn):
        launched["queued"] = True

    monkeypatch.setattr(ENGINE, "_launch", fail_launch)
    monkeypatch.setattr(SESSION, "enqueue", fake_enqueue)
    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    ENGINE.start(
        job_id="apply-linkedin-shared",
        apply_url="https://www.linkedin.com/jobs/view/4505529725",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer",
        headless=True,
    )
    try:
        assert launched["queued"]
        assert not launched["apply_profile"]
        assert ENGINE._shared_linkedin
        assert "signed-in LinkedIn window" in ENGINE.snapshot()["message"]
    finally:
        ENGINE._apply_done.set()
        ENGINE._shared_linkedin = False
        ENGINE._owns_browser = True
        ENGINE.stop()


def test_detect_wall_signals():
    assert detect_wall("Please sign in <input type='password'>", "https://example.com/login") == "signin"
    assert detect_wall("Create account / Sign up <input type='password'>", "https://example.com/signup") == "signup"
    assert detect_wall("Enter the verification code for two-factor authentication", "https://example.com") == "2fa"
    assert detect_wall("Please complete the CAPTCHA to verify you are human", "https://example.com") == "captcha"
    encoded_apply = (
        "https://www.linkedin.com/safety/go/?url=https%3a%2f%2fjobs.example.com%2fjob%2f"
        "any-city-senior-aws-cloud-solutions-engineer"
    )
    assert detect_wall(encoded_apply, "https://www.linkedin.com/jobs/view/4496149302") is None
    ashby_source = (
        "Name Email Resume recaptchaUniversalPublicSiteKey .grecaptcha-badge "
        "iframe src=/recaptcha/enterprise/anchor"
    )
    assert detect_wall(ashby_source, "https://jobs.ashbyhq.com/aevius/example/application") == "captcha"


def test_hidden_ashby_recaptcha_is_not_a_wall(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "location": "United States",
            "requires_sponsorship": False,
            "salary_expectation": "160000",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-captcha",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/captcha",
            "jd_snapshot": "Senior Cloud Engineer",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )
    ENGINE.start(
        job_id="apply-captcha",
        apply_url=f"http://127.0.0.1:{port}/captcha",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer",
        headless=True,
    )
    deadline = time.time() + 20
    state = ENGINE.snapshot()
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] in {"paused", "error", "questions", "review"}:
            break
        time.sleep(0.2)
    try:
        ENGINE.stop()
    except Exception:
        pass
    server.should_exit = True
    assert state["status"] == "paused", state
    assert state["wall"] == "captcha", state


def test_solved_captcha_checkbox_is_not_a_wall():
    from playwright.sync_api import sync_playwright

    unchecked = """
    <html><body>
      <form id="apply-form" action="/apply">
        <input name="full_name" />
        <p>I'm not a robot</p>
        <textarea name="g-recaptcha-response"></textarea>
      </form>
    </body></html>
    """
    solved = """
    <html><body>
      <form id="apply-form" action="/apply">
        <input name="full_name" />
        <p>I'm not a robot</p>
        <textarea name="g-recaptcha-response">solved-token</textarea>
      </form>
    </body></html>
    """
    expired = """
    <html><body>
      <form id="apply-form" action="/apply">
        <input name="full_name" />
        <p>I'm not a robot</p>
        <p>Verification expired. Check the checkbox again.</p>
        <textarea name="g-recaptcha-response">solved-token</textarea>
      </form>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(unchecked)
        assert ENGINE._visible_captcha_challenge(page)
        page.set_content(solved)
        assert not ENGINE._visible_captcha_challenge(page)
        page.set_content(expired)
        assert ENGINE._visible_captcha_challenge(page)
        browser.close()


def test_solved_form_captcha_resume_fills_name(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "location": "United States",
            "requires_sponsorship": False,
            "salary_expectation": "160000",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-captcha-form",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/captcha-form",
            "jd_snapshot": "Senior Cloud Engineer",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )
    ENGINE.start(
        job_id="apply-captcha-form",
        apply_url=f"http://127.0.0.1:{port}/captcha-form",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer",
        headless=True,
    )
    deadline = time.time() + 20
    state = ENGINE.snapshot()
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] in {"paused", "error", "questions", "review"}:
            break
        time.sleep(0.2)
    try:
        assert state["status"] == "paused", state
        assert state["wall"] == "captcha", state
        ENGINE.run_on_page(
            lambda page: page.evaluate(
                "() => { document.querySelector('#g-recaptcha-response').value = 'solved-token'; }"
            )
        )
        ENGINE.resume_after_user()
        filled = ""
        deadline = time.time() + 25
        while time.time() < deadline:
            state = ENGINE.snapshot()
            if state["status"] in {"questions", "review", "error", "applied"}:
                break
            time.sleep(0.2)
        filled = ENGINE.run_on_page(lambda page: page.input_value("#full_name"))
        assert filled, state
        assert state["status"] != "paused", state
        assert state["status"] != "applied", state
    finally:
        try:
            ENGINE.stop()
        except Exception:
            pass
        server.should_exit = True


def test_apply_engine_login_wall_fill_upload_confirm(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "linkedin_url": "https://www.linkedin.com/in/casey-applicant",
            "work_authorization": "Authorized to work in the United States",
            "salary_expectation": "160000",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started

    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-1",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/apply",
            "jd_snapshot": "Senior Cloud Engineer AWS Kubernetes",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )

    ENGINE.start(
        job_id="apply-1",
        apply_url=f"http://127.0.0.1:{port}/apply",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )

    paused = False
    deadline = time.time() + 30
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "paused":
            paused = True
            break
        if state["status"] in {"error", "applied"}:
            break
        time.sleep(0.2)
    assert paused, ENGINE.snapshot()
    assert ENGINE.snapshot()["wall"] in {"signin", "signup"}

    def complete_login(page):
        page.fill("input[name='email']", "alex.example@email.com")
        page.fill("input[name='password']", "password123")
        page.click("button[type='submit']")
        page.wait_for_timeout(500)

    ENGINE.run_on_page(complete_login)
    ENGINE.resume_after_user()

    asked = False
    deadline = time.time() + 40
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "questions":
            asked = True
            break
        if state["status"] in {"review", "applied", "error"}:
            break
        time.sleep(0.2)
    if asked:
        questions = ENGINE.snapshot()["questions"]
        assert questions, ENGINE.snapshot()
        question = questions[0]
        ENGINE.submit_answers({question: "I have led AWS and Kubernetes platforms and can support this cloud role."})

    reviewed = False
    deadline = time.time() + 40
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "review":
            reviewed = True
            break
        if state["status"] in {"applied", "error"}:
            break
        time.sleep(0.2)
    assert reviewed, ENGINE.snapshot()
    review = ENGINE.snapshot()["review"]
    assert review.get("resume")
    assert review.get("fields")
    assert Path(review.get("screenshot") or "").exists()
    live = ENGINE.snapshot()
    assert Path(live.get("live_screenshot") or "").exists()
    assert live.get("live_stamp")
    time.sleep(1.5)
    assert ENGINE.snapshot()["status"] == "review", ENGINE.snapshot()
    ENGINE.approve_review({field["label"]: field["value"] for field in review["fields"]})

    deadline = time.time() + 40
    final = ENGINE.snapshot()
    while time.time() < deadline:
        final = ENGINE.snapshot()
        if final["status"] in {"applied", "error"}:
            break
        time.sleep(0.2)
    try:
        ENGINE.stop()
    except Exception:
        pass
    assert final["status"] == "applied", final
    assert "Application submitted" in (final.get("confirmation") or "")
    assert Path(final["screenshot"]).exists()
    saved_answers = load_answers()
    # Only user-provided answers are reusable. A generated fit paragraph
    # belongs to this employer and must never become a saved answer.
    if asked:
        assert "I have led AWS and Kubernetes platforms and can support this cloud role." in saved_answers.values()
    else:
        assert saved_answers == {}
    assert "full name" not in saved_answers
    assert Path(DATA_DIR / "screenshots" / "apply-1_review.png").exists()

    upsert_job(
        {
            "job_id": "apply-2",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/apply",
            "jd_snapshot": "Senior Cloud Engineer AWS Kubernetes",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )
    ENGINE.start(
        job_id="apply-2",
        apply_url=f"http://127.0.0.1:{port}/apply",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )
    deadline = time.time() + 40
    reused = ENGINE.snapshot()
    while time.time() < deadline:
        reused = ENGINE.snapshot()
        if reused["status"] == "paused":
            ENGINE.run_on_page(complete_login)
            ENGINE.resume_after_user()
            time.sleep(0.2)
            continue
        if reused["status"] in {"review", "error", "questions"}:
            break
        time.sleep(0.2)
    assert reused["status"] == "review", reused
    ENGINE.approve_review({field["label"]: field["value"] for field in reused["review"]["fields"]})
    deadline = time.time() + 40
    while time.time() < deadline:
        reused = ENGINE.snapshot()
        if reused["status"] in {"applied", "error"}:
            break
        time.sleep(0.2)
    try:
        ENGINE.stop()
    except Exception:
        pass
    server.should_exit = True
    assert reused["status"] == "applied", reused


def test_offsite_apply_clicks_continue_and_opens_company_form(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "linkedin_url": "https://www.linkedin.com/in/casey-applicant",
            "work_authorization": "Authorized to work in the United States",
            "salary_expectation": "160000",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started

    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-offsite",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/offsite-job",
            "jd_snapshot": "Senior Cloud Engineer AWS Kubernetes",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )

    ENGINE.start(
        job_id="apply-offsite",
        apply_url=f"http://127.0.0.1:{port}/offsite-job",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )

    asked = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "questions":
            asked = True
            break
        if state["status"] in {"review", "applied", "error"}:
            break
        time.sleep(0.2)
    if asked:
        answer_open_questions("I have led AWS and Kubernetes platforms and can support this cloud role.")

    reviewed = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "review":
            reviewed = True
            break
        if state["status"] in {"applied", "error"}:
            break
        time.sleep(0.2)
    assert reviewed, ENGINE.snapshot()
    review = ENGINE.snapshot()["review"]
    labels = [field["label"].lower() for field in review.get("fields") or []]
    assert any("full name" in label or "name" in label for label in labels), review
    assert not any("language" in label for label in labels), review

    current_url = ENGINE.run_on_page(lambda page: page.url)
    assert "/company-apply" in current_url, current_url

    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/state") as resp:
        mock_state = json_load(resp.read())
    assert mock_state["continue_clicked"] is True, mock_state
    assert mock_state["company_opened"] is True, mock_state
    assert mock_state["last_upload"] == ""
    assert ENGINE.snapshot()["status"] == "review"

    try:
        ENGINE.stop()
    except Exception:
        pass
    server.should_exit = True
    job = get_job("apply-offsite")
    assert job["status"] == "resume_approved"


def test_offsite_apply_ignores_similar_job_cards(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "linkedin_url": "https://www.linkedin.com/in/casey-applicant",
            "work_authorization": "Authorized to work in the United States",
            "salary_expectation": "160000",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started

    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-similar",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/offsite-similar-job",
            "jd_snapshot": "Senior Cloud Engineer AWS Kubernetes",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )

    ENGINE.start(
        job_id="apply-similar",
        apply_url=f"http://127.0.0.1:{port}/offsite-similar-job",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )

    asked = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "questions":
            asked = True
            break
        if state["status"] in {"review", "applied", "error"}:
            break
        time.sleep(0.2)
    if asked:
        answer_open_questions("I have led AWS and Kubernetes platforms and can support this cloud role.")

    reviewed = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "review":
            reviewed = True
            break
        if state["status"] in {"applied", "error"}:
            break
        time.sleep(0.2)
    assert reviewed, ENGINE.snapshot()

    current_url = ENGINE.run_on_page(lambda page: page.url)
    assert "/company-apply" in current_url, current_url

    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/state") as resp:
        mock_state = json_load(resp.read())
    assert mock_state["similar_job_opened"] is False, mock_state
    assert mock_state["continue_clicked"] is True, mock_state
    assert mock_state["company_opened"] is True, mock_state
    assert ENGINE.snapshot()["status"] == "review"

    try:
        ENGINE.stop()
    except Exception:
        pass
    server.should_exit = True
    job = get_job("apply-similar")
    assert job["status"] == "resume_approved"


def test_easy_apply_reads_contact_step_asks_model_and_stops_at_review(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_config({"ai_provider": "mock"})
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "linkedin_url": "https://www.linkedin.com/in/casey-applicant",
            "location": "United States",
            "work_authorization": "Authorized to work in the United States",
            "requires_sponsorship": False,
            "willing_to_relocate": True,
            "salary_expectation": "160000",
            "years_of_experience": "6",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started

    resume_copy = tmp_path / "Lohith_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-easy",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/easy-apply-job",
            "jd_snapshot": "Senior Cloud Engineer AWS Kubernetes",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )

    ENGINE.start(
        job_id="apply-easy",
        apply_url=f"http://127.0.0.1:{port}/easy-apply-job",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )

    asked = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "questions":
            asked = True
            break
        if state["status"] in {"review", "applied", "error"}:
            break
        time.sleep(0.2)
    assert asked, ENGINE.snapshot()
    questions = ENGINE.snapshot()["questions"]
    joined = " ".join(questions).lower()
    assert "6+ years" in joined, questions
    assert "production incident" in joined, questions
    assert "u.s. citizen" in joined, questions
    assert "top choice" not in joined, questions
    ENGINE.submit_answers(
        {
            question: (
                "Yes"
                if "6+ years" in question.lower() or "authorized to work" in question.lower()
                else "No"
                if "u.s. citizen" in question.lower()
                else "0"
                if "production incident" in question.lower()
                else "I have led AWS and Kubernetes platforms and can support this cloud role."
            )
            for question in questions
        }
    )
    remembered = load_answers()
    assert any("6+ years" in key for key in remembered), remembered

    reviewed = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "review":
            reviewed = True
            break
        if state["status"] in {"applied", "error"}:
            break
        time.sleep(0.2)
    assert reviewed, ENGINE.snapshot()
    review = ENGINE.snapshot()["review"]
    labels = " ".join(field["label"].lower() for field in review.get("fields") or [])
    assert "email" in labels or "phone" in labels or review.get("fields") is not None

    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/state") as resp:
        mock_state = json_load(resp.read())
    assert mock_state["easy_apply_opened"] is True, mock_state
    assert mock_state["easy_apply_submitted"] is False, mock_state
    assert mock_state["last_fields"]["citizen"] == "No", mock_state["last_fields"]
    assert mock_state["last_upload"] == resume_copy.name, mock_state
    assert mock_state["selected_resume"] == resume_copy.name, mock_state
    assert ENGINE.snapshot()["status"] == "review"
    job = get_job("apply-easy")
    assert job["status"] == "resume_approved"

    try:
        ENGINE.stop()
    except Exception:
        pass
    server.should_exit = True
    save_config({"ai_provider": "paste"})
    job = get_job("apply-easy")
    assert job["status"] == "resume_approved"


def test_required_yesno_questions_block_review_until_answered(fixture_resume, tmp_path):
    init_db()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    save_profile(
        {
            "full_name": "Casey Applicant",
            "email": "casey.applicant@apply.test",
            "phone": "+1 (415) 014-8821",
            "linkedin_url": "https://www.linkedin.com/in/casey-applicant",
            "work_authorization": "Authorized to work in the United States",
            "requires_sponsorship": False,
            "salary_expectation": "160000",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started

    resume_copy = tmp_path / "Casey_resume_Mock_Senior_Cloud_Engineer.docx"
    resume_copy.write_bytes(Path(fixture_resume).read_bytes())
    upsert_job(
        {
            "job_id": "apply-yesno",
            "company": "Mock",
            "role": "Senior Cloud Engineer",
            "url": f"http://127.0.0.1:{port}/company-apply",
            "jd_snapshot": "Senior Cloud Engineer AWS Kubernetes",
            "status": "resume_approved",
            "saved_resume_path": str(resume_copy),
        }
    )
    ENGINE.start(
        job_id="apply-yesno",
        apply_url=f"http://127.0.0.1:{port}/company-apply",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )

    asked = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "questions":
            asked = True
            break
        if state["status"] in {"review", "applied", "error"}:
            break
        time.sleep(0.2)
    try:
        assert asked, ENGINE.snapshot()
        snapshot = ENGINE.snapshot()
        assert snapshot["status"] == "questions", snapshot
        joined = " ".join(snapshot["questions"]).lower()
        assert "4x a week" in joined, snapshot["questions"]
        details = {item["question"]: item for item in snapshot.get("question_fields") or []}
        for question in snapshot["questions"]:
            if "why are you a fit" in question.lower():
                continue
            assert details[question]["options"] == ["Yes", "No"], details[question]
        try:
            ENGINE.approve_review({})
            raise AssertionError("approval should stay blocked while required questions are empty")
        except RuntimeError as exc:
            assert "review" in str(exc).lower() or "required" in str(exc).lower()
        answer_open_questions("I have led AWS and Kubernetes platforms and can support this cloud role.")
        reviewed = False
        deadline = time.time() + 70
        while time.time() < deadline:
            state = ENGINE.snapshot()
            if state["status"] == "review":
                reviewed = True
                break
            if state["status"] in {"applied", "error"}:
                break
            time.sleep(0.2)
        assert reviewed, ENGINE.snapshot()
        review_fields = {
            field["label"]: field["value"]
            for field in (ENGINE.snapshot().get("review") or {}).get("fields") or []
        }
        assert review_fields.get("Are you able to work from the New York HQ 4x a week (Mon-Thurs)?") == "Yes"
        assert review_fields.get("Are you authorized to work in the United States for any employer?") == "Yes"
        assert review_fields.get("Will you now or in the future require visa sponsorship?") == "No"
        accepted = ENGINE.run_on_page(
            lambda page: page.evaluate(
                """() => [...document.querySelectorAll('.ashby-application-form-input-yesno')].map((group) => {
                  const pressed = [...group.querySelectorAll('button')].find((btn) => btn.getAttribute('aria-pressed') === 'true');
                  return pressed ? pressed.innerText.trim() : '';
                })"""
            )
        )
        assert accepted == ["Yes", "Yes", "No"], accepted
        assert ENGINE.snapshot()["status"] == "review"
    finally:
        try:
            ENGINE.stop()
        except Exception:
            pass
        server.should_exit = True

    from backend.apply.answers import remember_answers

    remember_answers(
        {
            "Are you able to work from the New York HQ 4x a week (Mon-Thurs)?": "Yes",
            "Are you authorized to work in the United States for any employer?": "Yes",
            "Will you now or in the future require visa sponsorship?": "No",
            "Why are you a fit for this cloud role?": "I have led AWS and Kubernetes platforms and can support this cloud role.",
        }
    )
    port = _free_port()
    app = create_mock_ats()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    ENGINE.start(
        job_id="apply-yesno",
        apply_url=f"http://127.0.0.1:{port}/company-apply",
        resume_path=str(resume_copy),
        jd_text="Senior Cloud Engineer AWS Kubernetes",
        headless=True,
    )
    reviewed = False
    deadline = time.time() + 70
    while time.time() < deadline:
        state = ENGINE.snapshot()
        if state["status"] == "review":
            reviewed = True
            break
        if state["status"] in {"questions", "applied", "error"}:
            break
        time.sleep(0.2)
    try:
        assert reviewed, ENGINE.snapshot()
        accepted = ENGINE.run_on_page(
            lambda page: page.evaluate(
                """() => [...document.querySelectorAll('.ashby-application-form-input-yesno')].map((group) => {
                  const pressed = [...group.querySelectorAll('button')].find((btn) => btn.getAttribute('aria-pressed') === 'true');
                  return pressed ? pressed.innerText.trim() : '';
                })"""
            )
        )
        assert accepted == ["Yes", "Yes", "No"], accepted
    finally:
        try:
            ENGINE.stop()
        except Exception:
            pass
        server.should_exit = True


def test_jazzhr_defaults_are_not_treated_as_answers():
    from playwright.sync_api import sync_playwright
    from backend.apply.easy_apply import choose_option, years_option

    html = """
    <html><body>
      <form id="apply-form" action="/apply">
        <div class="resumator-field-wrapper" id="resumator-q1">
          <div class="resumator-label">What is your work authorization status?*</div>
          <div class="resumator-input">
            <select id="auth" name="auth">
              <option value="resumator_no_selection" selected>-- No answer --</option>
              <option value="US Citizen">US Citizen</option>
              <option value="Need Sponsorship">Need Sponsorship</option>
            </select>
          </div>
        </div>
        <div class="resumator-field-wrapper">
          <div class="resumator-label">Gender</div>
          <div class="resumator-input">
            <select id="gender" name="resumator-eeo_gender-value">
              <option value="0" selected>Decline to answer</option>
              <option value="1">Female</option>
              <option value="2">Male</option>
            </select>
          </div>
        </div>
        <div class="resumator-field-wrapper" id="resumator-eeo-new-veteran">
          <div class="resumator-label">Veteran status</div>
          <div class="resumator-input" id="resumator-eeo-new-veteran-field">
            <input type="radio" name="resumator-eeoc_veteran-value" id="vet1" value="1" /> I IDENTIFY AS A PROTECTED VETERAN<br>
            <input type="radio" name="resumator-eeoc_veteran-value" id="vet2" value="2" /> I AM NOT A PROTECTED VETERAN<br>
            <input type="radio" name="resumator-eeoc_veteran-value" id="vet0" value="0" /> I DON'T WISH TO ANSWER
          </div>
        </div>
      </form>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
        auth = fields["What is your work authorization status?"]
        gender = fields["Gender"]
        veteran = fields["Veteran status"]
        assert not ENGINE._easy_apply_field_answered(auth), auth
        assert gender.get("value") == "Decline to answer", gender
        assert not ENGINE._easy_apply_field_answered(gender), gender
        assert "I AM NOT A PROTECTED VETERAN" in (veteran.get("options") or []), veteran
        assert "1" not in (veteran.get("options") or []), veteran
        assert not ENGINE._easy_apply_field_answered(veteran), veteran
        browser.close()
    assert years_option("6", ["0-2 years", "3-5 years", "5+ years"]) == "5+ years"
    assert choose_option("6", ["-- No answer --", "0-2 years", "3-5 years", "5+ years"]) == "5+ years"


def test_jazzhr_saved_veteran_and_disability_answers_are_selected():
    from playwright.sync_api import sync_playwright

    html = """
    <html><body>
      <form id="apply-form" action="/apply">
        <div class="resumator-field-wrapper" id="resumator-eeo-new-veteran">
          <div class="resumator-label">Veteran status</div>
          <div class="resumator-input">
            <input type="radio" name="resumator-eeoc_veteran-value" id="vet1" value="1" /> I IDENTIFY AS ONE OR MORE OF THE CLASSIFICATIONS OF PROTECTED VETERAN LISTED ABOVE<br>
            <input type="radio" name="resumator-eeoc_veteran-value" id="vet2" value="2" /> I AM NOT A PROTECTED VETERAN<br>
            <input type="radio" name="resumator-eeoc_veteran-value" id="vet0" value="0" /> I DON'T WISH TO ANSWER
          </div>
        </div>
        <div class="resumator-field-wrapper">
          <div class="resumator-label">Voluntary Self-Identification of Disability</div>
          <div class="resumator-input">
            <input type="radio" name="resumator-eeoc_disability-value" id="dis1" value="1" /> YES, I HAVE A DISABILITY, OR HAVE HAD ONE IN THE PAST<br>
            <input type="radio" name="resumator-eeoc_disability-value" id="dis2" value="2" /> NO, I DO NOT HAVE A DISABILITY AND HAVE NOT HAD ONE IN THE PAST<br>
            <input type="radio" name="resumator-eeoc_disability-value" id="dis0" value="0" /> I DO NOT WANT TO ANSWER
          </div>
        </div>
      </form>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
        veteran = fields["Veteran status"]
        disability = fields["Voluntary Self-Identification of Disability"]
        assert "I AM NOT A PROTECTED VETERAN" in (veteran.get("options") or [])
        assert "NO, I DO NOT HAVE A DISABILITY AND HAVE NOT HAD ONE IN THE PAST" in (disability.get("options") or [])
        assert ENGINE._fill_easy_apply_field(page, veteran, "I AM NOT A PROTECTED VETERAN")
        assert ENGINE._fill_easy_apply_field(page, disability, "NO, I DO NOT HAVE A DISABILITY AND HAVE NOT HAD ONE IN THE PAST")
        assert page.locator("#vet2").is_checked()
        assert page.locator("#dis2").is_checked()
        assert not page.locator("#vet1").is_checked()
        assert not page.locator("#dis1").is_checked()
        browser.close()


def test_jazzhr_name_and_location_fields_are_not_copied_blindly():
    from playwright.sync_api import sync_playwright
    from backend.apply.easy_apply import profile_value_for_field, split_person_name
    from backend.profile_contact import contact_from_resume

    resume = str(Path(__file__).resolve().parent.parent / "fixtures" / "sample_resume.docx")
    contact = contact_from_resume(resume)
    first, last = split_person_name(contact["full_name"])
    profile = {
        "full_name": contact["full_name"],
        "email": contact["email"],
        "phone": contact["phone"],
        "location": "United States",
        "_resume_contact_fields": ["full_name", "email", "phone"],
    }
    assert profile_value_for_field("First name resumator-firstname-value", profile) == first
    assert profile_value_for_field("Last name resumator-lastname-value", profile) == last
    assert profile_value_for_field("First name resumator-firstname-value", profile) != contact["full_name"]
    assert profile_value_for_field("City", profile) == ""
    assert profile_value_for_field("Address", profile) == ""
    assert profile_value_for_field("State", profile) == ""
    assert profile_value_for_field("Postal", profile) == ""

    html = """
    <html><body>
      <form id="apply-form" action="/apply">
        <div class="resumator-field-wrapper">
          <div class="resumator-label">First name*</div>
          <input name="resumator-firstname-value" id="resumator-firstname-value" />
        </div>
        <div class="resumator-field-wrapper">
          <div class="resumator-label">Last name*</div>
          <input name="resumator-lastname-value" id="resumator-lastname-value" />
        </div>
        <div class="resumator-field-wrapper" id="resumator-address">
          <div class="resumator-label">Location *</div>
          <input name="resumator-address-value" id="resumator-address-value" placeholder="Address" />
          <input name="resumator-city-value" id="resumator-city-value" placeholder="City" />
          <input name="resumator-state-value" id="resumator-state-value" placeholder="State" />
          <input name="resumator-postal-value" id="resumator-postal-value" placeholder="Postal" />
        </div>
        <div class="resumator-field-wrapper">
          <div class="resumator-label">What is your work authorization status?*</div>
          <select name="auth">
            <option value="resumator_no_selection" selected>-- No answer --</option>
            <option>US Citizen</option>
            <option>Need Sponsorship</option>
          </select>
        </div>
        <div class="resumator-field-wrapper">
          <div class="resumator-label">Are you open for hybrid role in-office / remote from Fremont, CA?*</div>
          <select name="hybrid">
            <option value="resumator_no_selection" selected>-- No answer --</option>
            <option>Yes</option>
            <option>No</option>
          </select>
        </div>
      </form>
    </body></html>
    """
    previous = ENGINE._resume_path
    ENGINE._resume_path = resume
    save_config({"ai_provider": "mock"})
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert set(fields) >= {"First name", "Last name", "Address", "City", "State", "Postal"}
            ENGINE._fill_profile(page)
            assert page.input_value("#resumator-firstname-value") == first
            assert page.input_value("#resumator-lastname-value") == last
            assert page.input_value("#resumator-address-value") == ""
            assert page.input_value("#resumator-city-value") == ""
            assert page.input_value("#resumator-state-value") == ""
            assert page.input_value("#resumator-postal-value") == ""
            pending = ENGINE._unanswered_easy_apply_fields(page)
            labels = {str(field.get("label") or "") for field in pending}
            assert {"Address", "City", "State", "Postal", "What is your work authorization status?", "Are you open for hybrid role in-office / remote from Fremont, CA?"} <= labels
            held = ENGINE._fill_pending_with_model(page, pending)
            held_labels = {str(field.get("label") or "") for field in held}
            assert "What is your work authorization status?" in held_labels
            assert "Are you open for hybrid role in-office / remote from Fremont, CA?" in held_labels
            assert page.locator("select[name='hybrid']").input_value() == "resumator_no_selection"
            assert page.locator("select[name='auth']").input_value() == "resumator_no_selection"
            browser.close()
    finally:
        ENGINE._resume_path = previous


def test_date_and_choice_questions_keep_the_portal_format():
    from playwright.sync_api import sync_playwright
    from backend.apply.easy_apply import format_date_value

    html = """
    <html><body>
      <form id="apply-form" action="/apply">
        <div class="resumator-field-wrapper">
          <div class="resumator-label">Veteran status</div>
          <div class="resumator-input">
            <input type="radio" name="veteran" id="vet1" value="1" /> I IDENTIFY AS A PROTECTED VETERAN<br>
            <input type="radio" name="veteran" id="vet2" value="2" /> I AM NOT A PROTECTED VETERAN<br>
            <input type="radio" name="veteran" id="vet0" value="0" /> I DON'T WISH TO ANSWER
          </div>
        </div>
        <label>Start date <input name="start_date" id="start_date" type="date" /></label>
        <label>Available from <input name="available_from" id="available_from" placeholder="MM/DD/YYYY" /></label>
      </form>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
        veteran = ENGINE._inspect_question_format(fields["Veteran status"])
        native = ENGINE._inspect_question_format(fields["Start date"])
        text_date = ENGINE._inspect_question_format(fields["Available from"])
        assert veteran["options"] == [
            "I IDENTIFY AS A PROTECTED VETERAN",
            "I AM NOT A PROTECTED VETERAN",
            "I DON'T WISH TO ANSWER",
        ]
        assert "Yes" not in veteran["options"]
        assert native["kind"] == "date"
        assert native["format"] == "YYYY-MM-DD"
        assert text_date["kind"] == "date"
        assert text_date["format"] == "MM/DD/YYYY"
        assert format_date_value("2026-12-29", "MM/DD/YYYY") == "12/29/2026"
        assert ENGINE._fill_easy_apply_field(page, fields["Start date"], "12/29/2026")
        assert ENGINE._fill_easy_apply_field(page, fields["Available from"], "2026-12-29")
        assert page.input_value("#start_date") == "2026-12-29"
        assert page.input_value("#available_from") == "12/29/2026"
        browser.close()


def test_page_decision_and_field_verify_use_saved_answers():
    from playwright.sync_api import sync_playwright
    from backend.settings_store import save_config, save_profile

    from backend.profile_contact import contact_from_resume
    from backend.apply.easy_apply import split_person_name

    save_config({"ai_provider": "mock"})
    save_profile({"full_name": "Casey Applicant", "email": "casey.applicant@apply.test", "location": "United States"})
    resume = str(Path(__file__).resolve().parent.parent / "fixtures" / "sample_resume.docx")
    full_name = contact_from_resume(resume)["full_name"]
    first, last = split_person_name(full_name)
    html = """
    <html><body>
      <a href="/jobs">Back to Jobs</a>
      <h1>Sr Platform Engineer</h1>
      <a href="#" onclick="document.getElementById('apply-form').hidden=false; return false;">Apply Now</a>
      <form id="apply-form" action="/apply/jobs/details/example" hidden>
        <label>First name <input name="first" id="first" /></label>
        <label>Last name <input name="last" id="last" /></label>
        <label>Email <input name="email" id="email" type="email" /></label>
        <label>City <input name="city" id="city" /></label>
      </form>
    </body></html>
    """
    previous_job = ENGINE.state.job_id
    previous_resume = ENGINE._resume_path
    ENGINE.state.job_id = "page-decision-loop"
    ENGINE._resume_path = str(Path(__file__).resolve().parent.parent / "fixtures" / "sample_resume.docx")
    ENGINE._stop_event.clear()
    stored = answers_path()
    if stored.exists():
        stored.unlink()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            decision = ENGINE._ask_model_for_page(page, "Open the application form. Do not submit.")
            assert decision["action"] == "click"
            assert decision["target"] == "Apply Now"
            assert ENGINE._perform_page_decision(page, decision)
            assert page.locator("#email").is_visible()
            page.fill("#first", full_name)
            page.fill("#last", full_name)
            page.fill("#city", "United States")
            verified = ENGINE._ask_model_to_verify(page)
            by_label = {item["label"]: item for item in verified.get("fields") or []}
            assert by_label["First name"]["ok"] is False
            assert by_label["Last name"]["ok"] is False
            assert by_label["City"]["ok"] is False
            ENGINE._verify_filled_fields(page)
            assert page.input_value("#first") == first
            assert page.input_value("#last") == last
            assert page.input_value("#city") == ""
            browser.close()
    finally:
        ENGINE.state.job_id = previous_job
        ENGINE._resume_path = previous_resume
        ENGINE._stop_event.clear()
        ENGINE._answers = {}


def test_date_word_in_label_does_not_turn_choices_or_prose_into_dates():
    assert not is_date_control(label="Can you start on the date we requested?", kind="select")
    assert not is_date_control(label="Describe your start date and notice", kind="textarea")
    assert is_date_control(label="Earliest start date", kind="text")
    assert is_date_control(input_type="date")


def test_workday_widgets_are_read_filled_and_navigated():
    from playwright.sync_api import sync_playwright
    from backend.apply import workday

    html = """
    <html><body>
      <div data-automation-id="applyFlowPage">
        <div data-automation-id="progressBarActiveStep">Current Step 1 of 2 My Information</div>
        <div data-automation-id="formField-legalNameSection_firstName">
          <label>First Name*</label>
          <input name="legalNameSection_firstName" />
        </div>
        <div data-automation-id="formField-country">
          <label>Country*</label>
          <button type="button" aria-haspopup="listbox" id="country-btn">Select One</button>
          <ul role="listbox" id="country-list" hidden>
            <li role="option">United States of America</li>
            <li role="option">Canada</li>
          </ul>
        </div>
        <div data-automation-id="formField-source">
          <label>How Did You Hear About Us?</label>
          <div data-automation-id="multiSelectContainer">
            <input data-automation-id="searchBox" />
            <div data-automation-id="promptOption" hidden>LinkedIn</div>
          </div>
        </div>
        <div data-automation-id="formField-startDate">
          <label>Available Start Date</label>
          <div data-automation-id="dateInputWrapper">
            <input data-automation-id="dateSectionMonth-input" />
            <input data-automation-id="dateSectionDay-input" />
            <input data-automation-id="dateSectionYear-input" />
          </div>
        </div>
        <button type="button" data-automation-id="pageFooterNextButton" id="next-btn">Save and Continue</button>
      </div>
      <script>
        const countryBtn = document.getElementById('country-btn');
        const countryList = document.getElementById('country-list');
        countryBtn.addEventListener('click', () => {
          countryList.hidden = !countryList.hidden;
        });
        countryList.querySelectorAll('[role=option]').forEach((opt) => {
          opt.addEventListener('click', () => {
            countryBtn.textContent = opt.textContent;
            countryList.hidden = true;
          });
        });
        const multi = document.querySelector('[data-automation-id="multiSelectContainer"]');
        const search = multi.querySelector('[data-automation-id="searchBox"]');
        const prompt = multi.querySelector('[data-automation-id="promptOption"]');
        const showPrompt = () => { prompt.hidden = false; };
        search.addEventListener('input', showPrompt);
        search.addEventListener('keydown', (event) => { if (event.key === 'Enter') showPrompt(); });
        prompt.addEventListener('click', () => {
          if (![...multi.querySelectorAll('[data-automation-id="selectedItem"]')].some((chip) => chip.textContent === 'LinkedIn')) {
            const chip = document.createElement('div');
            chip.setAttribute('data-automation-id', 'selectedItem');
            chip.textContent = 'LinkedIn';
            multi.appendChild(chip);
          }
          prompt.hidden = true;
          search.value = '';
        });
        document.getElementById('next-btn').addEventListener('click', () => {
          document.querySelector('[data-automation-id="progressBarActiveStep"]').textContent = 'Current Step 2 of 2 Review';
          document.getElementById('next-btn').textContent = 'Submit';
        });
      </script>
    </body></html>
    """
    previous_resume = ENGINE._resume_path
    ENGINE._resume_path = str(Path(__file__).resolve().parent.parent / "fixtures" / "sample_resume.docx")
    ENGINE._wd_options = {}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            workday_only = workday.read_fields(page)
            assert len(workday_only) == 3
            fields = ENGINE._read_easy_apply_fields(page)
            assert len(fields) == 4
            by_label = {str(field.get("label") or ""): field for field in fields}
            assert by_label["First Name"]["required"] is True
            assert by_label["First Name"]["kind"] == "text"
            assert by_label["Country"]["required"] is True
            assert by_label["Country"]["kind"] == "select"
            assert by_label["Country"]["options"] == ["United States of America", "Canada"]
            assert by_label["How Did You Hear About Us?"]["kind"] == "select"
            assert by_label["Available Start Date"]["kind"] == "date"
            assert by_label["Available Start Date"]["format"] == "MM/DD/YYYY"
            assert ENGINE._fill_easy_apply_field(page, by_label["First Name"], "Casey")
            fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert ENGINE._fill_easy_apply_field(page, fields["Country"], "United States of America")
            assert ENGINE._fill_easy_apply_field(page, fields["How Did You Hear About Us?"], "LinkedIn")
            assert ENGINE._fill_easy_apply_field(page, fields["Available Start Date"], "2027-01-05")
            filled = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert filled["First Name"]["value"] == "Casey"
            assert filled["Country"]["value"] == "United States of America"
            assert filled["How Did You Hear About Us?"]["value"] == "LinkedIn"
            assert filled["Available Start Date"]["value"] == "01/05/2027"
            assert workday.step_title(page) == "My Information"
            assert workday.click_next(page) == "Save and Continue"
            assert workday.is_review_step(page) is True
            assert workday.click_next(page) == ""
            ENGINE._read_easy_apply_fields(page)
            ENGINE._read_easy_apply_fields(page)
            keys = page.evaluate("() => [...document.querySelectorAll('[data-wd-key]')].map((el) => el.getAttribute('data-wd-key'))")
            assert len(keys) == len(set(keys))
            browser.close()
    finally:
        ENGINE._resume_path = previous_resume
        ENGINE._wd_options = {}


def test_rejected_format_is_sent_to_the_ai_and_refilled():
    from playwright.sync_api import sync_playwright
    from backend.settings_store import save_config

    save_config({"ai_provider": "mock"})
    html = """
    <html><body>
      <form id="apply-form" action="/apply">
        <div class="field">
          <label for="phone">Mobile phone</label>
          <input id="phone" name="phone" />
          <div role="alert" id="phone-error" hidden>Enter a 10-digit phone number</div>
        </div>
      </form>
      <script>
        const input = document.getElementById('phone');
        const alert = document.getElementById('phone-error');
        const sync = () => {
          const ok = /^\\d{10}$/.test(input.value);
          if (ok) {
            input.removeAttribute('aria-invalid');
            alert.hidden = true;
          } else if (input.value) {
            input.setAttribute('aria-invalid', 'true');
            alert.hidden = false;
          }
        };
        input.addEventListener('input', sync);
        input.addEventListener('change', sync);
      </script>
    </body></html>
    """
    ENGINE._repairing = False
    ENGINE._repair_tries = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
        phone = fields.get("Mobile phone") or next(iter(fields.values()))
        ENGINE._fill_easy_apply_field(page, phone, "+1 (555) 123-4567")
        assert page.input_value("#phone") == "5551234567"
        assert ENGINE._field_error_text(page, phone) == ""
        browser.close()


def test_saved_dropdown_answers_are_selected_and_filled_fields_are_left_alone(monkeypatch):
    from playwright.sync_api import sync_playwright
    from backend.ai.adapter import AIAdapter
    from backend.settings_store import load_config, save_config

    html = """
    <html><body>
      <form id="apply-form">
        <label for="city">City</label>
        <input id="city" name="city" value="Chandler" />
        <label id="race-label">What is your race/ethnicity</label>
        <input id="race" role="combobox" aria-labelledby="race-label" aria-haspopup="listbox" aria-expanded="false" readonly />
        <ul id="race-list" role="listbox" hidden>
          <li role="option">Asian (Not Hispanic or Latino)</li>
          <li role="option">White (Not Hispanic or Latino)</li>
          <li role="option">I choose to not self-identify</li>
        </ul>
        <label id="vet-label">What is your veteran status?</label>
        <input id="vet" role="combobox" aria-labelledby="vet-label" aria-haspopup="listbox" aria-expanded="false" readonly />
        <ul id="vet-list" role="listbox" hidden>
          <li role="option">Armed Forces Service Medal Veteran</li>
          <li role="option">No Military Service</li>
          <li role="option">I choose to not self-identify</li>
        </ul>
      </form>
      <script>
        window.cityWrites = 0;
        document.getElementById('city').addEventListener('input', () => { window.cityWrites += 1; });
        const bind = (inputId, listId) => {
          const input = document.getElementById(inputId);
          const list = document.getElementById(listId);
          input.addEventListener('click', () => {
            list.hidden = false;
            input.setAttribute('aria-expanded', 'true');
          });
          list.querySelectorAll('[role=option]').forEach((option) => {
            option.addEventListener('click', () => {
              input.value = option.textContent.trim();
              list.hidden = true;
              input.setAttribute('aria-expanded', 'false');
            });
          });
        };
        bind('race', 'race-list');
        bind('vet', 'vet-list');
        document.addEventListener('keydown', (event) => {
          if (event.key !== 'Escape') return;
          document.querySelectorAll('[role=listbox]').forEach((list) => { list.hidden = true; });
          document.querySelectorAll('[role=combobox]').forEach((input) => input.setAttribute('aria-expanded', 'false'));
        });
      </script>
    </body></html>
    """
    previous = load_config().get("ai_provider")
    save_config({"ai_provider": "mock"})
    ENGINE._choice_options = {}
    previous_pace = ENGINE._pace
    ENGINE._pace = lambda: None
    asked = []

    def fake_complete(self, prompt):
        asked.append(prompt)
        if "choose_portal_option" in prompt and "Not a veteran" in prompt:
            return json.dumps({"option": "No Military Service", "reason": "The given answer matches No Military Service."})
        if "choose_portal_option" in prompt and "Invent a status" in prompt:
            return json.dumps({"option": "Combat Veteran", "reason": "invented"})
        return json.dumps({"option": "", "reason": "No listed option matches the given answer."})

    monkeypatch.setattr(AIAdapter, "complete", fake_complete)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            city = fields["City"]
            race = fields["What is your race/ethnicity"]
            veteran = fields["What is your veteran status?"]
            assert race.get("kind") == "select"
            assert veteran.get("kind") == "select"
            assert ENGINE._fill_easy_apply_field(page, city, "Chandler")
            assert page.input_value("#city") == "Chandler"
            assert page.evaluate("() => window.cityWrites") == 0
            assert ENGINE._fill_easy_apply_field(page, race, "Asian")
            assert page.input_value("#race") == "Asian (Not Hispanic or Latino)"
            assert ENGINE._fill_easy_apply_field(page, veteran, "Not a veteran")
            assert page.input_value("#vet") == "No Military Service"
            assert any("choose_portal_option" in prompt and "Not a veteran" in prompt for prompt in asked)
            live = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert ENGINE._field_holds_intended_value(live["What is your race/ethnicity"], "Asian")
            assert ENGINE._fill_easy_apply_field(page, live["What is your race/ethnicity"], "Asian")
            assert page.input_value("#race") == "Asian (Not Hispanic or Latino)"
            assert ENGINE._listed_option("Combat Veteran", ["No Military Service", "I choose to not self-identify"]) == ""
            page.evaluate("() => { document.getElementById('vet').value = ''; }")
            ENGINE._choice_options = {}
            fresh = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert not ENGINE._fill_easy_apply_field(page, fresh["What is your veteran status?"], "Invent a status")
            assert page.input_value("#vet") == ""
            browser.close()
    finally:
        save_config({"ai_provider": previous})
        ENGINE._pace = previous_pace
        ENGINE._choice_options = {}


def test_successfactors_state_dropdown_selects_saved_arizona(monkeypatch):
    from playwright.sync_api import sync_playwright
    from backend.ai.adapter import AIAdapter
    from backend.settings_store import load_config, save_config

    html = """
    <html><body>
      <form id="apply-form">
        <label id="country-label">Country</label>
        <input id="country" role="combobox" aria-labelledby="country-label" value="United States" readonly />
        <div class="rcmFormField" id="state-wrap">
          <label id="state-label">State/Province</label>
          <input id="state" class="rcmpaginatedselectinput" role="combobox" aria-labelledby="state-label"
                 aria-owns="state-list" aria-expanded="false" placeholder="Select" readonly />
          <button type="button" class="rcmpaginatedselectbutton" aria-label="State/Province">Open</button>
          <ul id="state-list" role="listbox" hidden></ul>
        </div>
      </form>
      <script>
        const states = ['Alabama', 'Alaska', 'Arizona', 'Arkansas', 'California'];
        const input = document.getElementById('state');
        const list = document.getElementById('state-list');
        const button = document.querySelector('.rcmpaginatedselectbutton');
        const render = (filter) => {
          const wanted = String(filter || '').trim().toLowerCase();
          const rows = states.filter((name) => !wanted || name.toLowerCase().includes(wanted));
          list.innerHTML = rows.map((name) => `<li role="option"><a title="${name}">${name}</a></li>`).join('');
          list.hidden = false;
          input.setAttribute('aria-expanded', 'true');
          list.querySelectorAll('[role=option]').forEach((option) => {
            option.addEventListener('click', () => {
              input.value = option.innerText.trim();
              input.placeholder = '';
              list.hidden = true;
              input.setAttribute('aria-expanded', 'false');
            });
          });
        };
        const open = () => render('');
        input.addEventListener('click', open);
        button.addEventListener('click', open);
        document.addEventListener('keydown', (event) => {
          if (event.key !== 'Escape') return;
          list.hidden = true;
          input.setAttribute('aria-expanded', 'false');
        });
      </script>
    </body></html>
    """
    previous = load_config().get("ai_provider")
    save_config({"ai_provider": "mock"})
    ENGINE._choice_options = {}
    previous_pace = ENGINE._pace
    ENGINE._pace = lambda: None
    asked = []

    def fake_complete(self, prompt):
        asked.append(prompt)
        if "choose_portal_option" in prompt and '"answer": "AZ"' in prompt:
            return json.dumps({"option": "Arizona", "reason": "AZ is the listed Arizona option."})
        if "choose_portal_option" in prompt and "Desert State" in prompt:
            return json.dumps({"option": "Sonora", "reason": "invented"})
        return json.dumps({"option": "", "reason": "No listed option matches the given answer."})

    monkeypatch.setattr(AIAdapter, "complete", fake_complete)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            state = fields["State/Province"]
            assert state.get("kind") == "select"
            assert not state.get("options")
            assert ENGINE._fill_easy_apply_field(page, state, "Arizona")
            assert page.input_value("#state") == "Arizona"
            live = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert ENGINE._field_holds_intended_value(live["State/Province"], "Arizona")
            page.evaluate("() => { window.stateOpens = 0; document.getElementById('state').addEventListener('click', () => { window.stateOpens += 1; }); }")
            assert ENGINE._fill_easy_apply_field(page, live["State/Province"], "Arizona")
            assert page.input_value("#state") == "Arizona"
            assert page.evaluate("() => window.stateOpens") == 0
            page.evaluate("() => { const input = document.getElementById('state'); input.value = ''; input.placeholder = 'Select'; }")
            ENGINE._choice_options = {}
            fresh = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert ENGINE._fill_easy_apply_field(page, fresh["State/Province"], "AZ")
            assert page.input_value("#state") == "Arizona"
            assert any("choose_portal_option" in prompt and "AZ" in prompt for prompt in asked)
            page.evaluate("() => { const input = document.getElementById('state'); input.value = ''; input.placeholder = 'Select'; }")
            ENGINE._choice_options = {}
            again = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert not ENGINE._fill_easy_apply_field(page, again["State/Province"], "Desert State")
            assert page.input_value("#state") == ""
            browser.close()
    finally:
        save_config({"ai_provider": previous})
        ENGINE._pace = previous_pace
        ENGINE._choice_options = {}


def test_nomura_page_keeps_selected_veteran_and_fills_given_salary_notice(monkeypatch):
    from playwright.sync_api import sync_playwright
    from backend.apply.answers import remember_answers
    from backend.settings_store import load_config, save_config

    html = """
    <html><body>
      <form id="apply-form">
        <div id="host"></div>
        <button type="button" id="next" onclick="document.title='advanced'">Next</button>
      </form>
      <script>
        const root = document.getElementById('host').attachShadow({mode: 'closed'});
        root.innerHTML = `
          <label>Salary expectations*<input aria-label="Salary expectations*" required aria-required="true"></label>
          <label>Notice Period (in weeks)*<input aria-label="Notice Period (in weeks)*" required aria-required="true"></label>
          <label>What is your veteran status?
            <input role="combobox" aria-label="What is your veteran status?" aria-haspopup="listbox"
                   aria-expanded="false" value="No Military Service" readonly>
          </label>`;
      </script>
    </body></html>
    """
    previous = load_config().get("ai_provider")
    save_config({"ai_provider": "mock"})
    previous_pace = ENGINE._pace
    previous_answers = dict(ENGINE._answers)
    previous_status = ENGINE.state.status
    previous_session = ENGINE.state.session_id
    previous_resume = ENGINE._resume_event.is_set()
    previous_stop = ENGINE._stop_event.is_set()
    ENGINE._pace = lambda: None
    ENGINE._answers = {}
    ENGINE._choice_options = {}
    ENGINE.state.status = "questions"
    ENGINE._resume_event.clear()
    ENGINE._stop_event.clear()
    remember_answers({
        "What is your veteran status?": "No Data",
        "veteran status": "Not a veteran",
    })
    monkeypatch.setattr(ENGINE, "_ai_provider", lambda: "mock")
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            monkeypatch.setattr(ENGINE, "run_on_page", lambda fn, timeout=30.0: fn(page))
            fields = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert "Salary expectations" in fields
            assert "Notice Period (in weeks)" in fields
            assert fields["Salary expectations"].get("required")
            assert fields["Notice Period (in weeks)"].get("required")
            veteran = fields["What is your veteran status?"]
            assert veteran.get("value") == "No Military Service"
            assert ENGINE._placeholder_answer("No Data")
            assert not ENGINE._saved_answer_differs(veteran)
            assert ENGINE._field_holds_intended_value(veteran, "Not a veteran")
            pending = [str(field.get("label") or "") for field in ENGINE._unanswered_required_fields(page)]
            assert "What is your veteran status?" not in pending
            assert "Salary expectations" in pending
            assert "Notice Period (in weeks)" in pending
            asked = [str(field.get("label") or "") for field in ENGINE._unanswered_easy_apply_fields(page)]
            assert "What is your veteran status?" not in asked
            advanced, note = ENGINE._next_step(page, "Continue only if required answers are complete.")
            assert not advanced
            assert "Salary expectations" in note or "required" in note.lower()
            assert page.title() != "advanced"
            shown = ENGINE.chat.ask(ENGINE.state.session_id, "Show fields")["reply"]
            assert "Salary expectations" in shown
            assert "Notice Period (in weeks)" in shown
            ENGINE.chat.ask(ENGINE.state.session_id, "salary 200000")
            ENGINE.chat.ask(ENGINE.state.session_id, "and notice period, 2 weeks from the offer date")
            live = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert live["Salary expectations"].get("value") == "200000"
            assert live["Notice Period (in weeks)"].get("value") == "2"
            assert live["What is your veteran status?"].get("value") == "No Military Service"
            ENGINE.chat.ask(ENGINE.state.session_id, "please use a market salary")
            live = {str(field.get("label") or ""): field for field in ENGINE._read_easy_apply_fields(page)}
            assert live["Salary expectations"].get("value") == "200000"
            browser.close()
    finally:
        save_config({"ai_provider": previous})
        ENGINE._pace = previous_pace
        ENGINE._answers = previous_answers
        ENGINE._choice_options = {}
        ENGINE.state.status = previous_status
        ENGINE.state.session_id = previous_session
        if previous_resume:
            ENGINE._resume_event.set()
        else:
            ENGINE._resume_event.clear()
        if previous_stop:
            ENGINE._stop_event.set()
        else:
            ENGINE._stop_event.clear()


def test_review_page_reads_visible_values_and_apply_request_does_not_submit(monkeypatch):
    from playwright.sync_api import sync_playwright
    from backend.apply.steps import final_control
    from backend.settings_store import load_config, save_config

    html = """
    <html><body>
      <h2>2. Profile Information</h2>
      <div>Notice Period (in weeks):</div>
      <div>2.00</div>
      <div>Have you worked in any entity / region of Nomura before (as a Perm or CWR)?</div>
      <div>No</div>
      <h3>DIVERSITY INFORMATION</h3>
      <div>Which gender do you most identify with?</div>
      <div>Male</div>
      <div>What is your race/ethnicity</div>
      <div>Asian (Not Hispanic or Latino)</div>
      <div>What is your veteran status?</div>
      <div>No Military Service</div>
      <h2>4. Additional Information</h2>
      <a href="#">Edit</a>
      <button type="button" id="apply" onclick="document.title='submitted'">Apply</button>
      <button type="button" id="close">Close</button>
    </body></html>
    """
    previous = load_config().get("ai_provider")
    save_config({"ai_provider": "mock"})
    previous_status = ENGINE.state.status
    previous_session = ENGINE.state.session_id
    previous_wall = ENGINE.state.wall
    ENGINE.state.status = "paused"
    ENGINE.state.wall = "wizard"
    ENGINE._resume_event.clear()
    ENGINE._stop_event.clear()
    monkeypatch.setattr(ENGINE, "_ai_provider", lambda: "mock")
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            monkeypatch.setattr(ENGINE, "run_on_page", lambda fn, timeout=30.0: fn(page))
            fields = {str(field.get("label") or ""): str(field.get("value") or "") for field in ENGINE._read_easy_apply_fields(page)}
            assert fields["Notice Period (in weeks)"] == "2.00"
            assert fields["What is your veteran status?"] == "No Military Service"
            assert fields["Which gender do you most identify with?"] == "Male"
            assert fields["What is your race/ethnicity"] == "Asian (Not Hispanic or Latino)"
            assert ENGINE._address_blocker(page) == ""
            assert final_control(page) is not None
            shown = ENGINE.chat.ask(ENGINE.state.session_id, "Show fields")["reply"]
            assert "Notice Period (in weeks) = 2.00" in shown
            assert "What is your veteran status? = No Military Service" in shown
            reply = ENGINE.chat.ask(ENGINE.state.session_id, "it is an apply right click on apply now")["reply"]
            assert "did not click Apply" in reply
            assert "No Military Service" in reply
            assert page.title() != "submitted"
            assert not ENGINE._review_approved
            browser.close()
    finally:
        save_config({"ai_provider": previous})
        ENGINE.state.status = previous_status
        ENGINE.state.session_id = previous_session
        ENGINE.state.wall = previous_wall


def test_chat_apply_fills_known_answers_and_continues_without_submitting(monkeypatch):
    from playwright.sync_api import sync_playwright
    from backend.apply.answers import remember_answers
    from backend.settings_store import load_config, save_config

    html = """
    <html><body>
      <form>
        <label>Salary expectations* <input aria-label="Salary expectations*" required></label>
        <label>Notice Period (in weeks)* <input aria-label="Notice Period (in weeks)*" required></label>
        <button type="button" onclick="document.title='advanced'">Next</button>
        <button type="button" onclick="document.title='submitted'">Submit Application</button>
      </form>
    </body></html>
    """
    previous = load_config().get("ai_provider")
    save_config({"ai_provider": "mock"})
    previous_answers = dict(ENGINE._answers)
    previous_status = ENGINE.state.status
    previous_session = ENGINE.state.session_id
    previous_wall = ENGINE.state.wall
    previous_resume = ENGINE._resume_event.is_set()
    previous_stop = ENGINE._stop_event.is_set()
    ENGINE._answers = {}
    ENGINE.state.status = "paused"
    ENGINE.state.wall = "wizard"
    ENGINE._resume_event.clear()
    ENGINE._stop_event.clear()
    remember_answers({
        "Salary expectations": "160000",
        "Notice Period (in weeks)": "2",
    })
    monkeypatch.setattr(ENGINE, "_ai_provider", lambda: "mock")
    monkeypatch.setattr(ENGINE, "_pace", lambda: None)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            monkeypatch.setattr(ENGINE, "run_on_page", lambda fn, timeout=30.0: fn(page))
            reply = ENGINE.chat.ask(ENGINE.state.session_id, "please apply")["reply"]
            live = {str(field.get("label") or "").strip(" *"): str(field.get("value") or "") for field in ENGINE._read_easy_apply_fields(page)}
            assert live["Salary expectations"] == "160000"
            assert live["Notice Period (in weeks)"] == "2"
            assert "Clicked Next" in reply or page.title() == "advanced"
            assert page.title() != "submitted"
            assert not ENGINE._review_approved
            browser.close()
    finally:
        save_config({"ai_provider": previous})
        ENGINE._answers = previous_answers
        ENGINE.state.status = previous_status
        ENGINE.state.session_id = previous_session
        ENGINE.state.wall = previous_wall
        if previous_resume:
            ENGINE._resume_event.set()
        else:
            ENGINE._resume_event.clear()
        if previous_stop:
            ENGINE._stop_event.set()
        else:
            ENGINE._stop_event.clear()

