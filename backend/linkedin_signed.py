from __future__ import annotations

import os
import queue
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import urlencode

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from .linkedin_client import TIME_FILTERS, JobCard, LinkedInError, parse_detail_html, parse_search_html
from .paths import DATA_DIR

SIGNED_IN_SEARCH = "https://www.linkedin.com/jobs/search/"
LOGIN_URL = "https://www.linkedin.com/login"


class LinkedInLoginRequired(LinkedInError):
    pass


def signed_in_search_url(
    keywords: str = "Senior Cloud Engineer",
    location: str = "United States",
    time_filter: str = "24h",
    job_type: str = "F",
) -> str:
    tpr = TIME_FILTERS.get(time_filter, time_filter if str(time_filter).startswith("r") else "r86400")
    params = {
        "keywords": keywords,
        "location": location,
        "f_TPR": tpr,
        "f_JT": job_type or "F",
        "position": 1,
        "pageNum": 0,
    }
    return f"{SIGNED_IN_SEARCH}?{urlencode(params)}"


def job_id_from_href(href: str) -> str | None:
    if not href:
        return None
    match = re.search(r"/jobs/view/(?:[^/?]*?-)?(\d{8,})", href) or re.search(
        r"currentJobId=(\d{8,})", href
    )
    return match.group(1) if match else None


def parse_signed_in_cards(raw_cards: list[dict[str, str]]) -> list[JobCard]:
    cards: list[JobCard] = []
    seen: set[str] = set()
    for item in raw_cards:
        job_id = str(item.get("job_id") or "")
        if not job_id or job_id in seen:
            continue
        seen.add(job_id)
        cards.append(
            JobCard(
                job_id=job_id,
                role=(item.get("role") or "").strip(),
                company=(item.get("company") or "").strip(),
                location=(item.get("location") or "").strip(),
                url=item.get("url") or f"https://www.linkedin.com/jobs/view/{job_id}",
                posted=(item.get("posted") or "").strip(),
            )
        )
    return cards


SCRAPE_JS = """
() => {
  const jobs = [];
  const seen = new Set();
  const push = (job) => {
    if (!job.job_id || seen.has(job.job_id)) return;
    seen.add(job.job_id);
    jobs.push(job);
  };
  const idFromHref = (href) => {
    if (!href) return '';
    const view = href.match(/\\/jobs\\/view\\/(?:[^/?]*?-)?(\\d{8,})/);
    if (view) return view[1];
    const current = href.match(/currentJobId=(\\d{8,})/);
    return current ? current[1] : '';
  };
  const text = (el) => (el && (el.innerText || el.textContent) || '').replace(/\\s+/g, ' ').trim();

  document.querySelectorAll('[data-occludable-job-id], [data-job-id], [data-chameleon-result-urn], .job-card-container, .jobs-search-results__list-item').forEach((el) => {
    const urn = el.getAttribute('data-occludable-job-id')
      || el.getAttribute('data-job-id')
      || el.getAttribute('data-chameleon-result-urn')
      || '';
    const jobId = (urn.match(/(\\d{8,})/) || [])[1] || '';
    const link = el.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="], a.job-card-container__link, a.job-card-list__title');
    const role = text(el.querySelector('.job-card-list__title, .job-card-container__link, .artdeco-entity-lockup__title, .base-search-card__title, a[href*="/jobs/view/"]'));
    const company = text(el.querySelector('.job-card-container__primary-description, .job-card-container__company-name, .artdeco-entity-lockup__subtitle, .base-search-card__subtitle'));
    const location = text(el.querySelector('.job-card-container__metadata-item, .job-search-card__location, .artdeco-entity-lockup__caption'));
    push({
      job_id: jobId || idFromHref(link ? link.href : ''),
      role,
      company,
      location,
      url: link ? link.href.split('?')[0] : '',
      posted: text(el.querySelector('time')),
    });
  });

  document.querySelectorAll('div.base-search-card, li').forEach((el) => {
    const link = el.querySelector('a[href*="/jobs/view/"], a.base-card__full-link');
    if (!link) return;
    const jobId = idFromHref(link.href);
    const role = text(el.querySelector('.base-search-card__title, .job-card-list__title, a[href*="/jobs/view/"]'));
    const company = text(el.querySelector('.base-search-card__subtitle, .job-card-container__company-name, h4'));
    const location = text(el.querySelector('.job-search-card__location, .job-card-container__metadata-item'));
    push({
      job_id: jobId,
      role,
      company,
      location,
      url: link.href.split('?')[0],
      posted: text(el.querySelector('time')),
    });
  });
  return jobs;
}
"""


class LinkedInSession:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._commands: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self.state = {
            "status": "idle",
            "signed_in": False,
            "message": "LinkedIn is not signed in yet.",
            "login_required": True,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def _set(self, **kwargs: Any) -> None:
        with self._lock:
            self.state.update(kwargs)

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _call(self, fn: Callable[[], Any], timeout: float = 180.0) -> Any:
        self._ensure_thread()
        done = threading.Event()
        box: dict[str, Any] = {}
        self._commands.put((fn, done, box))
        if not done.wait(timeout):
            raise LinkedInError("Timed out waiting for the LinkedIn browser session")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _loop(self) -> None:
        while True:
            fn, done, box = self._commands.get()
            try:
                box["value"] = fn()
            except Exception as exc:
                box["error"] = exc
            done.set()

    def _profile_dir(self) -> str:
        path = DATA_DIR / "browser" / "linkedin"
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def _launch(self) -> Page:
        if self._page and self._context:
            return self._page
        headed = os.environ.get("LINKEDIN_HEADLESS", "").lower() not in {"1", "true", "yes"}
        self._playwright = sync_playwright().start()
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=self._profile_dir(),
            headless=not headed,
            viewport={"width": 1400, "height": 960},
            args=["--disable-blink-features=AutomationControlled"],
        )
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        return self._page

    def _cookies_signed_in(self) -> bool:
        if not self._context:
            return False
        cookies = self._context.cookies()
        return any(c.get("name") == "li_at" and c.get("value") for c in cookies)

    def _page_looks_signed_in(self, page: Page) -> bool:
        if self._cookies_signed_in():
            return True
        url = page.url.lower()
        if any(tok in url for tok in ("/login", "/checkpoint", "/uas/login", "/signup")):
            return False
        try:
            body = page.inner_text("body")[:2500].lower()
        except Exception:
            body = ""
        if "sign in" in body and "join now" in body and "me" not in body.split():
            return False
        return False

    def _refresh_signed_in_flag(self, page: Page | None = None) -> bool:
        signed_in = self._cookies_signed_in()
        if page is not None and not signed_in:
            signed_in = self._page_looks_signed_in(page)
        self._set(
            signed_in=signed_in,
            login_required=not signed_in,
            status="signed_in" if signed_in else self.state.get("status") or "idle",
            message=(
                "LinkedIn signed-in session is ready."
                if signed_in
                else "Sign in to LinkedIn in the browser window, then click Resume."
            ),
        )
        return signed_in

    def start_login(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            page = self._launch()
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1200)
            if self._refresh_signed_in_flag(page):
                self._set(status="signed_in", message="Already signed in to LinkedIn.")
            else:
                self._set(
                    status="waiting_for_login",
                    signed_in=False,
                    login_required=True,
                    message=(
                        "A LinkedIn browser window is open. Sign in there, complete any 2FA or CAPTCHA, "
                        "then click Resume."
                    ),
                )
            return self.snapshot()

        return self._call(work)

    def refresh_status(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            if self._context:
                page = self._page
                self._refresh_signed_in_flag(page)
            else:
                # Peek at persisted cookies by launching briefly only if a profile already exists.
                profile = DATA_DIR / "browser" / "linkedin"
                if profile.exists():
                    page = self._launch()
                    page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(1000)
                    self._refresh_signed_in_flag(page)
            return self.snapshot()

        try:
            return self._call(work, timeout=90)
        except Exception as exc:
            self._set(status="error", message=str(exc))
            return self.snapshot()

    def confirm_login(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            page = self._launch()
            page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            if not self._refresh_signed_in_flag(page):
                self._set(
                    status="waiting_for_login",
                    message="LinkedIn is still asking for sign-in, 2FA, or CAPTCHA. Finish that in the browser, then Resume again.",
                )
            return self.snapshot()

        return self._call(work)

    def search_page1(
        self,
        keywords: str = "Senior Cloud Engineer",
        location: str = "United States",
        time_filter: str = "24h",
        job_type: str = "F",
    ) -> list[JobCard]:
        def work() -> list[JobCard]:
            page = self._launch()
            url = signed_in_search_url(keywords, location, time_filter, job_type)
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2000)
            if not self._refresh_signed_in_flag(page):
                self._set(
                    status="waiting_for_login",
                    message="Signed-in LinkedIn search needs a login. Sign in in the browser window, then Resume.",
                )
                raise LinkedInLoginRequired(
                    "Sign in to LinkedIn in the browser window, then click Resume and fetch again."
                )
            # Signed-in results are virtualized; scroll the list so Page 1 cards load.
            for _ in range(10):
                page.mouse.wheel(0, 2200)
                page.wait_for_timeout(350)
            raw = page.evaluate(SCRAPE_JS)
            cards = parse_signed_in_cards(raw or [])
            if not cards:
                cards = parse_search_html(page.content())
            if not cards:
                raise LinkedInError("Signed-in LinkedIn search returned no job cards")
            self._set(
                status="signed_in",
                signed_in=True,
                login_required=False,
                message=f"Fetched {len(cards)} signed-in Page 1 jobs.",
            )
            return cards

        return self._call(work)

    def fetch_detail(self, job_id: str) -> dict[str, str]:
        def work() -> dict[str, str]:
            page = self._launch()
            if not self._refresh_signed_in_flag(page):
                raise LinkedInLoginRequired("LinkedIn login expired. Sign in again, then fetch.")
            page.goto(
                f"https://www.linkedin.com/jobs/view/{job_id}",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            page.wait_for_timeout(1200)
            return parse_detail_html(page.content())

        return self._call(work)

    def close(self) -> None:
        def work() -> None:
            try:
                if self._context:
                    self._context.close()
            except Exception:
                pass
            try:
                if self._playwright:
                    self._playwright.stop()
            except Exception:
                pass
            self._context = None
            self._playwright = None
            self._page = None

        if self._thread and self._thread.is_alive():
            try:
                self._call(work, timeout=30)
            except Exception:
                pass


SESSION = LinkedInSession()
