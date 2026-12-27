from __future__ import annotations

from backend.db import init_db, seen_job_ids, upsert_job
from backend.linkedin_client import LinkedInClient, jd_is_complete, parse_detail_html, parse_search_html


SAMPLE_SEARCH = """
<div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:111">
  <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/111"></a>
  <h3 class="base-search-card__title">Senior Cloud Engineer</h3>
  <h4 class="base-search-card__subtitle">Early Warning</h4>
  <span class="job-search-card__location">Chicago, IL</span>
</div>
<div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:222">
  <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/222"></a>
  <h3 class="base-search-card__title">Cloud Engineer (Active Top Secret required)</h3>
  <h4 class="base-search-card__subtitle">Accenture Federal Services</h4>
  <span class="job-search-card__location">Chantilly, VA</span>
</div>
"""

SAMPLE_DETAIL = """
<h2 class="top-card-layout__title">Senior Cloud Engineer</h2>
<a class="topcard__org-name-link">Early Warning</a>
<span class="topcard__flavor--bullet">Chicago, IL</span>
<div class="show-more-less-html__markup"><p>AWS Kubernetes Terraform required.</p></div>
"""


def test_parse_search_and_detail_html():
    cards = parse_search_html(SAMPLE_SEARCH)
    assert [c.job_id for c in cards] == ["111", "222"]
    assert cards[0].company == "Early Warning"
    detail = parse_detail_html(SAMPLE_DETAIL)
    assert "AWS Kubernetes" in detail["jd_snapshot"]
    assert not jd_is_complete(
        "Senior DevOps Engineer\nTwo Six Technologies\nHerndon, VA",
        "Senior DevOps Engineer",
        "Two Six Technologies",
        "Herndon, VA",
    )
    assert not jd_is_complete(
        "Senior DevOps Engineer\nTwo Six Technologies\nHerndon, VA",
        "Senior DevOps Engineer",
        "Two Six Technologies",
        "Two Six Technologies",
    )
    assert jd_is_complete(detail["jd_snapshot"], "Senior Cloud Engineer", "Early Warning", "Chicago, IL")
    assert jd_is_complete(
        "Senior Cloud Engineer\nEarly Warning\nChicago, IL\nAWS Kubernetes Terraform required.",
        "Senior Cloud Engineer",
        "Early Warning",
        "Chicago, IL",
    )
    assert jd_is_complete(
        "Senior Cloud Engineer AWS Kubernetes",
        "Senior Cloud Engineer",
        "Mock ATS",
        "United States",
    )


def test_sqlite_dedupe_hides_seen_ids(tmp_path):
    db = tmp_path / "jobs.sqlite"
    init_db(db)
    upsert_job({"job_id": "111", "company": "A", "role": "R", "status": "skipped"}, db)
    seen = seen_job_ids(db)
    assert "111" in seen
    cards = parse_search_html(SAMPLE_SEARCH)
    fresh = [c for c in cards if c.job_id not in seen]
    assert [c.job_id for c in fresh] == ["222"]


def test_opening_a_job_downloads_a_missing_description(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.db import get_job, init_db, upsert_job
    from backend.main import app

    init_db()
    upsert_job(
        {
            "job_id": "4456375106",
            "company": "Two Six Technologies",
            "role": "Senior DevOps Engineer",
            "location": "Herndon, VA",
            "url": "https://www.linkedin.com/jobs/view/4456375106",
            "jd_snapshot": "Senior DevOps Engineer\nTwo Six Technologies\nHerndon, VA",
            "status": "new",
        }
    )

    def fake_detail(self, job_id, retries=3):
        assert job_id == "4456375106"
        return {
            "role": "Senior DevOps Engineer",
            "company": "Two Six Technologies",
            "location": "Herndon, VA",
            "jd_snapshot": (
                "Senior DevOps Engineer\nTwo Six Technologies\nHerndon, VA\n"
                "About the job\nDesign CI/CD pipelines with Terraform and Ansible."
            ),
        }

    monkeypatch.setattr("backend.linkedin_client.LinkedInClient.fetch_detail", fake_detail)
    client = TestClient(app)
    detail = client.get("/api/jobs/4456375106").json()["job"]
    assert "About the job" in detail["jd_snapshot"]
    assert "Terraform and Ansible" in detail["jd_snapshot"]
    stored = get_job("4456375106")
    assert stored is not None
    assert "Terraform and Ansible" in stored["jd_snapshot"]


def test_fetch_retries_a_seen_job_with_only_a_stub_description(monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from backend.db import get_job, init_db, upsert_job
    from backend.linkedin_client import JobCard
    from backend.main import app

    class FakeSession:
        def search_page1(self, **kwargs):
            return [
                JobCard(
                    job_id="4456375107",
                    role="Senior DevOps Engineer",
                    company="Two Six Technologies",
                    location="Herndon, VA",
                    url="https://www.linkedin.com/jobs/view/4456375107",
                )
            ]

        def snapshot(self):
            return {"status": "signed_in", "signed_in": True, "login_required": False}

        def _set(self, **kwargs):
            return None

    def fake_detail(self, job_id, retries=3):
        return {
            "role": "Senior DevOps Engineer",
            "company": "Two Six Technologies",
            "location": "Herndon, VA",
            "jd_snapshot": (
                "Senior DevOps Engineer\nTwo Six Technologies\n"
                "Key Responsibilities Include CI/CD pipeline ownership."
            ),
        }

    init_db()
    upsert_job(
        {
            "job_id": "4456375107",
            "company": "Two Six Technologies",
            "role": "Senior DevOps Engineer",
            "location": "Herndon, VA",
            "jd_snapshot": "Senior DevOps Engineer\nTwo Six Technologies\nHerndon, VA",
            "status": "new",
        }
    )
    monkeypatch.setattr("backend.main.SESSION", FakeSession())
    monkeypatch.setattr("backend.linkedin_client.LinkedInClient.fetch_detail", fake_detail)
    client = TestClient(app)
    response = client.post(
        "/api/jobs/fetch",
        json={"keywords": "Senior DevOps Engineer", "location": "United States", "time_filter": "24h"},
    )
    assert response.status_code == 200
    assert response.json()["details_pending"] is True
    stored = None
    for _ in range(20):
        stored = get_job("4456375107")
        if stored and "CI/CD pipeline ownership" in (stored.get("jd_snapshot") or ""):
            break
        time.sleep(0.1)
    assert stored is not None
    assert "CI/CD pipeline ownership" in stored["jd_snapshot"]


def test_live_linkedin_page1_24h_and_7d():
    client = LinkedInClient(min_interval=1.2)
    day = client.search_page1("Senior Cloud Engineer", "United States", "24h", "F")
    week = client.search_page1("Senior Cloud Engineer", "United States", "7d", "F")
    assert len(day) >= 1, "LinkedIn 24h Page 1 returned no jobs"
    assert len(week) >= 1, "LinkedIn 7d Page 1 returned no jobs"
    assert all(card.job_id.isdigit() for card in day)
    assert all(card.role for card in day)
    detail = client.fetch_detail(day[0].job_id)
    assert detail["jd_snapshot"]
