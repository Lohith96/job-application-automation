from __future__ import annotations

import hashlib
import json
import queue
import random
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from playwright.sync_api import BrowserContext, Error as BrowserError, Page, Playwright, sync_playwright

from ..ai.adapter import AIAdapter, AIError, PasteRequired, configured_model
from ..ai.privacy import shape as privacy_shape, work_history
from ..ai.payload import (
    APPLY_ACTION_PROMPT,
    APPLY_CHOICE_PROMPT,
    APPLY_ERROR_PROMPT,
    APPLY_PAGE_PROMPT,
    APPLY_QUESTIONS_PROMPT,
    SAVED_QUESTION_PROMPT,
    APPLY_REPAIR_PROMPT,
    clean_jd_text,
    extract_json_object,
)
from ..db import daily_apply_count, get_job, increment_daily_apply, log_apply_event, update_job
from ..linkedin_signed import SESSION, is_linkedin_url
from ..paths import DATA_DIR, headed_context_options
from ..resume_docx import parse_resume
from ..settings_store import load_config, load_profile
from .controls import meant
from .answers import SIGNED_DATE, private_number, question_caution, load_answers, normalize_question, remember_answers, remembered_answer
from . import employment, lessons, pagemap, popups, prefill, questions, resume_gate, reuse, rightjob, workday
from .assistant import Assistant
from .chat import ApplicationChat
from .recovery import PortalRecovery
from .address import pick_place, OWNED_OPTIONS, is_country_label, country_option, address_key, asks_postal, address_fields, fill_address, select_region, select_choice, choice_matches, choice_options, in_application_form, _region
from .steps import NEXT, controls, final_control, click_next, named_button, navigation_status, step_signature, application_frames
from .easy_apply import (OPEN_QUESTION, 
    NOT_BASE_PAY,
    EASY_APPLY_ROOT_SELECTORS,
    apply_field_format,
    choose_option,
    date_format_for_control,
    format_date_value,
    is_date_control,
    is_linkedin_easy_apply_url,
    option_matches,
    profile_value_for_field,
)
from ..profile_contact import apply_profile_from_resume


def load_apply_profile(resume_path: str = "") -> dict[str, Any]:
    return apply_profile_from_resume(load_profile(), resume_path)


def uses_shared_linkedin_browser(url: str) -> bool:
    return is_linkedin_url(url)


def linkedin_job_id(url: str) -> str:
    match = re.search(r"/jobs/view/(\d+)", url or "")
    if match:
        return match.group(1)
    match = re.search(r"[?&]currentJobId=(\d+)", url or "")
    return match.group(1) if match else ""

DIALOG = "[role=dialog]:visible, [aria-modal=true]:visible, dialog[open]"
# Ways past an optional sign-in that never create an account.
GUEST = re.compile(r"(?:apply |continue |proceed )?without (?:a |my )?(?:resume|résumé|cv)|(?:apply|continue|proceed) as (?:a )?guest"
                   r"|(?:apply|continue|proceed) without (?:an |creating an )?account|(?:apply|continue) without (?:signing|logging) in|apply manually", re.I)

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
                    if re.search(r"type=[\"']password[\"']", blob) or re.search(r"\bpassword\b", blob):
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


PLACE = {"location", "current location", "your location"}
TROUBLE = re.compile(r"invalid input|this field is required|is a required field|missing entry|needs corrections?|must be (?:completed|answered)|"
                     r"please (?:correct|fix|review the)|(?:fix|correct) the (?:following|errors?|highlighted)|there (?:was|were|is|are) (?:a |an |some )?(?:problems?|errors?)|something went wrong", re.I)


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
    decision: str = ""
    question_id: str = ""
    questions: list[str] = field(default_factory=list)
    question_fields: list[dict[str, Any]] = field(default_factory=list)
    review: dict[str, Any] = field(default_factory=dict)
    session_id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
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
            "decision": self.decision,
            "questions": self.questions,
            "question_id": self.question_id,
            "question_fields": self.question_fields,
            "review": self.review,
            "events": self.events,
            "session_id": self.session_id,
        }


_NOTHING = re.compile(r"(?:n\.?/?a\.?|none|nil|no|no middle name|not applicable)", re.I)

# How employers say the application arrived.
SENT = re.compile(
    r"application (?:is |was |has been |have been )?(?:successfully )?(?:submitted|sent|received)\b"
    r"|successfully (?:submitted|applied|sent)\b|thanks for applying|thank you for (?:applying|your application)"
    r"|(?:received|got) your application|has been submitted|is processing your application")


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
        self._skipped: set[str] = set()
        self._hold = ""
        self._rejected: set[str] = set()
        self._reworded: dict[str, str] = {}
        self._field_frames = {}
        self._review_approved = False
        self._sent_by_user = False
        self._review_edits: dict[str, str] = {}
        self._headed = True
        self._chat_pause = threading.Event()
        self.chat = ApplicationChat(self)
        self.recovery = PortalRecovery()
        self.lessons = lessons.Lessons()
        self._reviewed: dict[str, str] = {}
        self._resume_put = ""
        self._own_tabs: list[Page] = getattr(self, "_own_tabs", [])
        self._earlier_tabs: list[Page] = []
        self._entered: set[str] = set()
        self._about_job = ("", "", "", "")
        self._other_ways: set[tuple] = set()
        self._user_actions: queue.Queue = queue.Queue()
        self._shared_linkedin = False
        self._owns_browser = True
        self._apply_done = threading.Event()
        self._apply_done.set()
        self._consulting = False
        self._completing_fields = False
        self._verify_asked: dict[str, int] = {}
        self._wd_options: dict[str, list[str]] = {}
        self._choice_options: dict[str, list[str]] = {}
        self._repairing = False
        self._repair_tries: dict[str, int] = {}
        self._resume_sent = ""
        self._consent_notified = False
        self._awaiting_form = False
        self._guest_tried: set[str] = set()
        self._popups_left: set[str] = set()
        self._popup_resume = ""
        self._assisted: set[str] = set()
        self._menu_options: dict[Any, list[str]] = {}
        self._given: set[str] = set()
        self._unapplied: dict[str, str] = {}
        self._assisting = False
        self._submit_attempted = False
        self._text_before_submit = ""
        self._start_args: dict[str, Any] = {}

    def run_on_page(self, fn: Callable[[Page], Any], timeout: float = 30.0) -> Any:
        """Run a callback on the Playwright thread while a session is paused or active."""
        done = threading.Event()
        box: dict[str, Any] = {}
        self._user_actions.put((fn, done, box))
        if not done.wait(timeout):
            box["cancelled"] = True
            raise TimeoutError("The browser is still finishing its last step, so I could not do that yet. Ask me again in a few seconds.")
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
                if not box.get("cancelled"):
                    box["value"] = fn(page)
            except Exception as exc:
                box["error"] = exc
            done.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.state.to_dict()

    def _safe_log(self, event: str, detail: str = "") -> None:
        try:
            log_apply_event(self.state.job_id, event, detail)
        except Exception:
            pass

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
        session_id: str = "",
    ) -> dict[str, Any]:
        cfg = load_config()
        cap = int(cfg.get("apply_daily_cap") or 25)
        if daily_apply_count() >= cap:
            raise RuntimeError(f"Daily apply cap of {cap} reached")
        if self._apply_running():
            if self.state.status in {"applied", "error", "stopped", "idle", "review", "questions", "paused"}:
                self.stop()
            else:
                raise RuntimeError("An apply session is already running")
        if self._thread and self._thread.is_alive():
            raise RuntimeError("The previous apply browser is still closing")
        self._resume_event.clear()
        self._stop_event.clear()
        self._chat_pause.clear()
        self.chat = ApplicationChat(self)
        self.recovery = PortalRecovery()
        self.lessons = lessons.Lessons()
        self._reviewed: dict[str, str] = {}
        self._resume_put = ""
        self._own_tabs: list[Page] = getattr(self, "_own_tabs", [])
        self._about_job = ("", "", "", "")
        self._other_ways: set[tuple] = set()
        self._apply_url = apply_url
        self._resume_path = resume_path
        self._jd = jd_text
        self._resume_sent = ""
        self._consent_notified = False
        self._awaiting_form = False
        self._guest_tried: set[str] = set()
        self._popups_left: set[str] = set()
        self._popup_resume = ""
        self._assisted: set[str] = set()
        self._menu_options: dict[Any, list[str]] = {}
        self._given: set[str] = set()
        self._unapplied: dict[str, str] = {}
        self._assisting = False
        self._submit_attempted = False
        self._text_before_submit = ""
        self._start_args = {"job_id": job_id, "apply_url": apply_url, "resume_path": resume_path,
                            "jd_text": jd_text, "headless": headless}
        self._answers = answers or {}
        self._skipped.clear()
        self._hold = ""
        self._rejected.clear()
        self._reworded.clear()
        self._field_frames.clear()
        self._verify_asked = {}
        self._wd_options = {}
        self._choice_options = {}
        self._repairing = False
        self._repair_tries = {}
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
        if session_id:
            self.state.session_id = session_id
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

    def restart(self) -> dict[str, Any]:
        """Run a failed application again in the same chat session, keeping the answers given so far."""
        if self.state.status != "error" or not self._start_args:
            raise ValueError("There is no stopped application to restart.")
        if self._submit_attempted:
            raise ValueError("This application may already have been submitted. Check the employer's page before applying again.")
        chat = self.chat
        try:
            # The browser panel and the request being handled belong to this session.
            self.start(**self._start_args, answers=dict(self._answers), session_id=self.state.session_id)
        except RuntimeError as exc:
            raise ValueError(str(exc)) from exc
        self.chat = chat
        return self.snapshot()

    def _apply_running(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        return self._shared_linkedin and not self._apply_done.is_set()

    def resume_after_user(self) -> dict[str, Any]:
        if self.state.status != "paused" or self.chat.lock.locked():
            return self.snapshot()
        return self._resume_paused()

    def _resume_paused(self) -> dict[str, Any]:
        self._set(status="resuming", message="Continuing application")
        self._resume_event.set()
        return self.snapshot()

    def _is_skipped(self, label: str) -> bool:
        if re.search(r"\bmiddle (?:name|initial)", str(label or ""), re.I) and _NOTHING.fullmatch(remembered_answer(str(label)) or self._reworded_answer(str(label)) or "-"):
            return True  # “n/a” means there is none. Typed in, it became part of the name.
        return normalize_question(label or "") in self._skipped

    def submit_answers(self, answers: dict[str, str], skipped: list[str] | None = None, *, question_id=None, remember=True) -> dict[str, Any]:
        if self.state.status != "questions" or self.chat.lock.locked():
            raise RuntimeError("Wait for pending corrections and application questions.")
        cleaned = {
            str(question): str(answer).strip()
            for question, answer in (answers or {}).items()
            if str(answer).strip() and not self._placeholder_answer(str(answer))
        }
        skip = set(skipped or [])
        if question_id is not None:
            if not question_id or question_id != self.state.question_id or set(cleaned) | skip != set(self.state.questions):
                raise RuntimeError("These questions changed. Review the current step.")
            for item in self.state.question_fields:
                value = cleaned.get(item["question"])
                if value and item.get("input_type") == "range" and not questions.slider_number(value, item.get("format")):
                    raise RuntimeError(f"Enter one number from {item.get('format')} for " + item["question"])
                if value and item.get("input_type") == "number" and not re.search(r"\d", value):
                    raise RuntimeError("This box only takes a number. Enter one for " + item["question"])
                if value and item.get("kind") == "checkboxes":
                    if not questions.chosen_options(value, item["options"]):
                        raise RuntimeError("Choose from the listed options for " + item["question"])
                elif value and item.get("options") and value not in item["options"]:
                    raise RuntimeError("Choose one of the listed options for " + item["question"])
        if not skip.issubset(self.state.questions) or skip.intersection(cleaned):
            raise RuntimeError("The questions changed. Check the current fields.")
        blocked = [f["question"] for f in self.state.question_fields
                   if f["question"] in skip and f.get("required") and not private_number(f["question"])]
        if blocked:
            raise RuntimeError("The employer requires an answer for " + ", ".join(blocked))
        if not cleaned and not skip:
            raise RuntimeError("Answer or skip each question")
        self._skipped.update(map(normalize_question, skip))
        self._skipped.difference_update(map(normalize_question, cleaned))
        if cleaned and remember:
            # Agreements belong to one application and are asked every time.
            cleaned_saved = {k: v for k, v in cleaned.items() if not questions.agreement(k)}
            self.lessons.settled(cleaned_saved)
            remember_answers(cleaned_saved if question_id else {k: v for k, v in cleaned_saved.items() if self.chat.temporary.get(k) != v})
        if not remember:
            self.chat.temporary.update(cleaned)
        self._answers.update(cleaned)
        self._given.update(map(normalize_question, cleaned))
        self._set(
            status="resuming",
            message="Applying your answers and checking for follow-up questions",
            question_id="",
            questions=[],
            question_fields=[],
        )
        self._resume_event.set()
        return self.snapshot()

    def approve_review(self, fields: dict[str, str] | None = None) -> dict[str, Any]:
        if self.state.status != "review" or self.chat.lock.locked():
            raise RuntimeError("There is no application review waiting for approval")
        def approve(page):
            if self.state.status != "review" or self.chat.lock.locked():
                raise RuntimeError("The current step changed. Review the application again.")
            if final_control(page) is None:
                raise RuntimeError("This is not a verified final step. Use Next in the assistant.")
            unanswered = self._unanswered_required_fields(page)
            if unanswered:
                labels = ", ".join(str(field.get("label") or "question") for field in unanswered)
                raise RuntimeError(f"Answer the required questions before approving: {labels}")
            self._review_edits = {str(k): str(v).strip() for k, v in (fields or {}).items() if str(k).strip()}
            self._review_approved = True
            self._set(status="resuming", message="Review approved. Submitting the application", review={})
            self._resume_event.set()
            return self.snapshot()

        return self.run_on_page(approve)

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        self._resume_event.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=20)
        elif self._shared_linkedin and not self._apply_done.is_set():
            self._apply_done.wait(timeout=20)
        if self._owns_browser and (thread is None or not thread.is_alive()):
            self._cleanup()
        elif not self._owns_browser:
            self._cleanup()
        self._set(status="stopped", message="Apply session stopped")
        return self.snapshot()

    def _pace(self, field: bool = False) -> None:
        """Wait like a person would: the full time after moving to another page, a moment after one field."""
        cfg = load_config()
        lo = int(cfg.get("apply_delay_ms_min") or 450)
        hi = int(cfg.get("apply_delay_ms_max") or 1400)
        if hi < lo:
            hi = lo
        time.sleep(random.uniform(lo, hi) / (4000.0 if field else 1000.0))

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
        if nxt not in self._own_tabs and not is_linkedin_url(nxt.url or ""):
            self._own_tabs.append(nxt)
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

    @staticmethod
    def _limit_waits(context: BrowserContext, timeout: float = 6000) -> None:
        """A covered control fails in seconds. The default of 30 per field froze the run and the chat."""
        context.set_default_timeout(timeout)
        context.set_default_navigation_timeout(30000)

    def _clear_popup(self, page: Page) -> bool:
        """Deal with a popup in front of the application. True when the page is free to use."""
        for _ in range(4):
            if self._stop_event.is_set() or page.is_closed() or is_linkedin_url(page.url or ""):
                return True
            try:
                popup = popups.find(page)
                said = popups.text(popup) if popup else ""
            except BrowserError:
                popup = None
            if popup is None:
                return True
            if said in self._popups_left:
                return False
            try:
                handled = self._answer_popup(page, popup, said)
            except BrowserError:
                handled = popups.find(page) is None
            if handled:
                continue
            if self.state.status not in {"opening", "uploading", "filling"}:
                return False
            self._pause_for_manual(page, f"A popup is covering the application: “{said[:180]}” Answer it in the browser window, "
                                         "or tell me which button to click. Then type “continue”.", wizard=True,
                                   assist=not (popups.PERSONAL.search(said) or popups.unticked(popup)))
            self._popups_left.add(said)
        return popups.find(page) is None

    def _answer_popup(self, page: Page, popup: Any, said: str) -> bool:
        self._safe_log("popup", said[:200])
        gone = lambda seconds: self._popup_gone(page, said, seconds)
        if popups.unticked(popup):
            return False
        if popups.asks_resume(popup):
            if self._popup_resume or not Path(self._resume_path).is_file():
                return False
            before, _ = self._form_values(page)
            self._set(message="The site asks for a resume first. Uploading the approved one")
            name = popups.attach_resume(page, popup, self._resume_path)
            if not name:
                return False
            self._popup_resume = name
            self._safe_log("resume_upload", f"{name} · {page.url}")
            if not gone(25):
                return False
            self._wait_for_autofill(page, before)
            return True
        if popups.PERSONAL.search(said):
            return False
        button = popups.close_button(popup)
        if button is None and self._ai_provider() not in {"paste", ""}:
            choices = popups.choices(popup)
            prompt = APPLY_ACTION_PROMPT + "\n\nINPUT:\n" + json.dumps({
                "task": "decide_apply_action", "url": page.url, "page_map": pagemap.build(page, popup=popup), "page_state": pagemap.states(said), "controls": [caption for caption, _ in choices],
                "goal": "This popup covers the application form. Choose the listed button that gets back to the form without "
                        "submitting, leaving or agreeing to anything. If none fits, use stop.", **self._private_values()})
            try:
                decision = extract_json_object(AIAdapter(self._ai_provider()).complete(prompt))
            except (PasteRequired, AIError, ValueError):
                decision = {}
            if isinstance(decision, dict) and decision.get("action") == "click":
                button = next((item for caption, item in choices if caption == decision.get("target")), None)
        if button is None:
            return False
        self._set(message="Closing a popup that covers the form")
        button.click(timeout=3000)
        return gone(4)

    def _popup_gone(self, page: Page, said: str, seconds: float) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline and not self._stop_event.is_set():
            page.wait_for_timeout(250)
            popup = popups.find(page)
            if popup is None or popups.text(popup) != said:
                return True
        return False

    def _attach_shared_linkedin(self) -> Page:
        if not SESSION.on_browser_thread():
            raise RuntimeError("LinkedIn apply must run on the signed-in browser thread")
        page = SESSION.prepare_apply_page()
        self._context = SESSION._context
        for tab in self._own_tabs:
            # An employer tab left from the last application can take the click meant for this one.
            if tab is not page and not tab.is_closed() and not is_linkedin_url(tab.url or ""):
                try:
                    tab.close()
                except BrowserError:
                    pass
        self._own_tabs = []
        self._limit_waits(self._context)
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
            **headed_context_options(not headless),
        }
        if not headless:
            launch_kwargs["slow_mo"] = 180
            launch_kwargs["args"] = ["--start-maximized"]
        self._context = self._playwright.chromium.launch_persistent_context(**launch_kwargs)
        self._limit_waits(self._context)
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page = page
        self._owns_browser = True
        if not headless:
            try:
                page.bring_to_front()
            except Exception:
                pass
        return page

    def _chat_checkpoint(self, page: Page) -> None:
        if not self._chat_pause.is_set() or self.state.status not in {"opening", "uploading", "filling"}:
            return
        self._chat_pause.clear()
        status, message = self.state.status, self.state.message
        self._resume_event.clear()
        self._set(status="paused", wall="chat", message="Automation paused for your correction.")
        self._capture_live(page)
        while not self._stop_event.is_set() and not self._resume_event.is_set():
            self._drain_user_actions(page)
            self._idle_capture(page)
            self._resume_event.wait(0.25)
        if not self._stop_event.is_set():
            self._resume_event.clear()
            self._set(status=status, wall=None, message=message)

    def _capture_live(self, page: Page) -> None:
        self._chat_checkpoint(page)
        if not self.state.job_id:
            return
        shot = DATA_DIR / "screenshots" / f"{self.state.job_id}_live.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Viewport capture only. Element screenshots of a tall form resize the
            # headed Chromium page and make the visible window flicker.
            page.screenshot(path=str(shot), full_page=False, animations="disabled")
        except Exception:
            return
        try:
            digest = hashlib.sha256(shot.read_bytes()).hexdigest()
        except Exception:
            digest = ""
        with self._lock:
            if digest and digest == getattr(self, "_live_digest", "") and self.state.live_stamp:
                return
            self._live_digest = digest
            self.state.live_screenshot = str(shot)
            self.state.screenshot = str(shot)
            self.state.live_stamp = int(time.time() * 1000)

    def _idle_capture(self, page: Page) -> None:
        now = time.time()
        if now - getattr(self, "_last_idle_capture", 0) < 2.5:
            return
        self._last_idle_capture = now
        self._capture_live(page)

    def _choose_autocomplete_option(self, page: Page, el: Any, value: str) -> None:
        wanted = str(value or "").strip()
        if not wanted:
            return
        try:
            role = (el.get_attribute("role") or "").lower()
            placeholder = (el.get_attribute("placeholder") or "").lower()
            klass = (el.get_attribute("class") or "").lower()
        except Exception:
            return
        if role != "combobox" and "start typing" not in placeholder and "autocomplete" not in klass:
            return
        try:
            options = page.locator("[role='option']")
            for _ in range(8):
                if options.count():
                    break
                page.wait_for_timeout(250)
            matches = [item for item in options.all() if item.is_visible()
                       and " ".join(item.inner_text().split()).casefold() == wanted.casefold()]
            if len(matches) == 1:
                matches[0].click(timeout=3000)
                page.wait_for_timeout(250)
        except Exception:
            return

    def _write_value(self, el: Any, value: str) -> None:
        text = str(value)
        role = ""
        try:
            role = (el.get_attribute("role") or "").lower()
        except Exception:
            role = ""
        input_type = ""
        try:
            input_type = (el.get_attribute("type") or "").lower()
        except Exception:
            input_type = ""
        if input_type in {"date", "datetime-local", "month", "week"}:
            el.fill(text)
            return
        try:
            current = str(el.input_value() or "").strip()
        except Exception:
            current = ""
        if current and current == text.strip():
            return
        if self._headed or role == "combobox":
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

    def _page_body_text(self, page: Page) -> str:
        try:
            return (page.inner_text("body") or "").lower()
        except Exception:
            return ""

    def _captcha_expired(self, page: Page) -> bool:
        body = self._page_body_text(page)
        return any(
            token in body
            for token in (
                "verification expired",
                "check the checkbox again",
                "captcha expired",
                "the captcha has expired",
            )
        )

    def _captcha_response_present(self, page: Page) -> bool:
        selectors = (
            "textarea[name='g-recaptcha-response']",
            "#g-recaptcha-response",
            "textarea[name='h-captcha-response']",
            "[name='h-captcha-response']",
            "textarea[name='cf-turnstile-response']",
            "[name='cf-turnstile-response']",
        )
        for sel in selectors:
            loc = page.locator(sel)
            try:
                count = loc.count()
            except Exception:
                continue
            for i in range(count):
                node = loc.nth(i)
                value = ""
                try:
                    value = node.input_value()
                except Exception:
                    try:
                        value = node.get_attribute("value") or ""
                    except Exception:
                        value = ""
                if str(value or "").strip():
                    return True
        try:
            token = page.evaluate(
                """() => {
                  const nodes = document.querySelectorAll(
                    'textarea[name="g-recaptcha-response"], #g-recaptcha-response, textarea[name="h-captcha-response"], [name="h-captcha-response"], textarea[name="cf-turnstile-response"], [name="cf-turnstile-response"]'
                  );
                  for (const node of nodes) {
                    const value = String(node.value || node.textContent || '').trim();
                    if (value) return value;
                  }
                  return '';
                }"""
            )
        except Exception:
            token = ""
        return bool(str(token or "").strip())

    def _captcha_checkbox_checked(self, page: Page) -> bool:
        selectors = (
            "#recaptcha-anchor[aria-checked='true']",
            ".recaptcha-checkbox-checked",
            "#checkbox[aria-checked='true']",
            "[role='checkbox'][aria-checked='true']",
        )
        for frame in page.frames:
            url = (frame.url or "").lower()
            title = ""
            try:
                title = (frame.name or "").lower()
            except Exception:
                title = ""
            if not any(token in f"{url} {title}" for token in ("recaptcha", "hcaptcha", "captcha")):
                continue
            for sel in selectors:
                try:
                    if frame.locator(sel).count():
                        return True
                except Exception:
                    continue
        return False

    def _captcha_solved(self, page: Page) -> bool:
        if self._captcha_expired(page):
            return False
        return self._captcha_response_present(page) or self._captcha_checkbox_checked(page)

    def _captcha_challenge_open(self, page: Page) -> bool:
        selectors = (
            "iframe[src*='recaptcha']",
            "iframe[src*='hcaptcha']",
            "iframe[src*='captcha']",
            "iframe[title*='captcha']",
            "iframe[title*='recaptcha']",
        )
        for sel in selectors:
            loc = page.locator(sel)
            try:
                count = loc.count()
            except Exception:
                continue
            for i in range(count):
                node = loc.nth(i)
                try:
                    if not node.is_visible():
                        continue
                    title = (node.get_attribute("title") or "").lower()
                    if "challenge" not in title or "expires" in title:
                        continue
                    box = node.bounding_box() or {}
                    width = float(box.get("width") or 0)
                    height = float(box.get("height") or 0)
                    if width >= 80 and height >= 80:
                        return True
                except Exception:
                    continue
        return False

    def _visible_captcha_challenge(self, page: Page) -> bool:
        if self._captcha_expired(page):
            return True
        if self._captcha_solved(page):
            return False
        body = self._page_body_text(page)
        if any(
            token in body
            for token in (
                "i'm not a robot",
                "i am not a robot",
                "verify you are human",
                "complete the captcha",
                "please complete the captcha",
            )
        ):
            return True
        selectors = (
            "iframe[src*='recaptcha']",
            "iframe[src*='hcaptcha']",
            "iframe[src*='captcha']",
            "iframe[title*='captcha']",
            "iframe[title*='recaptcha']",
            "#captcha-internal",
        )
        for sel in selectors:
            loc = page.locator(sel)
            try:
                count = loc.count()
            except Exception:
                continue
            for i in range(count):
                node = loc.nth(i)
                try:
                    if not node.is_visible():
                        continue
                    title = (node.get_attribute("title") or "").lower()
                    src = (node.get_attribute("src") or "").lower()
                    if "badge" in title:
                        continue
                    box = node.bounding_box() or {}
                    width = float(box.get("width") or 0)
                    height = float(box.get("height") or 0)
                    if "challenge" in title and width >= 80 and height >= 80:
                        return True
                    if ("anchor" in src or "hcaptcha" in src) and width >= 280 and height >= 70:
                        return True
                    if (node.get_attribute("id") or "") == "captcha-internal" and width >= 80 and height >= 40:
                        return True
                except Exception:
                    continue
        return False

    def _signin_prompt(self, page: Page) -> bool:
        # SuccessFactors can render the account form inside a frame or a
        # component whose password input isn't exposed to the main document.
        for frame in page.frames:
            if frame.is_detached():
                continue
            try:
                if frame != page.main_frame and not frame.frame_element().is_visible():
                    continue
                body = frame.locator("body")
                if not body.count():
                    continue
                text = body.inner_text(timeout=1000)
                if re.search(r"career opportunities:\s*sign in", text, re.I) and re.search(
                    r"enter your email address and password|forgot your password", text, re.I
                ):
                    return True
                if frame.locator("input[type=password]:visible").count() and re.search(
                    r"\b(sign in|log in)\b", text, re.I
                ) and not re.search(r"create (?:an )?account|sign up", text, re.I):
                    return True
            except Exception:
                # A redirect may detach a frame between the visibility and text checks.
                if not frame.is_detached():
                    raise
        return False

    def _visible_wall(self, page: Page) -> str | None:
        # Hidden dialogs, translations and redirect parameters may mention 2FA.
        text = page.locator("body").inner_text(timeout=5000)
        password = page.locator("input[type=password]:visible").count()
        # Some forms mark City and ZIP as one-time codes only to stop the browser filling them in.
        otp = page.locator(
            'input[autocomplete="one-time-code"]:visible, input[name="otp" i]:visible, '
            'input[aria-label*="verification code" i]:visible'
        ).evaluate_all("""all => all.filter(e => {
            const name = [[...(e.labels || [])].map(l => l.innerText).join(' '), e.getAttribute('aria-label'), e.placeholder, e.name, e.id].join(' ').replace(/[_-]/g, ' ').trim();
            return !name || /\\b(?:otp|pin|passcode|token|2fa|verif\\w*|authenticat\\w*|one time|digit|code)\\b/i.test(name.replace(/\\b(?:postal|zip|post|area|country|phone)\\s*(?:\\/\\s*\\w+\\s*)?code\\b/gi, ''));
        }).length""")
        if page.locator('iframe[src*="captcha-delivery.com"]').count():
            return "captcha"  # A bot check that fills the page and shows no text of its own.
        if page.locator('iframe[src*="captcha"]:visible, iframe[title*="captcha" i]:visible, #captcha-internal:visible').count() and self._visible_captcha_challenge(page):
            return "captcha"
        if otp:
            return "2fa"
        if self._signin_prompt(page):
            return "signin"
        if workday.is_workday_page(page) and re.search(r"create account|sign in", workday.step_title(page), re.I):
            return "signin"  # Also while it only shows “Sign in with email” and similar buttons.
        if password:
            text += " password"
        path = page.url.partition("?")[0].partition("#")[0]
        wall = detect_wall(text, path)
        if wall == "2fa" and not password and self._resume_start(page):
            # Ignore informational notices, never an actual verification prompt.
            if not re.search(r"(?i)\b(enter|type|send|resend|verify|confirm|approve|check)\b.{0,80}(code|identity|authenticator|sign.in|device)|code (was )?sent", text):
                return None
        if password and not wall:
            return "signin"
        if not password and wall in {"signin", "signup"} and self._resume_start(page):
            return None
        if not password and wall in {"signin", "signup"} and not re.search(r"login|sign-?in|sign-?up|register|/auth", path, re.I) and self._visible_apply_button(page) is not None:
            return None  # A job page with a “Log in” link in its menu. Its Apply button comes first.
        return wall

    def _resume_start(self, page: Page) -> bool:
        return bool(
            page.get_by_text(re.compile(r"automatically prefill your application by uploading your resume", re.I)).first.is_visible()
            and page.get_by_text(re.compile(r"getting started", re.I)).first.is_visible()
        )

    def _wait_if_wall(self, page: Page) -> None:
        self._chat_checkpoint(page)
        resumed_captcha = False
        while not self._stop_event.is_set():
            wall = self._visible_wall(page)
            # If the application form is already present, do not treat footer sign-in as a wall.
            if wall and page.locator("input[type='file'], form#apply-form, form[action*='apply']").count():
                if wall in {"signin", "signup"} and not self._signin_prompt(page) and page.locator("input[type='password']:visible").count() == 0:
                    wall = None
            if wall == "captcha":
                if self._captcha_expired(page) or self._captcha_challenge_open(page):
                    wall = "captcha"
                elif not self._visible_captcha_challenge(page):
                    wall = "signin" if page.locator("input[type='password']:visible").count() else None
                elif resumed_captcha and self._has_application_form(page):
                    # The checkbox label stays on the form after it is solved.
                    # Resume means the user finished that check, so filling can start.
                    wall = None
            wall = self._linkedin_wall(page, wall)
            if not wall:
                return
            if wall in {"signin", "signup"} and self._continue_as_guest(page):
                continue
            shot = DATA_DIR / "screenshots" / f"{self.state.job_id}_wall.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            try:
                page.screenshot(path=str(shot), full_page=not self._headed)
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
                    "This employer needs an account. Create one or sign in in the application browser; the password is yours to choose. Studio continues by itself when the form opens."
                    if wall == "signin" else
                    f"Paused for {wall}. Complete verification in the visible browser, then click Resume."
                ),
                screenshot=str(shot),
            )
            log_apply_event(self.state.job_id, "paused", wall)
            ready = 0
            while not self._resume_event.is_set() and not self._stop_event.is_set():
                self._drain_user_actions(page)
                self._idle_capture(page)
                if wall in {"signin", "signup", "2fa", "captcha"} and not self.chat.lock.locked():
                    try:
                        clear = not self._visible_wall(page) and self._has_application_form(page)
                        ready = ready + 1 if clear else 0
                        if ready >= 2:
                            break
                    except Exception:
                        if page.is_closed():
                            raise
                        ready = 0
                self._resume_event.wait(0.4)
            self._resume_event.clear()
            self._drain_user_actions(page)
            if self._stop_event.is_set():
                return
            if wall == "captcha":
                resumed_captcha = True
            self._set(status="checking", wall=None, message="Checking whether the wall is cleared")
            page.wait_for_timeout(800)

    def _fill_profile(self, page: Page) -> None:
        self._clear_popup(page)
        if workday.is_workday_page(page) and workday.step_title(page).casefold() == "my information":
            self._repair_workday_contact(page)
            return
        profile = load_apply_profile(self._resume_path)
        mapping = [
            (["full_name", "fullname", "applicant"], profile.get("full_name")),
            (["email", "e-mail"], profile.get("email")),
            (["phone", "mobile"], profile.get("phone")),
            (["linkedin"], profile.get("linkedin_url")),
            (["salary", "compensation"], profile.get("salary_expectation")),
            (["notice"], profile.get("notice_period")),
            (["website", "portfolio"], profile.get("website")),
        ]
        managed_regions = {address_key(f["label"]) for f in address_fields(page) if f.get("managed_choice")}
        inputs = page.locator("input, textarea, select")
        count = inputs.count()
        for i in range(count):
            el = inputs.nth(i)
            try:
                tag = el.evaluate("e => e.tagName.toLowerCase()")
                typ = (el.get_attribute("type") or "").lower()
                if typ in {"hidden", "submit", "button", "file", "checkbox", "radio"}:
                    continue
                if not el.is_visible():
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
                            el.get_attribute("placeholder"),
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
                if OPEN_QUESTION.search(label_text or self._question_label(el)):
                    continue  # “Anything else to tell us?” never takes a contact detail.
                if self._skipped and any(self._is_skipped(part) for part in
                                         (label_text, self._question_label(el), el.get_attribute("aria-label"), el.get_attribute("name"))):
                    continue
                if any(address_key(part) in managed_regions for part in (label_text, el.get_attribute("aria-label") or "", el.get_attribute("name") or "")):
                    continue
                if el.get_attribute("role") == "combobox" or el.get_attribute("aria-autocomplete") in {"list", "both"}:
                    continue
                current = str(el.input_value() or "").strip()
                shown = el.evaluate("e => e.selectedOptions?.[0]?.label || ''").strip() if tag == "select" else current
                key = prefill.contact_key(label_text or self._question_label(el), el.get_attribute("aria-label"),
                                          el.get_attribute("placeholder"), el.get_attribute("name"), el.get_attribute("id"))
                # A filled control that isn't clearly the applicant's own detail stays as the site left it.
                filled = bool(current) and not self._placeholder_answer(shown or current)
                if filled and not re.search(r"salary|compensation|notice", hay) and (
                        not key or el.evaluate(prefill.HISTORY_JS) or self._contact_label_repeats(page, el)):
                    continue
                value = (self._known_answer(label_text, profile) if key and label_text else "") or profile_value_for_field(hay, profile) or None
                if not value:
                    for keys, candidate in mapping:
                        if ("country" in hay and "code" in hay) or re.search(r"\bext(?:ension|n)?\b|phone[ _-]?ext", hay):
                            break
                        if "salary" in keys and NOT_BASE_PAY.search(hay):
                            continue
                        if candidate and any(k in hay for k in keys):
                            value = str(candidate)
                            break
                if value:
                    self._chat_checkpoint(page)
                    if filled:
                        if current == str(value).strip():
                            continue
                        same = (prefill.same_value(key, current, value) or prefill.same_value(key, shown, value)) if key else (
                            option_matches(current, str(value)) or self._numeric_answer_matches({"label": hay}, current, str(value)))
                        # Keep a correct value unless the site itself rejects how it is written.
                        if same and el.evaluate("e => e.validity.valid && e.getAttribute('aria-invalid') !== 'true'"):
                            continue
                        name = " ".join((label_text or el.get_attribute("aria-label") or key).split()).strip(" *:")
                        self._set(message=f"Correcting {name[:60]}: the site's value does not match your profile")
                    if tag == "select":
                        try:
                            el.select_option(label=value)
                        except Exception:
                            pass
                    else:
                        self._write_value(el, value)
                        self._choose_autocomplete_option(page, el, value)
                    self._capture_live(page)
                    self._pace(field=True)
            except Exception:
                continue

        self._fill_education(page)

    def _fill_shown_degree(self, page: Page, fields: list[dict[str, Any]]) -> None:
        """LinkedIn fills in the school but leaves its degree open. The resume says which one it was."""
        boxes = {name: [f for f in fields if str(f.get("label") or "").strip(" *") == name] for name in ("School", "Education Degree")}
        if any(len(found) != 1 for found in boxes.values()):
            return
        school, degree = boxes["School"][0], boxes["Education Degree"][0]
        known = employment.shown_school(str(school.get("value") or ""), self._schools())
        if known:
            self._fill_school_dates(page, known)
        if self._easy_apply_field_answered(degree) or self._is_skipped(degree["label"]):
            return
        if option := employment.degree_option(known.degree, self._listed_choice_options(degree)) if known else "":
            self._fill_easy_apply_field(page, degree, option)

    def _fill_school_dates(self, page: Page, school: Any) -> None:
        """The open entry has From and To menus without names: month, year, month, year. Only empty ones are filled."""
        menus = [menu for menu in self._easy_apply_scope(page).locator("select:visible").all()
                 if menu.evaluate("e => /^(month|year)$/i.test(e.options[0]?.text.trim() || '')")]
        kinds = [menu.evaluate("e => e.options[0].text.trim().toLowerCase()") for menu in menus]
        if kinds != ["month", "year", "month", "year"]:
            return
        for menu, value in zip(menus, (school.start_month, school.start, school.end_month, school.end)):
            if value and menu.evaluate("e => e.selectedIndex <= 0"):
                menu.select_option(label=value, timeout=2000)

    def _fill_education(self, page: Page) -> None:
        """Complete an empty School / Degree block from the newest school on the resume."""
        try:
            fields = self._read_easy_apply_fields(page)
            self._fill_shown_degree(page, fields)
            answers = employment.school_answers([str(f.get("label") or "") for f in fields], self._schools())
            if answers and any(f.get("label") == "Still Student?" for f in fields) and employment.finished(self._schools()):
                self._skipped.add(normalize_question("Still Student?"))  # The resume shows an end date that has passed.
            before = {f["label"]: f for f in fields if f.get("label") in answers}
            # Some sites put in today's year once a month is picked, so what was empty is settled before typing.
            empty = {label for label, f in before.items() if not self._easy_apply_field_answered(f)}
            for label, value in answers.items():
                field = self._same_box(page, {"label": label, "frame_key": before[label].get("frame_key")})
                if field and label in empty and not self._is_skipped(label) and not self._stop_event.is_set():
                    if label.endswith("year") and field.get("kind") != "select":
                        control = self._find_field_control(page, field)
                        if control is not None:
                            self._write_value(control, value)
                    else:
                        self._fill_easy_apply_field(page, field, value)
        except BrowserError:
            return  # The questions are still asked as usual.

    def _contact_label_repeats(self, page: Page, el: Any) -> bool:
        """Two controls with one label can't both be trusted to describe the applicant."""
        label = normalize_question(self._question_label(el))
        return bool(label) and sum(normalize_question(str(f.get("label") or "")) == label
                                   for f in self._read_easy_apply_fields(page)) > 1

    def _form_values(self, page: Page) -> tuple[list[str], bool]:
        values: list[str] = []
        busy = False
        for frame in [*page.frames[:1], *application_frames(page)]:
            try:
                state = frame.evaluate(prefill.STATE_JS)
            except Exception:
                continue
            values += state["values"]
            busy = busy or state["busy"]
        return values, busy

    def _wait_for_autofill(self, page: Page, before: list[str], timeout: float = 25) -> None:
        """Let the site finish filling the form from the resume, so its values are checked and not raced."""
        start = changed_at = time.time()
        last = before
        while time.time() - start < timeout and not self._stop_event.is_set():
            page.wait_for_timeout(300)
            values, busy = self._form_values(page)
            now = time.time()
            if values != last or busy:
                last, changed_at = values, now
            # Allow longer for a parser that has not written anything yet.
            elif now - changed_at >= (1.2 if values != before else 2.5):
                break
        filled = sum(1 for value in last if value.strip() and value != "false") - sum(
            1 for value in before if value.strip() and value != "false")
        if filled > 0:
            self._set(message=f"The site filled {filled} field{'s' if filled != 1 else ''} from the resume. Checking them against your profile")

    def _easy_apply_resume_step(self, page: Page) -> bool:
        if not self._easy_apply_open(page) or self._easy_apply_review_ready(page):
            return False
        text = self._easy_apply_text(page).lower()
        return "resume" in text and ("upload resume" in text or "select or upload a resume" in text or ".docx" in text or ".pdf" in text)

    def _approved_resume_selected(self, page: Page, resume_path: str) -> bool:
        wanted = Path(resume_path).name.lower()
        if not wanted:
            return False
        text = self._easy_apply_text(page).lower()
        root = self._easy_apply_scope(page)
        try:
            return bool(
                root.evaluate(
                    """(root, wanted) => {
                      const norm = (value) => String(value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                      const name = norm(wanted);
                      const stem = name.replace(/\\.(docx|pdf|doc)$/i, '');
                      const matchesName = (value) => {
                        const text = norm(value).replace(/\\.+$/, '').replace(/…$/, '').trim();
                        if (!text) return false;
                        if (text.includes(name) || text.includes(stem)) return true;
                        const shown = text.split('\\n')[0].replace(/\\.+$/, '').replace(/…$/, '').trim();
                        return shown.length >= 20 && (stem.startsWith(shown) || name.startsWith(shown));
                      };
                      const radios = [...root.querySelectorAll('input[type="radio"], [role="radio"]')];
                      const checked = radios.filter((radio) => radio.checked || radio.getAttribute('aria-checked') === 'true' || !!radio.closest('[aria-checked="true"], [aria-selected="true"]'));
                      if (checked.some((radio) => {
                        const host = radio.closest('label, li, div') || radio.parentElement;
                        return matchesName((host && host.innerText) || radio.getAttribute('aria-label') || '');
                      })) return true;
                      const selectedCard = [...root.querySelectorAll('[aria-checked="true"], [aria-selected="true"]')].some((node) => matchesName(node.innerText || ''));
                      if (selectedCard) return true;
                      const file = root.querySelector('input[type="file"]') || document.querySelector('input[type="file"]');
                      const uploaded = file && file.files && file.files[0] ? norm(file.files[0].name) : '';
                      return uploaded === name;
                    }""",
                    wanted,
                )
            )
        except Exception:
            return wanted in text or Path(resume_path).stem.lower()[:24] in text

    def _upload_resume(self, page: Page, resume_path: str) -> None:
        if not resume_path or not Path(resume_path).is_file():
            return
        easy = self._easy_apply_open(page)
        if not easy:
            self._clear_popup(page)
            if self._popup_resume or self._stop_event.is_set():
                return  # The popup already took the resume.
        if easy and not self._easy_apply_resume_step(page):
            return
        if easy and self._approved_resume_selected(page, resume_path):
            return
        scope = self._easy_apply_scope(page) if easy else page
        target = self._resume_file_input(scope) or (self._resume_file_input(page) if easy else None)
        attach = page.get_by_text(re.compile(r"attach resume|upload resume", re.I))
        if target is None:  # A hidden box takes the file as it is. Pressing its button would only open Finder.
            before, _ = self._form_values(page)
            try:
                given = attach.count() and self._click_without_finder(page, attach.first, timeout=3000)
                page.wait_for_timeout(400)
            except Exception:
                given = False
            if given:
                self._resume_put = page.url or ""
                self._wait_for_autofill(page, before)
                if easy:
                    self._select_approved_resume(page, resume_path)
                self._capture_live(page)
                return
            target = self._resume_file_input(scope) or self._resume_file_input(page)
        if target is None and not easy:
            self._ensure_resume(page, wait=8)
            return
        if target is None:
            return
        before, _ = self._form_values(page)
        target.set_input_files(resume_path)
        self._resume_put = page.url or ""
        self._wait_for_autofill(page, before)
        if easy:
            self._select_approved_resume(page, resume_path)
        self._capture_live(page)
        self._pace()

    def _click_without_finder(self, page: Page, button: Any, timeout: float = 5000) -> bool:
        """Press a button. If it asks for a file, answer with the resume here instead of letting the Mac's file window open.
        True when the resume was given."""
        asked: list[Any] = []
        listener = lambda chooser: asked.append(chooser)
        page.on("filechooser", listener)
        try:
            button.click(timeout=timeout)
            page.wait_for_timeout(300)
            for chooser in asked[:1]:
                near = chooser.element.evaluate("e => { let t = ''; for (let n = e, i = 0; n && i < 5; n = n.parentElement, i++) t = (n.innerText || '').slice(0, 400) || t; return t; }")
                if re.search(r"resume|résumé|\bcv\b", near, re.I) and Path(str(self._resume_path or "")).is_file():
                    chooser.set_files(resume_gate.file_for(chooser.element.get_attribute("accept"), self._resume_path))
                    return True
        finally:
            page.remove_listener("filechooser", listener)
        return False

    def _ensure_resume(self, page: Page, wait: float = 0) -> str:
        """Attach the resume to a form that still has an empty resume box, also inside a frame on the employer's site.
        Returns what is wrong when the form needs a resume and does not take it."""
        path = str(self._resume_path or "")
        if not path or not Path(path).is_file() or is_linkedin_url(page.url or ""):
            return ""
        stem, deadline = Path(path).stem.casefold(), time.time() + wait
        while not self._stop_event.is_set():
            for scope in [page, *application_frames(page)]:
                try:
                    target = self._resume_file_input(scope)
                    if target is None or target.evaluate("e => /cover/i.test(e.id + e.name + (e.getAttribute('aria-label') || ''))"):
                        continue  # A filled resume box is often removed, which leaves the one for a cover letter.
                    shown = lambda: stem in scope.locator("body").inner_text(timeout=2000).casefold() or bool(target.evaluate("e => e.files.length"))
                    if shown():
                        return ""
                    if scope is page and self._resume_put == (page.url or ""):
                        return ""  # Given already. Some sites show neither the file nor its name.
                    self._set(message="Uploading tailored resume")
                    target.set_input_files(path)
                    for _ in range(40):
                        page.wait_for_timeout(250)
                        if shown():
                            self._resume_put = page.url or ""
                            self._safe_log("resume_attached", "in a frame" if scope is not page else "on the page")
                            return ""
                    return "The site did not take your resume. Attach it in the browser before submitting."
                except BrowserError:
                    continue
            if time.time() >= deadline:
                return ""
            page.wait_for_timeout(400)
        return ""

    def _resume_file_input(self, scope: Any) -> Any | None:
        file_inputs = scope.locator("input[type='file']")
        ranked: list[tuple[int, Any]] = []
        for i in range(file_inputs.count()):
            candidate = file_inputs.nth(i)
            try:
                if candidate.evaluate("e => !!e.disabled"):
                    continue
            except Exception:
                pass
            nearby = ""
            try:
                nearby = str(
                    candidate.evaluate(
                        """e => {
                          const bits = [
                            e.getAttribute('id') || '',
                            e.getAttribute('name') || '',
                            e.getAttribute('aria-label') || '',
                          ];
                          let node = e;
                          for (let i = 0; i < 5 && node; i++) {
                            bits.push(node.innerText || '');
                            node = node.parentElement;
                          }
                          return bits.join(' ').replace(/\\s+/g, ' ').trim().toLowerCase();
                        }"""
                    )
                    or ""
                )
            except Exception:
                nearby = ""
            score = 0
            if "autofill" in nearby:
                score -= 5
            if "resume" in nearby or "cv" in nearby:
                score += 5
            ranked.append((score, candidate))
        if not ranked:
            return None
        ranked.sort(key=lambda item: item[0], reverse=True)
        return ranked[0][1]

    def _select_approved_resume(self, page: Page, resume_path: str) -> None:
        wanted = Path(resume_path).name
        if self._approved_resume_selected(page, resume_path):
            return
        root = self._easy_apply_scope(page)
        try:
            choice = root.get_by_text(wanted, exact=False)
            if choice.count():
                choice.first.click(timeout=3000)
                page.wait_for_timeout(300)
        except Exception:
            return

    def _question_label(self, el: Any) -> str:
        try:
            label = el.evaluate(
                """e => {
                  const clean = (text) => String(text || '').replace(/\\s+/g, ' ').replace(/\\*+$/g, '').trim();
                  const generic = (text) => /^((?:search|select|textbox)(?:\\.{3}|…)?|(?:please )?(?:select|choose|pick)(?: (?:an?|one|the|your))?(?: (?:item|option|answer|value|choice|one))?(?: from (?:the )?list)?(?:\\.{3}|…)?|type here\\.{0,3}|type your (?:response|answer)(?: here)?\\.{0,3}|start typing\\.{0,3}|hello@example\\.com\\.{0,3})$/i.test(clean(text));
                  if (PHONE_CODE_CHECK(e)) return 'Country phone code';
                  const part = (SCHOOL_PART)(e);
                  if (part) return part;
                  const refs = (e.getAttribute('aria-labelledby') || '').split(/\\s+/);
                  const linked = clean(refs.map(id => e.ownerDocument.getElementById(id)?.textContent || '').join(' '));
                  if (linked && !generic(linked)) return linked;
                  const id = e.id;
                  if (id) {
                    const lab = document.querySelector(`label[for="${CSS.escape(id)}"]`);
                    if (lab && clean(lab.innerText) && !generic(lab.innerText)) return clean(lab.innerText);
                  }
                  const parent = e.closest('label');
                  if (parent && clean(parent.innerText) && !generic(parent.innerText)) return clean(parent.innerText);
                  const entry = e.closest('.ashby-application-form-field-entry, [class*="fieldEntry"], [class*="field-entry"], fieldset, [role="group"], [role="radiogroup"]');
                  if (entry) {
                    const first = clean((entry.innerText || '').split('\\n')[0]);
                    if (first && !generic(first) && first.length < 240) return first;
                  }
                  const aria = clean(e.getAttribute('aria-label') || '');
                  if (aria && !generic(aria)) return aria;
                  const placeholder = clean(e.getAttribute('placeholder') || '');
                  if (placeholder && !generic(placeholder)) return placeholder;
                  return clean(e.getAttribute('name') || '');
                }""".replace("PHONE_CODE_CHECK", questions.PHONE_CODE_JS).replace("SCHOOL_PART", questions.SCHOOL_PART_JS)
            )
        except Exception:
            label = el.get_attribute("name") or "question"
        return re.sub(r"\s+", " ", str(label or "question")).strip()

    def _known_answer(self, question: str, profile: dict[str, Any]) -> str:
        wanted = normalize_question(question)
        for key, value in self._answers.items():
            if normalize_question(key) == wanted and str(value).strip() and not self._placeholder_answer(str(value)):
                return str(value).strip()
        remembered = remembered_answer(question)
        if remembered and not self._placeholder_answer(remembered):
            return remembered
        related = self._related_saved_answer(question)
        if related:
            return related
        return self._reworded_answer(question) or self._profile_answer(question, profile) or self._plain_fact(question)

    def _plain_fact(self, question: str) -> str:
        """What the saved details, the resume and the way the job was opened already say."""
        saved = {**load_answers(), **{normalize_question(key): str(value) for key, value in self._answers.items()}}
        if self._about_job[:2] != (self.state.job_id, self._resume_path):
            try:
                resume = parse_resume(self._resume_path).full_text
            except Exception:
                resume = ""
            try:
                company = str((get_job(self.state.job_id) or {}).get("company") or "") if self.state.job_id else ""
            except Exception:
                company = ""  # Knowing the company only helps. It must never stop an application.
            self._about_job = (self.state.job_id, self._resume_path, company, resume)
        _, _, company, resume = self._about_job
        return reuse.plain_fact(question, saved, company, resume, "LinkedIn" if self._shared_linkedin else "")

    def _usable_saved_answers(self) -> dict[str, str]:
        saved = {**load_answers(), **{normalize_question(key): str(value) for key, value in self._answers.items()}}
        return {key: value.strip() for key, value in saved.items()
                if value.strip() and not self._placeholder_answer(value) and reuse.reusable(key) and not address_key(key)}

    def _reworded_answer(self, question: str) -> str:
        """The user's own answer to the same question asked in other words."""
        key = normalize_question(question)
        if not key or address_key(question) or prefill.contact_key(question):
            return ""
        saved = self._usable_saved_answers()
        if self._reworded.get(key):
            return saved.get(self._reworded[key], "")
        match = reuse.saved_match(question, saved)
        if not match:
            return ""
        self._note_reuse(question, match[0])
        return match[1]

    def _note_reuse(self, question: str, old: str) -> None:
        self._reworded[normalize_question(question)] = normalize_question(old)
        self._set(decision=f"Reused your saved answer to “{old[:70]}” for “{question[:70]}”")
        self._safe_log("answer_reused", f"{question[:120]} <- {old[:120]}")

    def _fill_reworded(self, page: Page, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Let the AI pair new wording with a saved question. It sees no answers and cannot supply one."""
        saved = self._usable_saved_answers()
        fresh = []
        for field in fields:
            label = str(field.get("label") or "")
            key = normalize_question(label)
            if (key and key not in self._reworded and key not in saved and not reuse.saved_match(label, saved) and reuse.reusable(label) and not self._is_skipped(label)
                    and not address_key(label) and not prefill.contact_key(label) and not self._question_caution(label)
                    and any(reuse.compatible(label, old, answer) for old, answer in saved.items())):
                fresh.append(label)
        if not fresh or self._ai_provider() in {"paste", ""}:
            return fields
        payload = {"task": "match_saved_questions", "questions": fresh, "saved_questions": list(saved)}
        try:
            data = extract_json_object(AIAdapter(self._ai_provider()).complete(SAVED_QUESTION_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)))
        except Exception:
            data = {}
        pairs = {}
        for item in (data.get("matches") if isinstance(data, dict) else None) or []:
            if isinstance(item, dict):
                pairs[normalize_question(str(item.get("question") or ""))] = normalize_question(str(item.get("saved_question") or ""))
        for label in fresh:
            old = pairs.get(normalize_question(label), "")
            if old in saved and reuse.compatible(label, old, saved[old]):
                self._note_reuse(label, old)
            else:
                self._reworded[normalize_question(label)] = ""
        profile = load_apply_profile(self._resume_path)
        return [field for field in fields if not (
            self._reworded.get(normalize_question(str(field.get("label") or ""))) and
            (known := self._known_easy_apply_answer(field, profile)) and self._fill_easy_apply_field(page, field, known))]

    def _related_saved_answer(self, question: str) -> str:
        wanted = normalize_question(question)
        if "veteran" not in wanted:
            return ""
        stored = {**load_answers(), **{normalize_question(key): str(value) for key, value in self._answers.items()}}
        for key, value in stored.items():
            text = str(value or "").strip()
            if "veteran" in normalize_question(key) and text and not self._placeholder_answer(text):
                return text
        return ""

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
                      if (e.closest('[data-agent-employment]')) return true;
                      const hay = [
                        e.getAttribute('placeholder') || '',
                        e.getAttribute('aria-label') || '',
                        e.getAttribute('name') || '',
                        e.getAttribute('id') || '',
                        e.closest('label') ? e.closest('label').innerText : '',
                      ].join(' ').toLowerCase();
                      return /search|keyword|postal|job alert|cookie|chat|reply|notified|newsletter|subscribe/.test(hay);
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

    def _easy_apply_root(self, page: Page) -> Any | None:
        try:
            if is_linkedin_easy_apply_url(page.url or ""):
                for sel in EASY_APPLY_ROOT_SELECTORS:
                    loc = page.locator(sel)
                    for i in range(loc.count()):
                        node = loc.nth(i)
                        try:
                            if node.is_visible():
                                return node
                        except Exception:
                            continue
            for sel in EASY_APPLY_ROOT_SELECTORS:
                loc = page.locator(sel)
                for i in range(loc.count()):
                    node = loc.nth(i)
                    try:
                        if not node.is_visible():
                            continue
                        text = (node.inner_text() or "").lower()
                    except Exception:
                        continue
                    if (
                        "apply to" in text
                        or "contact info" in text
                        or "easy apply" in text
                        or re.search(r"\d+\s*/\s*\d+\s*pages", text)
                    ):
                        return node
        except Exception:
            return None
        return None

    def _easy_apply_open(self, page: Page) -> bool:
        if is_linkedin_easy_apply_url(page.url or ""):
            return True
        return self._easy_apply_root(page) is not None

    def _has_application_form(self, page: Page) -> bool:
        try:
            if page.locator("input[type='password']:visible").count():
                return False
            if self._resume_start(page) or workday.has_form(page):
                return True
            forms = page.locator("form#apply-form, form[action*='apply']")
            for i in range(forms.count()):
                try:
                    if forms.nth(i).is_visible():
                        return True
                except Exception:
                    continue
            markers = page.locator("#_systemfield_name, #_systemfield_email, #_systemfield_resume, .ashby-application-form-field-entry")
            for i in range(markers.count()):
                try:
                    if markers.nth(i).is_visible():
                        return True
                except Exception:
                    continue
            files = page.locator("input[type='file']")
            for i in range(files.count()):
                try:
                    if files.nth(i).is_visible() and files.nth(i).evaluate("e => !!e.closest('form')"):
                        return True
                except Exception:
                    continue
            if self._easy_apply_open(page):
                return True
        except Exception:
            return False
        filled, details = 0, set()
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
                        details.add("email" if "email" in hay else "other")
                except Exception:
                    continue
        except Exception:
            return False
        if details == {"email"} and final_control(page) is None and self._visible_apply_button(page) is not None:
            return False  # A job page with an email box for job alerts. Its Apply button opens the form.
        if filled >= 1 or any(frame.locator("form input:visible,form select:visible,form textarea:visible").count()
                              for frame in application_frames(page)):
            return True
        return self._resume_gate(page) is not None or self._question_step(page)

    def _question_step(self, page: Page) -> bool:
        """A later step of an application can hold only questions, with no contact or resume field."""
        try:
            if is_linkedin_url(page.url or "") or not (len(controls(page, NEXT)) == 1 or final_control(page) is not None):
                return False
            labels = {str(field.get("label") or "").strip() for field in self._read_easy_apply_fields(page)}
            return sum(label.endswith("?") for label in labels) >= 2
        except Exception:
            return False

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

    def _apply_control_name(self, btn: Any) -> str:
        try:
            aria = (btn.get_attribute("aria-label") or "").strip()
        except Exception:
            aria = ""
        try:
            label = (btn.inner_text() or "").strip()
        except Exception:
            label = ""
        visible, aria = (re.sub(r"\s*\(?\b(?:opens? )?in (?:a )?new (?:tab|window)\)?", "", re.sub(r"\s+", " ", text), flags=re.I).strip(" (") for text in (label, aria))
        if re.fullmatch(r"(Easy Apply|Apply Now|Apply)", visible, re.I):
            return visible
        return aria or visible

    def _is_similar_job_control(self, btn: Any) -> bool:
        try:
            href = btn.get_attribute("href") or ""
        except Exception:
            href = ""
        hay = href.lower()
        if "similar_jobs" in hay or "origintolandingjobpostings" in hay:
            return True
        started = linkedin_job_id(self._apply_url)
        other = linkedin_job_id(href)
        return bool(started and other and started != other)

    def _is_current_job_apply_control(self, btn: Any) -> bool:
        name = self._apply_control_name(btn).lower()
        if not name or "save" in name or "saved" in name:
            return False
        if self._is_similar_job_control(btn):
            return False
        if len(name) > 48:
            return False
        return bool(
            re.fullmatch(
                r"(easy apply|apply now|apply)( to this job| on company website)?",
                name,
            )
            or re.search(r"\bapply on company website\b", name)
            or re.fullmatch(r"apply for this (job|role|position)", name)
        )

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
            "button:has-text('Apply for this Job')",
            "a:has-text('Apply for this Job')",
            "[role='tab']:has-text('Application')",
            "a[href$='/application']",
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
                    if btn.is_visible() and self._is_current_job_apply_control(btn):
                        return btn
                except Exception:
                    continue
        return None

    def _restore_original_linkedin_job(self, page: Page) -> Page:
        started = linkedin_job_id(self._apply_url)
        current = linkedin_job_id(page.url or "")
        if not started or not current or started == current:
            return page
        self._set(status="opening", message="Returning to the original LinkedIn job")
        log_apply_event(self.state.job_id, "restore_job", page.url or "")
        page.goto(self._apply_url, wait_until="domcontentloaded", timeout=60000)
        if self._shared_linkedin:
            SESSION._set(page_url=page.url)
        self._pace()
        return page

    def _open_pages(self, page: Page) -> list[Page]:
        context = self._context or page.context
        try:
            # A tab left from an earlier application, or the user's own, is never part of this one.
            return [item for item in context.pages if not item.is_closed() and (item is page or item not in self._earlier_tabs)]
        except Exception:
            return [page]

    def _wait_for_handoff_page(self, page: Page, before: list[Page], timeout_ms: int = 12000, start: str = "") -> Page:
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
            if current and current != start and not is_linkedin_url(current) and "offsite-job" not in current:
                return page
            page.wait_for_timeout(250)
        return self._follow_apply_page(page, before)

    @staticmethod
    def _send_is_off(page: Page) -> str:
        """A greyed-out send button means the site still wants something, even when every box looks done."""
        try:
            for frame in [page.main_frame, *application_frames(page)]:
                sends = [b for b in frame.get_by_role("button", name=re.compile(r"^\s*(?:submit|apply|send)(?: (?:my |your )?application)?\s*$", re.I)).all() if b.is_visible()]
                if sends and all(b.is_disabled() for b in sends):
                    return "The site's send button is still greyed out, so something on this page needs an answer. "
        except BrowserError:
            pass
        return ""

    def _await_form(self, page: Page, seconds: float = 25) -> Page:
        """Apply was pressed but a slow site has not shown its form yet. Wait, then open the button's own link once."""
        self._set(status="opening", message="Waiting for the application form to open")
        start, began, opened = page.url or "", time.time(), False
        while time.time() - began < seconds and not self._stop_event.is_set():
            try:
                if page.is_closed():
                    page = self._follow_apply_page(page)
                if self._has_application_form(page) or (page.url != start and self._visible_wall(page)):
                    return page
                if not opened and time.time() - began > 4 and page.url == start and not is_linkedin_url(start):
                    opened, button = True, self._visible_apply_button(page)
                    href = urljoin(start, (button.get_attribute("href") if button is not None else "") or "")
                    if href.startswith(("http://", "https://")) and href.split("#")[0] != start.split("#")[0]:
                        page.goto(href, wait_until="domcontentloaded", timeout=30000)
            except BrowserError:
                pass  # The page is changing.
            page.wait_for_timeout(500)
        return page

    def _chosen_role(self) -> str:
        """The title of the job being applied to."""
        try:
            return str((get_job(self.state.job_id) or {}).get("role") or "")
        except Exception:
            return ""

    def _open_listed_job(self, page: Page) -> None:
        """The employer link opened a list of all openings. Open the chosen one, never a guess."""
        if is_linkedin_url(page.url or "") or self._has_application_form(page):
            return
        target = rightjob.listed(page, self._chosen_role())
        if not target or self._stop_event.is_set():
            return
        self._set(status="opening", message="This page lists every opening. Opening the job you chose")
        self._safe_log("listed_job", target)
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=30000)
            self._dismiss_cookie_banner(page)
            for _ in range(20):
                if self._visible_apply_button(page) is not None or self._has_application_form(page):
                    return
                page.wait_for_timeout(250)
        except BrowserError:
            return

    def _wrong_job_note(self, page: Page) -> str:
        role = self._chosen_role()
        title = "" if is_linkedin_url(page.url or "") else rightjob.other_form(page, role)
        return f"Check this first: the form says “{title}”, but you chose “{role}”. " if title else ""

    def _open_employer_link(self, page: Page) -> Page:
        """LinkedIn's Apply button sometimes does nothing on a later visit. Open the employer link it holds."""
        button = self._visible_apply_button(page) if is_linkedin_url(page.url or "") else None
        href = urljoin(page.url, (button.get_attribute("href") if button is not None else "") or "")
        if "/safety/go" not in href or self._stop_event.is_set():
            return page
        self._set(status="opening", message="LinkedIn did not open the company page. Opening its link")
        self._safe_log("employer_link", "opened the link held by the Apply button")
        before, tab = self._open_pages(page), page.context.new_page()
        try:
            tab.goto(href, wait_until="domcontentloaded", timeout=30000)
            for _ in range(20):
                if not is_linkedin_url(tab.url or "") and (tab.url or "about:blank") != "about:blank":
                    return self._follow_apply_page(tab, before)
                tab.wait_for_timeout(250)
        except BrowserError:
            pass
        tab.close()
        return page

    def _click_continue_handoff(self, page: Page) -> Page:
        btn = self._share_profile_continue(page)
        if btn is None:
            return page
        self._set(status="opening", message="Clicking Continue to open the company job posting")
        log_apply_event(self.state.job_id, "continue", page.url or "")
        before, start = self._open_pages(page), page.url or ""
        try:
            btn.click(timeout=5000)
        except Exception:
            pass
        # The posting opens in a new tab or in this one. Follow whichever comes first.
        nxt = self._wait_for_handoff_page(page, before, timeout_ms=7000, start=start)
        if nxt is page and not page.is_closed() and page.url == start:
            nxt = self._open_employer_link(page)
        for _ in range(20):
            if (nxt.url or "about:blank") != "about:blank":
                break
            nxt.wait_for_timeout(250)
        if self._shared_linkedin:
            SESSION._set(page_url=nxt.url)
        log_apply_event(self.state.job_id, "company_posting", nxt.url or "")
        self._save_apply_links(nxt.url or "")
        return nxt

    def _dismiss_cookie_banner(self, page: Page) -> None:
        """Answer a cookie banner, declining when it offers that. Some sites ignore every click until then."""
        try:
            choice = page.evaluate_handle(r"""() => {
                const text = e => String(e.innerText || '').replace(/\s+/g, ' ').trim();
                const banner = e => {
                    for (let n = e.parentElement, up = 0; n && n !== document.body && up < 7; n = n.parentElement, up++)
                        if (/cookie/i.test(text(n))) return text(n).length < 2500;
                    return false;
                };
                const buttons = [...document.querySelectorAll('button,[role=button]')].filter(e => e.getClientRects().length && banner(e));
                for (const want of [/^(reject|decline|refuse|deny)( all)?( cookies)?$|^(only |use )?(strictly )?(necessary|essential)( cookies)?( only)?$/i,
                                    /^(accept|allow)( all)?( cookies)?$|^(i agree|got it|ok)$/i]) {
                    const hit = buttons.find(e => want.test(text(e)));
                    if (hit) return hit;
                }
                return null;
            }""").as_element()
            if choice is None:
                return
            choice.click(timeout=3000)
            page.wait_for_timeout(800)  # Many sites reload after the choice.
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except BrowserError:
            return

    def _follow_dead_link(self, page: Page, href: str, start: str, before: list[Page], dialogs: int) -> None:
        """Open a link's own address when clicking it did nothing."""
        target = urljoin(start, href or "")
        if (not href or href.startswith("#") or not target.startswith(("http://", "https://")) or is_linkedin_url(start)
                or target.split("#")[0] == start.split("#")[0]):
            return
        for _ in range(8):
            if (self._stop_event.is_set() or page.is_closed() or page.url != start
                    or any(item not in before for item in self._open_pages(page)) or page.locator(DIALOG).count() > dialogs):
                return
            page.wait_for_timeout(250)
        self._safe_log("dead_link", target)
        try:
            page.goto(target, wait_until="domcontentloaded", timeout=30000)
        except BrowserError:
            return

    def _continue_as_guest(self, page: Page) -> bool:
        """Take the route a sign-in page offers to people without an account. It never creates one."""
        start = page.url or ""
        if is_linkedin_url(start) or start in self._guest_tried:
            return False
        # The page may still be reloading after a cookie choice, which can swallow the first attempt.
        for attempt in range(3):
            try:
                page.wait_for_load_state("load", timeout=10000)
                if self._stop_event.is_set():
                    return False
                if attempt and not self._visible_wall(page):
                    return True
                route = next((item for item in page.locator("a:visible, button:visible, [role=button]:visible").all()
                              if GUEST.fullmatch(" ".join((item.inner_text() or "").split()))), None)
                if route is None:
                    break
                if not attempt:
                    self._set(status="opening", message="Continuing without an account")
                    self._safe_log("guest_route", start)
                href = route.get_attribute("href") or ""
                target = urljoin(start, href)
                if href and not href.startswith("#") and target.startswith(("http://", "https://")):
                    page.goto(target, wait_until="domcontentloaded", timeout=30000)
                else:
                    route.click(timeout=5000)
                page.wait_for_timeout(1000)
                if page.url != start or not page.locator("input[type=password]:visible").count():
                    return True
            except BrowserError:
                page.wait_for_timeout(700)
        self._guest_tried.add(start)
        return False

    def _reach_form(self, page: Page) -> Page:
        """From an employer's job page, click Apply and pass an optional sign-in."""
        self._dismiss_cookie_banner(page)
        self._clear_popup(page)
        page = self._click_apply_button(page)
        self._capture_live(page)
        self._wait_if_wall(page)
        return page

    def _click_apply_button(self, page: Page) -> Page:
        if self._has_application_form(page) or self._easy_apply_open(page) or final_control(page) is not None:
            return page
        if is_linkedin_url(page.url or ""):
            try:
                # Left from an earlier visit: this application is not finished yet.
                unfinished = page.locator("button[aria-label^='Did you finish applying'][aria-label$='No']:visible")
                if unfinished.count() == 1:
                    unfinished.click(timeout=2000)
                    page.wait_for_timeout(500)
            except BrowserError:
                pass
        btn = self._visible_apply_button(page)
        if btn is None:
            return page
        self._set(status="opening", message="Clicking Apply to start the application")
        log_apply_event(self.state.job_id, "apply_click", page.url or "")
        before, start = self._open_pages(page), page.url or ""
        href, dialogs = btn.get_attribute("href") or "", page.locator(DIALOG).count()
        for _ in range(5):
            # Once the Continue popup is open it covers Apply, so another click could only time out.
            if self._share_profile_continue(page) is not None:
                return page
            try:
                btn.click(timeout=1500, no_wait_after=True)
                break
            except Exception:
                continue
        else:
            return page
        self._pace()
        page.wait_for_timeout(600)
        self._follow_dead_link(page, href, start, before, dialogs)
        pages = self._open_pages(page)
        newcomers = [item for item in pages if item not in before]
        if newcomers:
            nxt = self._wait_for_handoff_page(page, before, timeout_ms=4000)
            return self._restore_original_linkedin_job(nxt)
        if "/safety/go" in href:
            for _ in range(8):
                if self._share_profile_continue(page) is not None or page.locator(DIALOG).count() > dialogs or len(self._open_pages(page)) > len(before):
                    break
                page.wait_for_timeout(250)
            else:
                return self._open_employer_link(page)
        return self._restore_original_linkedin_job(page)

    def _open_company_application_tab(self, page: Page) -> Page:
        if self._has_application_form(page) or self._easy_apply_open(page):
            return page
        url = page.url or ""
        if "ashbyhq.com" not in url or url.rstrip("/").endswith("/application"):
            return page
        target = None
        for sel in (
            "[role='tab']:has-text('Application')",
            "a[href$='/application']",
            "a:has-text('Apply for this Job')",
            "button:has-text('Apply for this Job')",
        ):
            loc = page.locator(sel)
            try:
                for i in range(loc.count()):
                    item = loc.nth(i)
                    if item.is_visible():
                        target = item
                        break
            except Exception:
                continue
            if target is not None:
                break
        if target is None:
            return page
        self._set(status="opening", message="Opening the company application form")
        try:
            target.click()
        except Exception:
            return page
        self._pace()
        for _ in range(20):
            if self._has_application_form(page):
                break
            page.wait_for_timeout(250)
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

    def _save_apply_links(self, url: str) -> None:
        job_id = str(self.state.job_id or "")
        if not job_id:
            return
        fields: dict[str, str] = {}
        if job_id.isdigit():
            fields["linkedin_url"] = f"https://www.linkedin.com/jobs/view/{job_id}"
        cleaned = (url or "").strip()
        if cleaned and not is_linkedin_url(cleaned):
            fields["job_url"] = cleaned
        elif cleaned:
            fields["job_url"] = cleaned
        if not fields:
            return
        try:
            update_job(job_id, **fields)
        except KeyError:
            return

    def _still_on_linkedin_job(self, page: Page) -> bool:
        url = page.url or ""
        if not is_linkedin_url(url):
            return False
        if (
            self._has_application_form(page)
            or self._easy_apply_open(page)
            or is_linkedin_easy_apply_url(url)
        ):
            return False
        if self._share_profile_continue(page) is not None:
            return True
        return "/jobs/" in url

    def _address_blocker(self, page: Page, fields=None) -> str:
        if fields is None:
            fields = self._read_easy_apply_fields(page)
        for f in fields:
            if self._is_skipped(f.get("label")) and not self._field_must_be_answered(f):
                continue
            if f.get("managed_choice") and f.get("expanded"):
                return f"Finish selecting {f['label']} before continuing."
            if (address_key(f.get("label", "")) == "state" and f.get("managed_choice")
                    and not f.get("value") and self._known_answer("state", {})):
                return "State/Province is still empty. Confirm the country and select the saved state."
        missing = [f["label"] for f in fields if address_key(f.get("label", ""))
                   and self._field_must_be_answered(f) and not self._easy_apply_field_answered(f)]
        if missing:
            return "Required address fields still empty: " + ", ".join(missing)
        text = self._page_body_text(page)
        if not fields and re.search(r"(?m)^\s*\d+\.\s*profile information\s*\*?\s*$", text):
            visible = self._review_summary_fields(page)
            if visible:
                fields = visible
            else:
                return "I can see Profile Information but cannot read its fields. Check the form in the browser before continuing."
        keys = {address_key(f.get("label", "")) for f in fields}
        for label in re.findall(r"(?im)^\s*(address line 1|city|zip/postal code)\s*\*", text):
            if address_key(label) not in keys:
                return f"I cannot verify the required {label} field. Check the application browser."
        return ""

    def _recover_step(self, page: Page, *, visual=True) -> bool:
        """Re-read the live fields after asynchronous validation or a widget replacement."""
        if self._stop_event.is_set() or self._visible_wall(page):
            return False
        if final_control(page) is not None:
            # A single-page application can show Submit beside empty inputs.
            # Only recover blank contact controls here, never navigate.
            return visual and self.recovery.recover(page, self, load_apply_profile(self._resume_path))

        def form_state():
            return [(f.get("label"), f.get("value"), f.get("disabled"), f.get("expanded"))
                    for f in self._read_easy_apply_fields(page)]
        before = form_state()
        self._set(message="Checking the current step and retrying missing fields")
        self._choice_options.clear()
        self._wd_options.clear()
        self._fill_saved_answers(page)
        self._repair_fields_with_errors(page)
        if visual and not self._stop_event.is_set():
            if self.recovery.recover(page, self, load_apply_profile(self._resume_path)):
                return True
        return before != form_state()

    def _next_step(self, page: Page, goal: str) -> tuple[bool, str]:
        # Retry after refreshing dependent controls, never replay a successful click.
        if self.state.status == "questions":
            missing = self._unanswered_required_fields(page)
            labels = ", ".join(str(f.get("label") or "required field") for f in missing[:6])
            return False, "Waiting for required answers" + (f": {labels}." if labels else ".")
        self._clear_popup(page)
        before = step_signature(page)
        note = "The step did not advance."
        for attempt in range(3):
            if self._stop_event.is_set():
                return False, "Stopped"
            if attempt:
                page.wait_for_timeout(350 * attempt)
            if self._visible_wall(page):
                self._wait_if_wall(page)
                if self._stop_event.is_set():
                    return False, "Stopped"
            if final_control(page) is not None or step_signature(page) != before:
                return True, "The application changed steps."
            if attempt:
                self._recover_step(page, visual=attempt == 2)
                if step_signature(page) != before:
                    return True, "The application changed steps."
            blocker = self._address_blocker(page)
            missing = self._unanswered_required_fields(page)
            if blocker or missing:
                labels = ", ".join(str(f.get("label") or "required field") for f in missing[:6])
                note = blocker or f"Complete the required fields before continuing: {labels}."
                continue
            buttons = controls(page, NEXT)
            if len(buttons) != 1 or not buttons[0].is_enabled():
                note = navigation_status(page)
                if buttons or attempt or self._ai_provider() in {"mock", "paste"}:
                    continue
                # An unfamiliar caption: let the AI pick from the buttons that are really on the page.
                decision = self._ask_model_for_page(page, goal + " Choose the visible button that moves to the next section. Never submit.")
                target = str(decision.get("target") or "")
                if (decision.get("action") != "click" or self._stop_event.is_set() or self._visible_wall(page)
                        or named_button(page, target) is None):
                    continue
                self._set(decision=f"AI chose {target[:60]}")
                advanced, note = click_next(page, target)
                self._capture_live(page)
                if advanced:
                    return True, note
                continue
            if not attempt and self._ai_provider() not in {"mock", "paste"}:
                decision = self._ask_model_for_page(page, goal + " Check for missing information. Never submit.")
                if decision.get("action") == "wait":
                    page.wait_for_timeout(500)
                if decision.get("action") == "stop":
                    return False, str(decision.get("reason") or "Check the current step.")[:300]
            if self._stop_event.is_set():
                return False, "Stopped"
            if step_signature(page) != before:
                return True, "The application changed steps."
            if self._visible_wall(page):
                self._wait_if_wall(page)
                if self._stop_event.is_set() or step_signature(page) != before:
                    return True, "Verification rechecked."
            if self._unanswered_required_fields(page) or self._address_blocker(page):
                continue
            self._set(decision="Verified application step · Next")
            seen = len(questions.ALL_NEEDED.findall(self._page_body(page)))
            try:
                advanced, note = click_next(page)
            except Exception as exc:
                note = f"Next could not be activated ({type(exc).__name__})."
                continue
            self._capture_live(page)
            if advanced:
                self._rejected.clear()
                return True, note
            if needed := self._note_blank_rejection(page, seen):
                return False, needed
            if "was clicked" in note:
                # Wait for a slow transition. Only re-click after a verifiable correction.
                page.wait_for_timeout(700)
                if step_signature(page) != before or final_control(page) is not None:
                    return True, "The application changed steps."
                if not self._recover_step(page):
                    invalid = page.locator('[aria-invalid=true]:visible, input:invalid:visible, select:invalid:visible')
                    if invalid.count():
                        label = self._question_label(invalid.first)
                        if label:
                            note = f"The employer needs a valid answer for {label}."
                    return False, note
        return False, " ".join(filter(None, (note, self.recovery.last_issue)))

    def _advance_resume_start(self, page: Page) -> None:
        if not self._resume_start(page):
            return
        self._set(status="uploading", message="Adding the approved resume to Getting Started")
        name = Path(self._resume_path).name
        target = self._resume_file_input(page)

        def attached():
            if not name:
                return False
            if any(item.is_visible() for item in page.get_by_text(name, exact=False).all()):
                return True
            return bool(target is not None and target.count() and
                        target.evaluate("el => el.files[0]?.name || ''") == name)

        if not attached() and target is not None and not target.evaluate("el => el.files.length"):
            self._upload_resume(page, self._resume_path)
        while not self._stop_event.is_set() and self._resume_start(page):
            self._wait_if_wall(page)
            if self._stop_event.is_set() or not self._resume_start(page):
                return
            for _ in range(20):
                buttons = controls(page, NEXT)
                if self._stop_event.is_set() or not self._resume_start(page):
                    return
                if attached() and len(buttons) == 1 and buttons[0].is_enabled():
                    break
                page.wait_for_timeout(250)
            note = "The approved resume is not visible. Check the file and upload status."
            if attached():
                advanced, note = self._next_step(page, "The approved resume is attached. Advance to profile information.")
                if advanced and not self._resume_start(page):
                    break
            self._pause_for_manual(page, note, wizard=True)
        if not self._stop_event.is_set():
            self._wait_if_wall(page)

    def _resume_gate(self, page: Page) -> dict[str, Any] | None:
        """A first step that asks only for a resume. A posting with its own Apply button isn't one."""
        if is_linkedin_url(page.url or ""):
            return None
        gate = resume_gate.find(page)
        if (not gate or workday.is_workday_page(page) or self._resume_start(page)
                or self._easy_apply_open(page) or self._visible_apply_button(page) is not None):
            return None
        return gate

    def _consent_notice(self, gate: dict[str, Any]) -> str:
        """Point out an unticked agreement once. The app never ticks it; the user decides."""
        unticked = resume_gate.pending_consent(gate)
        if not unticked or self._consent_notified:
            return ""
        self._consent_notified = True
        return (f"This site shows an agreement next to the resume upload that is not ticked: “{unticked[0]}” "
                "Tick it in the browser if you agree. Then type “continue” and I will upload the resume.")

    def _send_resume_to_gate(self, page: Page, gate: dict[str, Any]) -> str:
        """Attach the approved resume once. Returns a problem to report, or an empty string."""
        if not Path(self._resume_path).is_file():
            return "The approved resume file is missing. Approve the resume again."
        notice = "Uploading the approved resume to start this application"
        if terms := resume_gate.accepted_consent(gate):
            notice += f". This site states: {terms[0]}"
        self._set(message=notice)
        name = resume_gate.attach(page, gate, self._resume_path)
        if not name:
            return "I could not open this site's file picker. Add the resume in the browser, then type “continue”."
        self._resume_sent = name
        self._safe_log("resume_upload", f"{name} · {page.url}")
        return ""

    def _after_gate_ready(self, page: Page) -> bool:
        if self._resume_gate(page):
            return False
        return bool(final_control(page) is not None or controls(page, NEXT)
                    or any(f.get("kind") != "checkbox" for f in self._read_easy_apply_fields(page)))

    def _wait_after_gate(self, page: Page, timeout: float = 45) -> str:
        """Wait for the site to read the resume. Returns a problem, or an empty string once it moved on."""
        deadline = time.time() + timeout
        while time.time() < deadline and not self._stop_event.is_set():
            if self._visible_wall(page) or self._after_gate_ready(page):
                return ""
            gate = self._resume_gate(page)
            if gate:
                if final_control(page) is not None and resume_gate.shows_file(gate, self._resume_sent):
                    return ""
                if error := resume_gate.upload_error(gate):
                    self._resume_sent = ""
                    return f"The site did not accept the resume: {error}"
                buttons = controls(page, NEXT)
                if len(buttons) == 1 and buttons[0].is_enabled() and resume_gate.shows_file(gate, self._resume_sent):
                    advanced, note = self._next_step(page, "The approved resume is attached. Continue to the next step.")
                    # The site can leave the resume step without the change being recognised.
                    return "" if advanced or self._after_gate_ready(page) else note
            page.wait_for_timeout(500)
        if self._stop_event.is_set():
            return ""
        return "I uploaded the resume but the site has not shown the next step. Check the browser, then type “continue”."

    def _advance_resume_gate(self, page: Page) -> bool:
        """Upload the resume on a resume-only step and wait for the questions behind it."""
        # Chat may already have sent the resume, leaving only a parsing screen.
        if not self._resume_sent and not self._resume_gate(page):
            return False
        while not self._stop_event.is_set():
            self._wait_if_wall(page)
            gate = self._resume_gate(page)
            if self._stop_event.is_set() or not gate:
                break
            self._set(status="uploading", message="This application starts with a resume upload")
            self._capture_live(page)
            if not self._resume_sent and (notice := self._consent_notice(gate)):
                self._pause_for_manual(page, notice, wizard=True, assist=False)
                continue
            note = "" if self._resume_sent else self._send_resume_to_gate(page, gate)
            if not note:
                note = self._wait_after_gate(page)
            self._capture_live(page)
            if note and not self._stop_event.is_set():
                self._pause_for_manual(page, note, wizard=True)
            elif not self._visible_wall(page):
                break
        if not self._stop_event.is_set() and not self._after_gate_ready(page):
            # The drop zone is gone but a parsing screen may still be showing.
            if note := self._wait_after_gate(page):
                self._pause_for_manual(page, note, wizard=True)
        if not self._stop_event.is_set():
            self._wait_for_autofill(page, [])
        return True

    def upload_from_chat(self, page: Page) -> tuple[bool, str]:
        """Upload the approved resume because the user asked for it. Returns (uploaded, reply)."""
        if self._signin_prompt(page) or page.locator("input[type=password]:visible").count():
            return False, "This page is showing a sign-in form with a password. Sign in there, then type “continue”."
        name = Path(self._resume_path).name
        if popups.find(page) is not None:
            self._popup_resume = ""  # Still asking, so the user's request is a new try.
            self._popups_left.clear()
            self._clear_popup(page)
            if self._popup_resume:
                self._capture_live(page)
                if popups.find(page) is None:
                    return True, f"Uploaded {self._popup_resume}. Continuing the application."
                return False, "I gave the popup your resume, but it is still open. Check the browser for a message from the site."
        elif self._popup_resume:
            return True, f"{self._popup_resume} is already uploaded. Continuing the application."
        gate = self._resume_gate(page)
        if gate:
            if notice := self._consent_notice(gate):
                return False, notice
            problem = self._send_resume_to_gate(page, gate)
            self._capture_live(page)
            return (False, problem) if problem else (True, f"Uploaded {self._resume_sent}. Continuing the application.")
        if self._easy_apply_open(page) or self._resume_file_input(page) is not None:
            if not Path(self._resume_path).is_file():
                return False, "The approved resume file is missing. Approve the resume again."
            self._upload_resume(page, self._resume_path)
            if self._approved_resume_selected(page, self._resume_path):
                return True, f"Uploaded {name}."
            return False, "I tried the upload, but the page does not show the resume yet. Check the browser."
        return False, "I don't see a resume upload on the current page."

    def _open_form_page(self, page: Page) -> Page | None:
        """The open tab that shows the application form, made current."""
        for candidate in [page, *reversed(self._open_pages(page))]:
            if candidate.is_closed() or is_linkedin_url(candidate.url or ""):
                continue
            if self._resume_sent or self._has_application_form(candidate) or final_control(candidate) is not None:
                if candidate is not page:
                    self._page = candidate
                    if self._shared_linkedin:
                        SESSION._page = candidate
                        SESSION._set(page_url=candidate.url)
                self._wait_if_wall(candidate)
                return candidate
        return None

    def _wait_for_form(self, page: Page) -> Page:
        """Stay paused and reachable from chat until an application form is on screen."""
        self._awaiting_form = True
        try:
            while not self._stop_event.is_set():
                self._pause_for_manual(
                    page,
                    "I can't find the application form on this page. Open it in the browser window, "
                    "then type “continue”. If it only asks for a resume, type “upload my resume”.",
                    wizard=True,
                )
                if self._stop_event.is_set():
                    break
                # The user may have opened the form in another tab.
                if found := self._open_form_page(page):
                    return found
                page = self._reach_form(self._page if self._page and not self._page.is_closed() else page)
                if self._stop_event.is_set():
                    break
                if found := self._open_form_page(page):
                    return found
        finally:
            self._awaiting_form = False
        return page

    @staticmethod
    def _closed_job(page: Page) -> bool:
        """LinkedIn says under the job title that the job is closed. The description and other jobs never count."""
        if not is_linkedin_url(page.url or ""):
            return False
        try:
            shown = page.locator("main").first.inner_text(timeout=2000) if page.locator("main").count() else page.locator("body").inner_text(timeout=2000)
        except BrowserError:
            return False
        top = re.split(r"\n\s*About the job\b", shown, maxsplit=1)[0][:1500]
        return bool(re.search(r"^\s*no longer accepting applications\W*$", top, re.I | re.M))

    def _open_framed_posting(self, page: Page) -> None:
        """Some careers pages show the job inside a frame from their hiring system. Open that job itself, without the page's chat boxes."""
        if is_linkedin_url(page.url or ""):
            return
        for _ in range(12):
            for frame in page.frames[1:]:
                job = re.match(r"(https://jobs\.ashbyhq\.com/[^/?#]+/[0-9a-f]{8}-[0-9a-f-]{27})(?:/application)?/?\?[^#]*\bembed=", frame.url or "")
                # Only the very job the address of this page names, never a list or another opening.
                if job and job[1][-36:] in page.url:
                    page.goto(job[1] + "/application", wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(800)
                    return
            if not re.search(r"[?&]ashby_jid=", page.url or ""):
                return
            page.wait_for_timeout(300)

    def _open_application(self, page: Page) -> Page:
        page = self._restore_original_linkedin_job(page)
        if self._visible_apply_button(page) is None and self._closed_job(page):
            raise RuntimeError("This job is closed. LinkedIn says it is no longer accepting applications, so there is nothing to apply to.")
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
        if workday.is_workday_page(page) and not self._has_application_form(page):
            page = self._open_workday_application(page)
        self._open_framed_posting(page)
        self._open_listed_job(page)
        if not is_linkedin_url(page.url or "") and not self._has_application_form(page) and self._visible_apply_button(page) is not None:
            page = self._reach_form(page)
            if self._stop_event.is_set():
                return page
        if workday.is_workday_page(page) and self._workday_start_open(page):
            page = self._open_workday_application(page)
        if not self._has_application_form(page):
            page = self._follow_model_actions(
                page,
                "Open the application form for this job. Do not leave this job posting. Do not submit an application.",
            )
            self._capture_live(page)
        self._wait_if_wall(page)
        if self._stop_event.is_set():
            return page
        if not self._has_application_form(page) and final_control(page) is None:
            page = self._click_apply_button(page)
            self._capture_live(page)
            page = self._open_company_application_tab(page)
            self._capture_live(page)
            self._dismiss_cookie_banner(page)
            if workday.is_workday_page(page) and not self._has_application_form(page):
                page = self._open_workday_application(page)
            if self._share_profile_continue(page) is not None:
                page = self._click_continue_handoff(page)
                self._capture_live(page)
            page = self._click_apply_now_choice(page)
            self._capture_live(page)
            for _ in range(30):
                if self._signin_prompt(page):
                    self._wait_if_wall(page)
                if self._stop_event.is_set():
                    return page
                if self._has_application_form(page) or self._easy_apply_open(page):
                    break
                page.wait_for_timeout(300)
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return page
            if (
                not is_linkedin_url(page.url or "")
                and not self._has_application_form(page)
                and page.locator("input[type='password']:visible").count() == 0
            ):
                page = self._wait_for_form(page)
                if self._stop_event.is_set():
                    return page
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
            self._save_apply_links(page.url or "")
        return page

    def _easy_apply_scope(self, page: Page) -> Any:
        return self._easy_apply_root(page) or page.locator("body")

    def _reveal_review_answers(self, page: Page) -> None:
        root = self._easy_apply_root(page)
        if root is None:
            return
        try:
            root.evaluate(
                """root => {
                  const nodes = [...root.querySelectorAll('h3, h4, p, span, div, li')];
                  const target = nodes.find((node) => {
                    const text = String(node.innerText || '').replace(/\\s+/g, ' ').trim();
                    return /citizen|green card/i.test(text) && text.length < 220;
                  });
                  const scrollers = [root, ...root.querySelectorAll('*')].filter((node) => node.scrollHeight > node.clientHeight + 20);
                  const scroller = scrollers.sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight))[0];
                  if (target && scroller) {
                    const top = target.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
                    scroller.scrollTop = Math.max(0, top - 80);
                  } else if (scroller) {
                    scroller.scrollTop = scroller.scrollHeight;
                  }
                }"""
            )
            page.wait_for_timeout(200)
        except Exception:
            return

    def _easy_apply_text(self, page: Page) -> str:
        root = self._easy_apply_root(page)
        try:
            if root is not None:
                return root.inner_text() or ""
        except Exception:
            pass
        return self._page_body(page)

    def _easy_apply_review_ready(self, page: Page) -> bool:
        text = self._easy_apply_text(page).lower()
        if "review your application" in text or "submit application" in text:
            submit = self._easy_apply_button(page, ("submit application",))
            if submit is not None:
                return True
        return False

    def _easy_apply_button(self, page: Page, labels: tuple[str, ...]) -> Any | None:
        root = self._easy_apply_scope(page)
        try:
            buttons = root.locator("button, [role='button']")
            count = buttons.count()
        except Exception:
            return None
        wanted = tuple(label.lower() for label in labels)
        for i in range(count):
            btn = buttons.nth(i)
            try:
                if not btn.is_visible():
                    continue
                label = ((btn.inner_text() or "") + " " + (btn.get_attribute("aria-label") or "")).strip().lower()
            except Exception:
                continue
            if any(token in label for token in wanted):
                if "submit" in label and "submit application" not in wanted:
                    continue
                return btn
        return None

    def _field_scope(self, page, field):
        if not field.get("frame_key"):
            return self._easy_apply_scope(page)
        frame = self._field_frames.get(field["frame_key"])
        if not frame or frame.is_detached() or frame.page != page:
            return None
        if field["frame_key"] != self._frame_key(frame) or not frame.frame_element().is_visible():
            return None
        return frame.locator("body")

    @staticmethod
    def _frame_key(frame):
        return str(id(frame)) + ":" + hashlib.sha256(frame.url.encode()).hexdigest()[:16]

    def _read_easy_apply_fields(self, page: Page) -> list[dict[str, Any]]:
        fields = self._read_scope_fields(page, self._easy_apply_scope(page))
        for frame in application_frames(page):
            key = self._frame_key(frame)
            self._field_frames[key] = frame
            for item in self._read_scope_fields(page, frame.locator("body"), embedded=True):
                fields.append({**item, "frame_key": key})
        labels = [normalize_question(str(item.get("label") or "")) for item in fields]
        for item, label in zip(fields, labels):
            if labels.count(label) > 1:
                item["repeated"] = True
        return fields

    @staticmethod
    def _contact_field(field: dict[str, Any]) -> str:
        """The applicant detail a plain text field holds, or '' when it must not be judged as one."""
        if (field.get("review") or field.get("history") or field.get("repeated") or field.get("managed_choice")
                or field.get("searchable") or field.get("workday") or str(field.get("kind") or "") != "text"):
            return ""
        return prefill.contact_key(field.get("label"))

    def _read_scope_fields(self, page, root, embedded=False):
        try:
            fields = list(
                root.evaluate(
                    """root => {
                      const inHistory = HISTORY_CHECK;
                      const fields = [];
                      const seenRadio = new Set();
                      const clean = (text) => String(text || '').replace(/\\s+/g, ' ').replace(/this field is required/ig, '').replace(/\\*+$/g, '').trim();
                      const optionOnly = (text) => /^(yes|no|y|n)$/i.test(clean(text));
                      const visibleEnough = (el) => {
                        if (!el || el.closest('[hidden], [aria-hidden="true"]')) return false;
                        const nodes = [el, el.closest('label'), el.closest('fieldset, [role="radiogroup"], [role="group"]')].filter(Boolean);
                        return nodes.some((node) => {
                          const style = window.getComputedStyle(node);
                          if (style.display === 'none' || style.visibility === 'hidden') return false;
                          if (typeof node.checkVisibility === 'function' && node.checkVisibility()) return true;
                          const rect = node.getBoundingClientRect();
                          return rect.width > 0 && rect.height > 0;
                        });
                      };
                      const genericPrompt = (text) => /^((?:search|select|textbox)(?:\\.{3}|…)?|(?:please )?(?:select|choose|pick)(?: (?:an?|one|the|your))?(?: (?:item|option|answer|value|choice|one))?(?: from (?:the )?list)?(?:\\.{3}|…)?|type here\\.{0,3}|type your (?:response|answer)(?: here)?\\.{0,3}|start typing\\.{0,3}|hello@example\\.com\\.{0,3})$/i.test(clean(text));
                      QUESTION_TITLES
                      const untitled = new Set();
                      const titled = (el, node) => { untitled.add(el); return clean(node.innerText); };
                      root.querySelectorAll('[data-studio-key]').forEach((el) => el.removeAttribute('data-studio-key'));
                      const keys = {};
                      const keyFor = (els, label) => {
                        keys[label] = (keys[label] || 0) + 1;
                        const key = `${label.slice(0, 120)}#${keys[label]}`;
                        els.forEach((el) => el.setAttribute('data-studio-key', key));
                        return key;
                      };
                      const labelFor = (el) => {
                        if (PHONE_CODE_CHECK(el)) return 'Country phone code';
                        const part = (SCHOOL_PART)(el);
                        if (part) return part;
                        const wd = el.closest('[data-automation-id^="formField-"]');
                        const ownLabel = wd && wd.querySelector('label,legend');
                        if (ownLabel && !el.matches('input[type=radio]') && clean(ownLabel.innerText))
                          return clean(ownLabel.innerText);
                        if (el.matches('select,[role=combobox],[aria-autocomplete]')) {
                          const name = clean(el.getAttribute('aria-label'));
                          if (name && !el.hasAttribute('aria-labelledby') && !genericPrompt(name)) return name;
                          const wrapper = el.closest('label');
                          if (wrapper) {
                            const copy = wrapper.cloneNode(true);
                            copy.querySelectorAll('select,input,[role=listbox]').forEach(node => node.remove());
                            if (clean(copy.textContent)) return clean(copy.textContent);
                          }
                        }
                        const labelledBy = el.getAttribute('aria-labelledby');
                        if (labelledBy) {
                          const text = labelledBy.split(/\\s+/).map((id) => {
                            const node = document.getElementById(id);
                            return node ? node.textContent : '';
                          }).join(' ');
                          if (clean(text) && !optionOnly(text) && !genericPrompt(text)) return clean(text);
                        }
                        // A section titled “Address” with its own label on every box: the box's label is the question.
                        const ownTitle = (e) => e.matches('input:not([type=radio]):not([type=checkbox]),textarea,select') && e.labels?.[0] && !e.labels[0].contains(e) ? clean(e.labels[0].innerText) : '';
                        const mine = ownTitle(el), section = mine && el.closest('fieldset, [role="group"]');
                        if (section && !optionOnly(mine) && !genericPrompt(mine) && !/^(?:month|day|year|date|from|to|mm|dd|yyyy|hours?|minutes?)\\b/i.test(mine)
                            && new Set([...section.querySelectorAll('input,textarea,select')].map(ownTitle).filter(Boolean)).size > 2) return mine;
                        const group = el.closest('fieldset, [role="radiogroup"], [role="group"], [data-testid="field"], [data-test-form-element], .fb-dash-form-element, .jobs-easy-apply-form-element, .ashby-application-form-field-entry, [class*="fieldEntry"], [class*="field-entry"], .resumator-field-wrapper');
                        // A box in a large section says what it agrees to in its own words, never in the section's title.
                        const said = el.type === 'checkbox' ? clean(el.labels?.[0]?.innerText || '') : '';
                        if (group && said && !optionOnly(said) && !genericPrompt(said)
                            && group.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]),textarea,select').length > 2) return said.replace(/^\\*\\s*/, '');
                        const placeholder = clean(el.getAttribute('placeholder') || '');
                        const groupedInputs = group ? group.querySelectorAll('input:not([type="hidden"]), textarea, select') : [];
                        if (placeholder && !genericPrompt(placeholder) && groupedInputs.length > 1) return placeholder;
                        const identName = `${el.getAttribute('name') || ''} ${el.id || ''}`.toLowerCase();
                        if (identName.includes('disability_signature')) return 'Disability signature';
                        if (identName.includes('disability_date')) return 'Disability date';
                        if (group) {
                          const legend = group.querySelector('legend, [role="heading"], h3, h4, .fb-dash-form-element__label, label.fb-dash-form-element__label, .resumator-label');
                          if (legend && clean(legend.innerText) && !optionOnly(legend.innerText) && !genericPrompt(legend.innerText)) return clean(legend.innerText);
                          const outside = el.type === 'radio' && choiceHost(el) === group && questionNode(el);
                          if (outside) return titled(el, outside);
                          const first = clean((group.innerText || '').split('\\n')[0]);
                          if (first && !optionOnly(first) && !genericPrompt(first) && first.length < 240) return first;
                          const question = [...group.querySelectorAll('span, p, legend, label, h3, h4')]
                            .map((node) => clean(node.innerText))
                            .find((text) => text && !optionOnly(text) && !genericPrompt(text) && text.length > 2);
                          if (question) return question;
                        }
                        const asked = el.type === 'radio' && questionNode(el);
                        if (asked) return titled(el, asked);
                        if (el.id) {
                          const lab = root.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                          if (lab && clean(lab.innerText) && !optionOnly(lab.innerText) && !genericPrompt(lab.innerText)) return clean(lab.innerText);
                        }
                        const parent = el.closest('label');
                        if (parent && clean(parent.innerText) && !optionOnly(parent.innerText) && !genericPrompt(parent.innerText)) return clean(parent.innerText);
                        const own = clean(el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || '');
                        const code = !el.getAttribute('aria-label') && !el.getAttribute('placeholder') && /\\d{4,}/.test(own);
                        const vague = !own || code || genericPrompt(own) || /^[mdy\\W]+$/i.test(own) || (el.type === 'range' && genericSlider(own));
                        const above = el.type !== 'checkbox' && (vague ? questionNode(el) : titleNode(group || el, [el], 1));
                        if (above) return titled(el, above);
                        let node = (group || el).previousElementSibling;
                        while (node) {
                          const text = clean(node.innerText);
                          if (text && text.length > 2 && !optionOnly(text) && !genericPrompt(text) && !/^(back|next|review)$/i.test(text)) return text;
                          node = node.previousElementSibling;
                        }
                        const fallback = clean(el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || '');
                        return /^(?:search|select|textbox|type here|start typing|hello@example\\.com)[.…]*$/i.test(fallback) ? '' : fallback;
                      };
                      const nearbyText = (el) => {
                        let node = el;
                        for (let i = 0; i < 6 && node; i++) {
                          const text = clean(node.innerText || '');
                          if (text && text.length < 500) return text;
                          node = node.parentElement;
                        }
                        const group = el.closest('fieldset, [role="radiogroup"], [role="group"], [data-test-form-element], .fb-dash-form-element, .jobs-easy-apply-form-element');
                        return clean((group && group.innerText) || labelFor(el) || '');
                      };
                      const isOptional = (el) => /\\boptional\\b/i.test(nearbyText(el));
                      const requiredMark = (el) => {
                        const group = el.closest('.ashby-application-form-field-entry, [class*="fieldEntry"], [class*="field-entry"], fieldset, [role="radiogroup"], [role="group"]') || el.parentElement;
                        const title = group && group.querySelector('.ashby-application-form-question-title, label, legend');
                        if (!title) return false;
                        if (/required/i.test(title.className || '')) return true;
                        if (title.getAttribute('aria-required') === 'true') return true;
                        const after = String((window.getComputedStyle(title, '::after') || {}).content || '');
                        return after.includes('*');
                      };
                      const isRequired = (el) => {
                        const hay = nearbyText(el) + (untitled.has(el) && /\\*\\s*$/.test((questionNode(el) || {}).innerText || '') ? ' *' : '');
                        if (/this field is required/i.test(hay)) return true;
                        if (isOptional(el)) return false;
                        if (el.required || el.getAttribute('aria-required') === 'true') return true;
                        if (el.getAttribute('aria-required') === 'false') return false;
                        if (requiredMark(el)) return true;
                        return /\\*/.test(hay);
                      };
                      const yesNoGroupFor = (el) => el && el.closest('.ashby-application-form-input-yesno, [class*="input-yesno"]');
                      const blankValue = (value) => {
                        const text = String(value || '').replace(/\\s+/g, ' ').trim();
                        if (!text || /^select\\b/i.test(text)) return true;
                        if (/^resumator_no_selection$/i.test(text)) return true;
                        if (/^no data$/i.test(text) || /^no selection$/i.test(text)) return true;
                        return /^-*\\s*no answer\\s*-*$/i.test(text);
                      };
                      for (const el of root.querySelectorAll('input, textarea, select')) {
                        const typ = (el.getAttribute('type') || el.tagName.toLowerCase()).toLowerCase();
                        if (['hidden', 'submit', 'button', 'file', 'password'].includes(typ)) continue;
                        if (el.closest('[data-agent-employment]')) continue;
                        if (!el.name && !el.id && el.closest('[data-automation-id^="formField-"]')?.querySelector('button[aria-haspopup=listbox]')) continue;
                        if (el.closest('[data-automation-id="dateInputWrapper"], [data-automation-id="multiSelectContainer"], [data-uxi-widget-type="multiselect"]')) continue;
                        // A drawn radio button often keeps the real one hidden inside it.
                        const drawn = typ === 'radio' && el.closest('[role="radiogroup"] [role="radio"]');
                        if (!visibleEnough(drawn || el)) continue;
                        // The search box inside a phone number's own country list is not a question.
                        if (typ === 'search' && el.closest('[role=dialog],.iti__dropdown-content')?.parentElement?.parentElement?.querySelector('input[type=tel]')) continue;
                        if (el.closest('header, nav, footer, [role="banner"]')) continue;
                        const ident = `${el.getAttribute('name') || ''} ${el.id || ''} ${el.getAttribute('aria-label') || ''}`.toLowerCase();
                        if (ident.includes('recaptcha') || ident.includes('captcha')) continue;
                        if (typ === 'radio') {
                          const host = el.name ? null : choiceHost(el);
                          const name = el.getAttribute('name') || host || labelFor(el);
                          if (seenRadio.has(name)) continue;
                          seenRadio.add(name);
                          const radios = el.name
                            ? [...root.querySelectorAll(`input[type="radio"][name="${CSS.escape(el.name)}"]`)]
                            : host ? [...host.querySelectorAll('input[type="radio"]')]
                            : [...root.querySelectorAll('input[type="radio"]')].filter((item) => labelFor(item) === labelFor(el));
                          // Each choice may carry its own caption and nothing may name the whole group.
                          const captioned = new Set(radios.map((item) => clean(labelFor(item)))).size > 1;
                          const optionText = (item) => {
                            const short = (text) => {
                              const value = clean(text);
                              if (!value || value.length > 180) return '';
                              const question = clean(labelFor(item));
                              if (question && value === question && !captioned) return '';
                              return value;
                            };
                            const own = (node) => {
                              if (!node) return '';
                              return short([...node.childNodes].filter((child) => child.nodeType === 3).map((child) => child.textContent).join(' '));
                            };
                            const face = item.parentElement && item.parentElement.closest('[role="radiogroup"] [role="radio"]');
                            if (face && short(face.innerText)) return short(face.innerText);
                            if (item.id) {
                              const lab = root.querySelector(`label[for="${CSS.escape(item.id)}"]`);
                              const labeled = own(lab) || short(lab && lab.innerText);
                              if (labeled) return labeled;
                            }
                            const wrap = item.closest('label');
                            const wrapped = own(wrap) || short(wrap && wrap.innerText);
                            if (wrapped) return wrapped;
                            const aria = short(item.getAttribute('aria-label'));
                            if (aria) return aria;
                            const sibling = item.nextElementSibling;
                            const next = own(sibling) || short(sibling && sibling.innerText);
                            if (next) return next;
                            const follower = item.nextSibling;
                            if (follower && follower.nodeType === 3) {
                              const text = short(follower.textContent);
                              if (text) return text;
                            }
                            let node = item.parentElement;
                            for (let depth = 0; depth < 5 && node; depth += 1) {
                              const lines = String(node.innerText || '').split('\\n').map(clean).filter(Boolean);
                              const shortLines = lines.filter((line) => line.length <= 180 && line !== clean(labelFor(item)));
                              if (shortLines.length === 1) return shortLines[0];
                              node = node.parentElement;
                            }
                            const value = short(item.value);
                            return value && value.toLowerCase() !== 'on' ? value : '';
                          };
                          let options = radios.map(optionText).filter((text) => text && text.toLowerCase() !== 'on');
                          if (options.length < 2) {
                            const group = el.closest('fieldset, [role="radiogroup"], [role="group"], div');
                            const lines = String((group && group.innerText) || '').split('\\n').map(clean).filter(Boolean);
                            const choices = lines.filter((line) => /^(yes|no)$/i.test(line));
                            if (choices.length >= 2) options = choices;
                          }
                          const isChecked = (item) => {
                            if (item.checked || item.getAttribute('aria-checked') === 'true') return true;
                            const host = item.closest('[aria-checked="true"], [aria-selected="true"]');
                            return !!host;
                          };
                          const checked = radios.find(isChecked);
                          const question = labelFor(el);
                          fields.push({
                            kind: 'radio',
                            name: el.getAttribute('name') || '',
                            label: question,
                            node_key: keyFor(radios, question),
                            untitled: untitled.has(el),
                            value: checked ? optionText(checked) : '',
                            options,
                            nearby: clean((el.closest('fieldset, [role="radiogroup"], div') && el.closest('fieldset, [role="radiogroup"], div').innerText) || (el.parentElement && el.parentElement.innerText) || '').slice(0, 180),
                            required: radios.some(isRequired),
                          });
                          continue;
                        }
                        if (typ === 'checkbox') {
                          const grid = el.closest('[role=grid]');
                          if (grid && grid.closest('[data-automation-id^="formField-"]')?.querySelector('label,legend')) {
                            const options = [...grid.querySelectorAll('input[type=checkbox]')].map(b=>clean(b.labels?.[0]?.innerText));
                            if (['yes|no','no|yes','full-time|part-time','part-time|full-time'].includes(options.join('|').toLowerCase())) continue;
                            const asks = grid.closest('[data-automation-id^="formField-"]').querySelector('label,legend').innerText;
                            if (options.length > 1 && options.every(Boolean) && (/disabilityStatus$/.test(el.id) || /\\b(?:check|select|choose) one\\b/i.test(asks))) continue;
                          }
                          if (yesNoGroupFor(el)) continue;
                          // “Mark all that apply”: a fieldset with its own heading and a label on every box is one question.
                          const set = grid ? null : el.closest('fieldset');
                          const inSet = set ? [...set.querySelectorAll('input:not([type=hidden]),select,textarea')] : [];
                          const heading = inSet.length > 1 && inSet.every((box) => box.type === 'checkbox' && clean(box.labels?.[0]?.innerText))
                            && [...set.querySelectorAll('legend,label')].find((node) => !inSet.some((box) => [...box.labels].includes(node)) && clean(node.innerText)
                              && node.compareDocumentPosition(inSet[0]) & Node.DOCUMENT_POSITION_FOLLOWING);
                          const host = grid ? null : heading ? set : choiceHost(el);
                          const title = heading || (host && questionNode(el));
                          if (title) {
                            // One question with several boxes to tick.
                            if (seenRadio.has(host)) continue;
                            seenRadio.add(host);
                            const boxes = [...host.querySelectorAll('input[type=checkbox]')];
                            const text = (box) => clean(box.labels?.[0]?.innerText || box.getAttribute('aria-label') || box.value);
                            const label = titled(el, title);
                            fields.push({
                              kind: 'checkboxes', name: '', label, node_key: keyFor(boxes, label), untitled: true,
                              value: boxes.filter((box) => box.checked).map(text).join('; '),
                              options: boxes.map(text), required: boxes.some(isRequired), optional: isOptional(el),
                            });
                            continue;
                          }
                          const wording = labelFor(el);
                          fields.push({
                            kind: 'checkbox',
                            name: el.getAttribute('name') || '',
                            label: wording,
                            node_key: keyFor([el], wording),
                            value: el.checked ? 'Yes' : '',
                            options: ['Yes', 'No'],
                            required: isRequired(el),
                            optional: isOptional(el),
                          });
                          continue;
                        }
                        const tag = el.tagName.toLowerCase();
                        const inputType = (el.getAttribute('type') || tag).toLowerCase();
                        const combo = el.getAttribute('role') === 'combobox'
                          || ['list', 'both'].includes(el.getAttribute('aria-autocomplete') || '')
                          || el.getAttribute('aria-haspopup') === 'listbox';
                        const options = tag === 'select' ? [...el.options].map(opt => (opt.label || opt.text || opt.value || '').trim()).filter(Boolean) : [];
                        const selected = tag === 'select' ? el.selectedOptions[0] : null;
                        const value = tag === 'select'
                          ? ((selected && (selected.label || selected.text)) || el.value || '')
                          : ((combo && CHOSEN_VALUE(el)) || el.value || el.getAttribute('aria-valuetext') || '');
                        const rawValue = tag === 'select' ? String((selected && selected.value) || el.value || '') : '';
                        const placeholder = clean(el.getAttribute('placeholder') || '');
                        const pattern = clean(el.getAttribute('pattern') || '');
                        const label = labelFor(el);
                        if (inputType === 'range') {
                          // A slider always shows a number, so an untouched one is not an answer.
                          const min = el.min || '0', max = el.max || '100';
                          el.studioLabel = label;
                          if (!el.studioWatched) {
                            el.studioWatched = true;
                            el.addEventListener('input', () => { el.studioAnswered = el.studioLabel; });
                          }
                          const start = [Number(min), (Number(min) + Number(max)) / 2].includes(Number(el.value));
                          fields.push({
                            kind: 'text', input_type: 'range', name: el.name || '', label, node_key: keyFor([el], label), untitled: true,
                            value: start && el.studioAnswered !== label ? '' : el.value, options: [], format: `${min} to ${max}`,
                            required: isRequired(el), optional: isOptional(el),
                          });
                          continue;
                        }
                        const dateHay = `${inputType} ${placeholder} ${pattern} ${label} ${el.getAttribute('name') || ''}`.toLowerCase();
                        const isDate = ['date', 'datetime-local', 'month', 'week'].includes(inputType)
                          || /\\b(date|calendar|mm\\/dd\\/yyyy|yyyy-mm-dd)\\b/.test(dateHay);
                        fields.push({
                          kind: tag === 'select' || combo ? 'select' : (tag === 'textarea' ? 'textarea' : (isDate ? 'date' : 'text')),
                          input_type: inputType,
                          searchable: combo && tag === 'input' && !el.readOnly,
                          expanded: combo && el.getAttribute('aria-expanded') === 'true',
                          name: el.getAttribute('name') || '',
                          label,
                          node_key: keyFor([el], label),
                          untitled: untitled.has(el),
                          placeholder,
                          pattern,
                          value: (blankValue(value) || (tag === 'select' && blankValue(rawValue))) ? '' : String(value || '').trim(),
                          options,
                          required: isRequired(el),
                          optional: el.getAttribute('aria-required') === 'false' && !isRequired(el),
                          history: inHistory(el),
                        });
                      }
                      const seenYesNo = new Set();
                      const yesNoGroups = [
                        ...root.querySelectorAll('.ashby-application-form-input-yesno, [class*="input-yesno"]'),
                        ...root.querySelectorAll('[role="group"]'),
                      ];
                      for (const group of yesNoGroups) {
                        if (seenYesNo.has(group)) continue;
                        const buttons = [...group.querySelectorAll('button, [role="button"]')].filter((btn) => /^(yes|no)$/i.test(clean(btn.innerText || btn.getAttribute('data-option') || '')));
                        if (buttons.length < 2) continue;
                        seenYesNo.add(group);
                        const entry = group.closest('.ashby-application-form-field-entry, [class*="fieldEntry"], [class*="field-entry"], fieldset') || group.parentElement || group;
                        const title = entry.querySelector('.ashby-application-form-question-title, label, legend');
                        const label = clean((title && title.innerText) || (entry.innerText || '').split('\\n')[0] || '');
                        if (!label || /^(yes|no)$/i.test(label)) continue;
                        const pressed = buttons.find((btn) => btn.getAttribute('aria-pressed') === 'true' || btn.getAttribute('aria-checked') === 'true');
                        const options = buttons.map((btn) => clean(btn.innerText) || (/^yes$/i.test(btn.getAttribute('data-option') || '') ? 'Yes' : 'No')).filter(Boolean);
                        const box = group.querySelector('input[type="checkbox"]');
                        fields.push({
                          kind: 'radio',
                          yesno: true,
                          name: (box && box.getAttribute('name')) || group.getAttribute('data-field-path') || '',
                          label,
                          value: pressed ? (clean(pressed.innerText) || (/^yes$/i.test(pressed.getAttribute('data-option') || '') ? 'Yes' : 'No')) : '',
                          options: options.length >= 2 ? options : ['Yes', 'No'],
                          required: isRequired(title || box || group),
                          optional: isOptional(title || box || group),
                        });
                      }
                      return fields;
                    }""".replace("HISTORY_CHECK", prefill.HISTORY_JS).replace("QUESTION_TITLES", questions.TITLE_JS)
                    .replace("PHONE_CODE_CHECK", questions.PHONE_CODE_JS).replace("SCHOOL_PART", questions.SCHOOL_PART_JS).replace("CHOSEN_VALUE", questions.CHOSEN_JS)
                )
                or []
            )
        except Exception:
            fields = []
        prepared = []
        for field in fields:
            if not isinstance(field, dict):
                continue
            prepared.append(self._with_question_format(field))
        if embedded:
            return prepared
        if workday.is_workday_page(page):
            prepared.extend(self._workday_fields(page))
        else:
            existing = {address_key(f.get("label", "")): f for f in prepared}
            for item in address_fields(page, include_choices=True, include_text=True):
                key = address_key(item["label"])
                matches = [f for f in prepared if normalize_question(f["label"]) == normalize_question(item["label"])]
                if item.get("managed_choice") and key not in {"country", "state"}:
                    # Only augment controls in the active application scope.
                    if len(matches) == 1 and matches[0].get("kind") in {"select", "text"}:
                        target = matches[0]
                        required = target.get("required") or item["required"]
                        target.update(item)
                        target.update(required=bool(required), optional=not required)
                    elif not matches and (key or in_application_form(page, item)):
                        prepared.append(item)
                    continue
                if key and key in existing:
                    if item.get("managed_choice"):
                        existing[key].update(item)
                    if item["required"]:
                        existing[key].update(required=True, optional=False)
                    continue
                if key:
                    prepared.append(item)
                    existing[key] = item
                    continue
                if not matches and any(f.get("placeholder") == item["label"] and f["label"] != item["label"] for f in prepared):
                    continue  # Already read under its question. This is only the hint inside the box.
                if matches:
                    target = matches[0]
                    if item.get("required"):
                        target.update(required=True, optional=False)
                    if not target.get("address_node") and item.get("address_node"):
                        target["address_node"] = item["address_node"]
                    if not str(target.get("value") or "").strip() and item.get("value"):
                        target["value"] = item["value"]
                elif in_application_form(page, item) or item.get("required"):
                    prepared.append(item)
        self._name_by_options(page, prepared)
        prepared.extend(self._review_summary_fields(page, prepared))
        return prepared

    def _name_by_options(self, page: Page, fields: list[dict[str, Any]]) -> None:
        """A menu that only says “Select an Item” is about whatever its options are about."""
        for field in fields:
            if not questions.unnamed(field.get("label")) or not (self._is_choice_field(field) or field.get("kind") == "checkboxes"):
                continue
            options = self._listed_choice_options(field)
            if not options and field.get("managed_choice"):
                key = (page.url, field.get("address_node"))
                if key not in self._menu_options:
                    self._menu_options[key] = [o for o in choice_options(page, field) if not self._placeholder_answer(o)]
                options = self._menu_options[key]
            name = questions.named_by_options(options)
            if name and not any(normalize_question(str(f.get("label") or "")) == normalize_question(name) for f in fields):
                field["site_label"], field["label"] = field["label"], name
                if field.get("managed_choice"):
                    field["options"] = list(options)

    def _review_summary_fields(self, page: Page, existing: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Read label/value pairs shown as text on a review page."""
        known = {normalize_question(str(field.get("label") or "")) for field in (existing or [])}
        try:
            body = (page.inner_text("body") or "").lower()
        except Exception:
            body = ""
        if not re.search(r"profile information|additional information|diversity information", body):
            return []
        try:
            rows = page.evaluate(
                """() => {
                  const clean = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
                  const lines = String(document.body && document.body.innerText || '').split(/\\n+/).map(clean).filter(Boolean);
                  const skip = /^(edit|apply|close|next|previous|back|resume|show fields|what is missing\\??)$/i;
                  const heading = /^(diversity information|supporting documentation|uploaded cover letter|\\d+\\.\\s+)/i;
                  const labelLike = (text) => /[:?*]$/.test(text) || /^(what|which|have|are|do|notice|salary|currency|home phone)\\b/i.test(text);
                  const fields = [];
                  for (let i = 0; i < lines.length - 1; i += 1) {
                    const label = lines[i];
                    const value = lines[i + 1];
                    if (!labelLike(label) || skip.test(label) || heading.test(label)) continue;
                    if (!value || skip.test(value) || heading.test(value) || labelLike(value)) continue;
                    if (label.length > 180 || value.length > 180) continue;
                    fields.push({
                      kind: 'text',
                      label: label.replace(/[:*]+$/g, '').trim(),
                      value,
                      required: /\\*/.test(label),
                      review: true,
                    });
                    i += 1;
                  }
                  return fields;
                }"""
            ) or []
        except Exception:
            return []
        fields = []
        for row in rows:
            label = str(row.get("label") or "").strip()
            value = str(row.get("value") or "").strip()
            key = normalize_question(label)
            if not label or not value or key in known or self._placeholder_answer(value):
                continue
            known.add(key)
            fields.append(self._with_question_format(row))
        return fields

    def _workday_fields(self, page: Page) -> list[dict[str, Any]]:
        items = []
        for field in workday.read_fields(page):
            item = self._with_question_format(field)
            if item.get("workday") == "dropdown" and not str(item.get("value") or "").strip():
                cache_key = normalize_question(str(item.get("label") or ""))
                if cache_key not in self._wd_options or address_key(item.get("label", "")) == "state":
                    self._wd_options[cache_key] = workday.dropdown_options(page, str(item.get("wd_key") or ""))
                item["options"] = list(self._wd_options.get(cache_key) or [])
            items.append(item)
        return items

    def _with_question_format(self, field: dict[str, Any]) -> dict[str, Any]:
        item = dict(field)
        if item.get("workday") or item.get("input_type") == "range" or item.get("kind") == "checkboxes":
            item["format"] = str(item.get("format") or "")
            item["input_type"] = str(item.get("input_type") or "")
            return item
        label = str(item.get("label") or "")
        placeholder = str(item.get("placeholder") or "")
        pattern = str(item.get("pattern") or "")
        input_type = str(item.get("input_type") or "")
        kind = str(item.get("kind") or "text")
        if is_date_control(input_type=input_type, placeholder=placeholder, pattern=pattern, label=label, kind=kind):
            item["kind"] = "date"
            item["format"] = date_format_for_control(
                input_type=input_type,
                placeholder=placeholder,
                pattern=pattern,
                label=label,
            ) or "YYYY-MM-DD"
        else:
            item["format"] = str(item.get("format") or ("" if kind == "select" else placeholder))
        item["input_type"] = input_type
        return item

    def _inspect_question_format(self, field: dict[str, Any]) -> dict[str, Any]:
        item = self._with_question_format(field)
        options = [
            str(option).strip()
            for option in (item.get("options") or [])
            if str(option).strip()
            and len(str(option).strip()) <= 180
            and str(option).strip().lower() != "on"
            and not self._placeholder_answer(str(option))
            and normalize_question(str(option)) != normalize_question(str(item.get("label") or ""))
        ]
        kind = str(item.get("kind") or "text")
        if options and kind not in {"radio", "select", "checkbox"}:
            kind = "select" if str(item.get("kind") or "") == "select" else kind
        return {
            "question": str(item.get("label") or item.get("question") or ""),
            "kind": kind,
            "options": options,
            "format": str(item.get("format") or ""),
            "input_type": str(item.get("input_type") or ""),
            "placeholder": str(item.get("placeholder") or ""),
        }

    def _must_ask_choice(self, question: str) -> bool:
        q = (question or "").lower()
        if "4x a week" in q or "4 times a week" in q:
            return True
        if "work from" in q and ("hq" in q or "office" in q or "new york" in q):
            return True
        return False

    def _yesno_field(self, page: Page, field: dict[str, Any]) -> bool:
        if field.get("yesno"):
            return True
        options = [str(option).strip().lower() for option in (field.get("options") or []) if str(option).strip()]
        if options[:2] != ["yes", "no"] and set(options) != {"yes", "no"}:
            return False
        label = str(field.get("label") or "").strip()
        if not label:
            return False
        root = self._field_scope(page, field)
        if root is None:
            return False
        try:
            return bool(
                root.evaluate(
                    """(root, question) => {
                      const norm = (text) => String(text || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                      const wanted = norm(question).slice(0, 48);
                      const groups = [...root.querySelectorAll('.ashby-application-form-input-yesno, [class*="input-yesno"], [role="group"]')];
                      return groups.some((group) => {
                        const entry = group.closest('.ashby-application-form-field-entry, fieldset') || group.parentElement || group;
                        const hay = norm((entry && entry.innerText) || group.innerText || '');
                        const buttons = [...group.querySelectorAll('button, [role="button"]')].filter((btn) => /^(yes|no)$/i.test(norm(btn.innerText || btn.getAttribute('data-option') || '')));
                        return buttons.length >= 2 && hay.includes(wanted);
                      });
                    }""",
                    label,
                )
            )
        except Exception:
            return False

    def _fill_yesno_field(self, page: Page, field: dict[str, Any], value: str) -> bool:
        option = choose_option(value, list(field.get("options") or []) or ["Yes", "No"])
        if not option:
            return False
        label = str(field.get("label") or "")
        root = self._field_scope(page, field)
        if root is None:
            return False
        clicked = False
        try:
            entries = root.locator(".ashby-application-form-field-entry, fieldset")
            target = None
            for i in range(entries.count()):
                entry = entries.nth(i)
                try:
                    hay = (entry.inner_text() or "").lower()
                except Exception:
                    continue
                if label.lower()[:48] in hay and entry.locator("button, [role='button']").count() >= 2:
                    target = entry
                    break
            if target is not None:
                buttons = target.locator("button, [role='button']")
                for i in range(buttons.count()):
                    button = buttons.nth(i)
                    if option_matches(button.inner_text() or "", option) or option_matches(button.get_attribute("data-option") or "", option):
                        button.click(timeout=3000)
                        clicked = True
                        break
        except Exception:
            clicked = False
        if not clicked:
            try:
                clicked = bool(
                    root.evaluate(
                        """(root, args) => {
                          const [question, option] = args;
                          const norm = (text) => String(text || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                          const wantedQuestion = norm(question).slice(0, 48);
                          const wanted = norm(option);
                          const groups = [...root.querySelectorAll('.ashby-application-form-input-yesno, [class*="input-yesno"], [role="group"]')];
                          const group = groups.find((node) => {
                            const entry = node.closest('.ashby-application-form-field-entry, fieldset') || node.parentElement || node;
                            const hay = norm((entry && entry.innerText) || node.innerText || '');
                            const buttons = [...node.querySelectorAll('button, [role="button"]')].filter((btn) => /^(yes|no)$/i.test(norm(btn.innerText || btn.getAttribute('data-option') || '')));
                            return buttons.length >= 2 && hay.includes(wantedQuestion);
                          });
                          if (!group) return false;
                          const button = [...group.querySelectorAll('button, [role="button"]')].find((btn) => {
                            const text = norm(btn.innerText || '');
                            const data = norm(btn.getAttribute('data-option') || '');
                            return text === wanted || data === wanted;
                          });
                          if (!button) return false;
                          button.click();
                          return true;
                        }""",
                        [label, option],
                    )
                )
            except Exception:
                clicked = False
        if not clicked:
            return False
        page.wait_for_timeout(250)
        self._capture_live(page)
        self._pace(field=True)
        return self._yesno_accepted(page, field, option)

    def _yesno_accepted(self, page: Page, field: dict[str, Any], option: str) -> bool:
        for live in self._read_easy_apply_fields(page):
            if live.get("frame_key") != field.get("frame_key"):
                continue
            if normalize_question(str(live.get("label") or "")) != normalize_question(str(field.get("label") or "")):
                continue
            current = str(live.get("value") or "").strip()
            if option_matches(current, option):
                return True
        return False

    def _refused_blank(self, field: dict[str, Any]) -> bool:
        return not str(field.get("value") or "").strip() and normalize_question(str(field.get("label") or "")) in self._rejected

    def _field_must_be_answered(self, field: dict[str, Any]) -> bool:
        if self._refused_blank(field):
            return True
        if field.get("optional"):
            return False
        if field.get("yesno"):
            return True
        return bool(field.get("required"))

    def _unanswered_required_fields(self, page: Page) -> list[dict[str, Any]]:
        pending: list[dict[str, Any]] = []
        for field in self._read_easy_apply_fields(page):
            if self._is_skipped(field.get("label")):
                if self._field_must_be_answered(field) or self._field_rejected(page, field):
                    pending.append(field)
                continue
            label = str(field.get("label") or "").strip()
            if self._saved_choice_missing(field):
                pending.append(field)
                continue
            if not label or not self._field_must_be_answered(field):
                continue
            if self._easy_apply_field_answered(field) and not self._field_rejected(page, field):
                continue
            pending.append(field)
        return pending

    def _pause_for_unanswered_required(self, page: Page) -> None:
        pending = self._unanswered_required_fields(page) or self._unanswered_easy_apply_fields(page)
        if not pending:
            return
        self._complete_application_fields(page)
        leftover = self._unanswered_required_fields(page)
        if leftover and not self._stop_event.is_set():
            labels = [str(field.get("label") or "question") for field in leftover]
            self._pause_for_questions(page, labels, leftover)

    def _radio_accepted(self, radio: Any) -> bool:
        try:
            return bool(
                radio.evaluate("e => !!(e.checked || e.getAttribute('aria-checked') === 'true' || (e.closest('[aria-checked=\"true\"], [aria-selected=\"true\"]')))")
            )
        except Exception:
            return False

    def _choice_checked(self, page: Page, question: str, option: str) -> bool:
        root = self._easy_apply_scope(page)
        try:
            return bool(
                root.evaluate(
                    """(root, args) => {
                      const [question, option] = args;
                      const norm = (text) => String(text || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                      const wanted = norm(option);
                      const radios = [...root.querySelectorAll('input[type="radio"]')];
                        const labelOf = (radio) => {
                        if (radio.id) {
                          const lab = radio.ownerDocument.querySelector(`label[for="${CSS.escape(radio.id)}"]`);
                          if (lab && norm(lab.innerText)) return norm(lab.innerText);
                        }
                        const wrap = radio.closest('label');
                        if (wrap && norm(wrap.innerText)) return norm(wrap.innerText);
                        return norm(radio.getAttribute('aria-label') || radio.value || '');
                      };
                      const matches = (label) => {
                        if (!label || !wanted) return false;
                        if (label === wanted) return true;
                        if (label.length > 180) return false;
                        if (label === wanted || label.startsWith(wanted + ',') || label.startsWith(wanted + ' ')) return true;
                        return (' ' + label + ' ').includes(' ' + wanted + ' ');
                      };
                      return radios.some((radio) => {
                        if (!(radio.checked || radio.getAttribute('aria-checked') === 'true')) return false;
                        const group = radio.closest('fieldset, [role="radiogroup"], [role="group"], div');
                        const hay = norm((group && group.innerText) || '');
                        return hay.includes(norm(question).slice(0, 48)) && matches(labelOf(radio));
                      });
                    }""",
                    [question, option],
                )
            )
        except Exception:
            return False

    def _question_radio_accepted(self, page: Page, field: dict[str, Any], option: str) -> bool:
        for live in self._read_easy_apply_fields(page):
            if live.get("frame_key") != field.get("frame_key"):
                continue
            if normalize_question(str(live.get("label") or "")) != normalize_question(str(field.get("label") or "")):
                continue
            current = str(live.get("value") or "").strip()
            if option_matches(current, option):
                return True
        return False

    def _is_choice_field(self, field: dict[str, Any]) -> bool:
        kind = str(field.get("kind") or "")
        return bool(field.get("managed_choice") or kind in {"select", "radio"})

    def _field_holds_intended_value(self, field: dict[str, Any], value: str) -> bool:
        current = str(field.get("value") or "").strip()
        wanted = str(value or "").strip()
        if not wanted or not current or field.get("expanded") or self._placeholder_answer(current):
            return False
        if field.get("input_type") == "range":
            return self._typed_answer(field, wanted) == self._typed_answer(field, current) != ""
        if field.get("kind") == "checkboxes":
            options = list(field.get("options") or [])
            return bool(options) and set(questions.chosen_options(wanted, options)) == set(current.split("; "))
        if is_country_label(field.get("label", "")):
            return choice_matches(field, wanted)
        if field.get("settled") and field["settled"] == wanted:
            return True
        if current == wanted or current.casefold() == wanted.casefold():
            return True
        if re.fullmatch(r"(?:mobile |home |work )?phone(?: number)?", str(field.get("label") or ""), re.I):
            digits = re.sub(r"[ ().-]", "", current)
            if digits.isdigit() and len(digits) >= 7 and digits == re.sub(r"[ ().-]", "", wanted):
                return True
        key = prefill.contact_key(field.get("label"))
        if key and (str(field.get("kind") or "text") == "text" or key == "state") and prefill.same_value(key, current, wanted):
            return True
        if self._numeric_answer_matches(field, current, wanted):
            return True
        if self._equivalent_choice_answer(field, current, wanted):
            return True
        if str(field.get("label") or "").strip(" *").casefold() in PLACE | {"location (city)"} and prefill.same_place(current, wanted):
            return True  # Retyping it only risks the site clearing the box.
        if not self._is_choice_field(field):
            return False
        if choice_matches(field, wanted) or option_matches(current, wanted):
            return True
        options = [str(option).strip() for option in (field.get("options") or []) if str(option).strip()]
        mapped = choose_option(wanted, options) if options else ""
        return bool(mapped) and (current.casefold() == mapped.casefold() or option_matches(current, mapped))

    def _listed_choice_options(self, field: dict[str, Any]) -> list[str]:
        return [
            str(option).strip()
            for option in (field.get("options") or [])
            if str(option).strip()
            and not self._placeholder_answer(str(option))
            and not self._placeholder_answer(str(option))
            and str(option).strip().lower() not in {"select", "select one", "please select", "on"}
        ]

    def _read_page_choice_options(self, page: Page, field: dict[str, Any]) -> list[str]:
        listed = self._listed_choice_options(field)
        if listed:
            return listed
        key = normalize_question(str(field.get("label") or ""))
        if key and key in self._choice_options and not field.get("searchable"):
            return list(self._choice_options[key])
        options: list[str] = []
        if field.get("frame_key"):
            return self._open_and_read_choice_options(page, field)
        if field.get("workday") == "dropdown":
            options = list(workday.dropdown_options(page, str(field.get("wd_key") or "")) or [])
        elif field.get("workday") == "multiselect":
            # Only this question's own list. Another open menu once offered countries here.
            options = workday.multiselect_options(page, str(field.get("wd_key") or ""))
            field["options"] = options
            if key and options:
                self._choice_options[key] = options
            return list(options)
        elif field.get("managed_choice") or field.get("address_node") or address_key(str(field.get("label") or "")) in {"country", "state"}:
            options = list(choice_options(page, field) or [])
        if not options:
            options = self._open_and_read_choice_options(page, field)
        cleaned = []
        for option in options:
            text = str(option).strip()
            if text and text not in cleaned and not self._placeholder_answer(text) and text.lower() not in {"select", "select one", "please select"}:
                cleaned.append(text)
        if key and cleaned:
            self._choice_options[key] = cleaned
        field["options"] = cleaned
        return cleaned

    def _open_and_read_choice_options(self, page: Page, field: dict[str, Any]) -> list[str]:
        control = self._find_field_control(page, field)
        if control is None:
            return []
        try:
            tag = control.evaluate("e => e.tagName.toLowerCase()")
        except Exception:
            tag = ""
        if tag == "select":
            try:
                return [
                    str(option).strip()
                    for option in control.evaluate(
                        "e => [...e.options].map(opt => (opt.label || opt.text || opt.value || '').trim()).filter(Boolean)"
                    )
                    if str(option).strip()
                ]
            except Exception:
                return []
        try:
            control.click(timeout=3000)
            page.wait_for_timeout(200)
            for _ in range(10):
                owned = control.evaluate("el => (" + OWNED_OPTIONS + ").call(el)")
                if owned is None:
                    break
                if owned:
                    page.keyboard.press("Escape")
                    return owned
                page.wait_for_timeout(100)
            else:
                page.keyboard.press("Escape")
                return []
            options = []
            loc = self._field_scope(page, field).locator("[role='option'], [role='menuitem'], [role='listboxoption']")
            for item in loc.all():
                try:
                    if not item.is_visible():
                        continue
                    text = " ".join((item.inner_text() or "").split()).strip()
                except Exception:
                    continue
                if text and text not in options:
                    options.append(text)
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return options
        except Exception:
            return []

    def _listed_option(self, picked: str, options: list[str]) -> str:
        wanted = str(picked or "").strip()
        if not wanted:
            return ""
        exact = [option for option in options if option.casefold() == wanted.casefold()]
        return exact[0] if len(exact) == 1 else ""

    def _ask_model_for_choice(self, field: dict[str, Any], answer: str, options: list[str]) -> str:
        """The AI lists other wordings of each option. The answer itself is compared here and never sent."""
        provider = self._ai_provider()
        if provider in {"paste", ""} or not answer or not options or len(options) > 80:
            return ""
        payload = {"task": "choose_portal_option", "question": str(field.get("label") or ""), "options": options}
        try:
            data = extract_json_object(AIAdapter(provider).complete(APPLY_CHOICE_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)))
        except Exception:
            return ""
        synonyms = data.get("synonyms")
        if not isinstance(synonyms, dict):
            return ""
        wanted = normalize_question(answer)
        matches = {str(option) for option, words in synonyms.items() if isinstance(words, list)
                   and wanted in {normalize_question(str(word)) for word in words}}
        return self._listed_option(matches.pop(), options) if len(matches) == 1 else ""

    def _resolve_choice_option(self, page: Page, field: dict[str, Any], answer: str) -> str:
        options = self._read_page_choice_options(page, field)
        if not options and answer and not field.get("frame_key"):
            options = list(choice_options(page, field, hint=answer) or [])
            cleaned = []
            for option in options:
                text = str(option).strip()
                if text and text not in cleaned and not self._placeholder_answer(text) and text.lower() not in {"select", "select one", "please select", "no selection"}:
                    cleaned.append(text)
            options = cleaned
            key = normalize_question(str(field.get("label") or ""))
            if key and options:
                self._choice_options[key] = options
            field["options"] = options
        if not options:
            return ""
        if is_country_label(field.get("label", "")):
            return country_option(answer, options)
        # A partial match in a filtered component menu can change the answer.
        if field.get("managed_choice") and not address_key(field.get("label", "")):
            # Veteran, disability and race menus show every choice at once, so a reworded one is safe to match.
            plain = reuse.clearer(field.get("label", ""), answer, self._usable_saved_answers())
            return next((pick for said in (answer, plain) if said and (pick := self._listed_option(said, options) or (
                reuse.fit(said, options) if questions.named_by_options(options) else ""))), "")
        mapped = choose_option(answer, options)
        if not mapped and (plain := reuse.clearer(field.get("label", ""), answer, self._usable_saved_answers())):
            mapped = choose_option(plain, options)
        if mapped:
            return mapped
        return self._ask_model_for_choice(field, answer, options)

    def _select_listed_choice(self, page: Page, field: dict[str, Any], option: str) -> bool:
        if field.get("managed_choice"):
            if address_key(str(field.get("label") or "")) not in {"country", "state"}:
                return select_choice(page, field.get("site_label") or field["label"], option, field.get("address_node"))
            country = self._known_answer("Country", {}) or profile_value_for_field("Country", load_apply_profile(self._resume_path))
            mapped_country = country
            if country:
                country_field = next((item for item in address_fields(page) if address_key(item["label"]) == "country"), None)
                if country_field:
                    mapped_country = country_option(country, self._read_page_choice_options(page, country_field)) or country
            return select_region(page, address_key(field["label"]), option, mapped_country)
        control = self._find_field_control(page, field)
        if control is None:
            return False
        try:
            tag = control.evaluate("e => e.tagName.toLowerCase()")
        except Exception:
            tag = ""
        try:
            if tag == "select":
                try:
                    control.select_option(label=option)
                except Exception:
                    control.select_option(value=option)
            else:
                control.click(timeout=3000)
                page.wait_for_timeout(200)
                ids = (control.get_attribute("aria-controls") or control.get_attribute("aria-owns") or "").split()
                matches = [
                    item
                    for item in self._field_scope(page, field).locator("[role='option'], [role='menuitem'], [role='listboxoption']").all()
                    if item.is_visible() and " ".join((item.inner_text() or "").split()).casefold() == option.casefold()
                    and (not ids or item.evaluate("(el, ids) => ids.some(id => el.getRootNode().getElementById(id)?.contains(el))", ids))
                ]
                if len(matches) != 1:
                    try:
                        page.keyboard.press("Escape")
                    except Exception:
                        pass
                    return False
                matches[0].click(timeout=3000)
            page.wait_for_timeout(200)
            self._capture_live(page)
            self._pace(field=True)
            live = next(
                (
                    item
                    for item in self._read_easy_apply_fields(page)
                    if item.get("frame_key") == field.get("frame_key")
                    and normalize_question(str(item.get("label") or "")) == normalize_question(str(field.get("label") or ""))
                ),
                field,
            )
            return self._field_holds_intended_value(live, option)
        except Exception:
            return False

    def _old_linkedin_years(self, field: dict[str, Any]) -> bool:
        """LinkedIn puts an old number in “How many years of … experience”. Once it said 1 for a skill used for years."""
        label, shown = str(field.get("label") or ""), str(field.get("value") or "").strip()
        if (not shown or field.get("kind") != "text" or normalize_question(label) in self._entered or self._is_skipped(label)
                or not re.search(r"\bhow many years\b.*\bexperience\b", label, re.I) or not is_linkedin_url(getattr(self._page, "url", "") or "")):
            return False
        return not self._known_answer(label, load_apply_profile(self._resume_path))

    def _fill_easy_apply_field(self, page: Page, field: dict[str, Any], value: str) -> bool:
        done = self._enter_field(page, field, value)
        if done:
            self._entered.add(normalize_question(str(field.get("label") or "")))
        return done

    def _enter_field(self, page: Page, field: dict[str, Any], value: str) -> bool:
        if self._is_skipped(field.get("label")):
            return False
        self._chat_checkpoint(page)
        if (field.get("kind") == "select" and field.get("searchable") and value and not field.get("managed_choice") and not field.get("options")
                and not str(field.get("value") or "").strip() and not is_country_label(field.get("label", "")) and not field.get("workday")):
            # Read the menu before choosing, because sites word the same answer differently.
            if normalize_question(field.get("label", "")) in PLACE:
                value = self._plain_fact("Location (City)") or value  # Suggestions spell the state and country out.
            field = {**field, "options": self._read_page_choice_options(page, field)}
            value = reuse.fit(value, field["options"]) or value
        result = self._fill_with_lessons(page, field, value)
        if result and field.get("kind") in {"text", "textarea", "select"} and self.lessons.check_twice(lessons.system(page), field):
            result = self._stays_filled(page, field, value) or self._fill_another_way(page, field, value)
        if not result and not self._stop_event.is_set() and popups.find(page) is not None and self._clear_popup(page):
            result = self._fill_easy_apply_field_once(page, field, value)
        if field.get("managed_choice") or self._is_choice_field(field) or not value or self._repairing or self._ai_provider() in {"paste", ""}:
            return result
        kind = str(field.get("kind") or "")
        if kind in {"radio", "checkbox", "checkboxes"} or field.get("input_type") == "range":
            return result
        error = self._field_error_text(page, field)
        format_problem = bool(error) or kind == "date" or bool(str(field.get("pattern") or "").strip())
        if not format_problem:
            return result
        if result and not error:
            return True
        return self._repair_field_format(page, field, value, error)

    def _fill_with_lessons(self, page: Page, field: dict[str, Any], value: str) -> bool:
        """Start with what worked here before. If the usual way fails, try the others and remember the one that works."""
        kind, label = str(field.get("kind") or "text"), str(field.get("label") or "")
        if (not value or not label or kind not in {"text", "textarea", "select"} or field.get("workday") or field.get("review") or field.get("yesno")
                or field.get("input_type") == "range" or questions.agreement(label) or self._is_skipped(label)):
            return self._fill_easy_apply_field_once(page, field, value)
        place, choice = lessons.system(page), self._is_choice_field(field) or bool(field.get("managed_choice"))
        wanted = self._typed_answer(field, value)
        if not wanted or self._field_holds_intended_value(field, wanted):
            return self._fill_easy_apply_field_once(page, field, value)
        first = self.lessons.method(place, field)
        if first and (option := self._option_for(field, wanted) if choice else wanted):
            self._set(decision=f"Using what worked before on {place}: {lessons.METHODS[first]}")
            done = lessons.attempt(self, page, field, option, first)
            self.lessons.box(place, field, first, done)
            if done:
                return True
        if self._fill_easy_apply_field_once(page, field, value):
            return True
        key = (place, page.url, field.get("frame_key"), field.get("node_key") or label, wanted)
        if key in self._other_ways or self._stop_event.is_set() or popups.find(page) is not None or self._visible_wall(page):
            return False
        self._other_ways.add(key)
        option = self._option_for(field, wanted) if choice else wanted
        if not option:
            return False  # The site does not offer this answer, so no way of clicking would help.
        for method in ("open", "type", "arrows") if choice else ("keys",):
            if method == first or self._stop_event.is_set():
                continue
            if lessons.attempt(self, page, field, option, method):
                self.lessons.box(place, field, method, True)
                self._capture_live(page)
                return True
        self.lessons.box(place, field, "", False)
        return False

    @staticmethod
    def _leave_boxes(page: Page) -> None:
        """Move the cursor out of the form. Sites check a box, and some clear it, only then."""
        try:
            page.evaluate("() => document.activeElement?.matches('input,textarea,[contenteditable]') && document.activeElement.blur()")
            page.wait_for_timeout(400)
        except BrowserError:
            pass

    def _same_box(self, page: Page, field: dict[str, Any]) -> dict[str, Any] | None:
        live = [item for item in self._read_easy_apply_fields(page)
                if item.get("label") == field.get("label") and item.get("frame_key") == field.get("frame_key")]
        return live[0] if len(live) == 1 else None

    def _stays_filled(self, page: Page, field: dict[str, Any], value: str) -> bool:
        self._leave_boxes(page)
        live = self._same_box(page, field)
        return live is None or bool(str(live.get("value") or "").strip()) and not self._refusal(page, live)

    def _refusal(self, page: Page, field: dict[str, Any]) -> str:
        """What the site says is wrong with this box, when it marks the box itself as wrong."""
        try:
            control = self._find_field_control(page, field)
            return str(control.evaluate("""el => {
                if (el.getAttribute('aria-invalid') !== 'true') return '';
                const ids = (el.getAttribute('aria-errormessage') || el.getAttribute('aria-describedby') || '').split(/\\s+/);
                const said = ids.map(id => el.getRootNode().getElementById?.(id)).filter(n => n && n.getClientRects().length).map(n => n.innerText.trim());
                return said.filter(Boolean).pop() || 'The site marked this answer as wrong.';
            }""") or "") if control is not None else ""
        except Exception:
            return ""

    def _fill_another_way(self, page: Page, field: dict[str, Any], value: str) -> bool:
        """The usual way did not last. Use each other way until the box keeps its answer after leaving it."""
        choice = self._is_choice_field(field) or bool(field.get("managed_choice"))
        wanted = self._typed_answer(field, value)
        for method in ("type", "open", "arrows") if choice else ("keys",):
            live = self._same_box(page, field)
            if live is None or self._stop_event.is_set():
                return False
            option = self._option_for(live, wanted) if choice else wanted
            if option and lessons.attempt(self, page, live, option, method) and self._stays_filled(page, live, value):
                self.lessons.box(lessons.system(page), field, method, True)
                return True
        return self._fill_easy_apply_field_once(page, self._same_box(page, field) or field, value) and self._stays_filled(page, field, value)

    def _restore_answers(self, page: Page) -> list[str]:
        """Put back reviewed answers the site dropped or refused, and remember which. Returns the boxes that stay wrong."""
        self._leave_boxes(page)
        wrong = []
        for field in self._read_easy_apply_fields(page):
            label = str(field.get("label") or "")
            value = self._reviewed.get(label, "")
            if not value or field.get("review") or field.get("workday") or field.get("kind") not in {"text", "textarea", "select"}:
                continue
            said = self._refusal(page, field)
            if not said and str(field.get("value") or "").strip():
                continue
            if not said and not self._field_must_be_answered(field):
                continue  # An optional box that is empty now may have been cleared by the user. It stays empty.
            self.lessons.refused(lessons.system(page), field, said)
            self._safe_log("refused_box", f"{label}: {said or 'the site emptied it'}"[:300])
            self._set(status="filling", message=f"The site did not keep “{label[:80]}”. Filling it another way.")
            if not self._fill_another_way(page, field, value):
                wrong.append(f"{label} ({said})" if said else label)
        return wrong

    def _option_for(self, field: dict[str, Any], value: str) -> str:
        """The listed option this answer means. The answer itself when the menu would not show its options."""
        options = self._listed_choice_options(field)
        if not options:
            return value
        if is_country_label(field.get("label", "")):
            return country_option(value, options)
        plain = reuse.clearer(field.get("label", ""), value, self._usable_saved_answers())
        return self._listed_option(value, options) or choose_option(value, options) or (choose_option(plain, options) if plain else "") or ""

    def _place_picker(self, page: Page, field: dict[str, Any]) -> Any | None:
        """A location box that only counts once one of its suggestions is clicked (Lever)."""
        root = self._field_scope(page, field) if field.get("kind") == "text" and field.get("name") == "location" else None
        box = root.locator("input[name=location]:visible") if root is not None else None
        try:
            return box if box is not None and box.count() == 1 and box.evaluate(
                "e => !!e.parentElement.querySelector('input[type=hidden][name=selectedLocation]') && !!e.parentElement.querySelector('.dropdown-results')") else None
        except BrowserError:
            return None

    def _pick_place(self, page: Page, box: Any, value: str) -> bool:
        """Type the place and click the suggestion that means the same. Without one the user picks it."""
        around = box.locator("xpath=..")
        chosen = around.locator("input[name=selectedLocation]")
        words = [part.strip().casefold() for part in value.split(",") if part.strip()]
        try:
            box.click()
            box.fill("")
            box.press_sequentially(value, delay=40)
            for _ in range(20):
                page.wait_for_timeout(400)
                for option in around.locator(".dropdown-results > *:visible").all():
                    parts = [part.strip().casefold() for part in option.inner_text().split(",")]
                    if parts and words and parts[0] == words[0] and all(word in parts or word in {"usa", "united states"} for word in words[1:]):
                        option.click()
                        page.wait_for_timeout(300)
                        return bool(chosen.input_value().strip())
                if self._stop_event.is_set():
                    break
            self._set(decision="The site did not offer a matching place. Pick your location from its list in the browser.")
        except BrowserError:
            pass
        return False

    def _typed_answer(self, field: dict[str, Any], value: str) -> str:
        text = str(value or "").strip()
        if not text or self._placeholder_answer(text):
            return ""
        if field.get("input_type") == "range":
            return questions.slider_number(text, field.get("format"))
        options = self._listed_choice_options(field)
        if text in options:
            return text
        label = " ".join(
            str(field.get(key) or "")
            for key in ("label", "placeholder", "name")
        ).lower()
        if "notice" in label and "week" in label:
            match = re.search(r"\d+", text.replace(",", ""))
            return match.group(0) if match else self._own_words(field, text)
        if "salary" in label or "compensation" in label:
            if options and (listed := questions.amount_option(text, options)):
                return listed
            match = re.search(r"\d[\d,]*", text)
            return match.group(0).replace(",", "") if match else self._own_words(field, text)
        if field.get("kind") == "text" and not options and re.match(r"\W*(?:how many|number of|total) (?:\w+ ){0,3}years\b", label):
            # A box that asks how many wants a number. Many refuse “6+ years”.
            if years := re.fullmatch(r"(?:about |around |over )?(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)?\.?", text, re.I):
                return years[1]
        return text

    def _own_words(self, field: dict[str, Any], text: str) -> str:
        """“Negotiable” goes in as the user wrote it, unless the box takes only a number. Never words the AI came up with."""
        label = str(field.get("label") or "")
        own = normalize_question(label) in self._given or remembered_answer(label) == text
        return text if own and field.get("input_type") != "number" else ""

    def _numeric_answer_matches(self, field: dict[str, Any], current: str, known: str) -> bool:
        label = str(field.get("label") or "").lower()
        if not any(token in label for token in ("notice", "salary", "compensation")):
            return False

        left, right = questions.amount(current), questions.amount(known)
        return left is not None and right is not None and left == right

    def _equivalent_choice_answer(self, field: dict[str, Any], current: str, known: str) -> bool:
        label = str(field.get("label") or "").lower()
        if re.search(r"\b(?:gender|sex)\b", label) and reuse.same_word(current, known):
            return True  # “Man” on the page is the saved “Male”.
        # The same reading that picks the option, so a filled answer is never called different and asked again.
        return reuse.topic(label) in {"veteran", "disability"} and reuse.stance(known) == "no" == reuse.stance(current)

    def _fill_searchable(self, page, field, value):
        # Some portals associate an input with its field container rather
        # than with a label or accessible name. Query its own popup only.
        root = self._field_scope(page, field)
        control = self._find_field_control(page, field)
        if root is None or control is None:
            return False
        try:
            handle = control.element_handle(timeout=1500)
            if not handle or not handle.evaluate("e=>e.matches('input:not([readonly])') && !e.disabled"):
                return False
            original = handle.input_value()
            handle.fill(value, timeout=2000)
            for turn in range(20):
                page.wait_for_timeout(180)
                if self._stop_event.is_set():
                    return False
                if turn == 4 and handle.get_attribute("aria-expanded") == "false":
                    handle.click(timeout=1500)  # Some menus stay shut while typing until they are clicked.
                ids = (handle.get_attribute("aria-controls") or handle.get_attribute("aria-owns") or "").split()
                if ids:
                    options = [el for el in root.locator('[role=option]:visible').all()
                               if el.evaluate("""(el,ids)=>{
                                   for(let n=el;n;n=n.parentElement) if(ids.includes(n.id)) return true;
                                   return false;
                               }""", ids)]
                else:
                    options = control.locator("..").locator('[role=option]:visible').all()
                if not options:
                    continue
                names = [" ".join(el.inner_text(timeout=500).split()) for el in options]
                if is_country_label(field["label"]):
                    chosen = country_option(value, names)
                else:
                    chosen = self._listed_option(value, names)
                    if not chosen and field["label"].strip(" *").casefold() in PLACE and "," in value:
                        matches = [n for n in names if n.casefold().startswith(value.casefold() + ",")]
                        chosen = matches[0] if len(matches) == 1 else ""
                if not chosen:
                    continue
                option = options[names.index(chosen)].element_handle(timeout=500)
                if not option or " ".join(option.inner_text().split()) != chosen:
                    continue
                option.click(timeout=2000)
                page.wait_for_timeout(350)
                if field.get("label", "").strip(" *").casefold() in PLACE:
                    handle.evaluate("el => el.blur()")
                    page.wait_for_timeout(180)
                return handle.evaluate("""(el,value)=>el.isConnected && (el.value.trim()===value ||
                    el.closest('[class*=select__control]')?.querySelector('[class*=single-value]')?.innerText.trim()===value) &&
                    el.getAttribute('aria-expanded')!=='true' && el.getAttribute('aria-invalid')!=='true'""", chosen)
            if handle.input_value() == value:
                handle.fill(original, timeout=1000)
                handle.press("Escape", timeout=1000)
            return False
        except Exception:
            return False

    def _press_box(self, page: Page, box: Any, on: bool) -> None:
        """Tick or clear one box. Some sites shrink the real box to nothing and draw its label instead."""
        size = box.bounding_box() or {"width": 0, "height": 0}
        if size["width"] and size["height"]:
            box.set_checked(on)
            return
        drawn = box.evaluate_handle("e => [...(e.labels || [])].find(l => { const r = l.getBoundingClientRect(); return r.width && r.height; }) || null").as_element()
        if drawn is None:
            box.set_checked(on, force=True)
            return
        drawn.click(timeout=3000, position={"x": 5, "y": 5})  # The corner, so a link inside the label is not opened.
        page.wait_for_timeout(200)

    def _shut_menu(self, page: Page, field: dict[str, Any]) -> None:
        """A menu left open covers the boxes below it, and its choices get read as theirs."""
        try:
            control = self._find_field_control(page, field)
            if control is not None and control.get_attribute("aria-expanded") == "true":
                control.press("Escape", timeout=1000)
                page.wait_for_timeout(150)
                if control.get_attribute("aria-expanded") == "true" and popups.find(page) is None:
                    control.click(timeout=1000)
        except Exception:
            pass

    def _fill_easy_apply_field_once(self, page: Page, field: dict[str, Any], value: str) -> bool:
        if self._is_skipped(field.get("label")):
            return False
        value = self._typed_answer(field, value)
        if not value:
            return False
        if field.get("frame_key") and self._field_scope(page, field) is None:
            return False
        if field.get("review"):
            return bool(str(field.get("value") or "").strip())
        if self._field_holds_intended_value(field, value):
            current = str(field.get("value") or "").strip()
            # Same meaning, but the site rejects how it is written: enter our own version.
            if current == value.strip() or not self._contact_field(field) or not self._field_error_text(page, field):
                return True
        if field.get("searchable") and (not field.get("managed_choice") or
                (field.get("role") == "textbox" and field.get("label", "").strip(" *").casefold() in PLACE)):
            return self._fill_searchable(page, field, value)
        if workday.is_workday_page(page):
            workday.close_open_menus(page)
        if field.get("workday"):
            filled = workday.fill_field(page, field, value)
            self._capture_live(page)
            self._pace(field=True)
            return filled
        if field.get("managed_choice") or (self._is_choice_field(field) and field.get("kind") != "radio" and not field.get("yesno")):
            # Learn how the widget accepts a choice, never which answer to use.
            key = self.recovery.widget_key(page, field) if field.get("managed_choice") else None
            direct = key and self.recovery.learned.get(key) == "exact"
            if direct and self._select_listed_choice(page, field, value):
                return True
            chosen = self._resolve_choice_option(page, field, value)
            if chosen and self._field_holds_intended_value(field, chosen):
                return True
            if chosen and self._select_listed_choice(page, field, chosen):
                self.recovery.remember(key, "listed")
                return True
            if field.get("managed_choice") and not chosen and (place := address_key(str(field.get("label") or ""))) in {"postal", "city"}:
                listed = [str(option) for option in field.get("options") or []]
                if listed and sum("," in option for option in listed) * 2 > len(listed):
                    state = str(self._known_answer("State", {}) or "").strip()
                    near = [prefill._STATES.get(state.lower(), state)] + ([str(self._known_answer("City", {}) or "")] if place == "postal" else [])
                    if pick_place(page, field, value, near):
                        return True
            if field.get("managed_choice") and not direct and not chosen:
                if self._select_listed_choice(page, field, value):
                    self.recovery.remember(key, "exact")
                    return True
            self._shut_menu(page, field)
            return False
        place = self._place_picker(page, field)
        if place is not None:
            return self._pick_place(page, place, value)
        if field.get("address_node"):
            if field.get("kind") == "date":
                value = format_date_value(value, str(field.get("format") or "YYYY-MM-DD")) or value
            return fill_address(page, field, value)
        root = self._field_scope(page, field)
        if root is None:
            return False
        label = str(field.get("label") or "")
        kind = str(field.get("kind") or "text")
        name = str(field.get("name") or "")
        keyed = root.locator(questions.selector(field)) if field.get("node_key") else None
        try:
            if keyed is not None and (field.get("input_type") == "range" or kind == "checkboxes"):
                if kind == "checkboxes":
                    wanted = questions.chosen_options(value, list(field.get("options") or []))
                    done = bool(wanted) and questions.tick_options(keyed, wanted)
                else:
                    done = keyed.count() == 1 and questions.set_slider(keyed.first, value)
                page.wait_for_timeout(200)
                self._capture_live(page)
                self._pace(field=True)
                return done
            if field.get("yesno") or self._yesno_field(page, field):
                return self._fill_yesno_field(page, field, value)
            if kind == "radio":
                option = choose_option(value, list(field.get("options") or [])) or value
                # Unnamed groups all offer the same Yes and No, so stay inside this question.
                radios = keyed if keyed is not None and keyed.count() else root.locator("input[type='radio']")
                matched = None
                for i in range(radios.count()):
                    radio = radios.nth(i)
                    try:
                        radio_name = radio.get_attribute("name") or ""
                    except Exception:
                        radio_name = ""
                    if name and radio_name and radio_name != name:
                        continue
                    radio_label = ""
                    try:
                        radio_label = radio.evaluate(
                            """e => {
                              const clean = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
                              if (e.id) {
                                const lab = e.ownerDocument.querySelector(`label[for="${CSS.escape(e.id)}"]`);
                                if (lab && clean(lab.innerText)) return clean(lab.innerText);
                              }
                              const wrap = e.closest('label');
                              if (wrap && clean(wrap.innerText)) return clean(wrap.innerText);
                              const aria = clean(e.getAttribute('aria-label'));
                              if (aria) return aria;
                              if (e.nextElementSibling && clean(e.nextElementSibling.innerText)) return clean(e.nextElementSibling.innerText);
                              const follower = e.nextSibling;
                              if (follower && follower.nodeType === 3 && clean(follower.textContent)) return clean(follower.textContent);
                              const value = clean(e.value);
                              return value && value.toLowerCase() !== 'on' ? value : '';
                            }"""
                        )
                    except Exception:
                        radio_label = radio.get_attribute("value") or ""
                    hay = str(radio_label or "").strip()
                    if option_matches(hay, option):
                        matched = radio
                        break
                listed = list(field.get("options") or [])
                if matched is None and option in listed and keyed is not None and keyed.count() == len(listed) == len(set(listed)):
                    # The circles are all named after the question. Their choices were read in this same order.
                    matched = keyed.nth(listed.index(option))
                if matched is None and field.get("untitled"):
                    return False
                if matched is None:
                    clicked_choice = False
                    try:
                        clicked_choice = bool(
                            root.evaluate(
                                """(root, args) => {
                                  const [question, option] = args;
                                  const norm = (text) => String(text || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                                  const wanted = norm(option);
                                  const groups = [...root.querySelectorAll('fieldset, [role="radiogroup"], [role="group"], div, section')];
                                  const group = groups.find((node) => norm(node.innerText).includes(norm(question).slice(0, 48)) && node.querySelector('input[type="radio"], [role="radio"]'));
                                  const scope = group || root;
                                  const candidates = [...scope.querySelectorAll('*')].filter((el) => norm(el.innerText) === wanted && el.getClientRects().length);
                                  candidates.sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
                                  const target = candidates[0];
                                  if (!target) return false;
                                  target.click();
                                  const host = target.closest('label') || target.parentElement;
                                  const input = (target.matches('input') && target) || (host && host.querySelector('input[type="radio"]')) || (target.getAttribute('for') && root.querySelector(`#${CSS.escape(target.getAttribute('for'))}`));
                                  if (input && typeof input.click === 'function') input.click();
                                  return true;
                                }""",
                                [label, option],
                            )
                        )
                    except Exception:
                        clicked_choice = False
                    if clicked_choice:
                        page.wait_for_timeout(250)
                        self._capture_live(page)
                        self._pace(field=True)
                        return self._question_radio_accepted(page, field, option) or self._choice_checked(page, label, option)
                    return False
                # Hold this exact choice. The page may rebuild it, and a position in the list could then mean another one.
                picked = matched.element_handle()

                def accepted() -> bool:
                    try:
                        return questions.is_ticked(picked) or self._question_radio_accepted(page, field, option)
                    except BrowserError:
                        return self._question_radio_accepted(page, field, option)

                def press_label() -> None:
                    label_box = picked.evaluate_handle("""e => {
                        const own = e.id && e.getRootNode().querySelector(`label[for="${CSS.escape(e.id)}"]`);
                        return [own, e.closest('label')].find(l => l && l.getClientRects().length) || null;
                    }""").as_element()
                    if label_box:
                        label_box.click(timeout=3000)

                # Some sites ignore a click on the caption, so press the circle next, then its own handler.
                for press in (press_label, lambda: picked.click(timeout=3000, force=True), lambda: picked.evaluate("e => e.click()")):
                    try:
                        press()
                    except Exception:
                        pass
                    page.wait_for_timeout(200)
                    if accepted():
                        break
                if not accepted() and not field.get("untitled"):
                    try:
                        option_text = root.get_by_text(re.compile(rf"^\s*{re.escape(option)}\s*$", re.I))
                        if option_text.count():
                            option_text.first.click(timeout=3000)
                            page.wait_for_timeout(200)
                    except Exception:
                        pass
                self._capture_live(page)
                self._pace(field=True)
                return accepted()
            if kind == "checkbox":
                if keyed is not None and keyed.count():
                    box = keyed.first
                else:
                    box = root.locator(f"input[type='checkbox'][name='{name}']").first if name else root.locator("input[type='checkbox']").first
                wanted_on = value.strip().lower() in {"yes", "true", "y", "1"}
                if not wanted_on and value.strip().lower() not in {"no", "false", "n", "0"}:
                    return False  # Not an answer to a single box, so nothing was done.
                if box.is_checked() != wanted_on:
                    self._press_box(page, box, wanted_on)
                self._capture_live(page)
                self._pace(field=True)
                return bool(box.is_checked()) if wanted_on else not bool(box.is_checked())
            target = keyed.first if field.get("untitled") and keyed.count() == 1 else None
            loc = root.locator("input, textarea, select")
            for i in range(loc.count() if target is None else 0):
                el = loc.nth(i)
                try:
                    current_label = self._question_label(el)
                except Exception:
                    continue
                try:
                    if not el.is_visible():
                        continue
                except Exception:
                    continue
                if current_label == label or (name and (el.get_attribute("name") or "") == name):
                    target = el
                    break
            if target is None:
                return False
            try:
                current = str(target.input_value() or "").strip()
            except Exception:
                current = str(field.get("value") or "").strip()
            if current and (current == str(value).strip() or current.casefold() == str(value).strip().casefold()):
                return True
            tag = target.evaluate("e => e.tagName.toLowerCase()")
            if tag == "select" or str(field.get("kind") or "") == "select":
                chosen = self._resolve_choice_option(page, field, value)
                if not chosen:
                    return False
                return self._select_listed_choice(page, field, chosen)
            else:
                fill_value = value
                if str(field.get("kind") or "") == "date" or is_date_control(
                    input_type=str(field.get("input_type") or ""),
                    placeholder=str(field.get("placeholder") or ""),
                    pattern=str(field.get("pattern") or ""),
                    label=label,
                    kind=str(field.get("kind") or ""),
                ):
                    formatted = format_date_value(value, str(field.get("format") or "YYYY-MM-DD"))
                    if not formatted:
                        input_type = str(field.get("input_type") or "").strip().lower()
                        if input_type in {"date", "datetime-local", "month", "week"}:
                            return False
                        fill_value = value
                    else:
                        fill_value = formatted
                self._write_value(target, fill_value)
                self._choose_autocomplete_option(page, target, fill_value)
            self._capture_live(page)
            self._pace(field=True)
            current = ""
            try:
                current = target.input_value()
            except Exception:
                current = ""
            return bool(str(current or "").strip())
        except Exception:
            return False

    def _find_field_control(self, page: Page, field: dict[str, Any]) -> Any | None:
        wd_key = str(field.get("wd_key") or "")
        if wd_key:
            loc = page.locator(f"[data-wd-key='{wd_key}']")
            try:
                if loc.count():
                    return loc.first
            except Exception:
                pass
        name = str(field.get("name") or "")
        label = str(field.get("label") or "")
        root = self._field_scope(page, field)
        if root is None:
            return None
        if field.get("searchable"):
            combos = root.locator("input[role=combobox]:visible, input[aria-autocomplete=list]:visible")
            matches = [item for item in combos.all() if self._question_label(item) == label]
            return matches[0] if len(matches) == 1 else None
        if field.get("untitled"):
            keyed = root.locator(questions.selector(field))
            return keyed.first if keyed.count() else None
        loc = root.locator("input, textarea, select, button")
        try:
            count = loc.count()
        except Exception:
            count = 0
        for i in range(count):
            el = loc.nth(i)
            try:
                if name and (el.get_attribute("name") or "") == name:
                    return el
            except Exception:
                continue
        for i in range(count):
            el = loc.nth(i)
            try:
                if label and self._question_label(el) == label:
                    return el
            except Exception:
                continue
        return None

    def _field_error_text(self, page: Page, field: dict[str, Any]) -> str:
        control = self._find_field_control(page, field)
        if control is None:
            return ""
        try:
            return str(
                control.evaluate(
                    """el => {
                      const wrap = el.closest("[data-automation-id^='formField-']")
                        || el.closest('fieldset')
                        || el.closest('[class*="field"]')
                        || el.parentElement
                        || el;
                      const shown = (node) => {
                        if (!node) return false;
                        if (node.hidden || node.getAttribute('aria-hidden') === 'true') return false;
                        const style = window.getComputedStyle(node);
                        if (style.display === 'none' || style.visibility === 'hidden') return false;
                        return true;
                      };
                      const nodes = [...wrap.querySelectorAll('[aria-invalid="true"], [data-automation-id="errorMessage"], [role="alert"], [class*="error"], [id*="error"], [class*="invalid"], [id*="invalid"]')];
                      if (el.getAttribute('aria-invalid') === 'true') nodes.unshift(el);
                      for (const node of nodes) {
                        if (!shown(node) && node !== el) continue;
                        const text = String(node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (text && node !== el) return text;
                      }
                      const invalid = el.getAttribute('aria-invalid') === 'true'
                        || [...wrap.querySelectorAll('[aria-invalid="true"]')].some(shown);
                      if (invalid) return 'Invalid value';
                      return '';
                    }"""
                )
                or ""
            )
        except Exception:
            return ""

    def _field_live_value(self, page: Page, field: dict[str, Any]) -> str:
        label = normalize_question(str(field.get("label") or ""))
        for live in self._read_easy_apply_fields(page):
            if normalize_question(str(live.get("label") or "")) == label:
                return str(live.get("value") or "")
        control = self._find_field_control(page, field)
        if control is None:
            return str(field.get("value") or "")
        try:
            return str(control.input_value() or "")
        except Exception:
            return str(field.get("value") or "")

    def _repair_field_format(self, page: Page, field: dict[str, Any], attempted: str, error: str) -> bool:
        key = normalize_question(str(field.get("label") or ""))
        if self._repair_tries.get(key, 0) >= 2:
            return False
        provider = self._ai_provider()
        if provider in {"paste", ""}:
            return False
        self._repairing = True
        try:
            while self._repair_tries.get(key, 0) < 2:
                self._repair_tries[key] = self._repair_tries.get(key, 0) + 1
                payload = {
                    "task": "repair_field_format",
                    "field": {
                        "label": field.get("label") or "",
                        "kind": field.get("kind") or "",
                        "input_type": field.get("input_type") or "",
                        "format": field.get("format") or "",
                        "placeholder": field.get("placeholder") or "",
                        "pattern": field.get("pattern") or "",
                    },
                    "value_shape": privacy_shape(attempted),
                    "error": error.replace(attempted, "[private]") if attempted else error,
                }
                prompt = APPLY_REPAIR_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)
                try:
                    raw = AIAdapter(provider).complete(prompt)
                    data = extract_json_object(raw)
                except (PasteRequired, AIError, ValueError, Exception):
                    return False
                repaired = apply_field_format(attempted, str((data or {}).get("format") or "").strip())
                options = [str(option).strip() for option in (field.get("options") or []) if str(option).strip()]
                known = self._known_value_for_label(str(field.get("label") or ""), field)
                if (
                    not repaired
                    or repaired == str(attempted or "").strip()
                    or (options and repaired not in options)
                    or (not known and self._unsupported_model_answer(field, repaired))
                ):
                    return False
                self._fill_easy_apply_field_once(page, field, repaired)
                error = self._field_error_text(page, field)
                if not error:
                    return True
                attempted = repaired
            return False
        finally:
            self._repairing = False

    def _repair_fields_with_errors(self, page: Page) -> None:
        for field in self._read_easy_apply_fields(page):
            value = str(field.get("value") or "").strip()
            if not value or self._is_skipped(field.get("label")) or field.get("review"):
                continue
            error = self._field_error_text(page, field)
            if error:
                self._repair_field_format(page, field, value, error)

    def _no_ai_wanted(self, questions_asked: list[dict[str, Any]]) -> bool:
        said = [str(item.get(key) or "") for item in questions_asked for key in ("label", "question", "placeholder")]
        page = self._page
        try:
            for frame in [page.main_frame, *application_frames(page)] if page is not None and not is_linkedin_url(page.url or "") else []:
                said += frame.evaluate("() => [...document.querySelectorAll('form,fieldset,[class*=application i]')].slice(0, 40).map(e => e.innerText || '')")
        except Exception:
            pass  # The page is moving on. The questions themselves were still checked.
        return any(questions.asks_for_no_ai(text) for text in said)

    def _ask_model_for_answers(self, questions: list[dict[str, Any]]) -> dict[str, str]:
        if not questions:
            return {}
        if self._no_ai_wanted(questions_asked=questions):
            self._set(decision="This employer asks for answers without AI, so the written answers are left to you")
            return {}
        # The resume file is attached already. A box called “CV” is no place for a summary the user never saw.
        questions_left = [item for item in questions if not re.fullmatch(r"\W*(?:paste |your |full )*(?:cv|resume|résumé|curriculum vitae)(?: text| here)?\W*", str(item.get("label") or item.get("question") or ""), re.I)]
        if not questions_left:
            return {}
        questions = questions_left
        provider = self._ai_provider()
        if provider == "paste":
            return {}
        payload = {
            "task": "answer_application_questions",
            "questions": [
                {
                    "question": item.get("label") or item.get("question") or "",
                    "field": item.get("name") or "",
                    "placeholder": item.get("placeholder") or "",
                    "kind": item.get("kind") or "text",
                    "format": item.get("format") or "",
                    "input_type": item.get("input_type") or "",
                    "options": item.get("options") or [],
                }
                for item in questions
            ],
            "resume": work_history(self._resume_path),
            "jd": clean_jd_text(self._jd),
        }
        prompt = APPLY_QUESTIONS_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)
        try:
            raw = AIAdapter(provider).complete(prompt)
            data = extract_json_object(raw)
        except (PasteRequired, AIError, ValueError, Exception):
            return {}
        answered: dict[str, str] = {}
        for item in data.get("answers") or []:
            if not isinstance(item, dict) or item.get("unknown"):
                continue
            question = str(item.get("question") or "").strip()
            answer = str(item.get("answer") or "").strip()
            if question and answer and not self._placeholder_answer(answer):
                answered[question] = answer
        return answered

    def _model_answer_for(self, field: dict[str, Any], answers: dict[str, str]) -> str:
        label = str(field.get("label") or "").strip()
        if not label or not answers:
            return ""
        if label in answers:
            return answers[label]
        wanted = normalize_question(label)
        for question, answer in answers.items():
            if normalize_question(question) == wanted:
                return answer
        return ""

    def _question_caution(self, label):
        if not label or any(normalize_question(k) == normalize_question(label) and v for k, v in self._answers.items()):
            return ""
        if caution := question_caution(reuse.core(label), load_answers()):
            if caution.startswith("Check the wording") and reuse.official_form(label) and reuse.topic(label) in {"veteran", "disability"}:
                return ""  # The official self-identification text is full of “not”. The options carry the meaning.
            if re.search(r"\bpreviously (?:worked|been employed)\b", label, re.I) and self._plain_fact(label):
                return ""  # The work history settles whether this employer is in it.
            return caution
        return "You changed this answer in an earlier application, so please confirm it once." if self.lessons.doubts(label) else ""

    def note_correction(self, field: dict[str, Any], value: str) -> None:
        """The user replaced a saved answer, for this application only. Next time, ask before using the old one."""
        label, before = str(field.get("label") or ""), str(field.get("value") or "").strip()
        if (not before or before == str(value).strip() or address_key(label) or prefill.contact_key(label) or questions.is_phone_code(label)
                or questions.agreement(label)):
            return
        # Only what was saved before this application counts, not what the user said a minute ago.
        older = {key: text for key, text in load_answers().items() if text.strip() and not self._placeholder_answer(text) and reuse.reusable(key)}
        saved = remembered_answer(label) or (reuse.saved_match(label, older) or ("", ""))[1]
        if saved and self._field_holds_intended_value({**field, "value": value}, saved):
            self.lessons.settled([label])  # Back to the saved answer, so it was right after all.
        elif saved and self._field_holds_intended_value(field, saved) and not self._field_holds_intended_value(field, value):
            self.lessons.corrected(label)

    def _fill_pending_with_model(self, page: Page, pending_fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
        pending_fields = self._fill_reworded(page, pending_fields)
        askable = []
        held: list[dict[str, Any]] = []
        for field in pending_fields:
            label = str(field.get("label") or "")
            if self._is_skipped(label) or normalize_question(label) in self._given:
                held.append(field)  # What the user said is final. A guess of “No” once replaced their “Yes”.
                continue
            saved = str(self._answers.get(label) or "").strip() or remembered_answer(label)
            if address_key(label) or self._question_caution(label):
                held.append(field)
                continue
            if (questions.personal_choice(label) or self._demographic_field(field) or self._willingness_field(field) or self._citizenship_choice_field(field)) and not saved:
                held.append(field)
                continue
            askable.append(field)
        if not askable:
            return held
        self._set(status="filling", message="Asking the AI to answer the remaining application questions")
        modeled = self._ask_model_for_answers(askable)
        still_pending = list(held)
        for field in askable:
            answer = self._model_answer_for(field, modeled)
            if self._unsupported_model_answer(field, answer):
                still_pending.append(field)
                continue
            if answer and self._fill_easy_apply_field(page, field, answer):
                label = str(field.get("label") or "")
                self._answers[label] = answer
                self.chat.temporary[label] = answer
                continue
            still_pending.append(field)
        return still_pending

    def _apply_given_answer(self, page: Page, question: str, field: dict[str, Any], required: bool) -> str:
        """Handle a question the user already answered here. Returns 'ask', 'done' or 'stuck'."""
        answer = next((str(value) for key, value in self._answers.items() if normalize_question(key) == normalize_question(question)), "")
        if normalize_question(question) not in self._given or not field.get("label") or field.get("repeated") or self._field_rejected(page, field):
            return "ask"
        value = self._typed_answer(field, answer)
        options = self._listed_choice_options(field) or (self._read_page_choice_options(page, field) if self._is_choice_field(field) else [])
        if options and field.get("kind") != "checkboxes" and value not in options:
            # “open the dropdown and select Hybrid” is an answer too.
            named = meant(value, options)
            value = named[0] if len(named) == 1 else value
        if not value or (options and field.get("kind") != "checkboxes" and value not in options):
            return "ask"
        if self._field_holds_intended_value(field, value) or self._fill_easy_apply_field(page, field, value):
            return "done"
        self._safe_log("answer_not_accepted", question)
        if required:
            return "stuck"
        self._skipped.add(normalize_question(question))
        self._unapplied[question] = answer
        self._set(message=f"This site did not accept “{answer[:80]}” for {question[:80]}. It is optional, so I left it blank")
        return "done"

    def _pause_for_questions(self, page: Page, pending: list[str], fields: list[dict[str, Any]] | None = None) -> None:
        private = [question for question in pending if private_number(question)]
        rest = [question for question in pending if question not in private]
        if rest:
            self._ask_questions(page, rest, [f for f in fields or [] if not private_number(f.get("label"))] if fields else fields)
        if private and not self._stop_event.is_set():
            self._wait_for_private_numbers(page, private)

    def _wait_for_private_numbers(self, page: Page, asked: list[str]) -> None:
        """A Social Security number and the like goes from the user straight to the employer's page."""
        wanted = {normalize_question(question) for question in asked}
        def blank():
            return [f for f in self._read_easy_apply_fields(page) if normalize_question(str(f.get("label") or "")) in wanted
                    and not str(f.get("value") or "").strip()]
        needed = [f for f in blank() if self._field_must_be_answered(f) or self._field_rejected(page, f)]
        self._skipped.update(wanted - {normalize_question(str(f["label"])) for f in needed})
        if not needed:
            return
        self._resume_event.clear()
        self._safe_log("private_number", "Waiting for the user to type it on the employer's page")
        self._set(status="paused", wall="manual", questions=[], question_fields=[], message=(
            "This employer asks for a private number: “" + str(needed[0]["label"])[:160] + "”. Type it on the page in the application browser, "
            "not here. Studio never saves it. Studio continues by itself once it is filled in."))
        checked, filled = time.time(), False
        while not self._resume_event.is_set() and not self._stop_event.is_set():
            self._drain_user_actions(page)
            self._idle_capture(page)
            if time.time() - checked > 2:
                checked = time.time()
                done = not [f for f in blank() if self._field_must_be_answered(f)] and not self._typing(page)
                if done and filled:
                    break
                filled = done
            self._resume_event.wait(0.4)
        self._resume_event.clear()
        if not self._stop_event.is_set():
            self._set(status="filling", wall=None, message="Continuing the application")

    def _ask_questions(self, page: Page, pending: list[str], fields: list[dict[str, Any]] | None = None) -> None:
        by_label = {
            normalize_question(str(field.get("label") or "")): field
            for field in (fields or [])
        }
        if fields and any(not self._easy_apply_field_answered(f) for f in fields):
            if self._recover_step(page):
                live = self._read_easy_apply_fields(page)
                done = {normalize_question(f["label"]) for f in live if self._easy_apply_field_answered(f)
                        and not self._field_rejected(page, f) and not self._saved_answer_differs(f)}
                pending = [q for q in pending if normalize_question(q) not in done]
        details = []
        stuck: list[str] = []
        live_fields = self._read_easy_apply_fields(page)
        order = {normalize_question(str(field.get("label") or "")): index for index, field in reversed(list(enumerate(live_fields)))}
        pending = sorted(pending, key=lambda question: order.get(normalize_question(question), len(order)))
        live_by_label = {
            normalize_question(str(field.get("label") or "")): field
            for field in live_fields
        }
        for question in pending:
            field = dict(live_by_label.get(normalize_question(question)) or by_label.get(normalize_question(question), {}))
            required = self._field_must_be_answered(field) or self._field_rejected(page, field)
            # Every blank question is the user's to answer or skip, required or not.
            if not required and self._is_skipped(question):
                continue
            outcome = self._apply_given_answer(page, question, field, required)
            if outcome != "ask":
                if outcome == "stuck":
                    stuck.append(question)
                continue
            if self._is_choice_field(field) and not self._listed_choice_options(field):
                field["options"] = self._read_page_choice_options(page, field)
            inspected = self._inspect_question_format({"label": question, **field})
            details.append(
                {
                    "question": question,
                    "reason": "The site did not accept this step while this question was blank."
                    if normalize_question(question) in self._rejected else self._question_caution(question),
                    "required": required,
                    "kind": inspected.get("kind") or "text",
                    "options": inspected.get("options") or [],
                    "format": inspected.get("format") or "",
                    "input_type": inspected.get("input_type") or "",
                    "placeholder": inspected.get("placeholder") or "",
                }
            )
        pending = [item["question"] for item in details]
        if stuck and not self._stop_event.is_set():
            self._pause_for_manual(page, "I have your answer, but this site did not accept it from me: " + "; ".join(stuck)[:300]
                                   + ". Please choose it in the browser window, then type “continue”.", assist=False)
        if not pending or self._stop_event.is_set():
            return
        self._resume_event.clear()
        self._set(
            status="questions",
            question_id=secrets.token_urlsafe(16),
            message="I need your input. Answer in the assistant to continue.",
            questions=pending,
            question_fields=details,
            wall=None,
        )
        log_apply_event(self.state.job_id, "questions", "; ".join(pending))
        # The user may answer on the site itself. Questions that were blank need no second answer here.
        blank = {normalize_question(q) for q in pending if not (live_by_label.get(normalize_question(q)) or {"value": "?"}).get("value")}
        checked, before = time.time(), {}
        while not self._resume_event.is_set() and not self._stop_event.is_set():
            self._drain_user_actions(page)
            self._idle_capture(page)
            if time.time() - checked > 2 and not self._resume_event.is_set() and {normalize_question(q) for q in pending} <= blank:
                checked = time.time()
                found = self._answered_on_page(page, pending)
                if len(found) == len(pending) and found == before and not self._typing(page):
                    self.accept_answers(found, [])
                    break
                before = found
            self._resume_event.wait(0.4)
        if self._stop_event.is_set():
            return
        self._set(status="filling", message="Filling your saved answers", questions=[])

    def _answered_on_page(self, page: Page, asked: list[str]) -> dict[str, str]:
        """What the site already shows for these questions, chosen by the user or by the app."""
        wanted = {normalize_question(question): question for question in asked}
        found: dict[str, str] = {}
        for field in self._read_easy_apply_fields(page):
            question = wanted.get(normalize_question(str(field.get("label") or "")))
            value = str(field.get("value") or "").strip()
            if question and value and not field.get("expanded") and not self._placeholder_answer(value) and not self._field_rejected(page, field):
                found[question] = value
        return found

    def _typing(self, page: Page) -> bool:
        try:
            return bool(page.evaluate("() => document.hasFocus() && !!document.activeElement?.matches('input:not([type=radio]):not([type=checkbox]),textarea')"))
        except Exception:
            return False

    def accept_answers(self, found: dict[str, str], skipped: list[str]) -> None:
        """Keep what the site shows as the user's answers and go on. Never ticks or approves anything."""
        self._answers.update(found)
        self._skipped.update(map(normalize_question, skipped))
        self._skipped.difference_update(map(normalize_question, found))
        self._set(status="resuming", message="Keeping the answers on the page and continuing", question_id="", questions=[], question_fields=[])
        self._resume_event.set()

    def _placeholder_answer(self, value: str) -> bool:
        text = re.sub(r"\s+", " ", (value or "").strip().lower())
        if not text or text.startswith("select "):
            return True
        if text in {"resumator_no_selection", "select", "select one", "select an option", "no data", "no selection"}:
            return True
        return bool(re.fullmatch(r"-*\s*no answer\s*-*|[-–—.\s]+", text))

    def _decline_answer(self, value: str) -> bool:
        text = re.sub(r"\s+", " ", (value or "").strip().lower()).replace("’", "'")
        return text in {
            "decline to answer",
            "i don't wish to answer",
            "i do not want to answer",
            "prefer not to answer",
            "prefer not to say",
        }

    def _demographic_field(self, field: dict[str, Any]) -> bool:
        hay = f"{field.get('label') or ''} {field.get('name') or ''}".lower()
        return any(token in hay for token in ("gender", "race", "ethnicity", "veteran", "disability", "eeo"))

    def _willingness_field(self, field: dict[str, Any] | str) -> bool:
        hay = field if isinstance(field, str) else f"{field.get('label') or ''} {field.get('name') or ''}"
        hay = hay.lower()
        return any(token in hay for token in ("hybrid", "in-office", "in office", "onsite", "on-site", "on site"))

    def _citizenship_choice_field(self, field: dict[str, Any]) -> bool:
        options = " ".join(str(option).lower() for option in (field.get("options") or []))
        return "us citizen" in options or "green card" in options or "need sponsorship" in options

    def _location_part_field(self, field: dict[str, Any] | str) -> bool:
        if isinstance(field, dict) and is_country_label(field.get("label") or ""):
            return False
        hay = field if isinstance(field, str) else " ".join(
            str(field.get(key) or "") for key in ("label", "name", "placeholder")
        )
        hay = hay.lower()
        return any(token in hay for token in ("address", "street", "city", "state", "postal", "zip"))

    def _unsupported_model_answer(self, field: dict[str, Any], answer: str) -> bool:
        text = str(answer or "").strip()
        if not text or questions.agreement(field.get("label")) or questions.personal_choice(field.get("label")):
            return True
        if re.search(r"\banything else\b|\badditional (?:information|comments|details)\b|\b(?:message|note) to (?:the |our )?(?:hiring|recruit)", str(field.get("label") or ""), re.I):
            return True  # An open invitation to write is for the user. Nothing was actually asked.
        if re.match(r"no\b", text, re.I) and re.match(r"(?:have you|do you have|are you (?:familiar|experienced|proficient))\b", str(field.get("label") or "").strip(), re.I):
            return True  # The resume not mentioning something is not a No. Only the user can say so.
        if self._demographic_field(field) or self._willingness_field(field) or self._citizenship_choice_field(field):
            return True
        if self._location_part_field(field) and text.lower() in {
            "united states",
            "united states of america",
            "usa",
            "us",
        }:
            return True
        return False

    def _easy_apply_field_answered(self, field: dict[str, Any]) -> bool:
        current = str(field.get("value") or "").strip()
        if field.get("kind") == "checkbox" and not current and not self._field_must_be_answered(field):
            # An unticked box is the answer once the user said no.
            return any(normalize_question(key) == normalize_question(str(field.get("label") or ""))
                       and str(value).strip().lower() in {"no", "false", "n", "0"} for key, value in self._answers.items())
        if self._placeholder_answer(current) or field.get("expanded") or self._old_linkedin_years(field):
            return False
        if self._demographic_field(field) and self._decline_answer(current):
            label = str(field.get("label") or "")
            saved = str(self._answers.get(label) or "").strip() or remembered_answer(label)
            if not saved:
                for key, value in self._answers.items():
                    if normalize_question(key) == normalize_question(label) and str(value).strip():
                        saved = str(value).strip()
                        break
            return bool(saved) and self._decline_answer(saved)
        return True

    def keep_choices(self, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> None:
        """Remember what the user just had changed, so a saved answer does not undo it."""
        old = {(f.get("frame_key"), f.get("label")): str(f.get("value") or "") for f in before}
        for field in after:
            label, value = str(field.get("label") or ""), str(field.get("value") or "")
            if label and old.get((field.get("frame_key"), label), value) != value and self._is_choice_field(field) | (field.get("kind") in {"checkbox", "checkboxes"}):
                self.note_correction({**field, "value": old.get((field.get("frame_key"), label), "")}, value)
                self._answers[label] = value or "No"
                self._skipped.discard(normalize_question(label))

    def _name_part_absent(self, field: dict[str, Any]) -> bool:
        """The saved answer says the user has no middle name or suffix, so an optional box stays blank."""
        label = str(field.get("label") or "")
        if field.get("required") or not re.search(r"\bmiddle (?:name|initial)\b|^(?:name )?suffix\b", label, re.I):
            return False
        saved = str(self._answers.get(label) or "") or remembered_answer(label) or self._related_saved_answer(label)
        return bool(re.fullmatch(r"\W*(?:n/?a|none|no|nil|not applicable|(?:i have )?no middle (?:name|initial)|)\W*", saved, re.I)) and bool(saved.strip())

    def _known_easy_apply_answer(self, field: dict[str, Any], profile: dict[str, Any]) -> str:
        if self._is_skipped(field.get("label")) or self._name_part_absent(field):
            return ""
        label = str(field.get("label") or "").strip()
        hay = " ".join(
            part
            for part in (
                label,
                str(field.get("name") or ""),
                str(field.get("placeholder") or ""),
            )
            if part
        )
        if SIGNED_DATE.fullmatch(label):
            return time.strftime("%m/%d/%Y")
        if self._question_caution(label):
            return ""
        if questions.is_phone_code(label):
            return self._phone_code_answer(field, profile)
        if label.casefold() in {"phone device type", "phone extension", "phone number extension"}:
            return str(self._answers.get(label) or remembered_answer(label) or "")
        key = address_key(label) or ("postal" if asks_postal(label) else "")
        if not key and re.fullmatch(r"(?:home )?region|state or region", label.strip(" *:"), re.I) and {"Alabama", "Alaska"} <= set(map(str, field.get("options") or [])):
            key = "state"  # Some sites call the state a region.
        if key:
            saved = self._known_answer(label, profile) or self._known_answer(key, profile)
            if saved:
                return saved
            if key == "address2":
                return str(profile.get("address2") or "")
        known = (
            self._known_answer(label, profile)
            or profile_value_for_field(hay, profile)
            or self._profile_answer(hay, profile)
        )
        if not known and not self._citizenship_choice_field(field):
            hay_l = hay.lower()
            if "authoriz" in hay_l or "work auth" in hay_l:
                known = str(profile.get("work_authorization") or "")
        if (str(known).strip().lower() in {"yes", "no"} and field.get("kind") in {"text", "textarea"} and not self._answers.get(label)
                and not re.search(r"\?|^(?:are|is|do|does|did|have|has|will|would|can|could|may)\b|\byes\b", label, re.I)):
            return ""  # “No” answers a question. It is not a name or any other detail.
        options = [str(option).strip() for option in (field.get("options") or []) if str(option).strip()]
        if not known and options and (topic := questions.named_by_options(options)):
            # A page of legal text above the menu hides the question. Its choices say what it is.
            known = self._known_answer(topic, profile)
        if known and options:
            if key == "country":
                return country_option(known, options) or known
            mapped = reuse.fit(known, options) or reuse.yes_or_no(label, known, options)
            if mapped:
                known = mapped
            elif "year" in label.lower() and "experience" in label.lower() and re.search(r"\d", known):
                from .easy_apply import years_option
                known = years_option(known, options)
            elif "year" not in label.lower():
                return self._typed_answer(field, known)
        return self._typed_answer(field, known) if known else known

    def _phone_code_answer(self, field: dict[str, Any], profile: dict[str, Any]) -> str:
        """The dialling code follows the saved phone number and country, so it is never a separate question."""
        label, shown = questions.PHONE_CODE, str(field.get("value") or "").strip()
        given = str(self._answers.get(label) or self._answers.get(str(field.get("label") or "")) or "").strip()
        phone = re.sub(r"[ ().-]", "", str(profile.get("phone") or ""))
        code = re.search(r"\+(\d+)", shown)
        if code and not given and (not phone.startswith("+") or phone.startswith("+" + code[1])):
            return shown
        country = given or remembered_answer(label) or self._known_answer("Country", profile)
        return country or ("United States" if re.fullmatch(r"\+1\d{10}", phone) else "")

    def _resume_choice_field(self, field: dict[str, Any]) -> bool:
        label = str(field.get("label") or "").strip().lower()
        if label.endswith((".pdf", ".docx", ".doc")):
            return True
        options = [str(option).strip().lower() for option in (field.get("options") or []) if str(option).strip()]
        if not options:
            return False
        files = [option for option in options if option.endswith((".pdf", ".docx", ".doc"))]
        return len(files) >= max(1, len(options) // 2)

    def _unanswered_easy_apply_fields(self, page: Page) -> list[dict[str, Any]]:
        pending: list[dict[str, Any]] = []
        resume_step = "resume" in self._easy_apply_text(page).lower()
        for field in self._read_easy_apply_fields(page):
            if self._is_skipped(field.get("label")):
                if self._field_must_be_answered(field) or self._field_rejected(page, field):
                    pending.append(field)
                continue
            label = str(field.get("label") or "").strip()
            if not label or (self._name_part_absent(field) and not self._field_rejected(page, field)):
                continue
            if (field.get("optional") and not field.get("required")
                    and not self._field_rejected(page, field)
                    and (field.get("value") or field.get("repeated")) and not self._saved_answer_differs(field)):
                continue
            if resume_step and self._resume_choice_field(field):
                continue
            if self._optional_choice_can_stay(field) and not self._field_rejected(page, field):
                continue
            if self._saved_answer_differs(field):
                pending.append(field)
                continue
            if self._saved_choice_missing(field):
                pending.append(field)
                continue
            if self._easy_apply_field_answered(field) and not self._field_rejected(page, field):
                continue
            pending.append(field)
        return pending

    def _saved_answer_differs(self, field: dict[str, Any]) -> bool:
        label = str(field.get("label") or "").strip()
        filled = str(field.get("value") or "").strip()
        if questions.is_phone_code(label) and filled:
            return not self._field_holds_intended_value(field, self._phone_code_answer(field, load_apply_profile(self._resume_path)) or filled)
        if field.get("history") and filled and not self._placeholder_answer(filled) and prefill.contact_key(label):
            return False
        known = str(self._answers.get(label) or "").strip() or remembered_answer(label) or self._related_saved_answer(label)
        if not known:
            for key, value in self._answers.items():
                if normalize_question(key) == normalize_question(label) and str(value).strip() and not self._placeholder_answer(str(value)):
                    known = str(value).strip()
                    break
        contact = self._contact_field(field)
        if not known and contact and filled and not self._is_skipped(label):
            # The site may have parsed a contact detail wrongly from the resume.
            known = profile_value_for_field(label, load_apply_profile(self._resume_path))
        if not known or self._placeholder_answer(known):
            return False
        current = filled
        if not current or self._placeholder_answer(current):
            return True
        if contact:
            return not prefill.same_value(contact, current, known)
        if self._field_holds_intended_value(field, known) or self._equivalent_choice_answer(field, current, known):
            return False
        if field.get("managed_choice") or address_key(label) == "country":
            return not choice_matches(field, known)
        mapped = choose_option(known, list(field.get("options") or [])) or known
        return not (option_matches(current, mapped) or option_matches(current, known) or current.lower() == known.lower())

    def _saved_choice_missing(self, field: dict[str, Any]) -> bool:
        if field.get("optional") and not field.get("required"):
            return False
        if str(field.get("kind") or "") not in {"radio", "select"}:
            return False
        label = str(field.get("label") or "").strip()
        known = str(self._answers.get(label) or "").strip() or remembered_answer(label) or self._related_saved_answer(label)
        if not known or self._placeholder_answer(known):
            return False
        return not self._easy_apply_field_answered(field)

    def _optional_choice_can_stay(self, field: dict[str, Any]) -> bool:
        if field.get("yesno") or str(field.get("kind") or "") != "checkbox":
            return False
        label = str(field.get("label") or "")
        optional = bool(field.get("optional")) or "optional" in label.lower() or not field.get("required")
        if not optional:
            return False
        if re.match(r"i(?:'m| am)? (?:currently|still) (?:attend|stud|enrolled|work|employed)", label.strip().lower()):
            return True  # An entry with an end date is over, so the empty box is the answer.
        if questions.worth_asking(label):
            return self._easy_apply_field_answered(field)
        known = self._known_answer(label, load_apply_profile(self._resume_path))
        if known and known.strip().lower() in {"yes", "true", "y", "1"}:
            return False
        return True

    def _note_blank_rejection(self, page: Page, seen: int) -> str:
        """The site refused the step without naming a field: every blank question is needed after all."""
        if len(questions.ALL_NEEDED.findall(self._page_body(page))) <= seen:
            return ""
        blank = [str(f.get("label")) for f in self._read_easy_apply_fields(page)
                 if f.get("label") and not str(f.get("value") or "").strip()]
        self._rejected = set(map(normalize_question, blank))
        return "The site needs an answer to every question on this step: " + ", ".join(blank[:6]) + "." if blank else ""

    def _field_rejected(self, page: Page, field: dict[str, Any]) -> bool:
        if self._refused_blank(field):
            return True
        if field.get("frame_key"):
            root = self._field_scope(page, field)
            if root is None:
                return True
            text = root.inner_text().lower()
        else:
            text = self._easy_apply_text(page).lower()
        if "invalid input" not in text and "this field is required" not in text:
            return False
        label = str(field.get("label") or "").strip().lower()
        if not label:
            return False
        index = text.find(label[:40])
        if index < 0:
            return False
        window = text[index:index + 180]
        return "invalid input" in window or "this field is required" in window

    def _complete_easy_apply_step(self, page: Page) -> None:
        profile = load_apply_profile(self._resume_path)
        self._set(status="filling", message="Reading this Easy Apply step")
        self._capture_live(page)
        self._upload_resume(page, self._resume_path)
        if self._easy_apply_resume_step(page) and not self._approved_resume_selected(page, self._resume_path):
            self._upload_resume(page, self._resume_path)
        self._fill_education(page)
        pending_fields = self._unanswered_easy_apply_fields(page)
        fill_rounds = 0
        while not self._stop_event.is_set():
            fill_rounds += 1
            if fill_rounds > 6:
                self._safe_log("fill_round_limit")
                break
            still_pending: list[dict[str, Any]] = []
            for field in pending_fields:
                known = self._known_easy_apply_answer(field, profile)
                if known and self._fill_easy_apply_field(page, field, known):
                    continue
                still_pending.append(field)
            pending_fields = still_pending or self._unanswered_easy_apply_fields(page)
            if not pending_fields:
                break
            pending_fields = self._fill_pending_with_model(page, pending_fields)
            if not pending_fields:
                pending_fields = self._unanswered_easy_apply_fields(page)
                if not pending_fields:
                    break
            labels = [str(field.get("label") or "question") for field in pending_fields]
            self._pause_for_questions(page, labels, pending_fields)
            if self._stop_event.is_set():
                return
            current_fields = {
                normalize_question(str(field.get("label") or "")): field
                for field in self._read_easy_apply_fields(page)
            }
            refreshed: list[dict[str, Any]] = []
            for field in pending_fields:
                label = str(field.get("label") or "").strip()
                # A question that left the page is settled. Holding on to the old copy asked it forever.
                if not self._is_skipped(label) and normalize_question(label) in current_fields:
                    refreshed.append(current_fields[normalize_question(label)])
            pending_fields = refreshed
            self._fill_saved_answers(page, pending_fields)
            self._verify_filled_fields(page)
        self._set(questions=[], question_fields=[])
        self._consult_page(page, "Continue this Easy Apply step. Do not submit.")

    def _await_easy_step(self, page: Page, before: str, seconds: float = 8) -> None:
        """Wait until the next step is really drawn: its button is back and two looks in a row agree."""
        last, began = None, time.time()
        while time.time() - began < seconds and not self._stop_event.is_set():
            page.wait_for_timeout(250)
            try:
                text = self._easy_apply_text(page)
                ready = self._easy_apply_button(page, ("continue to next step", "review your application", "next", "review", "submit application")) is not None
                look = (text, [(f.get("label"), f.get("value")) for f in self._read_easy_apply_fields(page)]) if ready else None
            except BrowserError:
                look = None  # The step is being replaced.
            if look is not None and look == last and (text != before or time.time() - began > 1.5):
                return
            last = look

    def _advance_easy_apply(self, page: Page) -> bool:
        if self._easy_apply_review_ready(page):
            return False
        btn = self._easy_apply_button(page, ("continue to next step", "review your application", "next", "review"))
        if btn is None:
            return False
        before = self._easy_apply_text(page)
        try:
            handle = btn.element_handle(timeout=1500)
            if not handle or not handle.evaluate(r"""el => {
                const label = (el.innerText || el.ariaLabel || '').trim();
                return el.isConnected && /^(next|continue to next step|review|review your application)$/i.test(label)
                    && !/submit|finish|send application|agree|consent/i.test(el.ariaLabel || '');
            }"""):
                return False
            handle.click(timeout=5000)
        except Exception:
            return False
        self._pace()
        self._await_easy_step(page, before)
        self._capture_live(page)
        after = self._easy_apply_text(page)
        lowered = after.lower()
        if "this field is required" in lowered or "invalid input" in lowered:
            return False  # The step is filled again from the saved answers first, then by the AI, then by the user.
        return after != before or self._easy_apply_review_ready(page)

    def _run_easy_apply(self, page: Page) -> None:
        stuck = ""
        for _ in range(30):
            if self._stop_event.is_set():
                return
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            self._consult_page(page, "This Easy Apply page responded. Decide the next step. Do not submit.", filling=True)
            if self._easy_apply_review_ready(page):
                return
            self._complete_easy_apply_step(page)
            if self._stop_event.is_set():
                return
            if self._easy_apply_review_ready(page):
                return
            if self._easy_apply_resume_step(page) and not self._approved_resume_selected(page, self._resume_path):
                self._upload_resume(page, self._resume_path)
            if self._easy_apply_resume_step(page) and not self._approved_resume_selected(page, self._resume_path):
                raise RuntimeError("The approved resume was not uploaded to this Easy Apply form.")
            advanced = self._advance_easy_apply(page)
            if self._easy_apply_review_ready(page):
                return
            if not advanced:
                # Stay on the current step if Next did not move forward.
                # Unanswered or unaccepted required questions pause instead of erroring.
                self._complete_easy_apply_step(page)
                if self._stop_event.is_set():
                    return
                if self._unanswered_easy_apply_fields(page):
                    continue
                self._recover_step(page)
                if not self._advance_easy_apply(page) and not self._easy_apply_review_ready(page):
                    here = self._easy_apply_text(page)
                    if here != stuck:
                        stuck = here  # Next opened another part of this step, such as the next school. Fill that one too.
                        continue
                    self._pause_for_manual(page, "Check the Easy Apply validation message or missing answer.")
        raise RuntimeError("Easy Apply had more steps than expected.")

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
        self._complete_application_fields(page)

    def _complete_application_fields(self, page: Page) -> None:
        if self._completing_fields:
            return
        self._completing_fields = True
        try:
            self._complete_application_fields_inner(page)
        finally:
            self._completing_fields = False

    def _complete_regions(self, page, profile):
        for key in ("country", "state"):
            field = _region(page, key)
            if not field or not field.get("managed_choice"):
                continue
            value = self._known_easy_apply_answer(field, profile) or field["value"]
            if choice_matches(field, value):
                continue
            if value:
                self._fill_easy_apply_field_once(page, field, value)

    def _complete_application_fields_inner(self, page: Page) -> None:
        profile = load_apply_profile(self._resume_path)
        self._set(status="filling", message="Reading the application form")
        self._capture_live(page)
        self._clear_popup(page)
        self._complete_regions(page, profile)
        addresses = [f for f in self._read_easy_apply_fields(page)
                     if address_key(f.get("label", "")) and not self._easy_apply_field_answered(f)
                     and (f.get("required") or address_key(f["label"]) != "address2")]
        if addresses:
            self._fill_saved_answers(page, addresses)
            self._capture_live(page)
        self._consult_page(page, "Fill this application form from the resume, profile, and saved answers. Do not submit.", filling=True)
        pending_fields = self._unanswered_easy_apply_fields(page)
        fill_rounds = 0
        while not self._stop_event.is_set():
            fill_rounds += 1
            if fill_rounds > 6:
                self._safe_log("fill_round_limit")
                break
            still_pending: list[dict[str, Any]] = []
            for field in pending_fields:
                known = self._known_easy_apply_answer(field, profile)
                if known and self._fill_easy_apply_field(page, field, known):
                    continue
                still_pending.append(field)
            pending_fields = still_pending or self._unanswered_easy_apply_fields(page)
            if not pending_fields:
                break
            pending_fields = self._fill_pending_with_model(page, pending_fields)
            if not pending_fields:
                pending_fields = self._unanswered_easy_apply_fields(page)
                if not pending_fields:
                    break
            # An answer can reveal another box, such as State after Country. Try what is saved before asking about it.
            tried = {normalize_question(str(field.get("label") or "")) for field in pending_fields}
            for _ in range(4):
                fresh = [f for f in self._unanswered_easy_apply_fields(page) if normalize_question(str(f.get("label") or "")) not in tried]
                if not fresh or self._stop_event.is_set():
                    break
                tried |= {normalize_question(str(f.get("label") or "")) for f in fresh}
                for field in fresh:
                    known = self._known_easy_apply_answer(field, profile)
                    if not (known and self._fill_easy_apply_field(page, field, known)):
                        pending_fields.append(field)
            labels = [str(field.get("label") or "question") for field in pending_fields]
            self._pause_for_questions(page, labels, pending_fields)
            if self._stop_event.is_set():
                return
            current_fields = {
                normalize_question(str(field.get("label") or "")): field
                for field in self._read_easy_apply_fields(page)
            }
            refreshed: list[dict[str, Any]] = []
            for field in pending_fields:
                label = str(field.get("label") or "").strip()
                # A question that left the page is settled. Holding on to the old copy asked it forever.
                if not self._is_skipped(label) and normalize_question(label) in current_fields:
                    refreshed.append(current_fields[normalize_question(label)])
            pending_fields = [
                field
                for field in refreshed
                if not self._easy_apply_field_answered(field)
            ]
            if not pending_fields:
                pending_fields = self._unanswered_easy_apply_fields(page)
            self._fill_saved_answers(page, refreshed)
            self._verify_filled_fields(page)
        self._set(questions=[], question_fields=[])
        self._repair_fields_with_errors(page)
        self._verify_filled_fields(page)
        self._consult_page(page, "The application form is filled. Verify each field. Do not submit.")

    def _profile_answer(self, question: str, profile: dict[str, Any]) -> str:
        q = (question or "").lower()
        if self._must_ask_choice(q):
            return ""
        if "sponsor" in q:
            return ""
        if "authoriz" in q or "eligible" in q:
            auth = str(profile.get("work_authorization") or "").strip()
            if not auth or auth.lower() == "authorized to work in the united states":
                return ""
            return auth
        if self._willingness_field(q):
            return ""
        if "relocat" in q and "expense" in q:
            return ""
        if "relocat" in q:
            return str(profile.get("relocation_preferences") or "")
        if ("salary" in q or "compensation" in q) and not NOT_BASE_PAY.search(q):
            return str(profile.get("salary_expectation") or "")
        if "notice" in q:
            return str(profile.get("notice_period") or "")
        # The total answers a question about the total. Experience leading people or with one tool is another number.
        if re.fullmatch(r"(?:how many )?(?:total |overall )?years of (?:total |overall )?(?:work |professional |relevant |full[- ]time )*experience"
                        r"(?: do you (?:currently )?have)?(?: in total| overall)?", q.strip(" ?*:.")):
            return str(profile.get("years_of_experience") or "")
        return ""

    def _form_fields(self, page: Page) -> list[dict[str, str]]:
        fields: list[dict[str, str]] = []
        if self._easy_apply_open(page):
            for field in self._read_easy_apply_fields(page):
                fields.append(
                    {
                        "label": str(field.get("label") or "field"),
                        "value": str(field.get("value") or ""),
                    }
                )
            return fields
        for field in self._read_easy_apply_fields(page):
            label = str(field.get("label") or "").strip()
            if not label or private_number(label):
                continue
            fields.append({"label": label, "value": str(field.get("value") or "")})
        resume_name = ""
        try:
            resume_name = str(
                page.evaluate(
                    """() => {
                      const inputs = [...document.querySelectorAll('input[type="file"]')];
                      const ranked = inputs.map((input) => {
                        const host = input.closest('.ashby-application-form-field-entry, [class*="field-entry"], label, div') || input.parentElement;
                        const nearby = String((host && host.innerText) || '').toLowerCase();
                        const file = input.files && input.files[0] ? input.files[0].name : '';
                        const score = (nearby.includes('autofill') ? -5 : 0) + ((nearby.includes('resume') || (input.id || '').includes('resume')) ? 5 : 0);
                        return { file, score };
                      }).filter((item) => item.file);
                      ranked.sort((a, b) => b.score - a.score);
                      return ranked.length ? ranked[0].file : '';
                    }"""
                )
                or ""
            )
        except Exception:
            resume_name = ""
        if resume_name:
            fields.append({"label": "Resume", "value": resume_name})
        return fields

    def _apply_review_edits(self, page: Page) -> None:
        if not self._review_edits:
            return
        managed = {f["label"]: f for f in self._read_easy_apply_fields(page)
                   if f.get("managed_choice") or f.get("frame_key") or f.get("searchable")
                   or ((f.get("untitled") or f.get("kind") in {"radio", "checkbox"})
                       and self._review_edits.get(f["label"], f["value"]) != f["value"])}
        failed = set()
        for label, field in managed.items():
            if label not in self._review_edits:
                continue
            if self._fill_easy_apply_field_once(page, field, self._review_edits[label]):
                self._answers[label] = self._review_edits[label]
            else:
                failed.add(label)
        loc = page.locator("input, textarea, select")
        for i in range(loc.count()):
            el = loc.nth(i)
            try:
                typ = (el.get_attribute("type") or "").lower()
                if typ in {"hidden", "submit", "button", "file", "checkbox", "radio", "password"}:
                    continue
                label = self._question_label(el)
                if label in managed or label not in self._review_edits:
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
                if value and label not in failed and normalize_question(label) in stored and self.chat.temporary.get(label) != value
            }
        )
        self._review_edits = {}

    def _step_moved(self, page: Page, before: Any, seconds: float) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline and not self._stop_event.is_set():
            page.wait_for_timeout(500)
            if step_signature(page) != before:
                return True
        return False

    def _ask_rejected_answers(self, page: Page) -> bool:
        """Ask for the answers the site is refusing, instead of stopping at Next."""
        refused = [field for field in self._read_easy_apply_fields(page)
                   if field.get("label") and not field.get("review") and self._field_error_text(page, field)]
        if not refused:
            return False
        self._pause_for_questions(page, [str(field["label"]) for field in refused], refused)
        if not self._stop_event.is_set():
            self._fill_saved_answers(page, refused)
        return True

    def _wait_for_review(self, page: Page) -> None:
        advances = stalls = 0
        while not self._stop_event.is_set():
            self._review_approved = False
            advanced = False
            if final_control(page) is None:
                self._capture_live(page)
                if not self._resume_sent and self._advance_resume_gate(page):
                    if self._stop_event.is_set():
                        return
                    self._fill_profile(page)
                    self._complete_application_fields(page)
                    continue
                if self._unanswered_required_fields(page):
                    self._pause_for_unanswered_required(page)
                    if self._stop_event.is_set():
                        return
                if self._unanswered_required_fields(page):
                    self._recover_step(page)
                if self._unanswered_required_fields(page):
                    advanced, note = False, "Complete the required fields before continuing."
                elif advances >= 20:
                    advanced, note = False, "Repeated steps detected. Check the current page."
                else:
                    advanced, note = self._next_step(page, "Check the visible fields. Continue only if the required answers are complete.")
                if self._stop_event.is_set():
                    return
                if advanced:
                    advances += 1
                    stalls = 0
                else:
                    if self._rejected and self._unanswered_required_fields(page):
                        advances = 0
                        continue
                    if advances < 20 and stalls < 2:
                        # Next is the app's job. Give a slow site time, then try again.
                        stalls += 1
                        self._set(message="The site has not moved on yet. Trying again")
                        self._step_moved(page, step_signature(page), 3 * stalls)
                    elif not (advances < 20 and self._ask_rejected_answers(page)):
                        self._pause_for_manual(page, note, wizard=True)
                    if stalls >= 2:
                        advances = 0
            else:
                self._review_once(page)
                if self._review_approved or self._stop_event.is_set():
                    return
                if self._hold:
                    message, self._hold = self._hold, ""
                    self._pause_for_manual(page, message, assist=False)
            if self._stop_event.is_set():
                return
            self._wait_if_wall(page)
            # The last step can hold questions too. Ask them before the first review.
            if not self._stop_event.is_set() and (
                final_control(page) is None or (advanced and self._unanswered_easy_apply_fields(page))
            ):
                self._fill_profile(page)
                self._complete_application_fields(page)

    def _review_once(self, page: Page) -> None:
        if self._unanswered_required_fields(page):
            self._pause_for_unanswered_required(page)
            if self._stop_event.is_set():
                return
            if self._unanswered_required_fields(page):
                raise RuntimeError("Required application questions are still unanswered.")
        if final_control(page) is None:
            return
        no_resume = self._ensure_resume(page)
        job = get_job(self.state.job_id) or {}
        shot = DATA_DIR / "screenshots" / f"{self.state.job_id}_review.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self._headed:
                page.screenshot(path=str(shot), full_page=False)
            else:
                root = self._easy_apply_root(page)
                form = page.locator("form").first
                if root is not None:
                    root.screenshot(path=str(shot))
                elif form.count():
                    form.screenshot(path=str(shot))
                else:
                    page.screenshot(path=str(shot), full_page=True)
        except Exception:
            try:
                page.screenshot(path=str(shot), full_page=not self._headed)
            except Exception:
                pass
        review = {
            "company": job.get("company") or "",
            "role": job.get("role") or "",
            "resume": Path(self._resume_path).name,
            "fields": self._form_fields(page),
            "screenshot": str(shot) if shot.exists() else "",
        }
        self._reviewed = {str(f.get("label") or ""): str(f.get("value") or "") for f in review["fields"]}
        self._resume_event.clear()
        self._review_edits = {}
        self._sent_by_user = False
        self._text_before_submit = self._all_text(page).lower()
        self._set(
            status="review",
            message=self._wrong_job_note(page) + (no_resume + " " if no_resume else "") + self._send_is_off(page) + "Review this application. It will submit only after you approve it."
            + (" Left blank because the site did not accept your answer: " + ", ".join(self._unapplied) + "." if self._unapplied else ""),
            review=review,
            screenshot=str(shot) if shot.exists() else "",
            questions=[],
            wall=None,
        )
        log_apply_event(self.state.job_id, "review", "Waiting for approval before submit")
        self._reveal_review_answers(page)
        # With the cursor still in a box, a stray key after the window comes forward would change an answer.
        self._leave_boxes(page)
        self._capture_live(page)
        if self._headed:
            try:
                page.bring_to_front()
            except Exception:
                pass
        checked = time.time()
        while not self._resume_event.is_set() and not self._stop_event.is_set():
            self._drain_user_actions(page)
            self._idle_capture(page)
            if time.time() - checked > 2 and not self._resume_event.is_set():
                checked = time.time()
                try:
                    self._sent_by_user = final_control(page) is None and self._application_succeeded(page)
                except BrowserError:
                    continue  # The page is changing.
                if self._sent_by_user:
                    self._review_approved = True
                    return
            self._resume_event.wait(0.4)
        if self._stop_event.is_set():
            return
        if not self._review_approved:
            return
        self._apply_review_edits(page)
        self._capture_live(page)
        self._set(status="resuming", message="Applying the approved review", review={})

    def _submit(self, page: Page) -> None:
        if self._sent_by_user:
            # Submitted in the browser window by the user. Record it, never send it twice.
            self._sent_by_user = self._review_approved = False
            self._submit_attempted = True
            self._safe_log("sent_by_user", "Submitted in the browser window")
            return
        self._reviewed.update({k: v for k, v in self._review_edits.items() if v})
        if wrong := self._restore_answers(page):
            raise RuntimeError("Nothing was sent. The site did not accept: " + "; ".join(wrong[:5]))
        if self._unanswered_required_fields(page):
            raise RuntimeError("Required application questions are still unanswered.")
        if self._still_on_linkedin_job(page):
            raise RuntimeError("Refusing to submit from the LinkedIn job page")
        button = final_control(page)
        if button is None or not self._review_approved:
            raise RuntimeError("The final submission control or approval is missing.")
        self._review_approved = False
        self._submit_attempted = True
        self._text_before_submit = self._all_text(page).lower()
        button.click(timeout=5000)
        self._pace()

    def _confirmation(self, page: Page) -> str:
        page.wait_for_timeout(800)
        text, before = self._all_text(page), {line.strip().lower() for line in self._text_before_submit.splitlines()}
        new = "\n".join(line for line in text.splitlines() if line.strip() and line.strip().lower() not in before)
        return (new if SENT.search(new.lower()) else text)[:2000]

    def _all_text(self, page: Page) -> str:
        """The page together with forms shown inside it. Their thank-you message appears in the frame."""
        parts = [self._page_body(page)]
        for frame in page.frames:
            try:
                if (frame != page.main_frame and not frame.is_detached() and not re.search(r"captcha|turnstile|googleads|doubleclick|stripe\.com", frame.url, re.I)
                        and frame.frame_element().is_visible()):
                    parts.append(frame.locator("body").inner_text(timeout=1500))
            except Exception:
                continue
        return "\n".join(parts)

    def _application_succeeded(self, page: Page) -> bool:
        text = self._all_text(page).lower()
        if "needs corrections" in text or "missing entry for required field" in text:
            return False
        # Only words that appeared after pressing Submit count. Job descriptions say “thank you” too.
        before = {line.strip() for line in self._text_before_submit.splitlines()}
        new = "\n".join(line for line in text.splitlines() if line.strip() not in before)
        if SENT.search(new) or ("thank you" in new and final_control(page) is None):
            return True
        return bool(re.search(r"/post-apply(?:/|$)|/jobTasks/completed/application$", (page.url or "").split("?")[0]))

    def _wait_for_confirmation(self, page: Page) -> None:
        """Some sites show the result only after a delayed redirect."""
        for _ in range(12):
            page.wait_for_timeout(500)
            if self._stop_event.is_set() or self._application_succeeded(page) or self._page_problem(page):
                return

    def _ai_provider(self) -> str:
        return str(load_config().get("ai_provider") or "paste")

    def _private_values(self) -> dict[str, Any]:
        """Values the privacy guard looks for and removes from page text. It never sends them."""
        profile = load_apply_profile(self._resume_path)
        return {
            "profile": {
                key: profile.get(key)
                for key in (
                    "full_name",
                    "email",
                    "phone",
                    "linkedin_url",
                    "location",
                    "work_authorization",
                    "requires_sponsorship",
                    "salary_expectation",
                    "willing_to_relocate",
                    "relocation_preferences",
                    "years_of_experience",
                    "notice_period",
                    "website",
                    "address",
                    "city",
                    "state",
                    "postal",
                )
            },
            "saved_answers": {**load_answers(), **self._answers},
            "current_application_answers_override_older_profile_and_saved_answers": self._answers,
        }

    def _ask_model_for_page(self, page: Page, goal: str) -> dict[str, Any]:
        provider = self._ai_provider()
        if provider == "paste":
            return {}
        source = configured_model(provider) if provider in {"openai_api", "anthropic_api", "xai_api"} else provider
        self._set(decision=f"{source} · checking page")
        snapshot = self._page_snapshot(page)
        payload = {
            "task": "decide_apply_page",
            "skipped_fields_do_not_fill_or_ask": sorted(self._skipped),
            "goal": goal,
            "url": snapshot["url"],
            "page_map": snapshot["map"],
            "page_state": snapshot["states"],
            "controls": snapshot["controls"],
            "fields": snapshot["fields"],
            "field_details": snapshot.get("field_details") or [],
            **self._private_values(),
            "jd": clean_jd_text(self._jd),
        }
        prompt = APPLY_PAGE_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)
        try:
            raw = AIAdapter(provider).complete(prompt)
            data = extract_json_object(raw)
        except Exception as exc:
            code = re.search(r"API error (\d+)", str(exc))
            problem = code.group(0) if code else type(exc).__name__
            self._set(decision=f"{source} · {problem} · using local checks")
            self._safe_log("ai_page_error", self.state.decision)
            return {}
        if isinstance(data, dict):
            self._set(decision=f"{source} · {data.get('action', 'unknown')}" +
                      (" Next" if str(data.get("target", "")).lower() == "next" else ""))
            self._safe_log("ai_page", json.dumps(data)[:500])
            return data
        return {}

    def _known_value_for_label(self, label: str, field: dict[str, Any] | None = None) -> str:
        profile = load_apply_profile(self._resume_path)
        item = field or {"label": label}
        if self._question_caution(label):
            return ""
        known = self._known_easy_apply_answer(item, profile)
        if known:
            return known
        saved = str(self._answers.get(label) or "").strip() or remembered_answer(label)
        if saved:
            return saved
        for key, value in self._answers.items():
            if normalize_question(key) == normalize_question(label) and str(value).strip():
                return str(value).strip()
        return ""

    def _clear_field(self, page: Page, field: dict[str, Any]) -> None:
        root = self._field_scope(page, field)
        if root is None:
            return None
        label = str(field.get("label") or "")
        name = str(field.get("name") or "")
        # The caption may not be linked to its box, so use the box that was read.
        keyed = root.locator(questions.selector(field, "input, textarea")) if field.get("node_key") else None
        if keyed is not None and keyed.count() == 1:
            try:
                keyed.fill("")
                if keyed.input_value():
                    keyed.press("ControlOrMeta+a")
                    keyed.press("Backspace")
                keyed.blur()
                page.wait_for_timeout(200)
            except Exception:
                pass
            return
        loc = root.locator("input, textarea, select")
        for i in range(loc.count()):
            el = loc.nth(i)
            try:
                current_label = self._question_label(el)
            except Exception:
                continue
            if current_label == label or (name and (el.get_attribute("name") or "") == name):
                try:
                    el.fill("")
                except Exception:
                    pass
                return

    def _fill_saved_answers(self, page: Page, fields: list[dict[str, Any]] | None = None) -> None:
        profile = load_apply_profile(self._resume_path)
        rows = self._read_easy_apply_fields(page)
        live = {(field.get("frame_key"), normalize_question(str(field.get("label") or ""))): field for field in rows}
        keyed = {(field.get("frame_key"), field["node_key"]): field for field in rows if field.get("node_key")}
        for field in fields or rows:
            label = str(field.get("label") or "").strip()
            current = keyed.get((field.get("frame_key"), field.get("node_key"))) or live.get((field.get("frame_key"), normalize_question(label)), field)
            if current.get("review"):
                continue
            known = self._known_easy_apply_answer(current, profile)
            if not known:
                continue
            if str(current.get("kind") or "") == "date":
                known = format_date_value(known, str(current.get("format") or "YYYY-MM-DD")) or known
            if self._field_holds_intended_value(current, known):
                continue
            if known and (address_key(label) == "country" or not self._easy_apply_field_answered(current) or self._saved_answer_differs(current)):
                self._fill_easy_apply_field(page, current, known)

    def _verify_filled_fields(self, page: Page) -> None:
        if self._stop_event.is_set():
            return
        # Checked on this computer, so the AI never sees the values.
        self._set(status="filling", message="Checking each filled field")
        mismatches: list[dict[str, Any]] = []
        local_bad = self._locally_invalid_fields(page)
        for field in local_bad:
            label = str(field.get("label") or "")
            if self._is_skipped(label):
                continue
            known = self._known_value_for_label(label, field)
            if str(field.get("kind") or "") == "date":
                known = format_date_value(str(field.get("value") or known), str(field.get("format") or "YYYY-MM-DD")) or known
            if known and self._fill_easy_apply_field(page, field, known):
                continue
            if self._location_part_field(field) and str(field.get("value") or "").strip().lower() in {
                "united states",
                "united states of america",
                "usa",
                "us",
            }:
                self._clear_field(page, field)
                continue
            if field not in mismatches:
                mismatches.append(field)
        kept: list[dict[str, Any]] = []
        for field in mismatches:
            key = normalize_question(str(field.get("label") or ""))
            if self._verify_asked.get(key, 0) >= 2:
                continue
            self._verify_asked[key] = self._verify_asked.get(key, 0) + 1
            kept.append(field)
        mismatches = kept
        if mismatches and self._apply_running() and not self._stop_event.is_set():
            labels = [str(field.get("label") or "question") for field in mismatches]
            self._pause_for_questions(page, labels, mismatches)
            if not self._stop_event.is_set():
                self._fill_saved_answers(page, mismatches)

    def _locally_invalid_field(self, field: dict[str, Any]) -> bool:
        profile = load_apply_profile(self._resume_path)
        full_name = str(profile.get("full_name") or "").strip()
        label = str(field.get("label") or "").strip()
        value = str(field.get("value") or "").strip()
        hay = label.lower()
        if " " in full_name and value == full_name and ("first name" in hay or "last name" in hay):
            return True
        if self._location_part_field(field) and value.lower() in {
            "united states",
            "united states of america",
            "usa",
            "us",
        }:
            return True
        return bool(self._saved_answer_differs(field) or self._saved_choice_missing(field))

    def _locally_invalid_fields(self, page: Page) -> list[dict[str, Any]]:
        bad: list[dict[str, Any]] = []
        profile = load_apply_profile(self._resume_path)
        full_name = str(profile.get("full_name") or "").strip()
        first, last = ("", "")
        if full_name:
            from .easy_apply import split_person_name

            first, last = split_person_name(full_name)
        for field in self._read_easy_apply_fields(page):
            label = str(field.get("label") or "").strip()
            value = str(field.get("value") or "").strip()
            hay = label.lower()
            if "first name" in hay and last and value == full_name:
                bad.append(field)
            elif "last name" in hay and last and value == full_name:
                bad.append(field)
            elif self._location_part_field(field) and value.lower() in {
                "united states",
                "united states of america",
                "usa",
                "us",
            }:
                bad.append(field)
            elif str(field.get("kind") or "") == "date" and value:
                formatted = format_date_value(value, str(field.get("format") or "YYYY-MM-DD"))
                if formatted and formatted != value:
                    bad.append(field)
            elif self._saved_answer_differs(field) or self._saved_choice_missing(field):
                bad.append(field)
        return bad

    def _perform_page_decision(self, page: Page, decision: dict[str, Any]) -> bool:
        action = str(decision.get("action") or "").strip().lower()
        target = str(decision.get("target") or decision.get("click") or "").strip()
        blocked = (
            "submit",
            "send application",
            "finish",
            "confirm and apply",
            "complete application",
            "back to jobs",
            "back to job",
            "share job",
            "share",
        )
        if action == "click":
            if not target or any(word in target.lower() for word in blocked):
                return False
            if any(word in target.lower() for word in ("next", "continue", "review")) and self._unanswered_required_fields(page):
                return False
            if re.fullmatch(r"apply", target, re.I) and final_control(page) is not None:
                return False
            if not self._has_application_form(page) and rightjob.opens_another(target, self._chosen_role()):
                self._safe_log("other_job", "refused to open a different job")
                return False
            self._set(status="opening", message=f"AI chose to click {target}")
            return self._click_named_control(page, target)
        if action == "fill":
            self._fill_profile(page)
            self._fill_saved_answers(page)
            if self._completing_fields:
                return True
            if self._easy_apply_open(page):
                self._complete_easy_apply_step(page)
            else:
                self._complete_application_fields(page)
            return True
        if action == "upload":
            self._upload_resume(page, self._resume_path)
            return True
        if action == "verify":
            self._verify_filled_fields(page)
            return True
        if action == "ask_user":
            label = str(decision.get("target") or decision.get("field") or "").strip()
            if self._is_skipped(label):
                return False
            live = self._read_easy_apply_fields(page)
            chosen = questions.named_question(live, label)
            if len(chosen) == 1:
                field = chosen[0]
                if self._easy_apply_field_answered(field) and not self._field_rejected(page, field):
                    return True
                known = self._known_easy_apply_answer(field, load_apply_profile(self._resume_path))
                if known and self._fill_easy_apply_field_once(page, field, known):
                    return True
            pending = chosen or self._unanswered_easy_apply_fields(page)
            if not pending:
                return False
            labels = [str(field.get("label") or "question") for field in pending]
            self._pause_for_questions(page, labels, pending)
            if not self._stop_event.is_set():
                self._fill_saved_answers(page, pending)
                self._verify_filled_fields(page)
            return not self._stop_event.is_set()
        if action == "wait":
            page.wait_for_timeout(500)
            return True
        if action in {"review", "stop"}:
            return True
        return False

    def _nothing_to_ask(self, page: Page, filling: bool) -> bool:
        """The form is open and in order, so the next move is already known. Asking the AI would only cost seconds."""
        try:
            easy = self._easy_apply_open(page)
            if not easy and not self._has_application_form(page):
                return False
            if easy:
                # LinkedIn keeps “This field is required” on screen until Next is pressed again. Filling comes first.
                return filling or not self._unanswered_required_fields(page)
            if TROUBLE.search(self._all_text(page)):
                return False
            if filling:  # The fields are about to be filled from the saved answers.
                return bool(self._read_easy_apply_fields(page))
            return not self._unanswered_required_fields(page)
        except BrowserError:
            return False

    def _consult_page(self, page: Page, goal: str, filling: bool = False) -> dict[str, Any]:
        """Ask the AI about this page. "filling" means the app fills the page right after this."""
        if self._stop_event.is_set() or self._consulting:
            return {}
        self._wait_if_wall(page)
        self._clear_popup(page)
        if self._stop_event.is_set() or self._nothing_to_ask(page, filling):
            return {}
        self._consulting = True
        try:
            decision = self._ask_model_for_page(page, goal)
            if not decision:
                return {}
            action = str(decision.get("action") or "").strip().lower()
            # Only the outer wizard loop owns navigation. A model callback
            # during filling or verification must never skip a step.
            if action in {"review", "stop"} or final_control(page) is not None:
                return decision
            if action == "click" and (self._completing_fields or self._easy_apply_open(page)
                                      or self._has_application_form(page)):
                return decision
            self._perform_page_decision(page, decision)
            self._capture_live(page)
            return decision
        finally:
            self._consulting = False

    def _map_buttons(self, page: Page) -> list[dict[str, Any]]:
        """Buttons for the page map. No ids, because these decisions name a button by its caption."""
        return [{**item, "id": ""} for item in Assistant(self).buttons(page, None)]

    def _page_snapshot(self, page: Page) -> dict[str, Any]:
        labels: list[str] = []
        fields: list[str] = []
        try:
            labels = page.evaluate(
                """() => {
                  const text = (el) => (el.innerText || el.getAttribute('aria-label') || el.value || '').replace(/\\s+/g, ' ').trim();
                  return [...document.querySelectorAll('a, button, [role="button"], [role="tab"]')]
                    .filter((el) => !el.matches('[role=combobox],[aria-haspopup=listbox]') && el.getClientRects().length && text(el))
                    .map((el) => text(el).slice(0, 80))
                    .slice(0, 30);
                }"""
            ) or []
        except Exception:
            labels = []
        try:
            fields = page.evaluate(
                """() => [...document.querySelectorAll('input, textarea, select')]
                  .filter((el) => el.getClientRects().length && el.type !== 'hidden')
                  .map((el) => (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || el.id || el.type || '').trim())
                  .filter(Boolean)
                  .slice(0, 30)"""
            ) or []
        except Exception:
            fields = []
        details = []
        for field in self._read_easy_apply_fields(page):
            label = str(field.get("label") or "").strip()
            if not label:
                continue
            details.append(
                {
                    "label": label,
                    "kind": field.get("kind") or "text",
                    "input_type": field.get("input_type") or "",
                    "format": field.get("format") or "",
                    "value": field.get("value") or "",
                    "options": field.get("options") or [],
                    "required": bool(field.get("required")),
                    "placeholder": field.get("placeholder") or "",
                    "app_has_answer": bool(self._known_value_for_label(label, field)),
                }
            )
        if controls_for_next := controls(page, NEXT):
            if len(controls_for_next) == 1 and controls_for_next[0].is_enabled() and "Next" not in labels:
                labels.append("Next")
        return {
            "url": page.url or "",
            "map": pagemap.build(page, self._read_easy_apply_fields(page), self._map_buttons(page)),
            "states": pagemap.states(self._page_body(page)),
            "controls": labels,
            "fields": fields,
            "field_details": details,
        }

    def _ask_model_for_action(self, page: Page, goal: str) -> dict[str, Any]:
        provider = self._ai_provider()
        if provider == "paste":
            return {}
        snapshot = self._page_snapshot(page)
        payload = {
            "task": "decide_apply_action",
            "goal": goal,
            "job_title": self._chosen_role(),
            "url": snapshot["url"],
            "page_map": snapshot["map"],
            "page_state": snapshot["states"],
            "controls": snapshot["controls"],
            "fields": snapshot["fields"],
            "field_details": snapshot["field_details"],
            **self._private_values(),
        }
        prompt = APPLY_ACTION_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)
        try:
            raw = AIAdapter(provider).complete(prompt)
            data = extract_json_object(raw)
        except (PasteRequired, AIError, ValueError, Exception):
            return {}
        if isinstance(data, dict):
            log_apply_event(self.state.job_id, "ai_action", json.dumps(data)[:500])
            return data
        return {}

    def _perform_model_action(self, page: Page, decision: dict[str, Any]) -> bool:
        action = str(decision.get("action") or "").strip().lower()
        target = str(decision.get("target") or "").strip()
        blocked = ("submit", "back to jobs", "back to job", "share job", "share")
        if action == "click":
            if not target or any(word in target.lower() for word in blocked):
                return False
            if not self._has_application_form(page) and rightjob.opens_another(target, self._chosen_role()):
                self._safe_log("other_job", "refused to open a different job")
                return False
            self._set(status="opening", message=f"AI chose to click {target}")
            return self._click_named_control(page, target)
        if action == "wait":
            page.wait_for_timeout(500)
            return True
        return False

    def _follow_model_actions(self, page: Page, goal: str) -> Page:
        for _ in range(4):
            self._wait_if_wall(page)
            if self._stop_event.is_set() or self._has_application_form(page) or self._easy_apply_open(page):
                return page
            decision = self._ask_model_for_action(page, goal)
            if not decision:
                return page
            if str(decision.get("action") or "").lower() in {"stop", "ask_user"}:
                self._wait_if_wall(page)
                return page
            before = page.url or ""
            if not self._perform_model_action(page, decision):
                return page
            page.wait_for_timeout(600)
            if (page.url or "") != before:
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:
                    pass
            self._capture_live(page)
        return page

    def _page_problem(self, page: Page) -> str:
        text = self._page_body(page)
        lowered = text.lower()
        if "needs corrections" in lowered or "missing entry for required field" in lowered:
            return text[:1500]
        # LinkedIn's “Did you finish applying?” only says the job was opened before. It is not an error.
        return ""

    def _ask_model_for_error(self, page: Page, problem: str) -> dict[str, Any]:
        provider = self._ai_provider()
        if provider == "paste":
            return {}
        snapshot = self._page_snapshot(page)
        payload = {
            "task": "decide_apply_error",
            "page_map": snapshot["map"],
            "page_state": snapshot["states"],
            "url": snapshot["url"],
            "controls": snapshot["controls"],
            "field_details": snapshot["field_details"],
            **self._private_values(),
        }
        prompt = APPLY_ERROR_PROMPT + "\n\nINPUT:\n" + json.dumps(payload)
        try:
            raw = AIAdapter(provider).complete(prompt)
            data = extract_json_object(raw)
        except (PasteRequired, AIError, ValueError, Exception):
            return {}
        return data if isinstance(data, dict) else {}

    def _safe_fix_value(self, field: str, proposed: str) -> str:
        profile = load_apply_profile(self._resume_path)
        label = (field or "").lower()
        known = ""
        if "location" in label or "city" in label or "address" in label or "state" in label or "postal" in label:
            known = profile_value_for_field(label, profile)
        elif "email" in label:
            known = str(profile.get("email") or "")
        elif "phone" in label:
            known = str(profile.get("phone") or "")
        elif "linkedin" in label:
            known = str(profile.get("linkedin_url") or "")
        elif "first" in label or "last" in label or "name" in label:
            known = profile_value_for_field(label, profile)
        proposed = str(proposed or "").strip()
        if known and (not proposed or proposed.lower() == known.lower()):
            return known
        return ""

    def _click_named_control(self, page: Page, label: str) -> bool:
        wanted = str(label or "").strip()
        if not wanted or re.search(r"submit|send application|finish|confirm and apply|complete application", wanted, re.I):
            return False
        if final_control(page) is not None or self._visible_wall(page):
            return False
        if re.search(r"\bapply\b", wanted, re.I) and self._has_application_form(page):
            return False
        if NEXT.fullmatch(wanted):
            if self._unanswered_required_fields(page) or self._visible_wall(page) or self._address_blocker(page):
                return False
            return click_next(page)[0]
        loc = page.get_by_text(re.compile(rf"^\s*{re.escape(wanted)}\s*$", re.I))
        try:
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible():
                    before, start, dialogs = self._open_pages(page), page.url or "", page.locator(DIALOG).count()
                    href = item.evaluate("e => e.closest('a')?.getAttribute('href') || ''")
                    self._click_without_finder(page, item)
                    self._pace()
                    self._follow_dead_link(page, href, start, before, dialogs)
                    return True
        except Exception:
            return False
        return False

    def _handle_apply_problem(self, page: Page, problem: str) -> bool:
        self._set(status="filling", message="The application page returned an error. Asking the AI what to do.")
        decision = self._ask_model_for_error(page, problem)
        action = str(decision.get("decision") or "").strip().lower()
        log_apply_event(self.state.job_id, "ai_decision", json.dumps(decision)[:500])
        if action == "fix_field":
            field = str(decision.get("field") or "")
            value = self._safe_fix_value(field, str(decision.get("value") or ""))
            if not value:
                return False
            matches = [item for item in self._read_easy_apply_fields(page)
                       if normalize_question(item.get("label", "")) == normalize_question(field)]
            if len(matches) != 1 or self._is_skipped(field) or matches[0].get("review"):
                return False
            return self._fill_easy_apply_field(page, matches[0], value)
        if action == "click":
            target = str(decision.get("click") or "")
            return bool(NEXT.fullmatch(target)) and self._click_named_control(page, target)
        if action == "ask_user":
            field = str(decision.get("field") or "question")
            self._pause_for_questions(page, [field], [{"label": field, "required": True}])
            return not self._stop_event.is_set()
        return False

    @staticmethod
    def _is_visible(loc: Any) -> bool:
        try:
            return bool(loc.count() and loc.first.is_visible())
        except Exception:
            return False

    def _repair_workday_contact(self, page, *, requested=False):
        profile = load_apply_profile(self._resume_path)
        expected = {}
        phone = page.locator('input[name="phoneNumber"]')
        extension = page.locator('input[name="extension"]')
        if phone.count() == extension.count() == 1 and not self._is_skipped("Phone Extension"):
            digits = re.sub(r"\D", "", phone.input_value())
            if len(digits) >= 10 and digits == extension.input_value().strip():
                extension.fill("")
                extension.blur()
        # A country change can destroy and recreate the rest of the address.
        for country_pass in (True, False):
            fields = self._read_easy_apply_fields(page)
            for field in fields:
                label = field["label"]
                key = address_key(label)
                if (key == "country") != country_pass or self._is_skipped(label):
                    continue
                if not key and label.casefold() not in {
                    "first name", "last name", "given name", "family name",
                    "phone number", "email", "email address", "phone device type",
                }:
                    continue
                if sum(f["label"] == label for f in fields) != 1:
                    continue
                value = self._known_easy_apply_answer(field, profile)
                if not value:
                    continue
                expected[label] = value
                if not self._field_holds_intended_value(field, value):
                    self._fill_easy_apply_field_once(page, field, value)
                    if country_pass:
                        page.wait_for_timeout(400)
                        self._wd_options.clear()
        live = {f["label"]: f for f in self._read_easy_apply_fields(page)}
        failed = [label for label, value in expected.items()
                  if label not in live or not self._field_holds_intended_value(live[label], value)]
        if failed:
            return "Check these Workday fields. I couldn't verify " + ", ".join(failed)
        if requested and not expected:
            return "I couldn't match contact fields to saved answers on this page."
        return ""

    def _repair_workday_page(self, page, *, requested=False):
        if workday.step_title(page).casefold() == "my information":
            return self._repair_workday_contact(page, requested=requested)
        reason = employment.reconcile(page, self._employment_history())
        if not reason:
            employment.fill_school(page, self._schools())
        return reason

    def _employment_history(self):
        try:
            return employment.jobs_from_resume(parse_resume(self._resume_path).full_text)
        except Exception:
            return []

    def _schools(self):
        try:
            return employment.schools_from_resume(parse_resume(self._resume_path).full_text)
        except Exception:
            return []

    def _workday_start_open(self, page: Page) -> bool:
        return self._is_visible(page.locator(workday.AUTOFILL_WITH_RESUME)) or self._is_visible(page.locator(workday.APPLY_MANUALLY))

    def _workday_start_choice(self, page: Page) -> None:
        autofill = page.locator(workday.AUTOFILL_WITH_RESUME)
        manual = page.locator(workday.APPLY_MANUALLY)
        if not self._is_visible(autofill) and not self._is_visible(manual):
            return
        # Avoid Workday splitting consulting assignments into separate employers.
        if self._is_visible(manual) and self._employment_history():
            manual.first.click(timeout=4000)
            return
        if self._is_visible(autofill):
            try:
                autofill.first.click(timeout=4000)
                page.wait_for_timeout(400)
                file_input = page.locator("input[type=file]").first
                file_input.set_input_files(self._resume_path)
                page.locator("[data-automation-id='file-upload-successful']").first.wait_for(timeout=15000)
                nxt = page.locator(workday.NEXT_BUTTON)
                if self._is_visible(nxt):
                    label = ""
                    try:
                        label = (nxt.first.inner_text() or "").strip()
                    except Exception:
                        label = ""
                    if "submit" not in label.lower():
                        nxt.first.click(timeout=4000)
                return
            except Exception:
                pass
        if self._is_visible(manual):
            try:
                manual.first.click(timeout=4000)
            except Exception:
                pass

    def _open_workday_application(self, page: Page) -> Page:
        apply_btn, pressed = page.locator(workday.APPLY_BUTTON), False
        for _ in range(30):
            # Workday draws its Apply button late, so look for it again each time.
            if not pressed and not self._workday_start_open(page) and self._is_visible(apply_btn):
                try:
                    apply_btn.first.click(timeout=5000)
                    pressed = True
                except Exception:
                    pass
            if (
                workday.has_form(page)
                or self._is_visible(page.locator(workday.AUTOFILL_WITH_RESUME))
                or self._is_visible(page.locator(workday.APPLY_MANUALLY))
                or page.locator("input[type='password']:visible").count()
            ):
                break
            page.wait_for_timeout(300)
        self._wait_if_wall(page)
        self._workday_start_choice(page)
        return page

    @staticmethod
    def _next_disabled(page: Page, unknown: bool = False) -> bool:
        """One visible Next that cannot be clicked. Returns unknown when there is no single Next."""
        try:
            buttons = controls(page, NEXT)
            return not buttons[0].is_enabled() if len(buttons) == 1 else unknown
        except Exception:
            return unknown

    def _moved_on(self, page: Page, before: Any) -> bool:
        """The step changed while paused, and the user is not typing in it."""
        try:
            typing = page.evaluate("() => !!document.activeElement?.matches('input:not([type=button]):not([type=submit]),textarea,select')")
            return (not typing and not self._visible_wall(page) and step_signature(page) != before
                    and bool(final_control(page) is not None or controls(page, NEXT)))
        except Exception:
            return False

    def _assist_when_stuck(self, page: Page, problem: str) -> bool:
        """Let the AI work the page before asking the user. True when it changed something worth another try."""
        if (not self._ai_provider().endswith("_api") or self._assisting or self._hold or self._stop_event.is_set()
                or len(self._assisted) >= 12 or page.is_closed() or is_linkedin_url(page.url or "")):
            return False
        before = step_signature(page)
        key = hashlib.sha256(f"{before}|{problem}".encode()).hexdigest()
        if key in self._assisted or self._visible_wall(page):
            return False
        self._assisted.add(key)
        self._assisting = True
        self._set(status="filling", wall=None, message="This step is unusual. The assistant is working on it")
        if self._awaiting_form:
            goal, met = "Open the application form for this job. The form shows fields such as name and email.", (
                lambda current: self._open_form_page(current) is not None)
        else:
            goal, met = "Move this application on to its next step without submitting it.", (lambda current: self._moved_on(current, before))
        place, topic = lessons.system(page), "open" if self._awaiting_form else "next"
        try:
            result = Assistant(self).run(page, f"{goal} The automation stopped here: {problem[:300]}", met=met, topic=topic)
        except BrowserError as exc:
            self._safe_log("assistant_error", type(exc).__name__)
            return False
        finally:
            self._assisting = False
        self.learn_steps(place, topic, result)
        self._safe_log("assistant_result", json.dumps({key: result[key] for key in ("changed", "done", "did", "ask")})[:400])
        return result["done"] or result["changed"]

    def learn_steps(self, place: str, topic: str, result: dict[str, Any]) -> None:
        """Keep which buttons got past a step, and which did nothing."""
        if not result["done"]:
            return
        pressed = list(dict.fromkeys(result.get("pressed") or []))
        for caption in pressed if len(pressed) <= 3 else []:
            self.lessons.step(place, topic, caption, True)
        for caption in list(dict.fromkeys(result.get("useless") or []))[:3]:
            if caption not in pressed:
                self.lessons.step(place, topic, caption, False)

    def _last_press(self, page: Page, fresh: bool = False) -> str:
        """The caption of the button the user last pressed on the site while the app waited."""
        try:
            return str(page.evaluate("""(fresh) => {
                if (fresh) window.studioPressed = '';
                if (!window.studioWatching) {
                    window.studioWatching = true;
                    addEventListener('click', (event) => {
                        const e = event.isTrusted && event.target.closest?.('button,a[href],[role=button],summary,input[type=button]');
                        if (e && !e.closest('[role=listbox],[role=radiogroup]')) window.studioPressed = (e.innerText || e.value || e.ariaLabel || '').replace(/\\s+/g, ' ').trim().slice(0, 60);
                    }, true);
                }
                return window.studioPressed || '';
            }""", fresh) or "")
        except Exception:
            return ""

    def _pause_for_manual(self, page: Page, message: str, *, wizard: bool = False, assist: bool = True) -> None:
        if assist and self._assist_when_stuck(page, message):
            return
        if self._stop_event.is_set():
            return
        self._resume_event.clear()
        self._safe_log("stuck", message[:200])
        self._set(status="paused", wall="wizard" if wizard else "manual", message=message)
        before = step_signature(page) if wizard else None
        waiting = wizard and self._next_disabled(page)
        checked = time.time()
        place, topic, pressed = lessons.system(page), "open" if self._awaiting_form else "next", ""
        self._last_press(page, fresh=True)
        try:
            start = step_signature(page)
        except BrowserError:
            start = None
        while not self._resume_event.is_set() and not self._stop_event.is_set():
            self._drain_user_actions(page)
            self._idle_capture(page)
            pressed = self._last_press(page) or pressed
            if self._hold:
                # The user went back a step. Wait for them instead of moving forward again.
                self._set(wall="manual", message=self._hold)
                self._hold, wizard = "", False
            if wizard and time.time() - checked > 2 and not self._resume_event.is_set():
                checked = time.time()
                if self._moved_on(page, before) or (waiting and not self._next_disabled(page, True)):
                    break
            self._resume_event.wait(0.4)
        self._resume_event.clear()
        try:
            if pressed and start is not None and not self._stop_event.is_set() and step_signature(page) != start:
                self.lessons.step(place, topic, pressed, True)
        except BrowserError:
            pass
        if not self._stop_event.is_set():
            self._set(status="filling", wall=None, message="Continuing the application")

    def _run_workday(self, page: Page) -> None:
        stuck = 0
        for _ in range(24):
            if self._stop_event.is_set():
                return
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            self._workday_start_choice(page)
            workday.wait_ready(page)
            if workday.is_review_step(page):
                return
            try:
                has_file = page.locator("input[type=file]").count() > 0
                uploaded = page.locator("[data-automation-id='file-upload-successful']")
                already = uploaded.count() > 0 and uploaded.first.is_visible()
            except Exception:
                has_file = False
                already = False
            if has_file and not already:
                self._upload_resume(page, self._resume_path)
            reason = self._repair_workday_page(page)
            if reason:
                self._pause_for_manual(page, reason)
                if self._stop_event.is_set():
                    return
            if workday.step_title(page).casefold() != "my information":
                self._fill_profile(page)
            self._complete_application_fields(page)
            self._pause_for_unanswered_required(page)
            if self._stop_event.is_set():
                return
            if workday.is_review_step(page):
                return
            before = workday.step_title(page)
            clicked = workday.click_next(page)
            if not clicked:
                if workday.is_review_step(page):
                    return
                self._recover_step(page)
                advanced, note = self._next_step(page, "Continue this Workday step.")
                if not advanced:
                    self._pause_for_manual(page, note)
                continue
            deadline = time.time() + 6
            while time.time() < deadline:
                if workday.errors(page) or workday.step_title(page) != before:
                    break
                page.wait_for_timeout(200)
            errs = workday.errors(page)
            if errs:
                self._repair_fields_with_errors(page)
                errs = workday.errors(page)
            title_changed = workday.step_title(page) != before
            if errs or not title_changed:
                stuck += 1
            else:
                stuck = 0
            if stuck == 1:
                self._recover_step(page)
            if stuck >= 3:
                self._pause_for_manual(page, "; ".join(errs) or "Workday did not advance to the next step.")
                stuck = 0
        if not workday.is_review_step(page):
            raise RuntimeError("Workday had more steps than expected.")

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
            self._earlier_tabs = [tab for tab in page.context.pages if tab is not page]
            log_apply_event(job_id, "launch", self._apply_url)
            log_apply_event(job_id, "help_counted", "")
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
            # A LinkedIn job with a visible Apply button needs no AI. Letting it click too would open the popup twice.
            # A page that only asks for the resume is handled by the upload step below.
            if not (is_linkedin_url(page.url or "") and (self._visible_apply_button(page) is not None or self._closed_job(page))) and not self._resume_gate(page):
                self._consult_page(page, "Open the application form for this job. Do not leave this job posting. Do not submit an application.")
            # LinkedIn offsite Apply opens Share your profile. Click Continue and
            # follow the company posting instead of treating the job page as the form.
            page = self._open_application(page)
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            resume_wizard = self._resume_start(page)
            if resume_wizard:
                self._advance_resume_start(page)
            else:
                resume_wizard = self._advance_resume_gate(page) or bool(self._resume_sent)
            if self._stop_event.is_set():
                return
            self._clear_popup(page)
            # With the form open, the resume goes first. The AI must not start typing before it.
            if resume_wizard or workday.is_workday_page(page) or self._easy_apply_open(page) or not self._has_application_form(page):
                self._consult_page(page, "The application page responded. Decide the next Apply step. Do not submit.", filling=True)
            if self._stop_event.is_set():
                return
            if page.locator("input[type='password']:visible").count():
                raise RuntimeError("Sign-in is still required before the application form can be filled.")
            if (
                not resume_wizard and not self._has_application_form(page)
                and not self._easy_apply_open(page)
            ):
                page = self._await_form(page)
                self._wait_if_wall(page)
                if self._stop_event.is_set():
                    return
                if not self._has_application_form(page) and not self._question_step(page):
                    raise RuntimeError("The application form did not open.")
                self._upload_resume(page, self._resume_path)
            if workday.is_workday_page(page) and not self._easy_apply_open(page):
                self._set(status="filling", message="Filling the Workday application")
                self._run_workday(page)
            elif self._easy_apply_open(page):
                self._set(status="filling", message="Reading the Easy Apply page")
                self._run_easy_apply(page)
            else:
                # Upload first: many sites fill the form from the resume and would overwrite earlier typing.
                if not resume_wizard:
                    self._set(status="uploading", message="Uploading tailored resume")
                    self._upload_resume(page, self._resume_path)
                self._set(status="filling", message="Checking profile fields in the visible browser")
                self._fill_profile(page)
                self._capture_live(page)
                self._set(status="filling", message="Checking application questions")
                self._complete_application_fields(page)
            self._verify_filled_fields(page)
            self._consult_page(page, "The filled application page responded. Verify the fields and decide the next step. Do not submit.")
            self._capture_live(page)
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            if self._still_on_linkedin_job(page):
                raise RuntimeError(
                    "Still on the LinkedIn job page. Apply with AI needs to click Continue and open the company posting."
                )
            self._pause_for_unanswered_required(page)
            if self._stop_event.is_set():
                return
            self._wait_for_review(page)
            if self._stop_event.is_set():
                return
            self._wait_if_wall(page)
            if self._stop_event.is_set():
                return
            if self._unanswered_required_fields(page):
                self._pause_for_unanswered_required(page)
                if self._stop_event.is_set():
                    return
                self._wait_for_review(page)
                if self._stop_event.is_set():
                    return
            if self._unanswered_required_fields(page):
                raise RuntimeError("Required application questions are still unanswered.")
            self._set(status="submitting", message="Submitting application in the visible browser")
            seen = len(questions.ALL_NEEDED.findall(self._page_body(page)))
            self._submit(page)
            self._wait_for_confirmation(page)
            while not self._application_succeeded(page) and self._note_blank_rejection(page, seen):
                # Nothing was sent. Ask for the blank questions, then review and approve again.
                self._wait_for_review(page)
                if self._stop_event.is_set():
                    return
                self._rejected.clear()
                self._set(status="submitting", message="Submitting application in the visible browser")
                self._submit(page)
                self._wait_for_confirmation(page)
            if not self._application_succeeded(page):
                problem = self._page_problem(page) or self._confirmation(page) or "The application was not confirmed."
                log_apply_event(job_id, "form_error", problem[:500])
                named = [f for f in self._read_easy_apply_fields(page) if self._refusal(page, f)]
                wrong = self._restore_answers(page) if named else []
                if wrong:
                    raise RuntimeError("Nothing was sent. The site did not accept: " + "; ".join(wrong[:5]))
                if named or self._handle_apply_problem(page, problem):
                    self._wait_for_review(page)
                    if self._stop_event.is_set():
                        return
                    self._set(status="submitting", message="Submitting application in the visible browser")
                    self._submit(page)
                    self._wait_for_confirmation(page)
                if not self._application_succeeded(page):
                    problem = self._page_problem(page) or "The application form still shows an error."
                    raise RuntimeError(problem[:500])
            confirmation = self._confirmation(page)
            shot = DATA_DIR / "screenshots" / f"{job_id}_confirmation.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot), full_page=not self._headed)
            self._capture_live(page)
            increment_daily_apply()
            log_apply_event(job_id, "submitted", confirmation[:500])
            try:
                self._save_apply_links(page.url or "")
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
            page = self._page
            problem = str(exc)
            if page is not None and not problem.startswith("Nothing was sent.") and not (self._submit_attempted and self._still_on_linkedin_job(page)):
                try:
                    problem = self._page_problem(page) or problem
                    if not self._visible_wall(page):
                        self._handle_apply_problem(page, problem)
                    problem = self._page_problem(page) or problem
                except Exception:
                    problem = str(exc)
            if problem != str(exc):
                log_apply_event(job_id, "cause", f"{type(exc).__name__}: {exc}"[:500])
            log_apply_event(job_id, "error", problem[:500])
            self._set(status="error", message=problem[:500])
        finally:
            # Keep our own browser open after submit so the confirmation stays visible. The shared
            # LinkedIn window stays open by itself, and waiting here would block fetching jobs.
            if self._shared_linkedin and self._context:
                try:
                    self._limit_waits(self._context, 30000)
                except Exception:
                    pass
            if self.state.status == "applied" and self._owns_browser:
                while not self._stop_event.is_set():
                    if self._page:
                        self._drain_user_actions(self._page)
                        self._idle_capture(self._page)
                    self._stop_event.wait(0.4)
                self._cleanup()
            elif self._stop_event.is_set() or self.state.status in {"applied", "error", "stopped"}:
                self._cleanup()


ENGINE = ApplyEngine()
