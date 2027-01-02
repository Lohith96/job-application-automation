from __future__ import annotations

import re
import time
from typing import Any

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import Page

from .address import address_key, country_option
from .easy_apply import choose_option, parse_date_value

NEXT_BUTTON = "[data-automation-id='pageFooterNextButton'], [data-automation-id='bottom-navigation-next-button']"
APPLY_BUTTON = "[data-automation-id='adventureButton']"
APPLY_MANUALLY = "[data-automation-id='applyManually']"
AUTOFILL_WITH_RESUME = "[data-automation-id='autofillWithResume']"
FORM_MARKERS = "[data-automation-id^='formField-'], [data-automation-id='applyFlowPage'], [data-automation-id='dateInputWrapper']"

_WORKDAY_URL = re.compile(
    r"myworkdayjobs|myworkdaysite|wd\d+\.myworkday|workday\.com",
    re.I,
)
_STEP_PREFIX = re.compile(r"^current step\s+\d+\s+of\s+\d+\s*", re.I)


def is_workday_url(url: str) -> bool:
    return bool(_WORKDAY_URL.search(url or ""))


def _visible(locator: Any) -> bool:
    try:
        return bool(locator.count() and locator.first.is_visible())
    except Exception:
        return False


def is_workday_page(page: Page) -> bool:
    if is_workday_url(page.url or ""):
        return True
    try:
        if page.locator("[data-automation-id='pageFooterNextButton']").count():
            return True
        if page.locator("[data-automation-id='adventureButton']").count():
            return True
    except Exception:
        return False
    return False


def has_form(page: Page) -> bool:
    try:
        markers = page.locator(FORM_MARKERS)
        for i in range(markers.count()):
            try:
                if markers.nth(i).is_visible():
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def read_fields(page: Page) -> list[dict[str, Any]]:
    try:
        fields = page.evaluate(
            """() => {
              document.querySelectorAll('[data-wd-key]').forEach((el) => el.removeAttribute('data-wd-key'));
              const fields = [];
              let nextKey = 0;
              const visible = (el) => {
                if (!el || el.closest('[data-agent-employment]')) return false;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
              };
              const clean = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
              const wrapperFor = (el) => el.closest("[data-automation-id^='formField-']");
              const rawLabel = (el) => {
                const wrap = wrapperFor(el);
                if (wrap) {
                  const node = wrap.querySelector('label, legend');
                  if (node && clean(node.innerText)) return String(node.innerText || '');
                }
                return String(el.getAttribute('aria-label') || '');
              };
              const fieldName = (el) => {
                const wrap = wrapperFor(el);
                return wrap ? String(wrap.getAttribute('data-automation-id') || '') : '';
              };
              const isRequired = (el, labelText) => {
                if (String(labelText || '').includes('*')) return true;
                if (el.getAttribute('aria-required') === 'true') return true;
                if (el.hasAttribute('required')) return true;
                return false;
              };
              const tag = (el) => {
                const key = 'wd' + nextKey;
                nextKey += 1;
                el.setAttribute('data-wd-key', key);
                return key;
              };
              for (const grid of document.querySelectorAll('[role=grid]')) {
                const boxes = [...grid.querySelectorAll('input[type=checkbox]')];
                const options = boxes.map(b => clean(b.labels?.[0]?.innerText));
                const raw = rawLabel(grid);
                const disability = boxes.some(b => /disabilityStatus$/.test(b.id));
                const pickOne = boxes.length > 1 && options.every(Boolean) && (disability || /\\b(?:check|select|choose) one\\b/i.test(raw));
                if (!visible(grid) || !raw || !(pickOne || ['yes|no','no|yes','full-time|part-time','part-time|full-time'].includes(options.join('|').toLowerCase()))) continue;
                const chosen = options.filter((_,i) => boxes[i].checked);
                fields.push({workday:'grid',kind:'radio',wd_key:tag(grid),name:fieldName(grid),
                  label:disability ? 'Voluntary Self-Identification of Disability' : clean(raw.replaceAll('*','')),options,value:chosen.length === 1 ? chosen[0] : '',
                  required:isRequired(grid,raw)});
              }
              for (const btn of document.querySelectorAll("button[aria-haspopup='listbox']")) {
                if (!visible(btn)) continue;
                const raw = rawLabel(btn);
                const label = clean(raw.replace(/\\*/g, ''));
                if (!label) continue;
                const text = clean(btn.innerText || btn.textContent || '');
                fields.push({
                  workday: 'dropdown',
                  kind: 'select',
                  input_type: 'select-one',
                  wd_key: tag(btn),
                  name: fieldName(btn),
                  label,
                  value: (!text || text === 'Select One') ? '' : text,
                  options: [],
                  required: isRequired(btn, raw),
                });
              }
              for (const box of document.querySelectorAll("[data-automation-id='multiSelectContainer']")) {
                if (!visible(box)) continue;
                const raw = rawLabel(box);
                const chips = [...box.querySelectorAll("[data-automation-id='selectedItem']")]
                  .map((chip) => clean(chip.innerText || chip.textContent || ''))
                  .filter(Boolean);
                fields.push({
                  workday: 'multiselect',
                  kind: 'select',
                  input_type: 'select-multiple',
                  wd_key: tag(box),
                  name: fieldName(box),
                  label: clean(raw.replace(/\\*/g, '')),
                  value: chips.join(', '),
                  settled: chips.length ? (box.getAttribute('data-studio-entered') || '') : '',
                  options: [],
                  required: isRequired(box, raw),
                });
              }
              for (const wrap of document.querySelectorAll("[data-automation-id='dateInputWrapper']")) {
                if (!visible(wrap)) continue;
                const raw = rawLabel(wrap);
                const month = wrap.querySelector("[data-automation-id='dateSectionMonth-input']");
                const day = wrap.querySelector("[data-automation-id='dateSectionDay-input']");
                const year = wrap.querySelector("[data-automation-id='dateSectionYear-input']");
                const monthVal = clean(month && month.value);
                const dayVal = clean(day && day.value);
                const yearVal = clean(year && year.value);
                const hasDay = !!day;
                const format = hasDay ? 'MM/DD/YYYY' : month ? 'MM/YYYY' : 'YYYY';
                let value = '';
                if (hasDay && monthVal && dayVal && yearVal) {
                  value = monthVal.padStart(2, '0') + '/' + dayVal.padStart(2, '0') + '/' + yearVal;
                } else if (!hasDay && monthVal && yearVal) {
                  value = monthVal.padStart(2, '0') + '/' + yearVal;
                } else if (!month && yearVal) {
                  value = yearVal;  // Schools ask for the year only.
                }
                fields.push({
                  workday: 'date',
                  kind: 'date',
                  input_type: 'text',
                  format,
                  wd_key: tag(wrap),
                  name: fieldName(wrap),
                  label: fieldName(wrap).includes('dateSignedOn') ? 'Date signed' : clean(raw.replace(/\\*/g, '')),
                  value,
                  options: [],
                  required: isRequired(wrap, raw),
                });
              }
              return fields;
            }"""
        )
    except Exception:
        return []
    return [item for item in (fields or []) if isinstance(item, dict)]


def _option_texts(page: Page) -> list[str]:
    texts: list[str] = []
    for selector in ("[role=option]", "[data-automation-id=promptOption]"):
        loc = page.locator(selector)
        try:
            count = loc.count()
        except Exception:
            continue
        for i in range(count):
            item = loc.nth(i)
            try:
                if not item.is_visible():
                    continue
                text = re.sub(r"\s+", " ", (item.inner_text() or "").strip())
            except Exception:
                continue
            if not text or text == "Select One" or text in texts:
                continue
            texts.append(text)
    return texts


def _close_dropdown(page: Page, button: Any) -> None:
    """Close this question's menu. Another question's open menu is no reason to click this one again."""
    def still_open() -> bool:
        menu = button.get_attribute("aria-controls", timeout=1000)
        return bool(menu and page.locator(f'[id="{menu}"]').filter(visible=True).count())

    def choose_same() -> None:
        # Some menus close only when something is chosen, so choose what is already there.
        now = " ".join(button.inner_text().split())
        same = [item for text, item in _readable(_own_options(page, button)) if text == now and now != "Select One"]
        if len(same) == 1:
            same[0].click(timeout=1500)

    escape = lambda: page.keyboard.press("Escape")
    for press in (escape, lambda: button.press("Escape", timeout=1500), choose_same, lambda: button.click(timeout=1500), escape):
        try:
            if not still_open():
                return
            press()
            for _ in range(8):  # It fades out. Clicking again too early opens it once more.
                page.wait_for_timeout(75)
                if not still_open():
                    return
        except BrowserError:
            pass


def close_open_menus(page: Page) -> None:
    """A menu left open covers the boxes under it."""
    for button in page.locator("button[aria-haspopup='listbox'][aria-expanded='true'][aria-controls]").all():
        _close_dropdown(page, button)


def dropdown_options(page: Page, key: str) -> list[str]:
    button = page.locator(f"[data-wd-key='{key}']")
    if not button.count() or button.first.is_disabled():
        return []
    found = list(dict.fromkeys(text for text, _ in open_options(page, button.first) if text != "Select One"))
    _close_dropdown(page, button.first)
    return found


def _own_options(page: Page, button: Any) -> Any:
    """The options of the menu this button opened. Workday can leave menus of other questions open."""
    for _ in range(10):
        try:
            menu = button.get_attribute("aria-controls", timeout=1000)
            if menu and button.get_attribute("aria-expanded") == "true":
                mine = page.locator(f'[id="{menu}"]').locator("[role=option], [data-automation-id=promptOption]")
                if mine.count():
                    return mine
        except BrowserError:
            break
        page.wait_for_timeout(100)
    return page.locator("[role=option], [data-automation-id=promptOption]")


def _readable(options: Any) -> list[tuple[str, Any]]:
    found = []
    for item in options.all():
        try:
            if item.is_visible() and (text := " ".join((item.inner_text() or "").split())):
                found.append((text, item))
        except BrowserError:
            continue
    return found


def open_options(page: Page, button: Any) -> list[tuple[str, Any]]:
    """Open this question's menu and return what it offers."""
    for _ in range(2):
        try:
            if button.get_attribute("aria-expanded") != "true":
                button.click(timeout=3000)
        except BrowserError:
            return []
        page.wait_for_timeout(120)
        if found := _readable(_own_options(page, button)):
            return found
    return []


def fill_dropdown(page: Page, field: dict[str, Any], value: str) -> bool:
    key = str(field.get("wd_key") or "")
    button = page.locator(f"[data-wd-key='{key}']")
    if not key or not button.count():
        return False
    button = button.first
    options = open_options(page, button)
    listed = [text for text, _ in options if not re.fullmatch(r"select one", text, re.I)]
    choose = country_option if address_key(field.get("label", "")) == "country" else choose_option
    chosen = choose(value, listed or list(field.get("options") or []))
    matches = [item for text, item in options if chosen and text == chosen]
    if len(matches) != 1:
        _close_dropdown(page, button)
        return False
    try:
        matches[0].click(timeout=3000)
        for _ in range(12):
            page.wait_for_timeout(120)
            if " ".join(button.inner_text(timeout=500).split()) == chosen:
                _close_dropdown(page, button)
                return True
    except BrowserError:
        return False
    return False


_OPEN_OPTION = "xpath=//*[@data-automation-id='promptOption'][not(ancestor::*[@data-automation-id='selectedItemList'])]"


def _pick_item(page: Page, box: Any, wanted: str) -> bool:
    """Search for one entry and click the suggestion that is the same thing."""
    inner = box.locator("input").first
    wanted = " ".join(wanted.split())
    chips = box.locator("[data-automation-id='selectedItem']")
    kind = r"\s*\((?:software|programming language|language|framework|platform|tool|operating system)\)$"
    same = lambda text: (re.sub(kind, "", text.casefold()) == wanted.casefold()  # “Docker (Software)” is Docker.
                         or f"({wanted.casefold()})" in text.casefold())
    try:
        if any(same(" ".join(text.split())) for text in chips.all_inner_texts()):
            return True
        before = chips.count()
        inner.focus(timeout=3000)
        inner.fill(wanted)
        inner.press("Enter")
        partial = []
        for _ in range(24):
            page.wait_for_timeout(250)
            if chips.count() > before:
                return True  # A single hit is taken at once.
            options = [(" ".join((item.inner_text() or "").split()), item) for item in page.locator(_OPEN_OPTION).all()]
            exact = [item for text, item in options if same(text)]
            partial = [item for text, item in options if wanted.casefold() in text.casefold()]
            if exact:
                partial = exact[:1]
                break
        if len(partial) != 1:
            return False
        partial[0].click(timeout=3000)
        page.wait_for_timeout(200)
        return chips.count() > before
    except BrowserError:
        return False
    finally:
        try:
            inner.fill("")
            inner.press("Tab")  # Escape leaves the list open on top of the form.
        except BrowserError:
            pass


def _list_of(page: Page, box: Any) -> Any:
    """The open list that belongs to this question, never another question's."""
    return page.locator(f'[data-associated-widget="{box.first.get_attribute("id") or "none"}"]').filter(visible=True)


def _open_list(page: Page, box: Any) -> list[tuple[str, bool, Any]]:
    """Open this question's list at its first level: each choice, whether it opens more choices, and its element."""
    if _list_of(page, box).count():
        box.locator("input").first.press("Tab")  # It may be showing a second level.
        page.wait_for_timeout(150)
    box.locator("input").first.click(timeout=3000)
    return _shown(page, box)


def _shown(page: Page, box: Any, before: list[str] | None = None) -> list[tuple[str, bool, Any]]:
    for _ in range(20):
        page.wait_for_timeout(150)
        found = []
        for item in _list_of(page, box).locator("[data-automation-id='promptOption']").all():
            text = " ".join((item.inner_text() or "").split())
            if text:
                found.append((text, item.evaluate("e => e.closest('[data-uxi-multiselectlistitem-hassidecharm]')?.dataset.uxiMultiselectlistitemHassidecharm === 'true'"), item))
        if found and [text for text, _, _ in found] != before:
            return found
    return []


def multiselect_options(page: Page, key: str) -> list[str]:
    """What a search list offers. “Social Media: LinkedIn” is LinkedIn on the list behind Social Media."""
    box = page.locator(f"[data-wd-key='{key}']")
    options: list[str] = []
    try:
        if not box.count() or not box.first.get_attribute("id"):
            return []
        first = _open_list(page, box)
        for index, (text, more, _) in enumerate(first):
            if not more or len(first) > 15:
                options.append(text)
                continue
            level = first if index == 0 else _open_list(page, box)
            item = next((item for name, _, item in level if name == text), None)
            if item is None:
                continue
            item.click(timeout=3000)
            options += [f"{text}: {name}" for name, _, _ in _shown(page, box, [name for name, _, _ in level])] or [text]
        box.locator("input").first.press("Tab")
    except BrowserError:
        pass
    return list(dict.fromkeys(options))


def _pick_nested(page: Page, box: Any, value: str) -> bool:
    """Choose “Social Media: LinkedIn” by opening Social Media first."""
    chips = box.locator("[data-automation-id='selectedItem']")
    group, _, wanted = (part.strip() for part in value.partition(": "))
    try:
        level = _open_list(page, box)
        item = next((item for text, more, item in level if more and text.casefold() == group.casefold()), None)
        if item is None or not wanted:
            return False
        item.click(timeout=3000)
        inner = [item for text, _, item in _shown(page, box, [text for text, _, _ in level]) if text.casefold() == wanted.casefold()]
        if len(inner) != 1:
            return False
        inner[0].click(timeout=3000)
        for _ in range(12):
            page.wait_for_timeout(150)
            if any(" ".join(text.split()).casefold() == wanted.casefold() for text in chips.all_inner_texts()):
                return True
        return False
    except BrowserError:
        return False
    finally:
        try:
            box.locator("input").first.press("Tab", timeout=1000)
        except BrowserError:
            pass


def fill_multiselect(page: Page, field: dict[str, Any], value: str) -> bool:
    key = str(field.get("wd_key") or "")
    box = page.locator(f"[data-wd-key='{key}']")
    text = str(value or "").strip()
    if not key or not box.count() or not text:
        return False
    entries = list(dict.fromkeys(part for raw in re.split(r"[,;\n]", text) if (part := raw.strip(" []'\"“”‘’"))))
    if len(entries) > 1 and re.search(r"skill", str(field.get("label") or ""), re.I):
        # One entry each. A skill the site does not list is left out.
        done = sum([_pick_item(page, box, entry) for entry in entries[:20]]) > 0
        if done:  # Remember what was tried: the site words skills its own way and lacks some.
            box.first.evaluate("(box, text) => box.setAttribute('data-studio-entered', text)", text)
        return done
    if ": " in text and _pick_nested(page, box, text):
        box.first.evaluate("(box, text) => box.setAttribute('data-studio-entered', text)", text)
        return True
    return _pick_item(page, box, text)


def wait_ready(page: Page, timeout: float = 12) -> None:
    """Workday shows the step's title first and its questions later. Wait until the step stops changing."""
    last, same_for = None, 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            now = page.evaluate("""() => { const flow = document.querySelector('[data-automation-id^="applyFlow"]');
                return flow ? [flow.dataset.automationId, flow.querySelectorAll('input,button,textarea,select').length, flow.innerText.length] : null; }""")
        except BrowserError:
            now = None
        busy = now is not None and not now[1] and now[2] < 200
        same_for = same_for + 1 if now == last and not busy else 0
        last = now
        if same_for >= (3 if now else 6):
            return
        page.wait_for_timeout(200)


def fill_date(page: Page, field: dict[str, Any], value: str) -> bool:
    parsed = parse_date_value(value)
    if parsed is None:
        return False
    key = str(field.get("wd_key") or "")
    wrap = page.locator(f"[data-wd-key='{key}']")
    if not key or not wrap.count():
        return False
    month = wrap.locator("[data-automation-id='dateSectionMonth-input']")
    day = wrap.locator("[data-automation-id='dateSectionDay-input']")
    year = wrap.locator("[data-automation-id='dateSectionYear-input']")
    try:
        if month.count():
            month.first.fill(f"{parsed.month:02d}")
        if day.count():
            day.first.fill(f"{parsed.day:02d}")
        if year.count():
            year.first.fill(f"{parsed.year:04d}")
        page.keyboard.press("Tab")
        page.wait_for_timeout(80)
    except Exception:
        return False
    return True


def fill_field(page: Page, field: dict[str, Any], value: str) -> bool:
    kind = str(field.get("workday") or "")
    if kind == "grid":
        grid = page.locator(f'[data-wd-key="{field["wd_key"]}"]')
        boxes = grid.locator('input[type=checkbox]')
        labels = boxes.evaluate_all("es=>es.map(e=>e.labels[0].innerText.trim())")
        matches = [i for i, label in enumerate(labels) if label.casefold() == value.strip().casefold()]
        if labels != field["options"] or len(matches) != 1:
            return False
        for i in range(len(labels)):
            boxes.nth(i).set_checked(i == matches[0], timeout=2000)
        return all(boxes.nth(i).is_checked() == (i == matches[0]) for i in range(len(labels)))
    if kind == "dropdown":
        return fill_dropdown(page, field, value)
    if kind == "multiselect":
        return fill_multiselect(page, field, value)
    if kind == "date":
        return fill_date(page, field, value)
    return False


def _visible_text(page: Page, selector: str) -> str:
    loc = page.locator(selector)
    try:
        count = loc.count()
    except Exception:
        return ""
    for i in range(count):
        item = loc.nth(i)
        try:
            if item.is_visible():
                return re.sub(r"\s+", " ", (item.inner_text() or "").strip())
        except Exception:
            continue
    return ""


def step_title(page: Page) -> str:
    text = _visible_text(page, "[data-automation-id='progressBarActiveStep']")
    text = _STEP_PREFIX.sub("", text).strip()
    if text:
        return text
    text = _visible_text(page, "[data-automation-id='pageHeader']")
    if text:
        return text
    return _visible_text(page, "h2")


def next_button_label(page: Page) -> str:
    loc = page.locator(NEXT_BUTTON)
    try:
        count = loc.count()
    except Exception:
        return ""
    for i in range(count):
        item = loc.nth(i)
        try:
            if item.is_visible():
                return re.sub(r"\s+", " ", (item.inner_text() or "").strip())
        except Exception:
            continue
    return ""


def is_review_step(page: Page) -> bool:
    return "submit" in next_button_label(page).lower()


def errors(page: Page) -> list[str]:
    found: list[str] = []
    for selector in ("[data-automation-id='errorMessage']", "[data-automation-id='errorBanner']"):
        loc = page.locator(selector)
        try:
            count = loc.count()
        except Exception:
            continue
        for i in range(count):
            item = loc.nth(i)
            try:
                if not item.is_visible():
                    continue
                text = re.sub(r"\s+", " ", (item.inner_text() or "").strip())
            except Exception:
                continue
            if text and text not in found:
                found.append(text)
    return found


def click_next(page: Page) -> str:
    loc = page.locator(NEXT_BUTTON)
    try:
        count = loc.count()
    except Exception:
        return ""
    for i in range(count):
        item = loc.nth(i)
        try:
            if not item.is_visible():
                continue
            text = re.sub(r"\s+", " ", (item.inner_text() or "").strip())
        except Exception:
            continue
        if not re.fullmatch(r"next(?: step)?|save (?:and|&) continue|continue|review(?: your application)?", text, re.I):
            continue
        try:
            handle = item.element_handle(timeout=1000)
            if not handle or not handle.evaluate(r"""(el,caption) =>
                el.isConnected && el.innerText.trim().replace(/\s+/g, ' ') === caption &&
                !/submit|finish|send application|agree|consent|apply/i.test(el.ariaLabel || '')""", text):
                continue
            handle.click(timeout=4000)
            return text
        except Exception:
            continue
    return ""
