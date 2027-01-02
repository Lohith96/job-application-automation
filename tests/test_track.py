"""The user can record a job they applied to themselves, by chat or on the Tracker page."""
import socket

import httpx
import pytest

from backend import db, track
from test_assistant import bot  # noqa: F401

LINK = "https://initech.wd1.myworkdayjobs.com/en-US/Initech-Careers/details/Cloud-Security-Engineer_JR900117"


@pytest.fixture(autouse=True)
def jobs(monkeypatch):
    db.init_db()
    with db.connect() as conn:
        conn.execute("DELETE FROM jobs")
    monkeypatch.setattr(track, "_get", lambda url, **k: (_ for _ in ()).throw(httpx.ConnectError("offline")))
    monkeypatch.setattr(track, "default_resume", lambda: "/files/base.docx")


@pytest.mark.parametrize("text,kind", [
    (f"{LINK} I applied this role aswell manually I got this role from a recuriter update this in my list to track I used the defauly resume.", "applied"),
    (f"i have already applied here {LINK}", "applied"), (f"add this to my list {LINK}", "new"), (f"track {LINK}", "new"), ("i applied to this one manually", "applied"),
    ("I already applied to this job on their website", "applied"), ("mark this as applied", "applied"), ("already applied", "applied"),
    (f"dont add this {LINK}", ""), (f"i have not applied to {LINK}", ""), (f"did I apply to {LINK}?", ""), (f"set my website to {LINK}", ""), (LINK, ""),
    ("I already submitted that answer", ""), ("i applied the filter", ""), ("apply to this job", ""), ("I submitted this answer multiple times", ""), ("apply now", ""), ("I applied for a visa", "")])
def test_what_counts(text, kind):
    assert track.wants_tracking(text) == kind


def test_the_users_own_message_works_even_after_an_error(bot):
    engine = bot[0]
    engine._set(status="error", message="This application may already have been submitted.")
    result = engine.chat.ask(engine.state.session_id, f"{LINK} I applied this role aswell manually I got this role from a recuriter update this in my list to track I used the defauly resume.")
    assert "marked as applied, with your default resume, from a recruiter" in result["reply"] and result["action"] == "refresh_jobs"
    (job,) = db.list_jobs()
    assert (job["status"], job["role"], job["company"], job["saved_resume_path"], job["job_url"]) == ("applied", "Cloud Security Engineer", "Initech", "/files/base.docx", LINK)
    assert "recruiter" in job["confirmation_notes"] and "couldn't read the job page" in result["reply"]
    assert "already marked" in engine.chat.ask(engine.state.session_id, f"i applied to {LINK}?utm_source=x")["reply"] and len(db.list_jobs()) == 1


def test_a_job_already_on_the_list_is_updated_not_added_twice():
    db.upsert_job({"job_id": "4448634492", "company": "Initech", "role": "Engineer", "url": "https://www.linkedin.com/jobs/view/4448634492", "job_url": LINK.replace("details", "job/Tucson") + "?gh_src=1",
                   "status": "tailored", "saved_resume_path": "/files/tailored.docx", "jd_snapshot": "Text"})
    assert track.track(f"i applied to {LINK}", "applied").startswith("Updated")
    (job,) = db.list_jobs()
    assert job["status"] == "applied" and job["saved_resume_path"] == "/files/tailored.docx" and job["jd_snapshot"] == "Text"
    assert "already on your list" in track.track("add https://www.linkedin.com/jobs/collections/x?currentJobId=1&x=/jobs/view/4448634492", "new") or len(db.list_jobs()) == 2


def test_the_open_job_can_be_marked_without_a_link(bot):
    engine = bot[0]
    db.upsert_job({"job_id": "bot", "company": "Initech", "role": "Engineer", "url": "https://x.test/1", "status": "resume_approved"})
    reply = engine.chat.ask(engine.state.session_id, "i applied to this one manually")["reply"]
    assert db.get_job("bot")["status"] == "applied" and "still open here" in reply


def test_the_public_page_gives_the_details(monkeypatch):
    class Reply:
        text = """<script type="application/ld+json">{"@type":"JobPosting","title":"SRE &amp; Cloud","hiringOrganization":{"name":"Hooli"},"jobLocation":{"address":{"addressLocality":"Reno","addressRegion":"NV"}},"description":"&lt;p&gt;Run things&lt;/p&gt;"}</script>"""
    monkeypatch.setattr(track, "_get", lambda url, **k: Reply)
    found, read = track.describe("https://jobs.hooli.test/openings/12")
    assert read and found == {"role": "SRE & Cloud", "company": "Hooli", "location": "Reno, NV", "jd_snapshot": "Run things"}


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.4", "169.254.169.254", "::1"])
def test_only_public_pages_are_read(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (address, 0))])
    with pytest.raises(httpx.RequestError):
        track._public_only(httpx.Request("GET", "https://sneaky.test/"))


def test_the_tracker_page_can_add_a_job():
    from fastapi.testclient import TestClient

    from backend.main import app
    client = TestClient(app)
    body = client.post("/api/jobs/track", json={"link": LINK, "note": "from a recruiter"}).json()
    assert "from a recruiter" in body["reply"] and body["jobs"][0]["status"] == "applied"
    assert client.post("/api/jobs/track", json={"link": "not a link"}).status_code == 422


def test_comments_are_kept_through_later_updates():
    from fastapi.testclient import TestClient

    from backend.main import app
    client = TestClient(app)
    job = {"job_id": "77", "company": "Initech", "role": "Engineer", "url": "https://x.test/1"}
    db.upsert_job(job)
    assert client.put("/api/jobs/77/comments", json={"comments": " Phone screen on Friday\nAsked about AWS "}).json() == {"comments": "Phone screen on Friday\nAsked about AWS"}
    db.upsert_job({**job, "role": "Senior Engineer"})
    db.update_job("77", status="applied")
    assert db.get_job("77")["comments"].startswith("Phone screen") and "Phone screen" in client.get("/api/tracker/export.csv").text
    assert client.put("/api/jobs/77/comments", json={"comments": ""}).json() == {"comments": ""}
    assert client.put("/api/jobs/gone/comments", json={"comments": "x"}).status_code == 404


def test_an_older_list_gains_the_comment_box(tmp_path):
    path = tmp_path / "old.sqlite"
    db.init_db(path)
    db.upsert_job({"job_id": "1", "role": "Engineer"}, path)
    with db.connect(path) as conn:
        conn.execute("ALTER TABLE jobs DROP COLUMN comments")
    db.init_db(path)
    assert db.get_job("1", path)["comments"] == "" and db.get_job("1", path)["role"] == "Engineer"
