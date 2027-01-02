"""What the bot learned from earlier applications, kept on this computer.

A lesson says how to work a kind of box, which box a site refused although it looked filled, which
button got past a step, or that the user corrected a saved answer. It never holds an answer. A lesson that stops working is dropped.

`shared_lessons.json` comes with the app, so a new user starts with what already worked. It only says which way
worked for a kind of box on a form system that many employers share. No question, employer, date or count is in it.
What this computer learned always comes first. `python -m backend.share_lessons` adds its lessons to the shared file.
"""
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from ..paths import DATA_DIR
from .answers import normalize_question

SYSTEMS = {
    "greenhouse": "Greenhouse", "lever.co": "Lever", "ashbyhq": "Ashby", "myworkday": "Workday", "workday": "Workday", "paylocity": "Paylocity",
    "icims": "iCIMS", "smartrecruiters": "SmartRecruiters", "jobvite": "Jobvite", "workable": "Workable", "bamboohr": "BambooHR", "taleo": "Taleo",
    "successfactors": "SuccessFactors", "oraclecloud": "Oracle", "ultipro": "UKG", "ukg": "UKG", "adp.com": "ADP", "breezy": "Breezy", "recruitee": "Recruitee",
    "applytojob": "JazzHR", "paycom": "Paycom", "rippling": "Rippling", "dayforce": "Dayforce", "linkedin": "LinkedIn",
}
METHODS = {
    "open": "open the menu and click the option", "type": "type the option, then click it", "arrows": "use the arrow keys",
    "keys": "type it one key at a time",
}
LIMIT = 300
SHARED = Path(__file__).with_name("shared_lessons.json")
_LOCK = threading.RLock()


def system(page) -> str:
    """The form system behind the page, which many employers share. Otherwise the site itself."""
    try:
        urls = [page.url, *(frame.url for frame in page.frames if frame != page.main_frame)]
    except Exception:
        return ""
    hosts = [(urlsplit(url).hostname or "").lower() for url in urls]
    for host in hosts:
        for mark, name in SYSTEMS.items():
            if mark in host:
                return name
    return ".".join(hosts[0].split(".")[-2:]) if hosts else ""


def shape(field) -> str:
    """How a box is built, whatever it asks."""
    marks = [name for name in ("searchable", "managed_choice", "unlinked", "untitled") if field.get(name)]
    return "|".join([str(field.get("kind") or "text"), str(field.get("role") or ""), *marks])


def caption_is_safe(text) -> bool:
    """Only plain button captions are kept. None that hold a name, a number or a detail of the user."""
    from ..ai.privacy import build_vault
    from .assistant import FORBIDDEN
    from .steps import FINAL, NEXT

    text = str(text or "").strip()
    if not 2 <= len(text) <= 50 or re.search(r"\d{3}|@|https?:", text) or FORBIDDEN.search(text) or FINAL.fullmatch(text) or NEXT.fullmatch(text):
        return False
    try:
        return build_vault().hide(text) == text
    except Exception:
        return False


_SHAPE = re.compile(r"(?:text|textarea|select)\|(?:combobox|textbox|spinbutton|listbox|button)?(?:\|(?:searchable|managed_choice|unlinked|untitled))*")


def shared(path=None) -> list[dict]:
    """The lessons that come with the app. Anything else in the file is ignored."""
    try:
        rows = json.loads((path or SHARED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    known = set(SYSTEMS.values())
    return [{"system": row["system"], "shape": row["shape"], "method": row["method"]} for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and row.get("system") in known and row.get("method") in METHODS and _SHAPE.fullmatch(str(row.get("shape") or ""))]


def shareable(rows, before=()) -> list[dict]:
    """What may leave this computer: the form system, how the box is built and the way that worked. Built from a fixed list, never copied."""
    known, score = set(SYSTEMS.values()), {}
    for row in rows:
        built = str(row.get("shape") or "")
        if row.get("kind") == "box" and row.get("system") in known and row.get("method") in METHODS and _SHAPE.fullmatch(built):
            key = (row["system"], built, row["method"])
            score[key] = score.get(key, 0) + row.get("worked", 0) - row.get("failed", 0)
    best = {(row["system"], row["shape"]): (0, row["method"]) for row in before}
    for (place, built, method), net in sorted(score.items()):
        if net > best.get((place, built), (0, ""))[0]:
            best[place, built] = (net, method)
    return [{"system": place, "shape": built, "method": method} for (place, built), (_, method) in sorted(best.items())]


class Lessons:
    def __init__(self, path=None):
        self.path = path or DATA_DIR / "lessons.json"

    # ---- storage ----------------------------------------------------------
    def all(self) -> list[dict]:
        with _LOCK:
            try:
                rows = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
        return [row for row in rows if isinstance(row, dict) and row.get("id")] if isinstance(rows, list) else []

    def _save(self, rows) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows[-LIMIT:], indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass  # Learning is a help. It must never stop an application.

    def _note(self, worked: bool, **about) -> None:
        key = hashlib.sha256(json.dumps(about, sort_keys=True).encode()).hexdigest()[:16]
        with _LOCK:
            rows = self.all()
            row = next((item for item in rows if item["id"] == key), None) or {"id": key, **about, "worked": 0, "failed": 0, "misses": 0}
            row["worked" if worked else "failed"] += 1
            row["misses"] = 0 if worked else row["misses"] + 1
            row["at"] = time.strftime("%Y-%m-%d")
            rows = [item for item in rows if item["id"] != key]
            # Once helpful, twice in a row not: the site changed, so forget it.
            if not (row["worked"] and row["misses"] >= 2):
                rows.append(row)
            self._save(rows)

    def forget(self, key: str) -> bool:
        with _LOCK:
            rows = self.all()
            kept = [row for row in rows if row["id"] != key]
            if len(kept) != len(rows):
                self._save(kept)
            return len(kept) != len(rows)

    def forget_all(self) -> int:
        with _LOCK:
            count = len(self.all())
            self._save([])
            return count

    # ---- boxes ------------------------------------------------------------
    def box(self, place, field, method, worked) -> None:
        if place:
            self._note(worked, kind="box", system=place, question=str(field.get("label") or "")[:120], shape=shape(field), method=method)

    def method(self, place, field) -> str:
        """The way that worked for this question here, or for boxes built the same way on this form system."""
        label, built = str(field.get("label") or "")[:120], shape(field)
        rows = [row for row in self.all() if row.get("kind") == "box" and row.get("system") == place and row.get("shape") == built
                and row.get("method") in METHODS and row["worked"] > row["misses"]]
        rows.sort(key=lambda row: (row.get("question") == label, row["worked"] - row["failed"]), reverse=True)
        if rows:
            return rows[0]["method"]
        here = [row for row in self.all() if row.get("kind") == "box" and row.get("system") == place and row.get("shape") == built]
        for row in shared():
            if row["system"] == place and row["shape"] == built and not any(own.get("method") == row["method"] and own["misses"] for own in here):
                return row["method"]
        return ""

    # ---- boxes that looked filled but the site refused ---------------------
    def refused(self, place, field, message="") -> None:
        """The site turned down a box that looked filled. From now on such boxes are checked again after leaving them."""
        from ..ai.privacy import build_vault

        message = " ".join(str(message or "").split())[:100]
        try:
            message = "" if build_vault().hide(message) != message else message
        except Exception:
            message = ""
        if place:
            self._note(True, kind="refused", system=place, question=str(field.get("label") or "")[:120], shape=shape(field), message=message)

    def check_twice(self, place, field) -> bool:
        label, built = normalize_question(str(field.get("label") or "")), shape(field)
        return any(row.get("kind") == "refused" and row.get("system") == place
                   and (normalize_question(row.get("question") or "") == label or ("select" in built and row.get("shape") == built)) for row in self.all())

    # ---- steps ------------------------------------------------------------
    def step(self, place, goal, caption, worked) -> None:
        if place and caption_is_safe(caption):
            self._note(worked, kind="step", system=place, goal=goal, caption=str(caption).strip())

    def hints(self, place, goal, captions) -> list[dict]:
        """Lessons about buttons that are on the page now."""
        here = set(captions)
        return [{"caption": row["caption"], "helped": row["worked"] > row["misses"]} for row in self.all()
                if row.get("kind") == "step" and row.get("system") == place and row.get("goal") == goal and row.get("caption") in here][-8:]

    # ---- answers the user corrected ----------------------------------------
    def corrected(self, question) -> None:
        if not self.doubts(question):
            self._note(False, kind="answer", question=str(question)[:160])

    def doubts(self, question) -> bool:
        key = normalize_question(str(question or ""))
        return any(row.get("kind") == "answer" and normalize_question(row.get("question") or "") == key for row in self.all())

    def settled(self, questions) -> None:
        keys = {normalize_question(str(item)) for item in questions}
        with _LOCK:
            rows = self.all()
            kept = [row for row in rows if row.get("kind") != "answer" or normalize_question(row.get("question") or "") not in keys]
            if len(kept) != len(rows):
                self._save(kept)

    # ---- for the app ------------------------------------------------------
    def shown(self) -> list[dict]:
        out = []
        for row in reversed(self.all()):
            if row["kind"] == "box":
                text = f"“{row['question']}”: " + (METHODS[row["method"]] + "." if row.get("method") in METHODS else "no way found yet.")
            elif row["kind"] == "step":
                goal = "open the form" if row.get("goal") == "open" else "get to the next step"
                text = f"Pressing “{row['caption']}” " + (f"helped to {goal}." if row["worked"] > row["misses"] else "did nothing.")
            elif row["kind"] == "refused":
                said = f" (“{row['message']}”)" if row.get("message") else ""
                text = f"“{row['question']}” looked filled, but the site refused it{said}. I now check boxes like it again before going on."
            else:
                text = f"You corrected “{row['question']}”. I will check with you next time."
            out.append({"id": row["id"], "where": row.get("system") or "Every site", "text": text, "worked": row["worked"], "failed": row["failed"], "at": row.get("at", "")})
        return out


# ---- other ways to work a box ------------------------------------------------
def _handle(engine, page, field):
    control = engine._find_field_control(page, field)
    if control is not None:
        return control.element_handle(timeout=1500)
    from . import controls
    from .commands import normal

    items = [item for item in controls.scan(page.main_frame)[0] if item["menu"] and normal(item["question"]) == normal(field.get("label") or "")]
    return items[0]["handle"] if len(items) == 1 else None


def _fresh_option(page, frame, listed, option):
    from . import controls
    from .commands import match_option

    for tried in range(8):
        page.wait_for_timeout(200 if tried else 60)
        fresh = [item for item in controls.scan(frame, listed)[0] if item["fresh"] and item["caption"] and controls.usable(item)]
        captions = list(dict.fromkeys(item["caption"] for item in fresh))
        found = next((c for c in captions if c.casefold() == option.casefold()), "") or match_option(option, captions)
        if found:
            return next(item for item in fresh if item["caption"] == found)
    return None


def _holds(engine, page, field, handle, value) -> bool:
    page.wait_for_timeout(250)
    live = [item for item in engine._read_easy_apply_fields(page) if item.get("label") == field.get("label") and item.get("frame_key") == field.get("frame_key")]
    if len(live) == 1 and str(live[0].get("value") or "").strip():
        return engine._field_holds_intended_value(live[0], value)
    try:
        # A menu drawn by the site may show its choice only as text.
        return not handle.evaluate("e => e.matches('input,textarea,select')") and handle.inner_text().strip().casefold() == value.casefold()
    except Exception:
        return False


def attempt(engine, page, field, value, method) -> bool:
    """Work the box in one other way. True only when the page then shows the value."""
    from . import controls

    handle = _handle(engine, page, field)
    if handle is None:
        return False
    frame = handle.owner_frame() or page.main_frame
    editable = handle.evaluate("e => e.matches('input,textarea') && !e.readOnly && !e.disabled")
    try:
        if method == "keys":
            if not editable:
                return False
            handle.click(timeout=2000)
            page.keyboard.press("ControlOrMeta+a")
            page.keyboard.type(value, delay=15)
            handle.evaluate("e => e.blur()")
            return _holds(engine, page, field, handle, value)
        listed = controls.scan(frame)[1]
        if method == "arrows":
            handle.focus()
            for _ in range(60):
                page.keyboard.press("ArrowDown")
                page.wait_for_timeout(50)
                at = handle.evaluate("""e => { const id = e.getAttribute('aria-activedescendant'); const o = id && e.getRootNode().getElementById(id);
                    return e.getAttribute('aria-expanded') === 'true' && o ? o.innerText.replace(/\\s+/g, ' ').trim() : ''; }""")
                if at.casefold() == value.casefold():
                    page.keyboard.press("Enter")  # The menu is open on this option, so Enter picks it.
                    return _holds(engine, page, field, handle, value)
        else:
            if method == "type" and not editable:
                return False
            try:
                handle.click(timeout=1500)
            except Exception:
                handle.evaluate_handle("e => e.parentElement").as_element().click(timeout=1500)
            if method == "type":
                page.keyboard.press("ControlOrMeta+a")
                page.keyboard.type(value[:60], delay=25)
            option = _fresh_option(page, frame, listed, value)
            if option is not None:
                option["handle"].scroll_into_view_if_needed(timeout=1500)
                option["handle"].click(timeout=2000)
                return _holds(engine, page, field, handle, value)
            if method == "type":
                page.keyboard.press("ControlOrMeta+a")
                page.keyboard.press("Backspace")
        page.keyboard.press("Escape")
    except Exception:
        pass
    return False
