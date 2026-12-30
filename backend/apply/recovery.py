"""Bounded, verified recovery of contact fields on an employer form."""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError

from ..ai.adapter import AIAdapter
from ..paths import DATA_DIR
from ..settings_store import load_config
from .easy_apply import profile_value_for_field

# A model can classify a control. It cannot supply a value, selector or click.
LABELS = ("First name", "Last name", "Full name", "Phone", "Email", "Address Line 1",
          "City", "State", "Country", "Postal code", "LinkedIn")
PRIVATE = re.compile(r"password|passcode|one.time|captcha|security|signature|consent|ssn|passport|card number|bank|verification|token|otp|birth|demographic|ethnic|veteran|disability|gender|salary", re.I)
CONTROL = """el => {
    const box = el.getBoundingClientRect();
    const parent = el.parentElement;
    if (!el.isConnected || el.disabled || el.readOnly || el.multiple ||
        el.closest('nav,header,footer,[role=search],[aria-hidden=true],[aria-disabled=true]') ||
        !box.width || !box.height || getComputedStyle(el).visibility !== 'visible') return null;
    const select = el.tagName === 'SELECT';
    if (!select && (!['text','tel','url','email'].includes(el.type) ||
        el.getAttribute('role') === 'combobox' || el.hasAttribute('aria-autocomplete'))) return null;
    const value = select ? el.selectedOptions[0]?.label || '' : el.value;
    if (value.trim() && !(select && /^(please select|select( one)?|not selected|choose)([. …]*)$/i.test(value.trim()))) return null;
    const nearby = parent && parent.querySelectorAll('input,select,textarea').length === 1
        ? parent.innerText.split('\\n')[0].slice(0,100) : '';
    return {id:el.id, name:el.name, kind:el.type, hint:[el.ariaLabel,el.labels?.[0]?.innerText,
        el.placeholder,el.autocomplete,nearby].filter(Boolean).join(' ').slice(0,240),
        required:el.required || el.getAttribute('aria-required')==='true'};
}"""


# Text in view and where it sits. Typed values are not text nodes, and lists of choices are left out.
NEARBY_TEXT = """() => {
    const out = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walk.nextNode() && out.length < 80) {
        const text = walk.currentNode.textContent.replace(/\\s+/g, ' ').trim(), el = walk.currentNode.parentElement;
        if (!text || text.length > 80 || el.closest('script,style,noscript,select,option,textarea,button,nav,header,footer,[role=listbox],[role=combobox],[contenteditable=true]')) continue;
        const range = document.createRange(); range.selectNodeContents(walk.currentNode);
        const box = range.getBoundingClientRect();
        if (!box.width || box.bottom < 0 || box.top > innerHeight || getComputedStyle(el).visibility !== 'visible') continue;
        out.push({text, box: {x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height: Math.round(box.height)}});
    }
    return out;
}"""


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


class PortalRecovery:
    def __init__(self, path: Path | None = None):
        self.path = path or DATA_DIR / "portal_strategies.json"
        self.seen = set()
        self.last_issue = ""
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            self.learned = stored if isinstance(stored, dict) else {}
        except (OSError, ValueError):
            self.learned = {}

    @staticmethod
    def widget_key(page, field):
        host = urlsplit(page.url).hostname
        if host and field.get("label"):
            return digest(["dropdown", host, field["label"], field.get("kind")])

    def remember(self, key, label):
        if not key or self.learned.get(key) == label:
            return
        self.learned[key] = label
        self.learned = dict(list(self.learned.items())[-300:])
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.learned), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            self.last_issue = "Could not save the local portal mapping."

    def recover(self, page, engine, profile):
        self.last_issue = ""
        if engine._stop_event.is_set() or engine._visible_wall(page):
            return False
        try:
            return self._recover(page, engine, profile)
        except BrowserError:
            self.last_issue = "The form changed during recovery."
            return False

    def _recover(self, page, engine, profile):
        url = page.url
        host = urlsplit(url).hostname
        if any(frame.locator('input[type=password]:visible, input[autocomplete=one-time-code]:visible, iframe[src*="captcha"]:visible').count()
               for frame in page.frames):
            return False
        entries = []
        for el in page.locator("form input, form select, [role=form] input, [role=form] select, input[required], select[required]").element_handles():
            meta = el.evaluate(CONTROL)
            if not meta or PRIVATE.search(str(meta)) or "optional" in meta["hint"].lower():
                continue
            key = digest([host, meta]) if host and (meta["name"] or meta["id"]) and meta["hint"] else None
            entries.append((el, meta, key))
        if not entries:
            return False
        changed = False
        pending = []
        for el, meta, key in entries:
            label = self.learned.get(key)
            if label in LABELS and sum(k == key for _, _, k in entries) == 1:
                if self._apply(engine, page, url, el, meta, label, profile):
                    engine._set(decision="Reused verified portal mapping · " + label)
                    changed = True
                    continue
            if meta["required"] or "*" in meta["hint"]:
                pending.append((el, meta, key))
        if not pending or not engine._ai_provider().endswith("_api") or not load_config().get("visual_recovery", True):
            return changed
        # Scroll to the first unresolved field. Only ask about controls in view.
        pending[0][0].scroll_into_view_if_needed(timeout=1500)
        size = page.evaluate("() => [innerWidth,innerHeight]")
        visible = {}
        for i, (el, meta, key) in enumerate(pending):
            box = el.bounding_box()
            if box and 0 <= box["x"] < size[0] and 0 <= box["y"] < size[1]:
                visible[i] = {k: round(v) for k,v in box.items()}
        signature = digest([url, [pending[i][1] for i in visible]])
        if not visible or signature in self.seen or len(self.seen) >= 8:
            return changed
        if engine._stop_event.is_set() or page.url != url or engine._visible_wall(page):
            return changed
        self.seen.add(signature)
        engine._set(message="Checking unlabelled fields", decision="AI · reading the text around unlabelled fields")
        payload = {"labels": LABELS, "visible_text": page.evaluate(NEARBY_TEXT),
                   "fields": [{"index": i, "box": box, "hint": pending[i][1]["hint"]} for i, box in visible.items()]}
        try:
            result = AIAdapter(engine._ai_provider()).inspect_form(payload)
        except Exception as exc:
            self.last_issue = f"Field recovery unavailable ({type(exc).__name__})."
            engine._set(decision=self.last_issue)
            return changed
        actions = result.get("fields") if isinstance(result, dict) else None
        if not isinstance(actions, list):
            return changed
        valid = [(a.get("index"), a.get("label")) for a in actions if isinstance(a, dict)
                 and type(a.get("index")) is int and a["index"] in visible and a.get("label") in LABELS]
        for i, label in valid:
            if sum(j == i or name == label for j, name in valid) != 1:
                continue
            el, meta, key = pending[i]
            if self._apply(engine, page, url, el, meta, label, profile):
                if sum(k == key for _, _, k in entries) == 1:
                    self.remember(key, label)
                engine._set(decision="Verified field recovery · " + label)
                changed = True
        return changed

    @staticmethod
    def _apply(engine, page, url, el, meta, label, profile):
        if engine._stop_event.is_set() or page.url != url or engine._visible_wall(page):
            return False
        if any(engine._is_skipped(v) for v in (label, meta["id"], meta["name"], meta["hint"])) or any(
                skipped and skipped in meta["hint"].casefold() for skipped in engine._skipped):
            return False
        if meta["kind"] in {"email", "url", "tel"} and {"email":"Email", "url":"LinkedIn", "tel":"Phone"}[meta["kind"]] != label:
            return False
        value = profile_value_for_field(label, profile)
        if not value or el.evaluate(CONTROL) != meta:
            return False
        if meta["kind"] == "select-one":
            options = el.evaluate("e => [...e.options].filter(o=>!o.disabled).map(o=>o.label)")
            matches = [v for v in options if v.strip().casefold() == value.casefold()]
            if len(matches) != 1:
                return False
            el.select_option(label=matches[0], timeout=1500)
        else:
            el.fill(value, timeout=1500)
            el.evaluate("e=>e.blur()")
        page.wait_for_timeout(300)
        return page.url == url and el.evaluate("""(el,value)=> el.isConnected && el.validity.valid &&
            el.getAttribute('aria-invalid') !== 'true' &&
            (el.tagName==='SELECT' ? el.selectedOptions[0]?.label : el.value)?.trim().toLowerCase() === value.toLowerCase()""", value)
