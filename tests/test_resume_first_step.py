"""Applications that open on a resume drop zone, with no form until it is uploaded."""
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from backend.apply import resume_gate
from backend.apply.chat import wants_proceed, wants_upload
from backend.apply.engine import ENGINE, ApplyEngine
from backend.db import init_db, upsert_job
from backend.main import app as studio
from backend.settings_store import save_config, save_profile

# The drop zone markup is copied from a live Ladders application (hidden input, no <form>).
DROP_ZONE = """
<h1>Welcome from LinkedIn, continue applying to Sr DevOps Engineer (Remote):</h1>
<ul><li>Resume</li><li>Contact Information</li><li>Eligibility</li></ul>
<main id="step"><div class="box"><p>Drag and drop your <b>.docx or .pdf resume</b> here, or</p>
<button onclick="this.nextElementSibling.click()">Browse Files</button>
<input type="file" accept=".pdf, .docx" style="display:none" onchange="sent(this)"></div>
<div><input id="terms" type="checkbox" CHECKED style="opacity:0;position:absolute">
<label for="terms">By uploading your resume, you agree to join Ladders and accept our Terms of Use</label></div>
<p class="error" id="error"></p></main>
<script>
const step = document.getElementById('step');
async function sent(input) {
  const ok = await fetch('/upload?name=' + encodeURIComponent(input.files[0].name)
    + '&terms=' + document.getElementById('terms').checked, {method: 'POST'}).then(r => r.json());
  if (!ok.accepted) { input.value = ''; document.getElementById('error').textContent = 'Upload failed. Please try again.'; return; }
  step.innerHTML = '<p>Reading your file</p>';
  setTimeout(() => step.innerHTML = `<h2>Contact Information</h2>
    <label>First name* <input name="first_name" required></label>
    <label>Email* <input name="email" type="email" required></label>
    <button type="button">Back</button><button type="button" onclick="eligibility()"><span>Save &amp; Go to Next Section</span> <svg width=20 height=20></svg></button>`, 1500);
}
function eligibility() {
  if (![...step.querySelectorAll('input')].every(e => e.value)) return;
  step.innerHTML = `<h2>Eligibility</h2><fieldset><legend>Are you authorized to work in the US?*</legend>
    <label><input type="radio" name="auth" value="Yes" required>Yes</label>
    <label><input type="radio" name="auth" value="No" required>No</label></fieldset>
    <button type="button" onclick="done()">Submit application</button>`;
}
function done() { fetch('/submit', {method: 'POST'}).then(() => step.innerHTML = '<h2>Application submitted</h2>'); }
</script>
"""


@pytest.fixture
def site():
    api = FastAPI()
    api.state.uploads, api.state.submitted, api.state.reject, api.state.open = [], 0, 0, True

    @api.get("/ladders", response_class=HTMLResponse)
    def ladders(terms: str = "on"):
        if not api.state.open:
            return "<h1>Welcome</h1><p id=blank>One moment</p>"
        return DROP_ZONE.replace("CHECKED", "checked" if terms == "on" else "")

    @api.post("/upload")
    def upload(name: str, terms: str):
        if api.state.reject:
            api.state.reject -= 1
            return {"accepted": False}
        api.state.uploads.append((name, terms))
        return {"accepted": True}

    @api.post("/submit")
    def submit(request: Request):
        api.state.submitted += 1
        return {}

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(api, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    api.state.url = f"http://127.0.0.1:{port}/ladders"
    yield api.state
    ENGINE.stop()
    server.should_exit = True


@pytest.fixture
def run(site, fixture_resume, tmp_path, monkeypatch):
    init_db()
    save_profile({"full_name": "Casey Applicant", "email": "casey@apply.test", "phone": "+1 415 014 8821"})
    monkeypatch.setattr(ApplyEngine, "_pace", lambda self, **_: None)
    resume = tmp_path / "Casey_resume.docx"
    resume.write_bytes(fixture_resume.read_bytes())
    client = TestClient(studio)

    class Run:
        def start(self, url=""):
            upsert_job({"job_id": "resume-first", "company": "Ladders", "role": "DevOps", "url": url or site.url,
                        "jd_snapshot": "DevOps", "status": "resume_approved", "saved_resume_path": str(resume)})
            response = client.post("/api/jobs/resume-first/apply", json={"headless": True})
            assert response.status_code == 200, response.text

        def wait(self, *statuses, timeout=40):
            deadline = time.time() + timeout
            while time.time() < deadline:
                state = client.get("/api/apply/status").json()
                if state["status"] in statuses:
                    return state
                time.sleep(0.1)
            raise AssertionError(client.get("/api/apply/status").json())

        def say(self, message):
            session = client.get("/api/apply/status").json()["session_id"]
            response = client.post("/api/apply/chat", json={"session_id": session, "message": message})
            assert response.status_code == 200, response.text
            return response.json()["reply"]

        def finish(self):
            """Answer anything the profile does not know, then approve like the user would."""
            state = self.wait("questions", "review", "error", "paused")
            if state["status"] == "questions":
                body = {"question_id": state["question_id"], "answers": {q: "Yes" for q in state["questions"]}}
                assert client.post("/api/apply/answers", json=body).status_code == 200
                state = self.wait("review", "error", "paused")
            assert state["status"] == "review", state
            assert site.submitted == 0
            assert client.post("/api/apply/approve", json={"fields": {}}).status_code == 200
            assert self.wait("applied", "error")["status"] == "applied"
            assert site.submitted == 1

    return Run()


def test_drop_zone_is_uploaded_and_application_reaches_submission(run, site):
    run.start()
    run.finish()
    assert site.uploads == [("Casey_resume.docx", "true")]
    messages = " ".join(event["message"] for event in ENGINE.snapshot()["events"])
    # The user is told what the upload agrees to.
    assert "agree to join Ladders" in messages


@pytest.mark.parametrize("message", [
    "you don't need sighin here they are asking to upload resume, upload that here",
    "there is no form, you can upload the resume here.",
    "proceed instead of getting blocked",
])
def test_unknown_page_pauses_and_chat_moves_it_forward(run, site, monkeypatch, message):
    monkeypatch.setattr(ApplyEngine, "_follow_model_actions", lambda self, page, goal: page)
    site.open = False
    run.start()
    state = run.wait("paused", "error")
    assert state["status"] == "paused" and state["wall"] == "wizard"
    assert "upload my resume" in run.say("Show fields")
    site.open = True
    ENGINE.run_on_page(lambda page: page.reload())
    assert "upload my resume" in run.say("Show fields")
    run.say(message)
    run.finish()
    assert len(site.uploads) == 1


def test_rejected_upload_can_be_retried_from_chat(run, site):
    site.reject = 1
    run.start()
    state = run.wait("paused", "error")
    assert "Upload failed" in state["message"]
    assert "Uploaded Casey_resume.docx" in run.say("upload my resume again")
    run.finish()
    assert len(site.uploads) == 1


@pytest.mark.parametrize("provider", ["paste", "mock"])
def test_unticked_agreement_is_left_to_the_user(run, site, provider):
    save_config({"ai_provider": provider})
    run.start(site.url + "?terms=off")
    state = run.wait("paused", "error")
    assert "not ticked" in state["message"]
    assert site.uploads == []
    ENGINE.run_on_page(lambda page: page.locator("label").click())
    run.say("continue")
    run.finish()
    assert site.uploads == [("Casey_resume.docx", "true")]


def test_failed_application_restarts_from_chat(run, site):
    run.start("http://127.0.0.1:9/closed")
    failed = run.wait("error")
    assert "try again" in run.say("Show fields")
    ENGINE._start_args["apply_url"] = site.url
    assert "again" in run.say("there is no form, you can upload the resume here.")
    run.finish()
    assert ENGINE.snapshot()["session_id"] == failed["session_id"]


def test_restart_refuses_after_a_submission_attempt():
    engine = ApplyEngine()
    engine.state.status = "error"
    engine._start_args = {"job_id": "x"}
    engine._submit_attempted = True
    with pytest.raises(ValueError, match="already have been submitted"):
        engine.chat.ask(engine.state.session_id, "try again")


def test_upload_and_continue_phrases():
    for text in ("upload my resume", "can you attach the CV?", "submit my resume here",
                 "what are you waiting for, upload the resume"):
        assert wants_upload(text), text
    for text in ("don't upload my resume", "did you upload my resume?", "why did you upload the resume",
                 "use my resume to answer salary", "submit the application with my resume", "Show fields"):
        assert not wants_upload(text), text
    for text in ("please try again", "go ahead", "resume"):
        assert wants_proceed(text), text
    for text in ("do not continue", "stop, don't continue", "how do I continue?", "use my resume to answer salary"):
        assert not wants_proceed(text), text


def test_only_real_resume_steps_are_detected(fixture_resume, tmp_path):
    engine = ApplyEngine()
    zone = "<div><p>Drag and drop your resume here, or</p><button>Browse Files</button><input type=file hidden></div>"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        for html, expected in (
            (zone, True),
            (zone + "<button>Apply now</button><h1>Job description</h1>", False),
            (zone + "<label>Email <input name=email></label>", False),
            (zone + "<label><input type=radio name=a>Yes</label>", False),
            ("<div hidden>" + zone + "</div>", False),
            ("<div>Upload a profile photo<input type=file accept='image/*'></div>", False),
            (zone + "<label>Password <input type=password></label>", False),
            ("<p>Attach your resume by email</p>", False),
        ):
            page.set_content(html)
            assert bool(engine._resume_gate(page)) is expected, html

        page.set_content(zone + "<label>Password <input type=password></label>")
        uploaded, reply = engine.upload_from_chat(page)
        assert not uploaded and "sign-in" in reply

        # The file input is created only when the button is clicked, and Word files are refused.
        resume = tmp_path / "Casey.docx"
        resume.write_bytes(fixture_resume.read_bytes())
        resume.with_suffix(".pdf").write_bytes(b"%PDF-1.4")
        page.set_content("""<div><p>Drag and drop your resume here, or</p><button onclick="
          const i=document.createElement('input'); i.type='file'; i.accept='.pdf';
          i.onchange=()=>document.title=i.files[0].name; i.click()">Browse Files</button></div>""")
        assert resume_gate.attach(page, engine._resume_gate(page), str(resume)) == "Casey.pdf"
        assert page.title() == "Casey.pdf"
        browser.close()
