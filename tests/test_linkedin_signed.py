from __future__ import annotations

from fastapi.testclient import TestClient

from backend.db import init_db
from urllib.parse import parse_qs, urlparse

from backend.db import init_db, list_jobs, remember_search_order, upsert_job
from backend.linkedin_signed import (
    LinkedInLoginRequired,
    employment_filter_applied,
    job_ids_from_html,
    parse_semantic_card_text,
    parse_signed_in_cards,
    profile_lock_pid,
    signed_in_search_url,
)
from backend.main import app


def test_profile_lock_pid_reads_chromium_singleton(tmp_path):
    lock = tmp_path / "SingletonLock"
    lock.symlink_to("Mac-53572")
    assert profile_lock_pid(tmp_path) == 53572
    assert profile_lock_pid(tmp_path / "missing") is None


def test_signed_in_search_url_uses_member_jobs_page():
    url = signed_in_search_url("Senior Cloud Engineer", "United States", "24h", "F")
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    assert url.startswith("https://www.linkedin.com/jobs/search-results/?")
    assert params["keywords"] == ["Senior Cloud Engineer"]
    assert params["geoId"] == ["103644278"]
    assert params["f_TPR"] == ["r86400"]
    assert params["f_SAL"] == ["f_SA_id_226001:272015"]
    assert "f_JT" not in params
    assert employment_filter_applied(url, "F")
    week = signed_in_search_url("Senior Cloud Engineer", "United States", "7d", "F")
    assert parse_qs(urlparse(week).query)["f_TPR"] == ["r604800"]
    assert not employment_filter_applied(
        "https://www.linkedin.com/jobs/search-results/?keywords=Senior+Cloud+Engineer&f_TPR=r86400",
        "F",
    )


def test_list_jobs_keeps_linkedin_search_order(tmp_path):
    db = tmp_path / "jobs.sqlite"
    init_db(db)
    upsert_job({"job_id": "1", "role": "High score later", "fit_score": 95, "search_rank": 2}, db)
    upsert_job({"job_id": "2", "role": "First on LinkedIn", "fit_score": 10, "search_rank": 1}, db)
    upsert_job({"job_id": "3", "role": "Older fetch", "fit_score": 99, "search_rank": 0}, db)
    assert [job["job_id"] for job in list_jobs(path=db)] == ["2", "1", "3"]
    remember_search_order(["1", "2"], db)
    assert [job["job_id"] for job in list_jobs(path=db)] == ["1", "2", "3"]
    upsert_job({"job_id": "2", "role": "First on LinkedIn", "fit_score": 40}, db)
    assert list_jobs(path=db)[1]["search_rank"] == 2


def test_employment_filter_can_be_selected_on_the_results_page():
    html = """
    <html><body>
      <button type="button" id="employment">Employment type</button>
      <div id="menu" hidden>
        <label><input type="checkbox"> Part-time</label>
        <label><input type="checkbox"> Contract</label>
        <label><input type="checkbox"> Internship</label>
        <label><input id="fulltime" type="checkbox"> Full-time</label>
        <label><input type="checkbox"> Volunteer</label>
      </div>
      <p>Full-time</p>
      <button type="button" id="apply">Apply</button>
      <script>
        window.applied = false;
        document.getElementById('employment').onclick = () => {
          document.getElementById('menu').hidden = false;
        };
        document.getElementById('apply').onclick = () => { window.applied = true; };
        document.addEventListener('keydown', (event) => {
          if (event.key === 'Escape') document.getElementById('menu').hidden = true;
        });
      </script>
    </body></html>
    """
    script = r"""
import sys
from playwright.sync_api import sync_playwright
from backend.linkedin_signed import apply_employment_filter, employment_filter_selected
html = sys.stdin.read()
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(html)
    apply_employment_filter(page, "F")
    print(page.locator('#fulltime').is_checked())
    print(page.evaluate('window.applied'))
    print(employment_filter_selected(page, "F"))
    browser.close()
"""
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-c", script],
        input=html,
        text=True,
        capture_output=True,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent),
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line]
    assert lines[-3:] == ["True", "False", "True"]


def test_selected_full_time_chip_counts_as_the_employment_filter():
    html = """
    <html><body>
      <div>
        <button type="button">Past 24 hours</button>
        <button type="button">Full-time</button>
        <button type="button">Company</button>
        <button type="button">Easy Apply</button>
      </div>
      <p>Full-time</p>
      <button type="button" id="apply">Apply</button>
      <script>window.applied = false; document.getElementById('apply').onclick = () => { window.applied = true; };</script>
    </body></html>
    """
    script = r"""
import sys
from playwright.sync_api import sync_playwright
from backend.linkedin_signed import apply_employment_filter, employment_filter_selected
html = sys.stdin.read()
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(html)
    print(employment_filter_selected(page, "F"))
    apply_employment_filter(page, "F")
    print(page.evaluate('window.applied'))
    browser.close()
"""
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-c", script],
        input=html,
        text=True,
        capture_output=True,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent),
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line]
    assert lines[-2:] == ["True", "False"]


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


def test_semantic_card_text_matches_signed_in_results():
    scientific = parse_semantic_card_text(
        "Sr. Site Reliability Engineer (SRE)\n"
        "Sr. Site Reliability Engineer (SRE)\n"
        "SCIENTIFIC GAMES\n"
        "Alpharetta, GA\n"
        "Viewed\n"
        "Be an early applicant"
    )
    assert scientific["role"] == "Sr. Site Reliability Engineer (SRE)"
    assert scientific["company"] == "SCIENTIFIC GAMES"
    assert scientific["location"] == "Alpharetta, GA"

    huma = parse_semantic_card_text(
        "Senior Cloud Services Engineer\n"
        "Humana\n"
        "Fort Lauderdale, FL (Remote)\n"
        "$106.9K/yr - $147K/yr · 401(k), +1 benefit\n"
        "You'd be a top applicant\n"
        "6 hours ago · Be an early applicant"
    )
    assert huma["role"] == "Senior Cloud Services Engineer"
    assert huma["company"] == "Humana"
    assert huma["location"] == "Fort Lauderdale, FL (Remote)"
    assert huma["posted"] == "6 hours ago"


def test_scrape_js_reads_search_results_cards_without_view_links():
    html = """
    <html><body>
      <div componentkey="SearchResultsMainContent">
        <div role="button" componentkey="job-card-component-ref-4496133934">
          <p>Sr. Site Reliability Engineer (SRE)</p>
          <p>SCIENTIFIC GAMES</p>
          <p>Alpharetta, GA</p>
          <p>Viewed</p>
        </div>
        <div role="button" componentkey="job-card-component-ref-4496133999">
          <p>Senior Cloud Infrastructure Architect</p>
          <p>ByteDance</p>
          <p>San Jose, CA (On-site)</p>
          <p>2 hours ago</p>
        </div>
      </div>
    </body></html>
    """
    # Playwright's sync API needs its own process. Other tests already start a browser.
    script = r"""
import json, sys
from playwright.sync_api import sync_playwright
from backend.linkedin_signed import SCRAPE_JS
html = sys.stdin.read()
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(html)
    print(json.dumps(page.evaluate(SCRAPE_JS)))
    browser.close()
"""
    import json
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-c", script],
        input=html,
        text=True,
        capture_output=True,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent),
    )
    assert completed.returncode == 0, completed.stderr
    raw = json.loads(completed.stdout)
    cards = parse_signed_in_cards(raw)
    assert [card.job_id for card in cards] == ["4496133934", "4496133999"]
    assert cards[0].company == "SCIENTIFIC GAMES"
    assert cards[0].role.startswith("Sr. Site Reliability")
    assert cards[1].company == "ByteDance"
    assert cards[1].location.startswith("San Jose")
    assert "jobs/view/4496133934" in cards[0].url


def test_job_ids_from_html_prefers_card_keys():
    html = """
    <div componentkey="job-card-component-ref-4496133934"></div>
    <div componentkey="job-card-component-ref-4496133999"></div>
    <script>{"jobId":"11111111","currentJobId":"22222222"}</script>
    """
    assert job_ids_from_html(html) == ["4496133934", "4496133999"]
    assert job_ids_from_html('{"jobId":"4496133934","jobId":"4496133999"}') == [
        "4496133934",
        "4496133999",
    ]
    assert job_ids_from_html("urn:li:fsd_jobPosting:4496133934") == ["4496133934"]


def test_clicking_search_result_cards_reads_current_job_id():
    html = """
    <html><body>
      <div id="results">
        <div>
          <p>Sr. Site Reliability Engineer (SRE)</p>
          <p>SCIENTIFIC GAMES</p>
          <p>Alpharetta, GA</p>
          <p>Viewed</p>
          <p>Be an early applicant</p>
        </div>
        <hr>
        <div>
          <p>Senior Cloud Infrastructure Architect</p>
          <p>ByteDance</p>
          <p>San Jose, CA (On-site)</p>
          <p>2 hours ago</p>
          <p>Be an early applicant</p>
        </div>
        <hr>
        <div>
          <p>Senior Cloud Services Engineer</p>
          <p>Humana</p>
          <p>Fort Lauderdale, FL (Remote)</p>
          <p>6 hours ago</p>
          <p>Be an early applicant</p>
        </div>
      </div>
      <script>
        const ids = ["4496133934", "4496133999", "4496133888"];
        [...document.querySelectorAll("#results > div")].forEach((card, index) => {
          card.addEventListener("click", () => {
            const url = new URL(location.href);
            url.searchParams.set("currentJobId", ids[index]);
            history.replaceState({}, "", url);
          });
        });
      </script>
    </body></html>
    """
    script = r"""
import json, sys
from playwright.sync_api import sync_playwright
from backend.linkedin_signed import LinkedInSession
html = sys.stdin.read()
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("https://example.com/jobs/search-results/")
    page.set_content(html)
    cards = LinkedInSession()._collect_cards_by_click(page)
    print(json.dumps([
        {"job_id": card.job_id, "role": card.role, "company": card.company, "location": card.location}
        for card in cards
    ]))
    browser.close()
"""
    import json
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-c", script],
        input=html,
        text=True,
        capture_output=True,
        cwd=str(__import__("pathlib").Path(__file__).resolve().parent.parent),
    )
    assert completed.returncode == 0, completed.stderr
    cards = json.loads(completed.stdout)
    assert [card["job_id"] for card in cards] == ["4496133934", "4496133999", "4496133888"]
    assert cards[0]["company"] == "SCIENTIFIC GAMES"
    assert cards[1]["company"] == "ByteDance"
    assert cards[2]["role"] == "Senior Cloud Services Engineer"


def test_fetch_stores_search_cards_when_detail_download_fails(monkeypatch):
    from backend.linkedin_client import JobCard, LinkedInError

    class FakeSession:
        def search_page1(self, **kwargs):
            return [
                JobCard(
                    job_id="4503333333",
                    role="Senior Cloud Engineer",
                    company="Humana",
                    location="Fort Lauderdale, FL",
                    url="https://www.linkedin.com/jobs/view/4503333333",
                )
            ]

        def snapshot(self):
            return {"status": "signed_in", "signed_in": True, "login_required": False}

        def _set(self, **kwargs):
            return None

    def fail_detail(self, job_id, retries=3):
        raise LinkedInError("detail unavailable")

    init_db()
    monkeypatch.setattr("backend.main.SESSION", FakeSession())
    monkeypatch.setattr("backend.linkedin_client.LinkedInClient.fetch_detail", fail_detail)
    client = TestClient(app)
    response = client.post(
        "/api/jobs/fetch",
        json={"keywords": "Senior Cloud Engineer", "location": "United States", "time_filter": "24h"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["page1_count"] == 1
    assert body["new_count"] == 1
    jobs = client.get("/api/jobs").json()["jobs"]
    match = next(job for job in jobs if job["job_id"] == "4503333333")
    assert match["company"] == "Humana"
    assert match["role"] == "Senior Cloud Engineer"


def test_secrets_endpoint_stores_keys_without_returning_them(monkeypatch):
    from backend.settings_store import save_config

    save_config({"ai_provider": "paste"})
    client = TestClient(app)
    response = client.put(
        "/api/secrets",
        json={"openai_api_key": "sk-test-openai", "anthropic_api_key": "", "xai_api_key": ""},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["keys"]["openai"] is True
    assert body["switched"] == "openai_api"
    assert body["ai_provider"] == "openai_api"
    assert "sk-test-openai" not in response.text
    providers = client.get("/api/providers").json()
    openai = next(item for item in providers["providers"] if item["id"] == "openai_api")
    assert openai["ready"] is True
    save_config({"ai_provider": "paste"})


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


def test_later_pages_of_the_search_can_be_fetched(monkeypatch):
    from backend.apply.commands import wants_next_page
    from backend.db import get_job
    from backend.linkedin_client import JobCard
    from backend.linkedin_signed import signed_in_search_url

    assert "start=0" in signed_in_search_url() and "start=25" in signed_in_search_url(page_number=2)
    asked = []

    class FakeSession:
        def search_page1(self, page_number=1, **kwargs):
            asked.append(page_number)
            if page_number > 2:
                return []
            job = str(4600000000 + page_number)
            return [JobCard(job_id=job, role="SRE", company=f"Co {page_number}", location="Remote", url=f"https://www.linkedin.com/jobs/view/{job}")]

        def _set(self, **kwargs):
            return None

    init_db()
    monkeypatch.setattr("backend.main.SESSION", FakeSession())
    client = TestClient(app)
    for number in (1, 2, 3):
        result = client.post("/api/jobs/fetch", json={"keywords": "SRE", "page": number, "fetch_details": False}).json()
        assert result["page"] == number and result["page1_count"] == (1 if number < 3 else 0)
    assert asked == [1, 2, 3]
    assert get_job("4600000001")["search_rank"] == 1 and get_job("4600000002")["search_rank"] == 26
    assert [wants_next_page(text) for text in ("fetch the second page", "fetch page 3", "get the next page of jobs", "fetch more jobs")] == [2, 3, 0, 0]
    assert [wants_next_page(text) for text in ("go to the next page", "fetch new jobs", "open page 2", "don't fetch page 2")] == [None] * 4
