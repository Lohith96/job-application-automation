from __future__ import annotations

from backend.db import init_db, seen_job_ids, upsert_job
from backend.linkedin_client import LinkedInClient, parse_detail_html, parse_search_html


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


def test_sqlite_dedupe_hides_seen_ids(tmp_path):
    db = tmp_path / "jobs.sqlite"
    init_db(db)
    upsert_job({"job_id": "111", "company": "A", "role": "R", "status": "skipped"}, db)
    seen = seen_job_ids(db)
    assert "111" in seen
    cards = parse_search_html(SAMPLE_SEARCH)
    fresh = [c for c in cards if c.job_id not in seen]
    assert [c.job_id for c in fresh] == ["222"]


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
