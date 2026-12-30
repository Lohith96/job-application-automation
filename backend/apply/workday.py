from __future__ import annotations

import re
from typing import Any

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
                if (!visible(grid) || !raw || !['yes|no','no|yes','full-time|part-time','part-time|full-time'].includes(options.join('|').toLowerCase())) continue;
                const chosen = options.filter((_,i) => boxes[i].checked);
                fields.push({workday:'grid',kind:'radio',wd_key:tag(grid),name:fieldName(grid),
                  label:clean(raw.replaceAll('*','')),options,value:chosen.length === 1 ? chosen[0] : '',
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
                const format = hasDay ? 'MM/DD/YYYY' : 'MM/YYYY';
                let value = '';
                if (hasDay && monthVal && dayVal && yearVal) {
                  value = monthVal.padStart(2, '0') + '/' + dayVal.padStart(2, '0') + '/' + yearVal;
                } else if (!hasDay && monthVal && yearVal) {
                  value = monthVal.padStart(2, '0') + '/' + yearVal;
                }
                fields.push({
                  workday: 'date',
                  kind: 'date',
                  input_type: 'text',
                  format,
                  wd_key: tag(wrap),
                  name: fieldName(wrap),
                  label: clean(raw.replace(/\\*/g, '')),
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
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(80)
    except Exception:
        pass
    if _option_texts(page):
        try:
            button.click(timeout=3000)
            page.wait_for_timeout(80)
        except Exception:
            pass


def dropdown_options(page: Page, key: str) -> list[str]:
    button = page.locator(f"[data-wd-key='{key}']")
    if not button.count() or button.first.is_disabled():
        return []
    try:
        button.first.click(timeout=3000)
        page.wait_for_timeout(120)
    except Exception:
        return []
    options = _option_texts(page)
    if not options:
        try:
            button.first.click(timeout=3000)
            page.wait_for_timeout(120)
        except Exception:
            pass
        options = _option_texts(page)
    _close_dropdown(page, button.first)
    return options


def fill_dropdown(page: Page, field: dict[str, Any], value: str) -> bool:
    key = str(field.get("wd_key") or "")
    button = page.locator(f"[data-wd-key='{key}']")
    if not key or not button.count():
        return False
    try:
        button.first.click(timeout=3000)
        page.wait_for_timeout(120)
    except Exception:
        return False
    options = _option_texts(page)
    if not options:
        try:
            button.first.click(timeout=3000)
            page.wait_for_timeout(120)
        except Exception:
            pass
        options = _option_texts(page)
    choose = country_option if address_key(field.get("label", "")) == "country" else choose_option
    chosen = choose(value, options or list(field.get("options") or []))
    if not chosen:
        _close_dropdown(page, button.first)
        return False
    options = page.locator("[role=option], [data-automation-id=promptOption]")
    matches = [item for item in options.all() if item.is_visible()
               and " ".join(item.inner_text().split()) == chosen]
    if len(matches) != 1:
        _close_dropdown(page, button.first)
        return False
    try:
        matches[0].click(timeout=3000)
        for _ in range(12):
            page.wait_for_timeout(120)
            current = " ".join(button.first.inner_text(timeout=500).split())
            if current == chosen and button.first.get_attribute("aria-expanded") != "true":
                return True
    except Exception:
        return False
    return False


def fill_multiselect(page: Page, field: dict[str, Any], value: str) -> bool:
    key = str(field.get("wd_key") or "")
    box = page.locator(f"[data-wd-key='{key}']")
    if not key or not box.count() or not str(value or "").strip():
        return False
    inner = box.locator("input").first
    try:
        inner.click(timeout=3000)
        inner.fill(str(value).strip())
        inner.press("Enter")
        page.wait_for_timeout(150)
    except Exception:
        return False
    options = []
    loc = page.locator("[data-automation-id=promptOption]")
    for i in range(loc.count()):
        item = loc.nth(i)
        try:
            if not item.is_visible():
                continue
            text = re.sub(r"\s+", " ", (item.inner_text() or "").strip())
        except Exception:
            continue
        if text:
            options.append((text, item))
    wanted = str(value).strip().lower()
    exact = [pair for pair in options if pair[0].lower() == wanted]
    chosen = exact[0] if exact else None
    if chosen is None:
        partial = [pair for pair in options if wanted in pair[0].lower()]
        if len(partial) == 1:
            chosen = partial[0]
    if chosen is None:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False
    try:
        chosen[1].click(timeout=3000)
        page.wait_for_timeout(120)
        page.keyboard.press("Escape")
    except Exception:
        return False
    try:
        return box.locator("[data-automation-id='selectedItem']").count() > 0
    except Exception:
        return False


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
