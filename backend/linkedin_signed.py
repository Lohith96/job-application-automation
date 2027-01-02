from __future__ import annotations

import os
import queue
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlencode, urlparse

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from .linkedin_client import TIME_FILTERS, JobCard, LinkedInError, parse_detail_html, parse_search_html
from .paths import DATA_DIR, headed_context_options

PROFILE_IN_USE = (
    "The LinkedIn browser is already open from another Studio process. "
    "Close that leftover window, then click Resume again."
)


def profile_lock_pid(profile_dir: str | Path) -> int | None:
    lock = Path(profile_dir) / "SingletonLock"
    try:
        target = os.readlink(lock)
    except OSError:
        return None
    match = re.search(r"(\d+)$", str(target))
    return int(match.group(1)) if match else None


def pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def pid_command(pid: int) -> str:
    try:
        return subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "command="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return ""


def pid_parent(pid: int) -> int | None:
    try:
        raw = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "ppid="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None
    return int(raw) if raw.isdigit() else None


def studio_pid_listening(port: int = 8787) -> set[int]:
    try:
        raw = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return set()
    return {int(line) for line in raw.splitlines() if line.strip().isdigit()}


def owning_studio_pid(chromium_pid: int) -> int | None:
    current = chromium_pid
    for _ in range(6):
        command = pid_command(current)
        if "python" in command.lower() and "backend" in command.lower():
            return current
        parent = pid_parent(current)
        if not parent or parent == current:
            return None
        current = parent
    return None


SIGNED_IN_SEARCH = "https://www.linkedin.com/jobs/search-results/"
LOGIN_URL = "https://www.linkedin.com/login"
PAGE1_LIMIT = 25
CARD_TEXT_SKIP = re.compile(
    r"^(viewed|promoted|easy apply|saved|applied|actively hiring)\b|"
    r"\b(ago|applicant|applicants|benefit|benefits|alumni)\b",
    re.I,
)
# Redesigned /jobs/search-results/ ignores classic f_JT. Employment type is an
# f_SAL facet: full-time is 226001:272015.
EMPLOYMENT_TYPE_FACET = "226001"
JOB_TYPE_TOKENS = {
    "F": "272015",
    "FULL_TIME": "272015",
    "FULL-TIME": "272015",
    "P": "273001",
    "PART_TIME": "273001",
    "PART-TIME": "273001",
    "C": "274001",
    "CONTRACT": "274001",
    "I": "275001",
    "INTERNSHIP": "275001",
    "V": "272002",
    "VOLUNTEER": "272002",
}
JOB_TYPE_LABELS = {
    "272015": "Full-time",
    "273001": "Part-time",
    "274001": "Contract",
    "275001": "Internship",
    "272002": "Volunteer",
}
LOCATION_GEO_IDS = {
    "united states": "103644278",
    "united states of america": "103644278",
    "usa": "103644278",
    "us": "103644278",
}


class LinkedInLoginRequired(LinkedInError):
    pass


def is_linkedin_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def normalize_job_type(job_type: str = "F") -> str:
    key = (job_type or "F").strip().upper().replace(" ", "_")
    if key in JOB_TYPE_TOKENS:
        return key
    return "F"


def employment_sal_token(job_type: str = "F") -> str:
    code = JOB_TYPE_TOKENS[normalize_job_type(job_type)]
    return f"f_SA_id_{EMPLOYMENT_TYPE_FACET}:{code}"


def employment_filter_label(job_type: str = "F") -> str:
    code = JOB_TYPE_TOKENS[normalize_job_type(job_type)]
    return JOB_TYPE_LABELS[code]


def geo_id_for_location(location: str) -> str:
    value = (location or "").strip()
    if value.isdigit():
        return value
    return LOCATION_GEO_IDS.get(value.lower(), "")


def employment_filter_applied(url: str, job_type: str = "F") -> bool:
    decoded = unquote(url or "")
    if employment_sal_token(job_type) in decoded:
        return True
    classic = normalize_job_type(job_type)
    classic_code = {"FULL_TIME": "F", "FULL-TIME": "F", "PART_TIME": "P", "PART-TIME": "P"}.get(
        classic, classic if len(classic) == 1 else ""
    )
    return bool(classic_code and re.search(rf"(?:^|[?&])f_JT={re.escape(classic_code)}(?:&|$)", url or ""))


def signed_in_search_url(
    keywords: str = "Senior Cloud Engineer",
    location: str = "United States",
    time_filter: str = "24h",
    job_type: str = "F",
    page_number: int = 1,
) -> str:
    tpr = TIME_FILTERS.get(time_filter, time_filter if str(time_filter).startswith("r") else "r86400")
    params: dict[str, str | int] = {
        "keywords": keywords,
        "f_TPR": tpr,
        "f_SAL": employment_sal_token(job_type),
        "start": (max(1, page_number) - 1) * PAGE1_LIMIT,
    }
    geo_id = geo_id_for_location(location)
    if geo_id:
        params["geoId"] = geo_id
    elif location:
        params["location"] = location
    return f"{SIGNED_IN_SEARCH}?{urlencode(params)}"


EMPLOYMENT_MENU_JS = """
(label) => {
  const roots = [];
  const walk = (root) => {
    roots.push(root);
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) walk(el.shadowRoot);
    });
  };
  walk(document);
  const queryAll = (selector) => roots.flatMap((root) => [...root.querySelectorAll(selector)]);
  queryAll('[data-jss-employment]').forEach((el) => el.removeAttribute('data-jss-employment'));
  const text = (el) => (el && (el.innerText || '') || '').replace(/\\s+/g, ' ').trim();
  const visible = (el) => {
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden' && el.getClientRects().length > 0;
  };
  const menus = queryAll('div, ul, section, [role="menu"], [role="listbox"], [role="dialog"]').filter((el) => {
    const value = text(el);
    return visible(el)
      && value.includes('Part-time')
      && value.includes('Contract')
      && value.includes('Full-time')
      && value.includes('Volunteer')
      && value.length < 500;
  });
  menus.sort((a, b) => text(a).length - text(b).length);
  const menu = menus[0];
  if (!menu) return {open: false, checked: false};
  const rows = [...menu.querySelectorAll('label, li, div, button, [role="checkbox"], [role="menuitemcheckbox"], [role="option"]')];
  const row = rows
    .filter((el) => text(el) === label)
    .sort((a, b) => text(a).length - text(b).length)[0];
  if (!row) return {open: true, checked: false};
  const input = row.matches('input') ? row : row.querySelector('input[type="checkbox"], input[type="radio"]');
  const checkedNode = row.matches('[aria-checked="true"], [aria-selected="true"]')
    ? row
    : row.querySelector('[aria-checked="true"], [aria-selected="true"], input:checked');
  const checked = Boolean((input && input.checked) || checkedNode);
  row.setAttribute('data-jss-employment', '1');
  return {open: true, checked};
}
"""


EMPLOYMENT_CHIP_JS = """
(label) => {
  const roots = [];
  const walk = (root) => {
    roots.push(root);
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) walk(el.shadowRoot);
    });
  };
  walk(document);
  const queryAll = (selector) => roots.flatMap((root) => [...root.querySelectorAll(selector)]);
  const text = (el) => (el && (el.innerText || '') || '').replace(/\\s+/g, ' ').trim();
  const visible = (el) => {
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden' && el.getClientRects().length > 0;
  };
  const normalize = (value) => value.replace(/[^A-Za-z-]+/g, '').toLowerCase();
  const wanted = normalize(label);
  const inFilterBar = (el) => {
    let node = el;
    for (let i = 0; i < 7 && node; i++) {
      const value = text(node);
      if (value.length < 900 && /(Past 24 hours|Past week|Company|Easy Apply|Employment type|All filters)/i.test(value)) {
        return true;
      }
      node = node.parentElement;
    }
    return false;
  };
  const chips = queryAll('button, [role="button"]').filter((el) => visible(el) && inFilterBar(el));
  const selected = chips.some((el) => normalize(text(el)) === wanted && text(el).length < 24);
  const menuButton = chips.some((el) => /employment type/i.test(text(el)) && text(el).length < 32);
  return {selected, menuButton};
}
"""


def _employment_menu_state(page: Page, job_type: str = "F") -> dict[str, bool]:
    state = page.evaluate(EMPLOYMENT_MENU_JS, employment_filter_label(job_type)) or {}
    return {"open": bool(state.get("open")), "checked": bool(state.get("checked"))}


def _employment_chip_state(page: Page, job_type: str = "F") -> dict[str, bool]:
    state = page.evaluate(EMPLOYMENT_CHIP_JS, employment_filter_label(job_type)) or {}
    return {"selected": bool(state.get("selected")), "menuButton": bool(state.get("menuButton"))}


def _open_employment_menu(page: Page) -> None:
    if _employment_menu_state(page)["open"]:
        return
    button = page.get_by_role("button", name=re.compile(r"Employment type", re.I))
    if not button.count():
        button = page.get_by_text(re.compile(r"^Employment type$", re.I))
    if not button.count():
        # A selected Full-time chip replaces the Employment type button.
        chip = page.get_by_role("button", name=re.compile(r"^Full-time$", re.I))
        if chip.count():
            chip.first.click(timeout=4000)
            page.wait_for_timeout(400)
            if _employment_menu_state(page)["open"]:
                return
        raise LinkedInError("LinkedIn did not show the Employment type filter.")
    button.first.click(timeout=4000)
    page.wait_for_timeout(400)
    if not _employment_menu_state(page)["open"]:
        raise LinkedInError("LinkedIn did not open the Employment type menu.")


def _close_employment_menu(page: Page) -> None:
    if not _employment_menu_state(page)["open"]:
        return
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)


def employment_filter_selected(page: Page, job_type: str = "F") -> bool:
    """Return whether LinkedIn is already filtering to the requested employment type.

    After Full-time is selected, the results page replaces the Employment type
    button with a Full-time chip.
    """
    if _employment_chip_state(page, job_type)["selected"]:
        return True
    if not _employment_chip_state(page, job_type)["menuButton"] and not _employment_menu_state(page, job_type)["open"]:
        return False
    _open_employment_menu(page)
    checked = _employment_menu_state(page, job_type)["checked"]
    _close_employment_menu(page)
    return checked


def apply_employment_filter(page: Page, job_type: str = "F") -> None:
    """Check the employment type in LinkedIn's Employment type menu.

    The signed-in results page lists Part-time, Contract, Internship, Full-time,
    and Volunteer as checkboxes. The job panel also has an Apply button, so this
    only clicks inside that menu.
    """
    label = employment_filter_label(job_type)
    if _employment_chip_state(page, job_type)["selected"]:
        return
    _open_employment_menu(page)
    state = _employment_menu_state(page, job_type)
    if not state["checked"]:
        option = page.locator('[data-jss-employment="1"]')
        if not option.count():
            raise LinkedInError(f"LinkedIn did not show the {label} checkbox.")
        option.first.click(timeout=4000)
        page.wait_for_timeout(700)
        state = _employment_menu_state(page, job_type)
    _close_employment_menu(page)
    if not state["checked"] and not employment_filter_selected(page, job_type):
        raise LinkedInError(f"LinkedIn did not check the {label} box.")


def job_id_from_href(href: str) -> str | None:
    if not href:
        return None
    match = (
        re.search(r"/jobs/view/(?:[^/?]*?-)?(\d{8,})", href)
        or re.search(r"currentJobId=(\d{8,})", href)
        or re.search(r"job-card-component-ref-(\d{8,})", href)
    )
    return match.group(1) if match else None


def parse_semantic_card_text(text: str) -> dict[str, str]:
    """Read title, company, and location from a signed-in search card.

    The current LinkedIn results page has no stable class names. Cards expose
    plain lines: title, company, location, then badges such as Viewed or
    "6 hours ago".
    """
    lines: list[str] = []
    for raw in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        line = re.sub(r"^Selected,\s*", "", line)
        line = re.sub(r"\s*\(Verified job\)\s*$", "", line, flags=re.I).strip()
        if not line:
            continue
        if lines and line == lines[-1]:
            continue
        if lines and CARD_TEXT_SKIP.search(line):
            continue
        lines.append(line)
    posted = ""
    posted_match = re.search(r"(\d+\s+(?:minute|hour|day|week|month)s?\s+ago)", text or "", re.I)
    if posted_match:
        posted = posted_match.group(1)
    return {
        "role": lines[0] if lines else "",
        "company": lines[1] if len(lines) > 1 else "",
        "location": lines[2] if len(lines) > 2 else "",
        "posted": posted,
    }


def job_ids_from_html(html: str, limit: int = PAGE1_LIMIT) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    patterns = (
        r"job-card-component-ref-(\d{8,})",
        r"urn:li:(?:fsd_)?jobPosting:(\d{8,})",
        r'"jobPostingId"\s*:\s*"?(\d{8,})"?',
        r'"jobId"\s*:\s*"?(\d{8,})"?',
        r"currentJobId=(\d{8,})",
        r"/jobs/view/(?:[^/?\"']*?-)?(\d{8,})",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, html or ""):
            job_id = match.group(1)
            if job_id in seen:
                continue
            seen.add(job_id)
            ids.append(job_id)
            if len(ids) >= limit:
                return ids
        if ids:
            return ids
    return ids


def cards_from_job_ids(job_ids: list[str]) -> list[JobCard]:
    return [
        JobCard(
            job_id=job_id,
            role="",
            company="",
            location="",
            url=f"https://www.linkedin.com/jobs/view/{job_id}",
        )
        for job_id in job_ids
    ]


def parse_signed_in_cards(raw_cards: list[dict[str, str]]) -> list[JobCard]:
    cards: list[JobCard] = []
    seen: set[str] = set()
    for item in raw_cards:
        job_id = str(item.get("job_id") or "")
        if not job_id or job_id in seen:
            continue
        seen.add(job_id)
        parsed = parse_semantic_card_text(item.get("text") or "")
        role = (item.get("role") or "").strip() or parsed["role"]
        company = (item.get("company") or "").strip() or parsed["company"]
        location = (item.get("location") or "").strip() or parsed["location"]
        posted = (item.get("posted") or "").strip() or parsed["posted"]
        cards.append(
            JobCard(
                job_id=job_id,
                role=role,
                company=company,
                location=location,
                url=item.get("url") or f"https://www.linkedin.com/jobs/view/{job_id}",
                posted=posted,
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
    if (current) return current[1];
    const component = href.match(/job-card-component-ref-(\\d{8,})/);
    return component ? component[1] : '';
  };
  const text = (el) => (el && (el.innerText || el.textContent) || '').replace(/\\s+/g, ' ').trim();
  const roots = [];
  const walk = (root) => {
    roots.push(root);
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) walk(el.shadowRoot);
    });
  };
  walk(document);
  const queryAll = (selector) => roots.flatMap((root) => [...root.querySelectorAll(selector)]);

  // Signed-in LinkedIn now renders /jobs/search-results/ cards as buttons.
  // The job id is in componentkey, and the card usually has no /jobs/view/ link.
  queryAll('[componentkey^="job-card-component-ref-"]').forEach((el) => {
    const key = el.getAttribute('componentkey') || '';
    const jobId = (key.match(/job-card-component-ref-(\\d{8,})/) || [])[1] || '';
    push({
      job_id: jobId,
      role: '',
      company: '',
      location: '',
      url: jobId ? ('https://www.linkedin.com/jobs/view/' + jobId) : '',
      posted: '',
      text: el.innerText || el.textContent || '',
    });
  });

  queryAll('[data-occludable-job-id], [data-job-id], [data-chameleon-result-urn], .job-card-container, .jobs-search-results__list-item').forEach((el) => {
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

  queryAll('div.base-search-card, li').forEach((el) => {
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

FIND_CARDS_JS = """
() => {
  const roots = [];
  const walk = (root) => {
    roots.push(root);
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) walk(el.shadowRoot);
    });
  };
  walk(document);
  const queryAll = (selector) => roots.flatMap((root) => [...root.querySelectorAll(selector)]);
  const looksLikeCard = (el) => {
    const value = (el.innerText || '').trim();
    if (value.length < 28 || value.length > 1800) return false;
    return /(ago|applicant|Easy Apply|Viewed|Promoted|Actively|\\$[0-9])/i.test(value);
  };
  const cards = [];
  const seen = new Set();
  const add = (el) => {
    if (!el || seen.has(el) || !looksLikeCard(el)) return;
    if ([...el.children].some((child) => looksLikeCard(child))) return;
    seen.add(el);
    const marker = String(cards.length);
    el.setAttribute('data-jss-card', marker);
    const key = el.getAttribute('componentkey') || '';
    const jobId = (key.match(/job-card-component-ref-(\\d{8,})/) || [])[1] || '';
    cards.push({ marker, job_id: jobId, text: el.innerText || '' });
  };
  queryAll('[componentkey^="job-card-component-ref-"]').forEach(add);
  if (!cards.length) {
    const lists = queryAll('div').filter((div) => {
      const kids = [...div.children];
      const cardKids = kids.filter((el) => el.tagName === 'DIV' && looksLikeCard(el));
      const rules = kids.filter((el) => el.tagName === 'HR').length;
      return cardKids.length >= 2 && (rules >= 1 || cardKids.length >= 3);
    });
    lists.sort((a, b) => b.children.length - a.children.length);
    const list = lists[0];
    if (list) [...list.children].forEach((el) => { if (el.tagName === 'DIV') add(el); });
  }
  if (!cards.length) queryAll('div, li, article').forEach(add);
  return cards;
}
"""


class LinkedInBusy(LinkedInError):
    """An application is using the shared window, so nothing else can run in it."""


BUSY = "Apply with AI is still using the LinkedIn window. Finish or cancel that application, then try again."


class LinkedInSession:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._commands: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._apply_busy = False
        self.state = {
            "status": "idle",
            "signed_in": False,
            "message": "LinkedIn is not signed in yet.",
            "login_required": True,
            "page_url": "",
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
        if self._apply_busy:
            raise LinkedInBusy(BUSY)
        self._ensure_thread()
        done = threading.Event()
        box: dict[str, Any] = {}
        self._commands.put((fn, done, box))
        if not done.wait(timeout):
            box["cancelled"] = True
            raise LinkedInError("Timed out waiting for the LinkedIn browser session")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def enqueue(self, fn: Callable[[], Any]) -> None:
        """Run an application on the LinkedIn Playwright thread without waiting for it to finish."""
        self._apply_busy = True
        self._ensure_thread()
        done = threading.Event()
        box: dict[str, Any] = {}
        self._commands.put((fn, done, box))

    def on_browser_thread(self) -> bool:
        return bool(self._thread and threading.current_thread() is self._thread)

    def prepare_apply_page(self) -> Page:
        """Reuse the signed-in fetch window. Call only on the LinkedIn Playwright thread."""
        self._apply_busy = True
        page = self._launch()
        try:
            page.bring_to_front()
        except Exception:
            pass
        signed_in = self._refresh_signed_in_flag(page)
        self._set(
            page_url=page.url,
            message=(
                "Apply with AI is using this signed-in LinkedIn window."
                if signed_in
                else "The LinkedIn window is open. Sign in there if LinkedIn asks, then Resume."
            ),
        )
        return page

    def release_apply(self) -> None:
        self._apply_busy = False
        if self.state.get("signed_in"):
            self._set(message="LinkedIn signed-in session is ready.")

    def _loop(self) -> None:
        while True:
            fn, done, box = self._commands.get()
            try:
                if not box.get("cancelled"):
                    box["value"] = fn()
            except Exception as exc:
                box["error"] = exc
            done.set()

    def _profile_dir(self) -> str:
        path = DATA_DIR / "browser" / "linkedin"
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    def _profile_in_use_error(self, exc: Exception) -> bool:
        text = str(exc).lower()
        return "processsingleton" in text or "profile is already in use" in text or "singletonlock" in text

    def _release_orphaned_profile(self) -> bool:
        profile = self._profile_dir()
        lock_pid = profile_lock_pid(profile)
        if lock_pid is None:
            return True
        if not pid_is_alive(lock_pid):
            self._clear_stale_profile_lock(profile)
            return True
        command = pid_command(lock_pid)
        if profile not in command:
            return False
        owner = owning_studio_pid(lock_pid)
        listeners = studio_pid_listening(int(os.environ.get("PORT", "8787")))
        if owner == os.getpid():
            return False
        if owner and owner in listeners:
            return False
        try:
            os.kill(lock_pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + 8
        while time.time() < deadline and pid_is_alive(lock_pid):
            time.sleep(0.2)
        if pid_is_alive(lock_pid):
            try:
                os.kill(lock_pid, signal.SIGKILL)
            except OSError:
                pass
            time.sleep(0.3)
        if pid_is_alive(lock_pid):
            return False
        self._clear_stale_profile_lock(profile)
        return True

    def _clear_stale_profile_lock(self, profile: str) -> None:
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            path = Path(profile) / name
            try:
                if path.exists() or path.is_symlink():
                    path.unlink()
            except OSError:
                pass

    def _page_is_open(self) -> bool:
        try:
            return bool(self._context and self._page and not self._page.is_closed())
        except Exception:
            return False

    def _reset_browser(self) -> None:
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

    def _launch(self) -> Page:
        if self._page_is_open():
            pages = []
            try:
                pages = [page for page in self._context.pages if not page.is_closed()]
            except Exception:
                pages = []
            if pages:
                # Leave an employer's page, such as a submitted application, open in its own tab.
                usable = [page for page in pages if is_linkedin_url(page.url or "")] or [
                    page for page in pages if (page.url or "about:blank").startswith(("about:", "chrome:"))]
                self._page = usable[-1] if usable else self._context.new_page()
                try:
                    self._page.bring_to_front()
                except Exception:
                    pass
                self._set(page_url=self._page.url)
                return self._page
        self._reset_browser()
        headed = os.environ.get("LINKEDIN_HEADLESS", "").lower() not in {"1", "true", "yes"}
        self._playwright = sync_playwright().start()
        try:
            self._context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=self._profile_dir(),
                headless=not headed,
                viewport={"width": 1400, "height": 960},
                args=["--disable-blink-features=AutomationControlled"],
                **headed_context_options(headed),
            )
        except Exception as exc:
            if not self._profile_in_use_error(exc):
                raise
            if not self._release_orphaned_profile():
                raise LinkedInError(PROFILE_IN_USE) from exc
            self._context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=self._profile_dir(),
                headless=not headed,
                viewport={"width": 1400, "height": 960},
                args=["--disable-blink-features=AutomationControlled"],
                **headed_context_options(headed),
            )
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        try:
            self._page.bring_to_front()
        except Exception:
            pass
        self._set(page_url=self._page.url)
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
            self._set(page_url=page.url)
            if not self._refresh_signed_in_flag(page):
                self._set(
                    status="waiting_for_login",
                    message="LinkedIn is still asking for sign-in, 2FA, or CAPTCHA. Finish that in the browser, then Resume again.",
                )
            else:
                self._set(
                    message="Signed in. Click Fetch Page 1. The LinkedIn window will leave the feed and open the job search.",
                )
            return self.snapshot()

        return self._call(work)

    def _wait_for_results(self, page: Page) -> None:
        try:
            page.wait_for_function(
                """() => {
                  if (document.querySelector('[componentkey^="job-card-component-ref-"]')) return true;
                  if (document.querySelector('[data-occludable-job-id], .job-card-container, .base-search-card, a[href*="/jobs/view/"]')) return true;
                  if (/\\b\\d+\\+?\\s+results\\b/i.test(document.body ? document.body.innerText : '')) return true;
                  return /"jobId"\\s*:\\s*"\\d{8,}"/.test(document.documentElement.innerHTML);
                }""",
                timeout=25000,
            )
        except Exception:
            page.wait_for_timeout(1500)

    def _scroll_results(self, page: Page) -> None:
        # Page 1 is virtualized. Scroll the results pane so later cards mount.
        for _ in range(8):
            try:
                visible = page.evaluate(
                    """() => document.querySelectorAll('[componentkey^="job-card-component-ref-"], [data-jss-card], .base-search-card, a[href*="/jobs/view/"]').length"""
                )
            except Exception:
                visible = 0
            if int(visible or 0) >= PAGE1_LIMIT:
                break
            self._scroll_results_once(page)

    def search_page1(
        self,
        keywords: str = "Senior Cloud Engineer",
        location: str = "United States",
        time_filter: str = "24h",
        job_type: str = "F",
        page_number: int = 1,
    ) -> list[JobCard]:
        """One page of 25 results from the signed-in search."""
        def work() -> list[JobCard]:
            page = self._launch()
            url = signed_in_search_url(keywords, location, time_filter, job_type, page_number)
            self._set(
                status="searching",
                message="Opening the LinkedIn job search in the browser window.",
                page_url=page.url,
            )
            responses = []

            def on_response(response) -> None:
                try:
                    url = response.url
                    if "linkedin.com" not in url or response.status != 200:
                        return
                    if any(token in url for token in ("job", "voyager", "search", "graphql")):
                        responses.append(response)
                except Exception:
                    return

            page.on("response", on_response)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(700)
                self._set(page_url=page.url, message=f"LinkedIn window opened {page.url}")
                if not self._refresh_signed_in_flag(page):
                    self._set(
                        status="waiting_for_login",
                        message="Signed-in LinkedIn search needs a login. Sign in in the browser window, then Resume.",
                    )
                    raise LinkedInLoginRequired(
                        "Sign in to LinkedIn in the browser window, then click Resume and fetch again."
                    )
                if "/jobs/" not in page.url:
                    raise LinkedInError(
                        "LinkedIn did not open the job search. The browser window is on "
                        + page.url
                    )
                self._wait_for_results(page)
                label = employment_filter_label(job_type)
                self._set(
                    page_url=page.url,
                    message=f"Selecting LinkedIn Employment type: {label}.",
                )
                if not employment_filter_selected(page, job_type):
                    apply_employment_filter(page, job_type)
                    self._wait_for_results(page)
                    if page_number > 1:  # Choosing a filter goes back to the first page.
                        page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        self._wait_for_results(page)
                self._set(page_url=page.url, message=f"LinkedIn window opened {page.url}")
                if not employment_filter_selected(page, job_type):
                    raise LinkedInError(
                        f"LinkedIn did not keep the {label} employment type checked. The browser window is on "
                        + page.url
                    )
                self._scroll_results(page)
                raw = page.evaluate(SCRAPE_JS)
                cards = parse_signed_in_cards(raw or [])
                if len(cards) < 3:
                    clicked = self._collect_cards_by_click(page)
                    if len(clicked) > len(cards):
                        cards = clicked
                html = page.content()
                if not cards:
                    cards = parse_search_html(html)
                if not cards:
                    blobs = []
                    for response in responses:
                        try:
                            blobs.append(response.text())
                        except Exception:
                            continue
                    blob = "\n".join([html, page.url, *blobs])
                    cards = cards_from_job_ids(job_ids_from_html(blob))
                cards = cards[:PAGE1_LIMIT]
                if not cards and page_number > 1:
                    self._set(status="signed_in", message=f"LinkedIn has no jobs on page {page_number} of this search.")
                    return []
                if not cards:
                    debug_dir = self._save_debug(page)
                    title = ""
                    try:
                        title = page.title()
                    except Exception:
                        title = ""
                    raise LinkedInError(
                        "Signed-in LinkedIn search returned no job cards from "
                        + page.url
                        + (f" ({title})" if title else "")
                        + f". A debug snapshot was saved in {debug_dir}."
                    )
            finally:
                try:
                    page.remove_listener("response", on_response)
                except Exception:
                    pass
            self._set(
                status="signed_in",
                signed_in=True,
                login_required=False,
                message=f"Fetched {len(cards)} signed-in Page {page_number} jobs.",
            )
            return cards

        return self._call(work, timeout=300)

    def _collect_cards_by_click(self, page: Page) -> list[JobCard]:
        """Read job ids from the current results page.

        Newer signed-in cards often have no link and no id attribute. Clicking a
        card sets currentJobId in the address bar, which is the id LinkedIn shows.
        """
        found: list[dict[str, str]] = []
        seen: set[str] = set()
        for _ in range(8):
            cards = page.evaluate(FIND_CARDS_JS) or []
            new_this_round = 0
            for card in cards:
                marker = str(card.get("marker") or "")
                text = card.get("text") or ""
                job_id = str(card.get("job_id") or "")
                if not job_id and marker:
                    before = job_id_from_href(page.url) or ""
                    try:
                        page.locator(f'[data-jss-card="{marker}"]').first.scroll_into_view_if_needed()
                        page.locator(f'[data-jss-card="{marker}"]').first.click(timeout=3000)
                        page.wait_for_function(
                            """(prev) => {
                              const id = new URL(location.href).searchParams.get('currentJobId') || '';
                              return Boolean(id) && id !== prev;
                            }""",
                            arg=before,
                            timeout=2500,
                        )
                    except Exception:
                        pass
                    after = job_id_from_href(page.url) or ""
                    if after and after != before:
                        job_id = after
                    elif after and not found:
                        job_id = after
                if not job_id or job_id in seen:
                    continue
                seen.add(job_id)
                found.append(
                    {
                        "job_id": job_id,
                        "text": text,
                        "url": f"https://www.linkedin.com/jobs/view/{job_id}",
                    }
                )
                new_this_round += 1
                if len(found) >= PAGE1_LIMIT:
                    return parse_signed_in_cards(found)
            self._scroll_results_once(page)
            if found and new_this_round == 0:
                break
        return parse_signed_in_cards(found)

    def _scroll_results_once(self, page: Page) -> None:
        page.evaluate(
            """() => {
              const cards = document.querySelectorAll('[data-jss-card], [componentkey^="job-card-component-ref-"], [data-occludable-job-id], .job-card-container, .base-search-card');
              const last = cards[cards.length - 1];
              if (last) last.scrollIntoView({block: 'end'});
              const root = document.querySelector('[componentkey="SearchResultsMainContent"], [data-testid="lazy-column"]') || document.body;
              const scrollers = [...root.querySelectorAll('div')].filter((el) => el.scrollHeight > el.clientHeight + 80);
              scrollers.sort((a, b) => b.scrollHeight - a.scrollHeight);
              if (scrollers[0]) scrollers[0].scrollTop += 1600;
              else window.scrollBy(0, 1600);
            }"""
        )
        page.wait_for_timeout(400)

    def _save_debug(self, page: Page) -> str:
        folder = DATA_DIR / "linkedin-debug"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            page.screenshot(path=str(folder / "last-search.png"), full_page=True)
        except Exception:
            pass
        try:
            (folder / "last-search.html").write_text(page.content(), encoding="utf-8")
            (folder / "last-search.txt").write_text(page.inner_text("body")[:20000], encoding="utf-8")
            (folder / "last-search-url.txt").write_text(page.url, encoding="utf-8")
        except Exception:
            pass
        return str(folder)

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
