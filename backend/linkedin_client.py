from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

GUEST_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
GUEST_DETAIL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

TIME_FILTERS = {
    "24h": "r86400",
    "7d": "r604800",
    "week": "r604800",
    "past_week": "r604800",
    "past_24h": "r86400",
}


class LinkedInError(RuntimeError):
    pass


class LinkedInRateLimited(LinkedInError):
    def __init__(self, retry_after: float | None = None):
        self.retry_after = retry_after
        wait = f" Retry after {int(retry_after)}s." if retry_after else ""
        super().__init__(
            "LinkedIn rate-limited the guest jobs endpoint (HTTP 429)." + wait
        )


@dataclass
class JobCard:
    job_id: str
    role: str
    company: str
    location: str
    url: str
    posted: str = ""
    jd_snapshot: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class RateLimiter:
    def __init__(self, min_interval: float = 1.4):
        self.min_interval = max(0.2, float(min_interval))
        self._last = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        delta = now - self._last
        if self._last and delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last = time.monotonic()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def stub_jd(role: str = "", company: str = "", location: str = "") -> str:
    return "\n".join(part.strip() for part in (role, company, location) if part and str(part).strip())


def jd_is_complete(jd: str, role: str = "", company: str = "", location: str = "") -> bool:
    """True when the stored snapshot has more than the search-card title block."""
    text = (jd or "").strip()
    if not text:
        return False
    lines = [_clean(line) for line in text.splitlines() if _clean(line)]
    stub_lines = [_clean(part) for part in (role, company, location) if _clean(part)]
    if stub_lines and lines == stub_lines:
        return False
    collapsed = _clean(text)
    stub = _clean(" ".join(stub_lines))
    if stub and collapsed == stub:
        return False
    # A real posting has a body. Card stubs are a few short header lines, even if
    # the stored location later drifted to the company name.
    if len(collapsed) >= 220 or len(lines) >= 6 or any(len(line) >= 90 for line in lines):
        return True
    role_line = _clean(role).lower()
    company_line = _clean(company).lower()
    location_line = _clean(location).lower()
    if role_line and lines and lines[0].lower() == role_line and 1 <= len(lines) <= 4:
        body = lines[1:]
        if body and all(
            line.lower() in {company_line, location_line} or (len(line) <= 40 and "," in line)
            for line in body
        ):
            return False
    header = {part.lower() for part in stub_lines}
    if lines and all(line.lower() in header or (len(line) <= 40 and "," in line) for line in lines):
        return False
    return True


def parse_search_html(html: str) -> list[JobCard]:
    soup = BeautifulSoup(html, "html.parser")
    cards: list[JobCard] = []
    seen: set[str] = set()
    for card in soup.select("div.base-search-card, div.job-search-card"):
        urn = card.get("data-entity-urn") or ""
        match = re.search(r"jobPosting:(\d+)", urn)
        if not match:
            href = ""
            link = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
            if link:
                href = link.get("href") or ""
            match = re.search(r"/jobs/view/[^/]*?(\d{8,})", href) or re.search(
                r"(\d{8,})", href
            )
        if not match:
            continue
        job_id = match.group(1)
        if job_id in seen:
            continue
        seen.add(job_id)
        title_el = card.select_one(".base-search-card__title, h3")
        company_el = card.select_one(".base-search-card__subtitle, h4")
        loc_el = card.select_one(".job-search-card__location")
        time_el = card.select_one("time")
        link = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
        url = ""
        if link and link.get("href"):
            url = link["href"].split("?")[0]
        if not url:
            url = f"https://www.linkedin.com/jobs/view/{job_id}"
        cards.append(
            JobCard(
                job_id=job_id,
                role=_clean(title_el.get_text() if title_el else ""),
                company=_clean(company_el.get_text() if company_el else ""),
                location=_clean(loc_el.get_text() if loc_el else ""),
                url=url,
                posted=_clean(time_el.get_text() if time_el else ""),
            )
        )
    return cards


def _first_text_node(soup: BeautifulSoup, selectors: tuple[str, ...]):
    for selector in selectors:
        node = soup.select_one(selector)
        if node and _clean(node.get_text()):
            return node
    return None


def parse_detail_html(html: str) -> dict[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = _first_text_node(soup, (".top-card-layout__title", ".topcard__title", "h2"))
    company = _first_text_node(soup, (".topcard__org-name-link", "a.topcard__org-name-link"))
    location = _first_text_node(soup, (".topcard__flavor--bullet", ".top-card-layout__second-subline .topcard__flavor"))
    markup = soup.select_one(".show-more-less-html__markup, .description__text, .decorated-job-posting__details")
    criteria = []
    for item in soup.select(".description__job-criteria-item"):
        criteria.append(_clean(item.get_text(" ", strip=True)))
    description = ""
    if markup:
        description = markup.get_text("\n", strip=True)
    else:
        description = soup.get_text("\n", strip=True)
    description = re.sub(r"\n{3,}", "\n\n", description).strip()
    snapshot_parts = []
    if title:
        snapshot_parts.append(_clean(title.get_text()))
    if company:
        snapshot_parts.append(_clean(company.get_text()))
    if location:
        snapshot_parts.append(_clean(location.get_text()))
    if criteria:
        snapshot_parts.append(" | ".join(criteria))
    snapshot_parts.append(description)
    return {
        "role": _clean(title.get_text()) if title else "",
        "company": _clean(company.get_text()) if company else "",
        "location": _clean(location.get_text()) if location else "",
        "jd_snapshot": "\n".join(p for p in snapshot_parts if p).strip(),
        "jd_text": description,
    }


class LinkedInClient:
    def __init__(
        self,
        min_interval: float = 1.4,
        timeout: float = 25.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.limiter = RateLimiter(min_interval)
        self.timeout = timeout
        self.transport = transport

    def _client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "headers": {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
            "timeout": self.timeout,
            "follow_redirects": True,
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.Client(**kwargs)

    def _get(self, url: str, retries: int = 3) -> httpx.Response:
        last_exc: Exception | None = None
        with self._client() as client:
            for attempt in range(retries):
                self.limiter.wait()
                try:
                    response = client.get(url)
                except httpx.HTTPError as exc:
                    last_exc = exc
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After")
                    wait_s = float(retry_after) if retry_after and retry_after.isdigit() else 8.0 * (attempt + 1)
                    if attempt == retries - 1:
                        raise LinkedInRateLimited(wait_s)
                    time.sleep(wait_s)
                    continue
                if response.status_code >= 500:
                    last_exc = LinkedInError(f"LinkedIn HTTP {response.status_code}")
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if response.status_code >= 400:
                    raise LinkedInError(f"LinkedIn HTTP {response.status_code} for {url}")
                return response
        raise LinkedInError(f"LinkedIn request failed: {last_exc}")

    def search_page1(
        self,
        keywords: str = "Senior Cloud Engineer",
        location: str = "United States",
        time_filter: str = "24h",
        job_type: str = "F",
    ) -> list[JobCard]:
        tpr = TIME_FILTERS.get(time_filter, time_filter if str(time_filter).startswith("r") else "r86400")
        params = {
            "keywords": keywords,
            "location": location,
            "f_TPR": tpr,
            "f_JT": job_type or "F",
            "start": 0,
        }
        url = f"{GUEST_SEARCH}?{urlencode(params)}"
        response = self._get(url)
        cards = parse_search_html(response.text)
        if not cards and "jobPosting" not in response.text:
            # Empty page is possible, but a login wall should be reported.
            if "sign in" in response.text.lower() and "base-search-card" not in response.text:
                raise LinkedInError("LinkedIn returned a sign-in wall instead of guest job cards")
        return cards

    def fetch_detail(self, job_id: str, retries: int = 3) -> dict[str, str]:
        response = self._get(GUEST_DETAIL.format(job_id=job_id), retries=retries)
        return parse_detail_html(response.text)

    def fetch_page1_with_details(
        self,
        keywords: str = "Senior Cloud Engineer",
        location: str = "United States",
        time_filter: str = "24h",
        job_type: str = "F",
        skip_ids: set[str] | None = None,
        fetch_details: bool = True,
    ) -> list[JobCard]:
        skip_ids = skip_ids or set()
        cards = self.search_page1(keywords, location, time_filter, job_type)
        fresh = [c for c in cards if c.job_id not in skip_ids]
        if not fetch_details:
            return fresh
        detailed: list[JobCard] = []
        for card in fresh:
            try:
                detail = self.fetch_detail(card.job_id)
            except LinkedInRateLimited:
                raise
            except LinkedInError:
                card.jd_snapshot = f"{card.role}\n{card.company}\n{card.location}"
                detailed.append(card)
                continue
            card.role = detail.get("role") or card.role
            card.company = detail.get("company") or card.company
            card.location = detail.get("location") or card.location
            card.jd_snapshot = detail.get("jd_snapshot") or card.jd_snapshot
            detailed.append(card)
        return detailed
