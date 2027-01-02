"""Address labels and Chromium accessibility fallback for component-based forms."""
import re
from playwright.sync_api import Error as BrowserError

from .questions import CHOSEN_JS, PHONE_CODE, PHONE_CODE_JS, is_phone_code, unnamed


def address_key(label):
    text = re.sub(r"[*:]+|\((?:required|optional)\)", "", label.lower()).strip()
    text = re.sub(r"^(?:home|current|mailing|residential) ", "", re.sub(r"[-_/\s]+", " ", text))
    for key, pattern in (
        ("address2", r"(?:street )?address ?(?:line ?)?2|apt|apartment|suite"),
        ("address", r"(?:street )?address(?: ?(?:line ?)?1)?|street"),
        ("city", r"city(?: town)?|town"),
        ("postal", r"(?:zip )?(?:code )?postal(?: code)?(?: zip(?: code)?)?|zip(?: code)?|postcode(?: zip)?"),
        ("state", r"state(?: (?:or )?(?:province|region))*|province"),
        ("country", r"country(?: region)?"),
    ):
        if re.fullmatch(pattern, text):
            return key
    return ""


def asks_postal(label):
    """“Please provide the zip code of your current, permanent address.” is the postal code box, worded as a sentence."""
    return bool(re.fullmatch(r"(?:please )?(?:provide|enter|list|share|what is|what's) (?:the |your )?(?:(?:current|home|residential) )?(?:zip|postal)(?:/postal)?(?: ?code)?"
                             r"(?: (?:of|for|where) (?:your (?:(?:current|permanent|home|primary|residential)[, ]+(?:and |or )?)*(?:address|residence|home)|you (?:currently )?(?:live|reside)))?",
                             re.sub(r"\s+", " ", str(label or "")).strip(" *:?.").lower()))


# A menu whose caption is only written near it. Returns that caption and what the closed menu shows.
UNLINKED_CHOICE = r"""function() {
    const clean = (text) => String(text || '').replace(/\s+/g, ' ').trim();
    if (!this.getClientRects || !this.getClientRects().length || this.matches('select,textarea')) return null;
    const typed = this.matches('input');
    const controls = 'input:not([type=hidden]),select,textarea,[role=combobox]';
    let label = '';
    for (let node = this.parentElement, depth = 0; node && depth < 6 && !label; node = node.parentElement, depth++) {
        if ([...node.querySelectorAll(controls)].some((el) => el !== this && !this.contains(el))) break;
        const near = [...node.querySelectorAll('label,legend,[class*=label i],[class*=question i]')].filter((el) =>
            !el.contains(this) && !this.contains(el) && el.getClientRects().length && clean(el.innerText).length > 2
            && (el.compareDocumentPosition(this) & Node.DOCUMENT_POSITION_FOLLOWING));
        if (near.length) label = clean(near[0].innerText);
        else if (depth < 4) {
            for (let before = node.previousElementSibling; before && !label; before = before.previousElementSibling) {
                if (before.querySelector(controls) || before.matches(controls)) break;
                const text = clean(before.innerText);
                if (before.getClientRects().length && !before.matches('button,a,svg') && text.length > 2 && text.length < 160) label = text;
            }
        }
    }
    let shown = '';
    if (typed) {
        // The chosen option is often written beside the search box, which stays empty.
        for (let node = this.parentElement, depth = 0; node && depth < 5 && !shown && node.querySelectorAll(controls).length < 2; node = node.parentElement, depth++)
            shown = clean(node.querySelector('[class*=single-value i],[class*=singlevalue i]')?.innerText);
        return {label, typed, value: /^(?:please )?(?:select|choose)\b/i.test(shown) ? '' : shown};
    }
    const walk = document.createTreeWalker(this, NodeFilter.SHOW_TEXT);
    while (walk.nextNode())
        if (!walk.currentNode.parentElement.closest('[role=listbox],[role=option],[role=menu],[aria-hidden=true],style,script')) shown += ' ' + walk.currentNode.data;
    return {label, typed, value: clean(shown)};
}"""


def address_fields(page, *, include_choices=False, include_text=False):
    """Use the accessibility tree to reach inputs missing from querySelectorAll."""
    try:
        client = page.context.new_cdp_session(page)
        try:
            nodes = client.send("Accessibility.getFullAXTree")["nodes"]
            # React Select clears its search box after committing an option.
            if page.locator(".select__single-value, .select__multi-value").count():
                for node in nodes:
                    if node.get("role", {}).get("value") != "combobox" or not node.get("backendDOMNodeId"):
                        continue
                    try:
                        selected = _node_call(client, node["backendDOMNodeId"], "function(){return " + CHOSEN_JS + "(this)}")
                        if selected:
                            node["value"] = {"value": selected}
                    except BrowserError:
                        continue
            for node in nodes if include_choices else []:
                name = str(node.get("name", {}).get("value") or "").strip()
                if (node.get("ignored") or node.get("role", {}).get("value") not in {"combobox", "ComboBoxGrouping", "ComboBoxMenuButton"}
                        or not node.get("backendDOMNodeId") or not unnamed(name)):
                    continue
                try:
                    near = _node_call(client, node["backendDOMNodeId"], UNLINKED_CHOICE)
                except BrowserError:
                    continue
                # A search box with no name at all is read with the other inputs.
                if near and (name if near["typed"] else near["label"] or name):
                    node["name"], node["unlinked"] = {"value": near["label"] or name}, True
                    if near["value"] or not near["typed"]:
                        node["value"] = {"value": near["value"]}
            for node in nodes:
                # The month, day and year inside the browser's own date box are not questions.
                if node.get("role", {}).get("value") == "spinbutton" and node.get("backendDOMNodeId") and not node.get("ignored"):
                    try:
                        if _node_call(client, node["backendDOMNodeId"], "function(){return this.getRootNode().host?.localName === 'input'}"):
                            node["ignored"] = True
                    except BrowserError:
                        continue
            for node in nodes:
                name = str(node.get("name", {}).get("value") or "").strip(" *:")
                if node.get("ignored") or not node.get("backendDOMNodeId") or node.get("role", {}).get("value") not in _CHOICE_ROLE_RANK or not re.fullmatch(r"country(?: code)?", name, re.I):
                    continue
                try:
                    if _node_call(client, node["backendDOMNodeId"], "function(){return " + PHONE_CODE_JS + "(this)}"):
                        node["name"] = {"value": PHONE_CODE}
                except BrowserError:
                    continue
        finally:
            client.detach()
    except (BrowserError, AttributeError):
        return []
    result = []
    for node in nodes:
        role = node.get("role", {}).get("value")
        if node.get("ignored") or role not in {"textbox", "spinbutton", "combobox", "ComboBoxGrouping", "ComboBoxMenuButton"}:
            continue
        props = {p["name"]: p["value"].get("value") for p in node.get("properties", [])}
        raw = node.get("name", {}).get("value", "").strip()
        label = raw.strip(" *:")
        if re.fullmatch(r"(search|select|textbox)(?:\.{3}|…)?", label, re.I):
            continue
        key = address_key(label)
        region = key in {"country", "state"}
        choice = role not in {"textbox", "spinbutton"} or props.get("hasPopup") == "listbox"
        if props.get("autocomplete") in {"list", "both"}:
            choice = True
        generic = include_choices and choice and not region and bool(label)
        text_field = include_text and not choice and role in {"textbox", "spinbutton"} and bool(label)
        if not (key or generic or text_field) or not node.get("backendDOMNodeId") or props.get("hidden"):
            continue
        if not region and not generic and not text_field and (choice or props.get("disabled") or props.get("readonly")):
            continue
        if text_field and (props.get("disabled") or props.get("readonly") or re.search(r"\b(search|password)\b", label, re.I)):
            continue
        required = bool(props.get("required") or "*" in raw or "(required)" in raw.lower())
        value = str(node.get("value", {}).get("value") or "").strip()
        if value.lower() in {"not selected", "select", "select...", "please select", "no data", "no selection"} or re.fullmatch(r"[-–—.\s]+", value):
            value = ""
        result.append(dict(kind="select" if choice else "text", label=label, name="", required=required,
                           optional=not required, value=value, expanded=bool(props.get("expanded")),
                           disabled=bool(props.get("disabled")), managed_choice=choice,
                           address_node=node["backendDOMNodeId"], role=role, **({"unlinked": True} if node.get("unlinked") else {})))
    return result


def fill_address(page, field, value):
    """Only write to a unique, still-visible input with the same accessible name."""
    matches = [f for f in address_fields(page, include_text=True) if f["label"] == field["label"]]
    if field.get("address_node") and not matches:
        matches = [f for f in address_fields(page, include_text=True) if f["address_node"] == field["address_node"]]
    if len(matches) != 1 or matches[0]["address_node"] != field.get("address_node", matches[0]["address_node"]):
        return False
    field = matches[0]
    client = page.context.new_cdp_session(page)
    try:
        obj = client.send("DOM.resolveNode", {"backendNodeId": field["address_node"]})
        result = client.send("Runtime.callFunctionOn", {
            "objectId": obj["object"]["objectId"],
            "arguments": [{"value": value}],
            "functionDeclaration": """function(value) {
                if (!this.isConnected || !this.matches('input,textarea') || this.disabled ||
                    this.readOnly || !this.getClientRects().length ||
                    !['text','textarea','number','tel'].includes(this.type)) return false;
                if (this.value === value) return true;
                this.focus();
                const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(this), 'value').set;
                setter.call(this, value);
                this.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
                this.dispatchEvent(new Event('change', {bubbles:true, composed:true}));
                this.blur();
                return this.value === value;
            }""", "returnByValue": True,
        })
        return result.get("result", {}).get("value") is True
    except BrowserError:
        return False
    finally:
        client.detach()


def _node_call(client, node, script, value=""):
    obj = client.send("DOM.resolveNode", {"backendNodeId": node})
    result = client.send("Runtime.callFunctionOn", {
        "objectId": obj["object"]["objectId"], "functionDeclaration": script,
        "arguments": [{"value": value}], "returnByValue": True,
    })
    return result.get("result", {}).get("value")


_CHOICE_ROLE_RANK = {"combobox": 0, "textbox": 1, "ComboBoxMenuButton": 2, "spinbutton": 3, "ComboBoxGrouping": 4}


def _best_choice(fields):
    usable = [field for field in fields if field.get("address_node") and not field.get("disabled")]
    if not usable:
        usable = [field for field in fields if field.get("address_node")]
    if not usable:
        return None
    usable.sort(key=lambda field: _CHOICE_ROLE_RANK.get(field.get("role"), 5))
    best_rank = _CHOICE_ROLE_RANK.get(usable[0].get("role"), 5)
    top = [field for field in usable if _CHOICE_ROLE_RANK.get(field.get("role"), 5) == best_rank]
    return top[0] if len(top) == 1 else None


def _region(page, key):
    fields = [f for f in address_fields(page) if address_key(f["label"]) == key]
    if len(fields) == 1:
        return fields[0]
    return _best_choice(fields)


def is_country_label(label):
    return address_key(label) == "country" or is_phone_code(label) or label.strip(" *:").casefold() == "country of residence"


def country_name(value):
    name = " ".join(str(value or "").casefold().split())
    name = re.sub(r"(?<=[^\W\d])[ .]*\(?\+\d[\d -]*\)?$", "", name)  # United States +1
    if name in {"us", "usa", "u.s.", "u.s.a.", "united states of america"}:
        return "united states"
    return name


def country_option(value, options):
    matches = [item for item in options if country_name(item) == country_name(value)]
    return matches[0] if len(matches) == 1 else ""


def choice_matches(field, value):
    current = str(field.get("value") or "").strip()
    wanted = str(value or "").strip()
    if not wanted or field.get("expanded") or field.get("disabled") or not current:
        return False
    if is_phone_code(field.get("label")) and re.fullmatch(r"\+\d+", current) and (code := re.search(r"\+\d+(?=\)?$)", wanted)):
        return code[0] == current  # The closed menu shows only +1.
    if is_country_label(field.get("label", "")):
        return country_name(current) == country_name(wanted)
    if current.casefold() == wanted.casefold():
        return True
    from .easy_apply import option_matches
    return option_matches(current, wanted)


def _click_option(client, page, node_id, value):
    # SAP dropdowns can require a pointer-down before input blur. Use the
    # center of the verified option only when it is actually hit-testable.
    point = _node_call(client, node_id, r"""function(value) {
        if (!this.isConnected || this.disabled || !this.getClientRects().length ||
            this.closest('[aria-disabled=true]')) return null;
        const text = (this.innerText || this.textContent || this.ariaLabel || '').trim();
        if (text.replace(/\s+/g, ' ').toLowerCase() !== value.toLowerCase()) return null;
        this.scrollIntoView({block:'nearest',behavior:'instant'});
        const r = this.getBoundingClientRect();
        const x = r.x + r.width/2, y = r.y + r.height/2;
        let node = this;
        while (node) {
            const root = node.getRootNode();
            if (!node.contains(root.elementFromPoint(x,y))) return null;
            node = root.host;
        }
        return [x,y];
    }""", value)
    if not point:
        return False
    page.mouse.click(*point)
    return True


def in_application_form(page, field):
    """Limit extra accessibility-only controls to form content."""
    client = page.context.new_cdp_session(page)
    try:
        return bool(_node_call(client, field["address_node"], """function(among){
            let form = false;
            for(let el=this; el; el=el.parentElement || el.getRootNode().host) {
                if(el.matches('header,nav,footer,[role=search],[role=banner]')) return false;
                if(el.matches('form,[role=form]')) form=true;
                // Some sites use no form element. A captioned menu among other answer boxes is still part of the form.
                if(among && !form && el !== document.body && [...el.querySelectorAll('input,textarea,select')].filter(i =>
                    !/^(hidden|submit|button|search|checkbox)$/.test(i.type) && i.getClientRects().length).length > 1) form=true;
            }
            return form;
        }""", bool(field.get("unlinked"))))
    except BrowserError:
        return False
    finally:
        client.detach()


def _unique_choice(page, label, node=None):
    matches = [f for f in address_fields(page, include_choices=True)
               if f["label"] == label and f["managed_choice"]]
    if node and (same := [f for f in matches if f["address_node"] == node]):
        return same[0]
    if len(matches) == 1:
        return matches[0]
    return _best_choice(matches)


def _read_select_options(client, node):
    return _node_call(client, node, """function() {
        const select = this.tagName === 'SELECT' ? this : (this.querySelector && this.querySelector('select'));
        if (!select) return [];
        return [...select.options].map(o => (o.label || o.text || o.value || '').trim()).filter(Boolean);
    }""") or []


def _read_open_options(page):
    try:
        return page.evaluate("""() => {
            const clean = (text) => String(text || '').replace(/\\s+/g, ' ').trim();
            const skip = (text) => !text || /^(select|select one|please select|no selection|no data)$/i.test(text);
            const visible = (el) => {
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
            };
            const roots = [document, ...[...document.querySelectorAll('*')].map(el => el.shadowRoot).filter(Boolean)];
            const options = [];
            for (const root of roots) {
                for (const el of root.querySelectorAll('[role=option], [role=menuitem], [role=listboxoption], li[role=option], .rcmpaginatedselectitem, [class*="paginatedselect"] li')) {
                    if (!visible(el)) continue;
                    const text = clean(el.getAttribute('title') || (el.querySelector('a') && (el.querySelector('a').getAttribute('title') || el.querySelector('a').innerText)) || el.innerText || el.textContent);
                    if (!skip(text) && !options.includes(text)) options.push(text);
                }
            }
            return options;
        }""") or []
    except BrowserError:
        return []


# None means no ownership information. An empty list means the linked menu
# is still loading, so unrelated page options must not be used.
OWNED_OPTIONS = r"""function() {
    const ids = this.getAttribute('aria-controls') || this.getAttribute('aria-owns');
    if (!ids) return null;
    const values = [];
    for (const id of ids.split(/\s+/)) {
        const menu = this.getRootNode().getElementById(id) || this.ownerDocument.getElementById(id);
        if (!menu) continue;
        for (const item of menu.querySelectorAll('[role=option],[role=menuitem],[role=listboxoption]')) {
            if (!item.getClientRects().length || item.matches('[aria-disabled=true],:disabled')
                || getComputedStyle(item).visibility === 'hidden') continue;
            const text = (item.innerText || item.getAttribute('aria-label') || '').replace(/\s+/g,' ').trim();
            if (text && !values.includes(text)) values.push(text);
        }
    }
    return values;
}"""


def _open_for_real(client, page, node):
    """Some menus ignore a scripted press and open only for the mouse. Waiting on them cost seconds for every question."""
    page.wait_for_timeout(50)
    at = _node_call(client, node, """function() {
        if (!this.isConnected || !this.matches('[role=combobox]') || this.getAttribute('aria-expanded') !== 'false' || window.top !== window) return null;
        this.scrollIntoView({block:'center', behavior:'instant'});
        const box = this.closest('.select__value-container') || this, r = box.getBoundingClientRect();
        const x = r.x + Math.min(r.width / 2, 40), y = r.y + r.height / 2;
        let hit = document.elementFromPoint(x, y);
        while (hit && hit.shadowRoot && hit.shadowRoot.elementFromPoint(x, y) && hit.shadowRoot.elementFromPoint(x, y) !== hit) hit = hit.shadowRoot.elementFromPoint(x, y);
        return hit && (box.contains(hit) || hit.contains(box)) ? [x, y] : null;
    }""")
    if at:
        page.mouse.click(at[0], at[1])


def place_option(value, options, near=()):
    """The one line such as “89101, Las Vegas, Washoe, NV” for a saved ZIP code or city. Empty unless it is certain."""
    parts = lambda option: [part.strip().casefold() for part in str(option).split(",")]
    hits = [option for option in options if len(parts(option)) > 1 and parts(option)[0] == str(value).strip().casefold()]
    close = [option for option in hits if all(str(word).strip().casefold() in parts(option) for word in near if str(word).strip())]
    return close[0] if len(close) == 1 else ""


def pick_place(page, field, value, near=()):
    """Type a saved ZIP code or city into a menu of places, and choose the line that matches the rest of the address."""
    client, node = page.context.new_cdp_session(page), field["address_node"]
    try:
        focused = _node_call(client, node, """function() {
            if (!this.isConnected || !this.matches('input:not([readonly])') || this.disabled) return false;
            this.focus(); this.select(); return this.getRootNode().activeElement === this;
        }""")
        if not focused:
            return False
        page.keyboard.insert_text(str(value))
        for turn in range(16):
            page.wait_for_timeout(150)
            option = place_option(value, _node_call(client, node, OWNED_OPTIONS) or [], near)
            at = option and _node_call(client, node, r"""function(wanted) {
                const clean = e => (e.innerText || '').replace(/\s+/g, ' ').trim();
                for (const id of (this.getAttribute('aria-controls') || this.getAttribute('aria-owns') || '').split(/\s+/)) {
                    const item = [...(document.getElementById(id)?.querySelectorAll('[role=option]') || [])].find(e => clean(e) === wanted);
                    if (!item) continue;
                    item.scrollIntoView({block:'nearest', behavior:'instant'});
                    const r = item.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
                    return item.contains(document.elementFromPoint(x, y)) ? [x, y] : null;
                }
                return null;
            }""", option)
            if at:
                page.mouse.click(*at)
                page.wait_for_timeout(600)  # The site now fills the city, state and county itself.
                shown = _unique_choice(page, field["label"], node) or _unique_choice(page, field["label"])
                return str((shown or {}).get("value") or "").split(",")[0].strip().casefold() == str(value).strip().casefold()
        _node_call(client, node, "function(typed) { if (this.value === typed) { this.value = ''; this.dispatchEvent(new Event('input', {bubbles:true})); } this.blur(); }", str(value))
        return False
    except BrowserError:
        return False
    finally:
        client.detach()


def choice_options(page, field, hint=""):
    """Open a choice control, read the portal options, then close it."""
    label = str((field or {}).get("label") or "")
    current = field if field.get("address_node") else _unique_choice(page, label)
    if (not current or not current.get("address_node")) and address_key(label) in {"country", "state"}:
        current = _region(page, address_key(label))
    if not current or not current.get("address_node"):
        current = _unique_choice(page, label)
    if not current or not current.get("address_node"):
        return []
    client = page.context.new_cdp_session(page)
    try:
        opened = _node_call(client, current["address_node"], """function() {
            const control = (this.tagName === 'SELECT' || this.matches('input,[role=combobox],button'))
                ? this
                : (this.querySelector && this.querySelector('select, input, [role=combobox], button')) || this;
            if (!control.isConnected || control.disabled || !control.getClientRects().length) return false;
            if (control.tagName === 'SELECT') return 'select';
            control.focus();
            if (control.closest('.select__value-container') && control.getAttribute('aria-expanded') !== 'true')
                control.dispatchEvent(new MouseEvent('mousedown', {bubbles:true, button:0}));
            if (control.getAttribute('aria-expanded') !== 'true') control.click();
            const button = control.parentElement && control.parentElement.querySelector('button[type=button].rcmpaginatedselectbutton, button[type=button][aria-haspopup=listbox]');
            if (button && button !== control && control.getAttribute('aria-expanded') !== 'true') button.click();
            return control.matches('input:not([readonly])') ? 'editable' : 'popup';
        }""")
        if opened == "select":
            return [option for option in _read_select_options(client, current["address_node"]) if option]
        if not opened:
            nested = _read_select_options(client, current["address_node"])
            return nested
        options = []
        _open_for_real(client, page, current["address_node"])
        for attempt in range(16):
            page.wait_for_timeout(120 if attempt else 40)
            options = _node_call(client, current["address_node"], OWNED_OPTIONS)
            if options is None:
                nodes = client.send("Accessibility.getFullAXTree")["nodes"]
                options = []
                for node in nodes:
                    if node.get("ignored") or not node.get("backendDOMNodeId"):
                        continue
                    role = node.get("role", {}).get("value")
                    if role not in {"option", "menuitem", "listboxoption"}:
                        continue
                    text = str(node.get("name", {}).get("value") or "").strip()
                    if text and text not in options and text.lower() not in {"select", "select one", "please select", "no selection", "no data"}:
                        options.append(text)
                for text in _read_open_options(page):
                    if text not in options:
                        options.append(text)
            if options:
                break
            if hint and attempt in {2, 8} and opened == "editable":
                focused = _node_call(client, current["address_node"], """function() {
                    const control = this.matches('input') ? this : (this.querySelector && this.querySelector('input'));
                    if (!control || control.readOnly || control.disabled) return false;
                    control.focus();
                    control.select();
                    return control.getRootNode().activeElement === control;
                }""")
                if focused:
                    page.keyboard.insert_text(str(hint))
        try:
            page.keyboard.press("Escape")
            # Some menus ignore Escape. One left open would be taken for the one the user is looking at.
            # Others fold away slowly, and opening them again half closed leaves them stuck.
            for attempt in range(12):
                page.wait_for_timeout(80)
                if not _node_call(client, current["address_node"], """function(press) {
                    if (!this.isConnected || !this.matches('[role=combobox]:not(input),button')) return false;
                    if (press && this.getAttribute('aria-expanded') === 'true') this.click();
                    const id = this.getAttribute('aria-controls') || this.getAttribute('aria-owns');
                    const menu = id && this.getRootNode().getElementById(id);
                    return this.getAttribute('aria-expanded') === 'true' || !!(menu && menu.getClientRects().length);
                }""", attempt == 2):
                    break
        except BrowserError:
            pass
        return options
    except BrowserError:
        return []
    finally:
        client.detach()


def select_choice(page, label, value, node=None):
    # Re-read after parent changes, which can replace or enable this control.
    for _ in range(16):
        field = _unique_choice(page, label, node)
        if field and not field["disabled"]:
            return choice_matches(field, value) or _choose(page, field, value)
        page.wait_for_timeout(150)
    return False


def _choose(page, field, value):
    """Commit the exact visible option, not the first prefix match."""
    client = page.context.new_cdp_session(page)
    try:
        outcome = _node_call(client, field["address_node"], """function(value) {
            const control = (this.tagName === 'SELECT' || this.matches('input,[role=combobox],button'))
                ? this
                : (this.querySelector && this.querySelector('select, input, [role=combobox], button')) || this;
            if (!control.isConnected || control.disabled || control.getAttribute('aria-disabled') === 'true'
                || !control.getClientRects().length) return false;
            if (control.tagName === 'SELECT') {
                const options = [...control.options].filter(o => !o.disabled &&
                    o.label.trim().toLowerCase() === value.toLowerCase());
                if (options.length !== 1) return false;
                control.selectedIndex = options[0].index;
                for (const type of ['input','change'])
                    control.dispatchEvent(new Event(type, {bubbles:true, composed:true}));
                return 'selected';
            }
            control.focus();
            if (control.closest('.select__value-container') && control.getAttribute('aria-expanded') !== 'true')
                control.dispatchEvent(new MouseEvent('mousedown', {bubbles:true, button:0}));
            if (control.getAttribute('aria-expanded') !== 'true') control.click();
            const button = control.parentElement && control.parentElement.querySelector('button[type=button].rcmpaginatedselectbutton, button[type=button][aria-haspopup=listbox]');
            if (button && button !== control && control.getAttribute('aria-expanded') !== 'true') button.click();
            return control.matches('input:not([readonly])') ? 'editable' : 'popup';
        }""", value)
        if not outcome:
            return False
        if outcome != "selected":
            _open_for_real(client, page, field["address_node"])
            for attempt in range(24):
                page.wait_for_timeout(150 if attempt else 50)
                nodes = client.send("Accessibility.getFullAXTree")["nodes"]
                options = [n for n in nodes if not n.get("ignored") and n.get("backendDOMNodeId")
                           and n["role"]["value"] in {"option", "menuitem", "listboxoption"}
                           and n.get("name", {}).get("value", "").strip().casefold() == value.casefold()]
                # Restrict portal-rendered menus to the owning control when linked.
                if options:
                    owned = _node_call(client, field["address_node"], """function(){
                        return this.getAttribute('aria-controls') || this.getAttribute('aria-owns') || '';
                    }""")
                    if owned:
                        options = [o for o in options if _node_call(client, o["backendDOMNodeId"],
                            r"""function(ids){
                                for(let el=this; el; el=el.parentElement || el.getRootNode().host)
                                    if(el.id && ids.split(/\s+/).includes(el.id)) return true;
                                return false;
                            }""", owned)]
                if len(options) == 1 and _click_option(client, page, options[0]["backendDOMNodeId"], value):
                    # A menu that keeps several choices would keep the old answer too.
                    _node_call(client, field["address_node"], """function(value) {
                        const box = this.closest('[class*=value-container i]');
                        for (const chip of box ? [...box.querySelectorAll('[class*=multi-value]')] : []) {
                            const label = chip.querySelector('[class*=multi-value__label]'), cross = chip.querySelector('[class*=multi-value__remove]');
                            if (label && cross && label.innerText.trim().toLowerCase() !== value.toLowerCase()) cross.click();
                        }
                    }""", value)
                    break
                if attempt in (2, 11) and outcome == "editable":
                    focused = _node_call(client, field["address_node"], """function() {
                        if (!this.isConnected || this.disabled || this.readOnly) return false;
                        this.focus();
                        this.select();
                        return this.getRootNode().activeElement === this;
                    }""")
                    if not focused:
                        return False
                    # Replace the entire query in one input event. Filtering
                    # must not accept a prefix such as United States Minor…
                    page.keyboard.insert_text(value)
                    if not _node_call(client, field["address_node"],
                            "function(){return this.getRootNode().activeElement===this}"):
                        continue
                    page.keyboard.press("End")
                    if attempt == 11:
                        page.keyboard.press("ArrowDown")
            else:
                # A typed filter is not a committed answer.
                if outcome == "editable":
                    _node_call(client, field["address_node"], """function(query){
                        if (this.isConnected && this.value === query &&
                            this.getRootNode().activeElement === this) {
                            this.value = '';
                            this.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
                            this.blur();
                        }
                    }""", value)
                return False
        stable = 0
        for _ in range(18):
            page.wait_for_timeout(120)
            actual = _unique_choice(page, field["label"], field.get("address_node"))
            stable = stable + 1 if actual and choice_matches(actual, value) else 0
            if stable >= 3:
                return True
        return False
    except BrowserError:
        return False
    finally:
        client.detach()


def select_region(page, key, value, country=""):
    field = _region(page, key)
    if field and choice_matches(field, value):
        return True
    if key == "country" and field and field.get("managed_choice"):
        client = page.context.new_cdp_session(page)
        try:
            labels = _read_select_options(client, field["address_node"])
            if labels:
                value = country_option(value, labels)
                if not value:
                    return False
        finally:
            client.detach()
    if key == "state":
        parent = _region(page, "country")
        if parent and parent["value"] and not parent.get("expanded"):
            # Country may already be committed while the portal fetches states.
            for _ in range(12):
                if field and not field.get("disabled"):
                    break
                page.wait_for_timeout(150)
                field = _region(page, key)
        if parent and (not field or field.get("disabled") or parent.get("expanded") or not parent["value"]):
            choice = country or parent["value"]
            if not choice or not _choose(page, parent, choice):
                return False
        for _ in range(20):
            field = _region(page, key)
            if field and not field.get("disabled"):
                break
            page.wait_for_timeout(150)
    if not field or field.get("disabled"):
        return False
    if not field.get("managed_choice"):
        return fill_address(page, field, value)
    return _choose(page, field, value)
