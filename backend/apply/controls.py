"""Hands for the assistant: find any choice on the page by what is visible, do what the user asked, and check it.

Sites draw menus, switches, chips and steppers in their own way, often without any markup that says so.
This works from what a person sees: a question, and things under it that can be pressed. It runs on this
computer, so neither the options nor the user's choice reach the AI.
"""
import re

from playwright.sync_api import Error as BrowserError

from .commands import _NOT, _stems, normal
from .questions import agreement
from .steps import FINAL, NEXT, application_frames

OFF = re.compile(r"\b(?:un-?(?:check|tick|select)|de-?select|(?:turn|switch|toggle) (?:it |that |this )?off|disable|opt out|clear the (?:tick|check)|.+ off$)", re.I)
ON = re.compile(r"\b(?:check|tick|(?:turn|switch|toggle) (?:it |that |this )?on|enable|opt in|mark|.+ on$)", re.I)
ORDER = re.compile(r"\b(?:click|select|choose|pick|press|tap|hit|set|put|say|answer|go with|mark|tick|check|make it|change|use|want)\b", re.I)
EMPTY = re.compile(r"[\W_]*|(?:please )?(?:select|choose|pick)\b.{0,30}|open (?:the )?(?:dropdown|menu|list)|not selected|none selected", re.I)
MORE, LESS = re.compile(r"\+|plus|increase|increment|add one|up", re.I), re.compile(r"[-−–]|minus|decrease|decrement|down", re.I)
GUARDED = re.compile(r"password|\bssn\b|social security|signature|certify|\bterms\b|\bconsent\b|\bagree|submit|withdraw|delete|sign ?(?:in|up|out)|log ?(?:in|out)|\bpay(?:ment)?\b|purchase", re.I)

SCAN = r"""([before]) => {
  const clean = t => String(t || '').replace(/\s+/g, ' ').trim();
  const seen = e => { const s = getComputedStyle(e); return e.getClientRects().length > 0 && s.visibility !== 'hidden' && s.opacity !== '0'; };
  const outside = e => e.closest('nav,header,footer,[role=navigation],[role=banner],[role=contentinfo],a[href]');
  const labelOf = e => e.labels?.[0] || e.closest('label');
  const picks = 'button,[role=button],[role=option],[role=radio],[role=checkbox],[role=switch],[role=menuitemradio],[role=menuitemcheckbox],[role=combobox]:not(input),input[type=radio],input[type=checkbox]';
  const found = new Set();
  for (const e of document.querySelectorAll(picks)) {
    if (outside(e) || !(seen(e) || (e.matches('input') && labelOf(e) && seen(labelOf(e))))) continue;
    if (!e.matches('input') && e.querySelector('input[type=radio],input[type=checkbox]')) continue;
    if (e.parentElement.closest('[role=combobox]') && !e.matches('[role=option]')) continue;
    found.add(e);
  }
  for (const e of document.querySelectorAll('div,span,li,p,td')) {
    if (getComputedStyle(e).cursor !== 'pointer' || !seen(e) || outside(e) || e.closest(picks) || e.closest('label')) continue;
    if (e.querySelector(picks + ',input,select,textarea') || !clean(e.innerText) || clean(e.innerText).length > 90) continue;
    if (getComputedStyle(e.parentElement).cursor === 'pointer') continue;
    found.add(e);
  }
  const items = [...found].slice(0, 400);
  const words = (box, item) => {
    const ahead = [], behind = [], walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const text = walk.currentNode, holder = text.parentElement;
      if (!clean(text.data) || !seen(holder) || holder.closest('style,script,option,[role=listbox],[role=menu]')) continue;
      let node = holder, taken = false;
      for (; node && node !== box; node = node.parentElement) if (found.has(node)) { taken = true; break; }
      const wrap = holder.closest('label');
      if (taken || (wrap && box.contains(wrap) && wrap.querySelector('input'))) continue;
      const named = wrap && wrap.htmlFor && document.getElementById(wrap.htmlFor);
      if (named && found.has(named)) continue;
      (item.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_PRECEDING ? ahead : behind).push(clean(text.data));
    }
    return clean(ahead.join(' ')).slice(-260) || clean(behind.join(' ')).slice(0, 160);
  };
  const boxes = [];
  const info = items.map(e => {
    let question = '', group = -1;
    for (let box = e.parentElement, depth = 0; box && depth < 7; box = box.parentElement, depth++) {
      if ([...box.querySelectorAll('input:not([type=hidden]):not([type=radio]):not([type=checkbox]),textarea,select')].some(o => !e.contains(o) && seen(o)) || box === document.body && depth > 1) break;
      const ids = box.getAttribute('aria-labelledby');
      question = clean(box.getAttribute('aria-label')) || clean((ids || '').split(/\s+/).map(id => id && document.getElementById(id)?.innerText || '').join(' ')) || words(box, e);
      if (question.length > 2) { if (!boxes.includes(box)) boxes.push(box); group = boxes.indexOf(box); break; }
      question = '';
    }
    const role = e.getAttribute('role') || '', type = e.matches('input') ? e.type : '';
    const flag = ['aria-checked', 'aria-pressed', 'aria-selected'].map(a => e.getAttribute(a)).find(v => v !== null);
    const label = type ? labelOf(e) : null;
    return {
      caption: clean(type ? (label?.innerText || e.getAttribute('aria-label') || e.value) : (e.innerText || e.getAttribute('aria-label') || e.title)).slice(0, 120),
      name: clean(e.getAttribute('aria-label') || e.title), question, group, box: group < 0 ? '' : clean(boxes[group].innerText).slice(0, 400),
      kind: type === 'checkbox' || ['checkbox', 'switch', 'menuitemcheckbox'].includes(role) ? 'check' : type === 'radio' || role === 'radio' ? 'radio' : 'press',
      on: type ? e.checked : flag === 'true', menu: role === 'combobox' || e.hasAttribute('aria-haspopup') || e.hasAttribute('aria-expanded'),
      option: role === 'option' || role.startsWith('menuitem'), off: !!(e.disabled || e.closest('[aria-disabled=true]')), fresh: before ? !before.includes(e) : false,
      submits: e.type === 'submit' && !!e.form,
    };
  });
  return {items, info};
}"""
STATE = """e => { const l = e.labels?.[0] || e; return JSON.stringify([e.checked, ...['aria-checked','aria-pressed','aria-selected','aria-expanded'].map(a => e.getAttribute(a)),
  e.className, l.className, e.getAttribute('style'), e.dataset.state, e.parentElement?.className, e.innerText]); }"""


class Unclear(ValueError):
    """More than one place on the page fits the request."""


def scan(frame, before=None):
    found = frame.evaluate_handle(SCAN, [before])
    listed = found.get_property("items")
    info = found.get_property("info").json_value()
    for index, item in enumerate(info):
        item["handle"] = listed.get_property(str(index)).as_element()
    return [item for item in info if item["handle"]], listed


def usable(item):
    text = f"{item['caption']} {item['name']}"
    return not (item["off"] or FINAL.fullmatch(item["caption"]) or NEXT.fullmatch(item["caption"]) or GUARDED.search(text))


def meant(words, captions):
    """The captions the words mean. More than one only when each is named in full."""
    said = f" {normal(words)} "
    full = [c for c in captions if normal(c) and f" {normal(c)} " in said]
    full = [c for c in full if not any(c != o and f" {normal(c)} " in f" {normal(o)} " for o in full)]
    if full:
        return full
    starts = [c for c in captions if (word := re.match(r"(yes|no)\b", normal(c))) and f" {word.group(1)} " in said]
    if starts:
        return starts if len(starts) == 1 else []
    stems, ours = {c: _stems(c) for c in captions}, _stems(words)
    close = [c for c in captions if (stems[c] - set().union(*(stems[o] for o in captions if o != c))) & ours]
    return close if len(close) == 1 else []


def rest(message, question):
    """The request without the words that only name the question."""
    asked = _stems(question)
    return " ".join(word for word in normal(message).split() if word in {"yes", "no"} or word[:5] not in asked)


def press(page, item):
    """Press it and report whether anything about it changed."""
    handle = item["handle"]
    before = handle.evaluate(STATE)
    target = handle
    if handle.evaluate("e => e.matches('input') && !(e.getClientRects().length && getComputedStyle(e).opacity !== '0')"):
        target = handle.evaluate_handle("e => e.labels?.[0] || e.closest('label') || e").as_element()
    target.scroll_into_view_if_needed(timeout=2000)
    target.click(timeout=4000)
    page.wait_for_timeout(350)
    try:
        return handle.evaluate("e => !e.isConnected") or handle.evaluate(STATE) != before
    except BrowserError:
        return True


def guard(*texts):
    text = " ".join(texts)
    if GUARDED.search(text) or agreement(text):
        raise PermissionError


def _name(item):
    return item["question"].strip(" *:") or item["caption"]


def _boxes(page, message, items):
    """Tick boxes and switches."""
    off, on = OFF.search(message), ON.search(message)
    boxes = [item for item in items if item["kind"] == "check"]
    alone = [item for item in boxes if sum(other["group"] == item["group"] for other in boxes) == 1 or item["group"] < 0]
    picked = []
    if off or on:
        ours = _stems(message)
        scored = [(len(_stems(item["caption"] or item["question"]) & ours), item) for item in alone]
        best = max((score for score, _ in scored), default=0)
        picked = [item for score, item in scored if score == best and best]
        if len(picked) > 1:
            raise Unclear(" · ".join(item["caption"] or item["question"] for item in picked[:5]))
    if not picked:
        for group in {item["group"] for item in boxes if item not in alone}:
            inside = [item for item in boxes if item["group"] == group]
            names = meant(rest(message, inside[0]["question"]), [item["caption"] for item in inside])
            if names and (off or on or ORDER.search(message) or _stems(inside[0]["question"]) & _stems(message)):
                picked += [item for item in inside if item["caption"] in names]
    if not picked:
        return ""
    done = []
    for item in picked:
        guard(*([item["caption"], item["question"]] if not off else [""]))
        if item["on"] == bool(off):
            press(page, item)
            now = item["handle"].evaluate("e => e.matches('input') ? e.checked : e.getAttribute('aria-checked') === 'true'")
            if now == bool(off):
                raise ValueError(f"I pressed “{item['caption'] or item['question']}”, but the page did not change it.")
        done.append(item["caption"] or item["question"])
    return ("Unticked " if off else "Ticked ") + ", ".join(f"“{name}”" for name in done) + "."


def _stepper(page, message, items):
    number = re.search(r"\b(\d{1,3})\b", normal(message))
    if not number:
        return ""
    wanted = int(number.group(1))
    for item in items:
        up = MORE.fullmatch(item["caption"]) or MORE.match(item["name"])
        if not up or not _stems(item["question"]) & _stems(message):
            continue
        down = next((o for o in items if o["group"] == item["group"] and (LESS.fullmatch(o["caption"]) or LESS.match(o["name"]))), None)
        if down is None:
            continue
        read = lambda: item["handle"].evaluate_handle("""(e, other) => { let n = e; while (n && !n.contains(other)) n = n.parentElement; return n; }""",
                                                      down["handle"]).evaluate("n => (n.innerText.match(/\\d+/g) || []).pop() || n.querySelector('input')?.value || ''")
        for _ in range(60):
            now = read()
            if not str(now).isdigit():
                return ""
            if int(now) == wanted:
                return f"Set {_name({**item, 'question': re.sub(r'[ 0-9]+$', '', item['question'])})} to {wanted}."
            button = item if int(now) < wanted else down
            button["handle"].click(timeout=3000)
            page.wait_for_timeout(60)
            if read() == now:
                raise ValueError(f"I can't set that to {wanted}. The page stops at {now}.")
    return ""


def _options(page, message, items, order):
    """Visible options: radios, chips and open menus."""
    groups = {}
    for item in items:
        if item["kind"] != "check" and item["caption"]:
            groups.setdefault(item["group"], []).append(item)
    hits = []
    for inside in groups.values():
        question = inside[0]["question"]
        about = len(_stems(question) & _stems(message))
        if len(inside) < 2 and not inside[0]["option"] or not (about or order):
            continue
        names = meant(rest(message, question), [item["caption"] for item in inside if not EMPTY.fullmatch(item["caption"])])
        if len(names) == 1:
            hits.append((about, next(item for item in inside if item["caption"] == names[0])))
    if not hits:
        return ""
    best = max(about for about, _ in hits)
    hits = [item for about, item in hits if about == best]
    if len(hits) > 1:
        raise Unclear(" · ".join(_name(item) for item in hits[:5]))
    item = hits[0]
    guard(item["caption"], item["question"])
    if item["kind"] == "radio" and item["on"]:
        return f"“{item['caption']}” is already chosen for {_name(item)}."
    if not press(page, item):
        return f"I pressed “{item['caption']}” for {_name(item)}, but the page shows no sign that it was selected. Please check it."
    return f"Chose “{item['caption']}” for {_name(item)}."


def _menus(page, frame, message, items, listed, order):
    """Closed menus: open the one the user means, choose, and check what it shows."""
    menus = [item for item in items if item["kind"] == "press" and not item["option"] and (item["menu"] or EMPTY.fullmatch(item["caption"]))
             and item["group"] >= 0 and item["caption"] + item["name"] and not MORE.fullmatch(item["caption"]) and not LESS.fullmatch(item["caption"])]
    about = {id(item): len(_stems(item["question"]) & _stems(message)) for item in menus}
    best = max(about.values(), default=0)
    tries = [item for item in menus if about[id(item)] == best] if best else [m for m in menus if EMPTY.fullmatch(m["caption"])] if order else []
    hits = []
    for item in tries[:5]:
        guard(item["question"])
        text = item["handle"].inner_text
        shown = text()
        press(page, item)
        page.wait_for_timeout(200)
        fresh = [o for o in scan(frame, listed)[0] if o["fresh"] and usable(o) and o["caption"]]
        names = meant(rest(message, item["question"]), list(dict.fromkeys(o["caption"] for o in fresh if not EMPTY.fullmatch(o["caption"]))))
        option = next((o for o in fresh if len(names) == 1 and o["caption"] == names[0]), None)
        if option is not None and len(tries) == 1:
            press(page, option)
            for _ in range(8):
                now = text() if item["handle"].evaluate("e => e.isConnected") else ""
                if normal(option["caption"]) in normal(now) and now != shown or not now:
                    return f"Chose “{option['caption']}” for {_name(item)}."
                page.wait_for_timeout(150)
            return f"I pressed “{option['caption']}” for {_name(item)}, but the page still shows “{now[:60]}”. Please check it."
        if option is not None:
            hits.append(item)
        if fresh and fresh[0]["handle"].is_visible():
            press(page, item)  # Leave it closed, as it was.
            page.wait_for_timeout(200)
    if len(hits) == 1:
        again, relisted = scan(frame)
        only = [o for o in again if o["question"] == hits[0]["question"] and o["caption"] == hits[0]["caption"] and usable(o)]
        return _menus(page, frame, f"{message} {hits[0]['question']}", only, relisted, order) if len(only) == 1 else ""
    if hits:
        raise Unclear(" · ".join(_name(item) for item in hits))
    return ""


def operate(page, message):
    """Do one plain request about a choice on the page. Returns what was done and checked, or nothing if this is not one."""
    if _NOT.search(message) or message.rstrip().endswith("?"):
        return ""
    order = bool(ORDER.search(message))
    try:
        for frame in [page.main_frame, *application_frames(page)]:
            try:
                everything, listed = scan(frame)
                items = [item for item in everything if usable(item)]
                done = (_boxes(page, message, [item for item in everything if not item["off"]]) or _stepper(page, message, items) or _options(page, message, items, order)
                        or _menus(page, frame, message, items, listed, order))
            except BrowserError:
                continue
            if done:
                return done
    except Unclear as which:
        return f"That fits more than one question. Which one? {which}"
    except PermissionError:
        return "That is an agreement or a sensitive answer, so please do it yourself in the browser."
    return ""
