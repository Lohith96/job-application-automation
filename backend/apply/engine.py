from __future__ import annotations

import queue
import random
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from ..db import daily_apply_count, get_job, increment_daily_apply, log_apply_event, update_job
from ..linkedin_signed import SESSION, is_linkedin_url
from ..paths import DATA_DIR
from ..settings_store import load_config, load_profile
from .answers import load_answers, normalize_question, remember_answers, remembered_answer


def uses_shared_linkedin_browser(url: str) -> bool:
    return is_linkedin_url(url)


def linkedin_job_id(url: str) -> str:
    match = re.search(r"/jobs/view/(\d+)", url or "")
    if match:
        return match.group(1)
    match = re.search(r"[?&]currentJobId=(\d+)", url or "")
    return match.group(1) if match else ""

WALL_PATTERNS = {
    "signin": [
        r"sign in",
        r"log in",
        r"login",
        r"sign-in",
        r"welcome back",
    ],
    "signup": [
        r"sign up",
        r"create (an )?account",
        r"register",
        r"join now",
        r"new to linkedin",
    ],
    "2fa": [
        r"two[- ]factor",
        r"\b2fa\b",
        r"verification code",
        r"one[- ]time (code|password)",
        r"authenticator",
        r"enter the code",
    ],
    "captcha": [
        r"captcha",
        r"i'?m not a robot",
        r"verify you are human",
        r"unusual traffic",
        r"hcaptcha",
        r"recaptcha",
    ],
}


def detect_wall(text: str, url: str = "") -> str | None:
    blob = f"{url} {text}".lower()
    # Prefer stronger signals first.
    for kind in ("captcha", "2fa", "signup", "signin"):
        for pat in WALL_PATTERNS[kind]:
            if re.search(pat, blob):
                # Avoid false positives on pages that merely mention "sign in" in a footer
                # while the application form is already visible.
                if kind in {"signin", "signup"}:
                    if re.search(r"type=[\"']password[\"']", blob) or "password" in blob:
                        return kind
                    if any(tok in url.lower() for tok in ("login", "signin", "signup", "auth")):
                        return kind
                    continue
                return kind
    if any(tok in url.lower() for tok in ("/login", "/signin", "/sign-in", "/auth")):
        return "signin"
    if any(tok in url.lower() for tok in ("/signup", "/register", "/sign-up")):
        return "signup"
    return None


@dataclass
class ApplyState:
    status: str = "idle"
    job_id: str = ""
    message: str = ""
    wall: str | None = None
    confirmation: str = ""
    screenshot: str = ""
    live_screenshot: str = ""
    live_stamp: int = 0
    questions: list[str] = field(default_factory=list)
    review: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "job_id": self.job_id,
            "message": self.message,
            "wall": self.wall,
            "confirmation": self.confirmation,
            "screenshot": self.screenshot,
            "live_screenshot": self.live_screenshot,
            "live_stamp": self.live_stamp,
            "questions": self.questions,
            "review": self.review,
            "events": self.events,
        }


class ApplyEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.state = ApplyState()
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._resume_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._apply_url: str = ""
        self._resume_path: str = ""
        self._jd: str = ""
        self._answers: dict[str, str] = {}
        self._review_edits: dict[str, str] = {}
        self._headed = True
        self._user_actions: queue.Queue = queue.Queue()
        self._shared_linkedin = False
        self._owns_browser = True
        self._apply_done = threading.Event()
        self._apply_done.set()

    def run_on_page(self, fn: Callable[[Page], Any], timeout: float = 30.0) -> Any:
        """Run a callback on the Playwright thread while a session is paused or active."""
        done = threading.Event()
        box: dict[str, Any] = {}
        self._user_actions.put((fn, done, box))
        if not done.wait(timeout):
            raise TimeoutError("Timed out waiting for the apply browser thread")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _drain_user_actions(self, page: Page) -> None:
        while True:
            try:
                fn, done, box = self._user_actions.get_nowait()
            except queue.Empty:
                return
            try:
                box["value"] = fn(page)
            except Exception as exc:
                box["error"] = exc
            done.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.state.to_dict()

    def _set(self, **kwargs: Any) -> None:
        with self._lock:
            for key, value in kwargs.items():
                setattr(self.state, key, value)
            if "message" in kwargs:
                self.state.events.append(
                    {"status": self.state.status, "message": str(kwargs["message"])}
                )

    def start(
        self,
        *,
        job_id: str,
        apply_url: str,
        resume_path: str,
        jd_text: str,
        answers: dict[str, str] | None = None,
        headless: bool | None = None,
    ) -> dict[str, Any]:
        cfg = load_config()
        cap = int(cfg.get("apply_daily_cap") or 25)
        if daily_apply_count() >= cap:
            raise RuntimeError(f"Daily apply cap of {cap} reached")
        if self._apply_running():
            if self.state.status in {"applied", "error", "stopped", "idle"}:
                self.stop()
            else:
                raise RuntimeError("An apply session is already running")
        self._resume_event.clear()
        self._stop_event.clear()
        self._apply_url = apply_url
        self._resume_path = resume_path
        self._jd = jd_text
        self._answers = answers or {}
        headed = True if headless is None else (not headless)
        if headless is None:
            headed = bool(cfg.get("headed_browser", True))
        self._headed = headed
        self._shared_linkedin = uses_shared_linkedin_browser(apply_url)
        self._owns_browser = not self._shared_linkedin
        launching = (
            "Opening the application in the signed-in LinkedIn window"
            if self._shared_linkedin
            else "Opening the application browser in front of you"
        )
        self.state = ApplyState(
            status="launching",
            job_id=job_id,
            message=launching,
        )
        self._apply_done.clear()
        if self._shared_linkedin:
            SESSION.enqueue(lambda: self._run_shared(headless=not headed))
            self._thread = None
        else:
            self._thread = threading.Thread(
                target=self._run_owned,
                kwargs={"headless": not headed},
                daemon=True,
            )
            self._thread.start()
        return self.snapshot()

    def _apply_running(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        return self._shared_linkedin and not self._apply_done.is_set()

    def resume_after_user(self) -> dict[str, Any]:
        self._resume_event.set()
        self._set(status="resuming", message="Resuming after user completed the wall")
        return self.snapshot()

    def submit_answers(self, answers: dict[str, str]) -> dict[str, Any]:
        cleaned = {str(question): str(answer).strip() for question, answer in (answers or {}).items() if str(answer).strip()}
        if not cleaned:
            raise RuntimeError("Enter an answer for each question")
        remember_answers(cleaned)
        self._answers.update(cleaned)
        self._resume_event.set()
        self._set(status="resuming", message="Saved your answers and continuing the application", questions=[])
        return self.snapshot()

    def approve_review(self, fields: dict[str, str] | None = None) -> dict[str, Any]:
        if self.state.status != "review":
            raise RuntimeError("There is no application review waiting for approval")
        cleaned = {
            str(label): str(value).strip()
            for label, value in (fields or {}).items()
            if str(label).strip()
        }
        self._review_edits = cleaned
        self._resume_event.set()
        self._set(status="resuming", message="Review approved. Submitting the application", review={})
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        self._resume_event.set()
        if self._owns_browser:
            self._cleanup()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=15)
        elif self._shared_linkedin and not self._apply_done.is_set():
            self._apply_done.wait(timeout=15)
        self._set(status="stopped", message="Apply session stopped")
        return self.snapshot()

    def _pace(self) -> None:
        cfg = load_config()
        lo = int(cfg.get("apply_delay_ms_min") or 450)
        hi = int(cfg.get("apply_delay_ms_max") or 1400)
        if hi < lo:
            hi = lo
        time.sleep(random.uniform(lo, hi) / 1000.0)

    def _follow_apply_page(self, page: Page, before: list[Page] | None = None) -> Page:
        pages = self._open_pages(page)
        if not pages:
            return page
        nxt = page
        if before is not None:
            newcomers = [item for item in pages if item not in before]
            if newcomers:
                nxt = newcomers[-1]
        elif page.is_closed():
            nxt = pages[-1]
        if nxt is not page:
            try:
                nxt.bring_to_front()
            except Exception:
                pass
            self._page = nxt
            if self._shared_linkedin:
                SESSION._page = nxt
                SESSION._set(page_url=nxt.url)
        return nxt

    def _attach_shared_linkedin(self) -> Page:
        if not SESSION.on_browser_thread():
            raise RuntimeError("LinkedIn apply must run on the signed-in browser thread")
        page = SESSION.prepare_apply_page()
        self._context = SESSION._context
        self._playwright = None
        self._page = page
        self._owns_browser = False
        return page

    def _launch(self, headless: bool) -> Page:
        profile = DATA_DIR / "browser" / "apply"
        profile.mkdir(parents=True, exist_ok=True)
        self._playwright = sync_playwright().start()
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile),
            "headless": headless,
            "viewport": {"width": 1280, "height": 900},
            "accept_downloads": True,
        }
        if not headless:
            launch_kwargs["slow_mo"] = 180
            launch_kwargs["args"] = ["--start-maximized"]
        self._context = self._playwright.chromium.launch_persistent_context(**launch_kwargs)
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page = page
        self._owns_browser = True
        if not headless:
            try:
                page.bring_to_front()
            except Exception:
                pass
        return page

    def _capture_live(self, page: Page) -> None:
        if not self.state.job_id:
            return
        shot = DATA_DIR / "screenshots" / f"{self.state.job_id}_live.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        try:
            form = page.locator("form").first
            if form.count():
                form.screenshot(path=str(shot))
            else:
                page.screenshot(path=str(shot), full_page=False)
        except Exception:
            try:
                page.screenshot(path=str(shot), full_page=False)
            except Exception:
                return
        with self._lock:
            self.state.live_screenshot = str(shot)
            self.state.screenshot = str(shot)
            self.state.live_stamp = int(time.time() * 1000)

    def _write_value(self, el: Any, value: str) -> None:
        text = str(value)
        if self._headed:
            el.click()
            el.fill("")
            el.press_sequentially(text, delay=18)
        else:
            el.fill(text)

    def _cleanup(self) -> None:
        if not self._owns_browser:
            self._page = None
            self._context = None
            self._playwright = None
            SESSION.release_apply()
            return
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

    def _linkedin_wall(self, page: Page, wall: str | None) -> str | None:
        if not wall or not self._shared_linkedin:
            return wall
        if not is_linkedin_url(page.url or ""):
            return wall
        url = (page.url or "").lower()
        signed_out_url = any(
            tok in url
            for tok in ("/login", "/checkpoint", "/signup", "/uas/login", "/authwall", "/sign-in")
        )
        try:
            signed_in = SESSION._cookies_signed_in()
        except Exception:
            signed_in = False
        if signed_in and not signed_out_url:
            if wall in {"signin", "signup"}:
                return None
            if wall == "captcha":
                challenge = page.locator(
                    "iframe[src*='captcha'], iframe[src*='recaptcha'], iframe[title*='captcha'], #captcha-internal"
                )
                if challenge.count() == 0:
                    return None
            if wall == "2fa":
                challenge = page.locator(
                    "input[name*='pin'], input[id*='verification'], input[autocomplete='one-time-code'], "
                    "input[name*='otp'], #input__email_verification_pin"
                )
                visible_text = ""
                try:
                    visible_text = (page.inner_text("body") or "").lower()
                except Exception:
                    visible_text = ""
                real_prompt = any(
                    token in visible_text
                    for token in (
                        "two-factor",
                        "two factor",
                        "verification code",
                        "enter the code",
                        "authenticator",
                    )
                )
                if challenge.count() == 0 and not real_prompt:
                    return None
        return wall

    def _page_text(self, page: Page) -> str:
        try:
            html = page.content()
        except Exception:
            html = ""
        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
        return f"{html}\n{text}"

    def _wait_if_wall(self, page: Page) -> None:
        while not self._stop_event.is_set():
            wall = detect_wall(self._page_text(page), page.url)
            # If the application form is already present, do not treat footer sign-in as a wall.
            if wall and page.locator("input[type='file'], form#apply-form, form[action*='apply']").count():
                if wall in {"signin", "signup"} and page.locator("input[type='password']").count() == 0:
                    wall = None
            if wall == "captcha":
                challenge = page.locator(
                    "iframe[src*='captcha'], iframe[src*='recaptcha'], iframe[title*='captcha'], #captcha-internal"
                )
                if challenge.count() == 0:
                    wall = "signin" if page.locator("input[type='password']").count() else None
            wall = self._linkedin_wall(page, wall)
            if not wall:
                return
            shot = DATA_DIR / "screenshots" / f"{self.state.job_id}_wall.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:
                pass
            self._capture_live(page)
            try:
                page.bring_to_front()
            except Exception:
                pass
            self._set(
                status="paused",
                wall=wall,
                message=(
                    f"Paused for {wall}. Complete sign-in/sign-up/2FA/CAPTCHA in the "
                    "visible browser window, then click Resume."
                ),
                screenshot=str(shot),
            )
            log_apply_event(self.state.job_id, "paused", wall)
            while not self._resume_event.is_set() and not self._stop_event.is_set():
                self._drain_user_actions(page)
                self._capture_live(page)
                self._resume_event.wait(0.4)
            self._resume_event.clear()
            self._drain_user_actions(page)
            if self._stop_event.is_set():
                return
            self._set(status="checking", wall=None, message="Checking whether the wall is cleared")
            page.wait_for_timeout(800)

    def _fill_profile(self, page: Page) -> None:
        profile = load_profile()
        mapping = [
            (["name", "full_name", "fullname", "applicant"], profile.get("full_name")),
            (["email", "e-mail"], profile.get("email")),
            (["phone", "mobile", "tel"], profile.get("phone")),
            (["linkedin"], profile.get("linkedin_url")),
            (["location", "city"], profile.get("location")),
            (["salary", "compensation"], profile.get("salary_expectation")),
            (["authorization", "work auth", "eligible"], profile.get("work_authorization")),
            (["relocat"], profile.get("relocation_preferences")),
            (["notice"], profile.get("notice_period")),
            (["website", "portfolio"], profile.get("website")),
            (["years", "experience"], profile.get("years_of_experience")),
        ]
        inputs = page.locator("input, textarea, select")
        count = inputs.count()
        for i in range(count):
            el = inputs.nth(i)
            try:
                tag = el.evaluate("e => e.tagName.toLowerCase()")
                typ = (el.get_attribute("type") or "").lower()
                if typ in {"hidden", "submit", "button", "file", "checkbox", "radio"}:
                    continue
                if self._non_application_field(el):
                    continue
                ident = " ".join(
                    filter(
                        None,
                        [
                            el.get_attribute("name"),
                            el.get_attribute("id"),
                            el.get_attribute("placeholder"),
                            el.get_attribute("aria-label"),
                            el.get_attribute("autocomplete"),
                        ],
                    )
                ).lower()
                label_text = ""
                try:
                    label_text = el.evaluate(
                        """e => {
                          const id = e.id;
                          if (id) {
                            const lab = document.querySelector(`label[for="${id}"]`);
                            if (lab) return lab.innerText;
                          }
                          const parent = e.closest('label');
                          return parent ? parent.innerText : '';
                        }"""
                    )
                except Exception:
                    label_text = ""
                hay = f"{ident} {label_text}".lower()
                value = None
                for keys, candidate in mapping:
                    if candidate and any(k in hay for k in keys):
                        value = str(candidate)
                        break
                if value:
                    if tag == "select":
                        try:
                            el.select_option(label=value)
                        except Exception:
                            pass
                    else:
                        self._write_value(el, value)
                    self._capture_live(page)
                    self._pace()
            except Exception:
                continue

        # Sponsorship / relocation radios or selects
        sponsorship = "no" if not profile.get("requires_sponsorship") else "yes"
        for sel in page.locator("select").all():
            try:
                name = ((sel.get_attribute("name") or "") + (sel.get_attribute("id") or "")).lower()
                if "sponsor" in name:
                    sel.select_option(label=re.compile(sponsorship, re.I))
            except Exception:
                pass

    def _upload_resume(self, page: Page, resume_path: str) -> None:
        file_inputs = page.locator("input[type='file']")
        if file_inputs.count() == 0:
            return
        file_inputs.first.set_input_files(resume_path)
        self._capture_live(page)
        self._pace()

    def _question_label(self, el: Any) -> str:
        try:
            label = el.evaluate(
                """e => {
                  const id = e.id;
                  if (id) {
                    const lab = document.querySelector(`label[for="${id}"]`);
                    if (lab) return lab.innerText;
                  }
                  const parent = e.closest('label');
                  if (parent) return parent.innerText;
                  return e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('name') || '';
                }"""
            )
        except Exception:
            label = el.get_attribute("name") or "question"
        return re.sub(r"\s+", " ", str(label or "question")).strip()

    def _known_answer(self, question: str, profile: dict[str, Any]) -> str:
        wanted = normalize_question(question)
        for key, value in self._answers.items():
            if normalize_question(key) == wanted and str(value).strip():
                return str(value).strip()
        remembered = remembered_answer(question)
        if remembered:
            return remembered
        return self._profile_answer(question, profile)

    def _linkedin_chrome_field(self, el: Any) -> bool:
        try:
            href = str(el.evaluate("e => e.ownerDocument.location.href") or "")
        except Exception:
            href = ""
        if href and not is_linkedin_url(href):
            return False
        if not self._shared_linkedin and not is_linkedin_url(href):
            return False
        try:
            return bool(
                el.evaluate(
                    """e => {
                      if (e.closest('header, nav, footer, [role="banner"], .global-nav, .msg-overlay-list-bubble')) return true;
                      const hay = [
                        e.getAttribute('placeholder') || '',
                        e.getAttribute('aria-label') || '',
                        e.getAttribute('name') || '',
                        e.getAttribute('id') || '',
                      ].join(' ').toLowerCase();
                      return hay.includes('looking for') || hay.includes('search') || hay.includes('language');
                    }"""
                )
            )
        except Exception:
            return False

    def _non_application_field(self, el: Any) -> bool:
        if self._linkedin_chrome_field(el):
            return True
        try:
            return bool(
                el.evaluate(
                    """e => {
                      const hay = [
                        e.getAttribute('placeholder') || '',
                        e.getAttribute('aria-label') || '',
                        e.getAttribute('name') || '',
                        e.getAttribute('id') || '',
                        e.closest('label') ? e.closest('label').innerText : '',
                      ].join(' ').toLowerCase();
                      return /search|keyword|postal|job alert|cookie|chat|reply/.test(hay);
                    }"""
                )
            )
        except Exception:
            return False

    def _page_body(self, page: Page) -> str:
        try:
            return page.inner_text("body") or ""
        except Exception:
            return ""

    def _easy_apply_open(self, page: Page) -> bool:
        try:
            return bool(
                page.locator(
                    ".jobs-easy-apply-modal, .jobs-easy-apply-content, [data-test-modal-id='easy-apply-modal']"
                ).count()
            )
        except Exception:
            return False

    def _has_application_form(self, page: Page) -> bool:
        try:
            if page.locator("input[type='password']").count():
                return False
            if page.locator("form#apply-form, form[action*='apply']").count():
                return True
            files = page.locator("input[type='file']")
            for i in range(files.count()):
                try:
                    if files.nth(i).evaluate("e => !!e.closest('form')"):
                        return True
                except Exception:
                    continue
            if self._easy_apply_open(page):
                return True
        except Exception:
            return False
        filled = 0
        try:
            loc = page.locator("input, textarea, select")
            for i in range(min(loc.count(), 40)):
                el = loc.nth(i)
                try:
                    typ = (el.get_attribute("type") or "text").lower()
                    if typ in {"hidden", "submit", "button", "checkbox", "radio", "file"}:
                        continue
                    if self._non_application_field(el):
                        continue
                    hay = " ".join(
                        filter(
                            None,
                            [
                                el.get_attribute("name"),
                                el.get_attribute("id"),
                                el.get_attribute("placeholder"),
                                el.get_attribute("aria-label"),
                                el.get_attribute("type"),
                            ],
                        )
                    ).lower()
                    applicant = any(
                        token in hay
                        for token in ("email", "phone", "mobile", "name", "resume", "linkedin", "applicant")
                    )
                    if el.is_visible() and applicant:
                        filled += 1
                except Exception:
                    continue
        except Exception:
            return False
        return filled >= 1

    def _share_profile_continue(self, page: Page) -> Any | None:
        if self._easy_apply_open(page):
            return None
        body = self._page_body(page).lower()
        on_linkedin = is_linkedin_url(page.url or "")
        share_modal = "share your profile" in body
        dialog_continue = False
        try:
            dialog_continue = bool(
                page.locator(
                    "[role='dialog'] button:has-text('Continue'), [role='dialog'] a:has-text('Continue'), "
                    ".artdeco-modal button:has-text('Continue'), .artdeco-modal a:has-text('Continue')"
                ).count()
            )
        except Exception:
            dialog_continue = False
        if not share_modal and not (on_linkedin and dialog_continue):
            return None
        selectors = [
            "[role='dialog'] button:has-text('Continue')",
            "[role='dialog'] a:has-text('Continue')",
            ".artdeco-modal button:has-text('Continue')",
            ".artdeco-modal a:has-text('Continue')",
            "button:has-text('Continue')",
            "a:has-text('Continue')",
        ]
        for sel in selectors:
            loc = page.locator(sel)
            try:
                count = loc.count()
            except Exception:
                continue
            for i in range(count):
                btn = loc.nth(i)
                try:
                    if btn.is_visible():
                        return btn
                except Exception:
                    continue
        return None

    def _visible_apply_button(self, page: Page) -> Any | None:
        selectors = [
            "[role='menuitem']:has-text('Apply Now')",
            "[role='menu'] a:has-text('Apply Now')",
            "[role='menu'] button:has-text('Apply Now')",
            "button[aria-label*='Apply on company website']",
            "button.jobs-apply-button",
            "button:has-text('Easy Apply')",
            "a:has-text('Easy Apply')",
            "button:has-text('Apply now')",
            "a:has-text('Apply now')",
            "button:has-text('Apply')",
            "a:has-text('Apply')",
        ]
        for sel in selectors:
            loc = page.locator(sel)
            try:
                count = loc.count()
            except Exception:
                continue
            for i in range(count):
                btn = loc.nth(i)
                try:
                    label = (btn.inner_text() or "").strip().lower()
                    aria = (btn.get_attribute("aria-label") or "").strip().lower()
                    hay = f"{label} {aria}"
                    if "save" in hay or "saved" in hay or "linkedin" in hay:
                        continue
                    if btn.is_visible():
                        return btn
                except Exception:
                    continue
        return None

    def _open_pages(self, page: Page) -> list[Page]:
        context = self._context or page.context
        try:
            return [item for item in context.pages if not item.is_closed()]
        except Exception:
            return [page]

    def _wait_for_handoff_page(self, page: Page, before: list[Page], timeout_ms: int = 12000) -> Page:
        deadline = time.time() + (timeout_ms / 1000.0)
        while time.time() < deadline:
            pages = self._open_pages(page)
            newcomers = [item for item in pages if item not in before]
            if newcomers:
                nxt = newcomers[-1]
                try:
                    nxt.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:
                    pass
                return self._follow_apply_page(nxt, before)
            try:
                if page.is_closed():
                    return self._follow_apply_page(page, before)
            except Exception:
                return self._follow_apply_page(page, before)
            current = page.url or ""
            if current and not is_linkedin_url(current) and "offsite-job" not in current:
                return page
            page.wait_for_timeout(250)
        return self._follow_apply_page(page, before)

    def _click_continue_handoff(self, page: Page) -> Page:
        btn = self._share_profile_continue(page)
        if btn is None:
            return page
        self._set(status="opening", message="Clicking Continue to open the company job posting")
        log_apply_event(self.state.job_id, "continue", page.url or "")
        before = self._open_pages(page)
        clicked = False
        try:
            with page.expect_popup(timeout=8000) as popup_info:
                btn.click()
                clicked = True
            nxt = popup_info.value
            try:
                nxt.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                pass
            try:
                nxt.bring_to_front()
            except Exception:
                pass
            self._page = nxt
            if self._shared_linkedin:
                SESSION._page = nxt
                SESSION._set(page_url=nxt.url)
            log_apply_event(self.state.job_id, "company_posting", nxt.url or "")
            return nxt
        except Exception:
            if not clicked:
                try:
                    btn.click()
                except Exception:
                    pass
            self._pace()
            nxt = self._wait_for_handoff_page(page, before)
            log_apply_event(self.state.job_id, "company_posting", nxt.url or "")
            return nxt

    def _dismiss_cookie_banner(self, page: Page) -> None:
        body = self._page_body(page).lower()
        if "cookie" not in body:
            return
        for sel in (
            "button:has-text('Accept')",
            "button:has-text('Accept all')",
            "button:has-text('I agree')",
            "button:has-text('Allow all')",
        ):
            loc = page.locator(sel)
            try:
                if loc.count() and loc.first.is_visible():
                    loc.first.click()
                    page.wait_for_timeout(300)
                    return
            except Exception:
                continue

    def _click_apply_button(self, page: Page) -> Page:
        if self._has_application_form(page):
            return page
        btn = self._visible_apply_button(page)
        if btn is None:
            return page
        self._set(status="opening", message="Clicking Apply to start the application")
        log_apply_event(self.state.job_id, "apply_click", page.url or "")
        before = self._open_pages(page)
        try:
            btn.click()
        except Exception:
            return page
        self._pace()
        page.wait_for_timeout(600)
        pages = self._open_pages(page)
        newcomers = [item for item in pages if item not in before]
        if newcomers:
            return self._wait_for_handoff_page(page, before, timeout_ms=4000)
        return page

    def _click_apply_now_choice(self, page: Page) -> Page:
        if self._has_application_form(page):
            return page
        target = None
        for sel in (
            "[role='menuitem']:has-text('Apply Now')",
            "[role='menu'] a:has-text('Apply Now')",
            "[role='menu'] button:has-text('Apply Now')",
            "a:has-text('Apply Now')",
        ):
            loc = page.locator(sel)
            try:
                for i in range(loc.count()):
                    item = loc.nth(i)
                    label = ((item.inner_text() or "") + " " + (item.get_attribute("aria-label") or "")).lower()
                    if "linkedin" in label:
                        continue
                    if item.is_visible():
                        target = item
                        break
            except Exception:
                continue
            if target is not None:
                break
        if target is None:
            toggle = page.locator("button:has-text('Apply Now')").last
            toggle_box = None
            try:
                if toggle.count():
                    toggle_box = toggle.bounding_box()
            except Exception:
                toggle_box = None
            loc = page.get_by_text(re.compile(r"^\s*Apply Now\s*$", re.I))
            try:
                count = loc.count()
            except Exception:
                count = 0
            for i in range(count):
                item = loc.nth(i)
                try:
                    if not item.is_visible():
                        continue
                    box = item.bounding_box()
                    if toggle_box and box and box["y"] < toggle_box["y"] - 4:
                        target = item
                        break
                except Exception:
                    continue
        if target is None:
            return page
        before = self._open_pages(page)
        start_url = page.url or ""
        try:
            target.click()
        except Exception:
            return page
        log_apply_event(self.state.job_id, "apply_click", start_url)
        self._pace()
        deadline = time.time() + 20
        nxt = page
        while time.time() < deadline:
            pages = self._open_pages(page)
            newcomers = [item for item in pages if item not in before]
            if newcomers:
                nxt = self._follow_apply_page(newcomers[-1], before)
                break
            try:
                if (page.url or "") != start_url or self._has_application_form(page):
                    nxt = page
                    break
            except Exception:
                pass
            page.wait_for_timeout(250)
        try:
            nxt.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        return nxt

    def _still_on_linkedin_job(self, page: Page) -> bool:
        url = page.url or ""
        if not is_linkedin_url(url):
            return False
        if self._has_application_form(page) or self._easy_apply_open(page):
            return False
        if self._share_profile_continue(page) is not None:
            return True
        return "/jobs/" in url

    def _open_application(self, page: Page) -> Page:
        page = self._click_apply_button(page)
        self._capture_live(page)
        for _ in range(16):
            if self._share_profile_continue(page) is not None:
                break
            if self._easy_apply_open(page):
                break
            if not is_linkedin_url(page.url or "") and self._has_application_form(page):
                break
            if not is_linkedin_url(page.url or "") and "offsite-job" not in (page.url or ""):
                break
            page.wait_for_timeout(300)
        for _ in range(8):
            if self._share_profile_continue(page) is None:
                break
            page = self._click_continue_handoff(page)
            self._capture_live(page)
            if not is_linkedin_url(page.url or "") or self._has_application_form(page):
                break
            page.wait_for_timeout(400)
        if self._share_profile_continue(page) is not None:
            page = self._click_continue_handoff(page)
            self._capture_live(page)
        self._dismiss_cookie_banner(page)
        if not self._has_application_form(page):
            page = self._click_apply_button(page)
            self._capture_live(page)
            self._dismiss_cookie_banner(page)
            if self._share_profile_continue(page) is not None:
                page = self._click_continue_handoff(page)
                self._capture_live(page)
            page = self._click_apply_now_choice(page)
            self._capture_live(page)
            for _ in range(30):
                if self._has_application_form(page) or self._easy_apply_open(page):
                    break
                page.wait_for_timeout(300)
            if (
                not is_linkedin_url(page.url or "")
                and not self._has_application_form(page)
                and page.locator("input[type='password']").count() == 0
            ):
                raise RuntimeError(f"The company application form did not open. Current page: {page.url}")
        started_id = linkedin_job_id(self._apply_url)
        current_id = linkedin_job_id(page.url or "")
        if started_id and current_id and started_id != current_id:
            raise RuntimeError(
                "Apply with AI left the original LinkedIn job. It needs to click Continue and open that company posting."
            )
        if self._still_on_linkedin_job(page):
            raise RuntimeError(
                "Still on the LinkedIn job page. Apply with AI needs to click Continue and open the company posting."
            )
        if not is_linkedin_url(page.url or ""):
            log_apply_event(self.state.job_id, "company_posting", page.url or "")
        return page

    def _screening_fields(self, page: Page) -> list[Any]:
        fields: list[Any] = []
        for selector in ("textarea", "input"):
            loc = page.locator(selector)
            for i in range(loc.count()):
                el = loc.nth(i)
                try:
                    if selector == "input":
                        typ = (el.get_attribute("type") or "text").lower()
                        if typ not in {"text", "search", "url", "tel", "email", ""}:
                            continue
                    if self._non_application_field(el):
                        continue
                    fields.append(el)
                except Exception:
                    continue
        return fields

    def _answer_questions(self, page: Page) -> None:
        profile = load_profile()
        while True:
            pending: list[str] = []
            for el in self._screening_fields(page):
                try:
                    current = el.input_value()
                    if current.strip():
                        continue
                    label = self._question_label(el)
                    answer = self._known_answer(label, profile)
                    if answer:
                        self._write_value(el, answer)
                        self._capture_live(page)
                        self._pace()
                    elif label and label not in pending:
                        pending.append(label)
                except Exception:
                    continue
            if not pending:
                self._set(questions=[])
                return
            self._resume_event.clear()
            self._set(
                status="questions",
                message="Answer these application questions. The app will remember them for later applications.",
                questions=pending,
                wall=None,
            )
            log_apply_event(self.state.job_id, "questions", "; ".join(pending))
            while not self._resume_event.is_set() and not self._stop_event.is_set():
                self._drain_user_actions(page)
                self._capture_live(page)
                self._resume_event.wait(0.4)
            if self._stop_event.is_set():
                return
            self._set(status="filling", message="Filling your saved answers", questions=[])

    def _profile_answer(self, question: str, profile: dict[str, Any]) -> str:
        q = (question or "").lower()
        if "sponsor" in q:
            return "No" if not profile.get("requires_sponsorship") else "Yes"
        if "authoriz" in q or "eligible" in q:
            return str(profile.get("work_authorization") or "")
        if "relocat" in q:
            return str(profile.get("relocation_preferences") or "")
        if "salary" in q or "compensation" in q:
            return str(profile.get("salary_expectation") or "")
        if "notice" in q:
            return str(profile.get("notice_period") or "")
        if "years" in q and "experience" in q:
            return str(profile.get("years_of_experience") or "")
        return ""

    def _form_fields(self, page: Page) -> list[dict[str, str]]:
        fields: list[dict[str, str]] = []
        loc = page.locator("input, textarea, select")
        for i in range(loc.count()):
            el = loc.nth(i)
            try:
                tag = el.evaluate("e => e.tagName.toLowerCase()")
                typ = (el.get_attribute("type") or "").lower()
                if typ in {"hidden", "submit", "button", "file", "checkbox", "radio", "password"}:
                    continue
                if self._non_application_field(el):
                    continue
                label = self._question_label(el)
                if tag == "select":
                    value = el.input_value()
                else:
                    value = el.input_value()
                fields.append({"label": label or f"field {i + 1}", "value": value or ""})
            except Exception:
                continue
        return fields

    def _apply_review_edits(self, page: Page) -> None:
        if not self._review_edits:
            return
        loc = page.locator("input, textarea, select")
        for i in range(loc.count()):
            el = loc.nth(i)
            try:
                typ = (el.get_attribute("type") or "").lower()
                if typ in {"hidden", "submit", "button", "file", "checkbox", "radio", "password"}:
                    continue
                label = self._question_label(el)
                if label not in self._review_edits:
                    continue
                value = self._review_edits[label]
                tag = el.evaluate("e => e.tagName.toLowerCase()")
                if tag == "select":
                    try:
                        el.select_option(label=value)
                    except Exception:
                        pass
                else:
                    self._write_value(el, value)
                if value:
                    self._answers[label] = value
            except Exception:
                continue
        stored = load_answers()
        remember_answers(
            {
                label: value
                for label, value in self._review_edits.items()
                if value and normalize_question(label) in stored
            }
        )
        self._review_edits = {}

    def _wait_for_review(self, page: Page) -> None:
        job = get_job(self.state.job_id) or {}
        shot = DATA_DIR / "screenshots" / f"{self.state.job_id}_review.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        try:
            form = page.locator("form").first
            if form.count():
                form.screenshot(path=str(shot))
            else:
                page.screenshot(path=str(shot), full_page=True)
        except Exception:
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:
                pass
        review = {
            "company": job.get("company") or "",
            "role": job.get("role") or "",
            "resume": Path(self._resume_path).name,
            "fields": self._form_fields(page),
            "screenshot": str(shot) if shot.exists() else "",
        }
        self._resume_event.clear()
        self._review_edits = {}
        self._set(
            status="review",
            message="Review this application. It will submit only after you approve it.",
            review=review,
            screenshot=str(shot) if shot.exists() else "",
            questions=[],
            wall=None,
        )
        log_apply_event(self.state.job_id, "review", "Waiting for approval before submit")
        self._capture_live(page)
        if self._headed:
            try:
                page.bring_to_front()
            except Exception:
                pass
        while not self._resume_event.is_set() and not self._stop_event.is_set():
            self._drain_user_actions(page)
            self._capture_live(page)
            self._resume_event.wait(0.4)
        if self._stop_event.is_set():
            return
        self._apply_review_edits(page)
        self._capture_live(page)
        self._set(status="filling", message="Applying the approved review", review={})

    def _submit(self, page: Page) -> None:
        candidates = [
            "button[type='submit']",
            "input[type='submit']",
            "button:has-text('Submit')",
            "button:has-text('Apply')",
            "button:has-text('Send application')",
        ]
        if self._still_on_linkedin_job(page):
            raise RuntimeError("Refusing to submit from the LinkedIn job page")
        for sel in candidates:
            loc = page.locator(sel)
            if loc.count():
                loc.first.click()
                self._pace()
                return
        raise RuntimeError("Could not find a submit/apply button")

    def _confirmation(self, page: Page) -> str:
        page.wait_for_timeout(800)
        text = ""
        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
        return text[:2000]

    def _run_owned(self, headless: bool) -> None:
        try:
            self._run(headless=headless)
        finally:
            self._apply_done.set()

    def _run_shared(self, headless: bool) -> None:
        try:
            self._run(headless=headless)
        finally:
            SESSION.release_apply()
            self._apply_done.set()

    def _run(self, headless: bool) -> None:
        job_id = self.state.job_id
        try:
            if self._shared_linkedin:
                page = self._attach_shared_linkedin()
            else:
                page = self._launch(headless=headless)
            log_apply_event(job_id, "launch", self._apply_url)
            opening = (
                "Opening the application in the signed-in LinkedIn window"
                if self._shared_linkedin
                else "Opening the application in the visible browser"
            )
            self._set(status="opening", message=opening)
            page.goto(self._apply_url, wait_until="domcontentloaded", timeout=60000)
            if self._shared_linkedin:
                SESSION._set(page_url=page.url)
            self._capture_live(page)
            if self._headed:
                try:
                    page.bring_to_front()
                except Exception:
                    pass
            self._pace()
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            # LinkedIn offsite Apply opens Share your profile. Click Continue and
            # follow the company posting instead of treating the job page as the form.
            page = self._open_application(page)
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            if page.locator("input[type='password']").count():
                raise RuntimeError("Sign-in is still required before the application form can be filled.")
            if (
                not self._has_application_form(page)
                and not self._easy_apply_open(page)
            ):
                raise RuntimeError("The application form did not open.")
            self._set(status="filling", message="Filling profile fields in the visible browser")
            self._fill_profile(page)
            self._capture_live(page)
            self._set(status="uploading", message="Uploading tailored resume")
            self._upload_resume(page, self._resume_path)
            self._set(status="filling", message="Checking application questions")
            self._answer_questions(page)
            self._capture_live(page)
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            if self._still_on_linkedin_job(page):
                raise RuntimeError(
                    "Still on the LinkedIn job page. Apply with AI needs to click Continue and open the company posting."
                )
            self._wait_for_review(page)
            if self._stop_event.is_set():
                return
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            self._set(status="submitting", message="Submitting application in the visible browser")
            self._submit(page)
            page.wait_for_timeout(1000)
            confirmation = self._confirmation(page)
            shot = DATA_DIR / "screenshots" / f"{job_id}_confirmation.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot), full_page=True)
            self._capture_live(page)
            increment_daily_apply()
            log_apply_event(job_id, "submitted", confirmation[:500])
            try:
                update_job(
                    job_id,
                    status="applied",
                    confirmation_notes=confirmation[:1500],
                    confirmation_screenshot=str(shot),
                )
            except KeyError:
                pass
            stay_open = (
                "Application submitted. The signed-in LinkedIn window stays open so you can see the confirmation."
                if self._shared_linkedin
                else "Application submitted. The browser stays open so you can see the confirmation."
            )
            self._set(
                status="applied",
                message=stay_open,
                confirmation=confirmation,
                screenshot=str(shot),
                wall=None,
            )
        except Exception as exc:
            log_apply_event(job_id, "error", str(exc))
            self._set(status="error", message=str(exc))
        finally:
            # Keep the browser open after submit so the confirmation stays visible.
            if self.state.status == "applied":
                while not self._stop_event.is_set():
                    if self._page:
                        self._drain_user_actions(self._page)
                        self._capture_live(self._page)
                    self._stop_event.wait(0.4)
                self._cleanup()
            elif self.state.status in {"error", "stopped"}:
                self._cleanup()


ENGINE = ApplyEngine()
