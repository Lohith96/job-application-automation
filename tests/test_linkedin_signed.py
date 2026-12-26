from __future__ import annotations

from fastapi.testclient import TestClient

from backend.db import init_db
from backend.linkedin_signed import (
    LinkedInLoginRequired,
    parse_signed_in_cards,
    signed_in_search_url,
)
from backend.main import app


def test_signed_in_search_url_uses_member_jobs_page():
    url = signed_in_search_url("Senior Cloud Engineer", "United States", "24h", "F")
    assert url.startswith("https://www.linkedin.com/jobs/search/?")
    assert "keywords=Senior+Cloud+Engineer" in url
    assert "location=United+States" in url
    assert "f_TPR=r86400" in url
    assert "f_JT=F" in url
    week = signed_in_search_url("Senior Cloud Engineer", "United States", "7d", "F")
    assert "f_TPR=r604800" in week


def test_parse_signed_in_cards_keeps_personalized_order():
    cards = parse_signed_in_cards(
        [
            {
                "job_id": "4501111111",
                "role": "Sr. Site Reliability Engineer (SRE)",
                "company": "SCIENTIFIC GAMES",
                "location": "Alpharetta, GA",
                "url": "https://www.linkedin.com/jobs/view/4501111111",
            },
            {
                "job_id": "4502222222",
                "role": "Senior Cloud Infrastructure Architect",
                "company": "ByteDance",
                "location": "San Jose, CA",
                "url": "https://www.linkedin.com/jobs/view/4502222222",
            },
            {
                "job_id": "4501111111",
                "role": "duplicate",
                "company": "X",
                "location": "Y",
            },
        ]
    )
    assert [c.job_id for c in cards] == ["4501111111", "4502222222"]
    assert cards[0].company == "SCIENTIFIC GAMES"
    assert cards[1].role.startswith("Senior Cloud Infrastructure")


def test_fetch_requires_signed_in_linkedin(monkeypatch):
    class FakeSession:
        def search_page1(self, **kwargs):
            raise LinkedInLoginRequired("Sign in to LinkedIn in the browser window, then click Resume and fetch again.")

        def start_login(self):
            return {"status": "waiting_for_login", "signed_in": False}

        def snapshot(self):
            return {"status": "waiting_for_login", "signed_in": False, "login_required": True}

    init_db()
    monkeypatch.setattr("backend.main.SESSION", FakeSession())
    client = TestClient(app)
    response = client.post(
        "/api/jobs/fetch",
        json={"keywords": "Senior Cloud Engineer", "location": "United States", "time_filter": "24h"},
    )
    assert response.status_code == 401
    assert "Sign in to LinkedIn" in response.json()["detail"]
