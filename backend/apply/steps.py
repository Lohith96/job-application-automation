"""Identify visible application controls independently of the automation state."""
import re
from dataclasses import dataclass
from playwright.sync_api import Error as BrowserError

# Shared with the page scripts below, so it must also be valid JavaScript.
_ARROW = r"[\s→›»>]*"
_NEXT_SOURCE = (
    r"^(?:(?:save(?: changes| progress)? (?:and|&|\+) )?"
    r"(?:(?:(?:go|move|continue|proceed|advance) (?:on )?(?:to )?(?:the )?)?next(?: step| page| section| question)?|continue|proceed)"
    r"|(?:continue|proceed) to (?:the )?review|review (?:your |my )?application)" + _ARROW + "$"
)
NEXT = re.compile(_NEXT_SOURCE, re.I)
FINAL = re.compile(r"^(?:(?:(?:save|finish) (?:and|&|\+) )?submit(?: (?:my |the |your )?application)?|send (?:my |the )?application"
                   r"|(?:finish|complete) (?:my |the |your )?application)" + _ARROW + "$", re.I)
# Never clicked by caption, whoever suggests it: submission, agreements, payment, leaving or undoing.
UNSAFE = re.compile(
    r"\b(?:submit|send|finish|complete|agree|accept|consent|certify|confirm|pay|payment|purchase|buy|apply|"
    r"sign|log ?in|log ?out|register|create (?:an )?account|delete|remove|withdraw|cancel|back|previous|exit|quit|close|share|"
    r"upload|browse|for later)\b", re.I)
_BUTTONS = ("button:visible, [role=button]:visible, input[type=button]:visible, input[type=submit]:visible, "
            "a[href]:visible, ui5-button:visible, .sapMBtn:visible")
APPLY_TO_JOB = re.compile(r"^apply to (?:this |the )?(?:job|position|role)$", re.I)
BACK = re.compile(r"^(?:back|previous)$", re.I)
BACK_STEP = re.compile(r"^[\s←‹<«]*(?:go )?(?:back|previous)(?: (?:to )?(?:the )?(?:previous )?(?:step|page|section))?$", re.I)
SAVE = re.compile(r"^save$", re.I)
REVIEW_APPLY = re.compile(r"^apply$", re.I)
REVIEW_CLOSE = re.compile(r"^close$", re.I)


def requests_next(message):
    text = message.casefold().strip(" .!?")
    if re.search(r"\b(?:don['’]?t|do not|never|avoid|stop|without|shouldn't)\b", text):
        return False
    return bool(re.fullmatch(r"(?:please )?next(?: step)?(?: please)?", text)
                or re.search(r"\b(?:click(?:ing)?|press(?:ing)?|tap|hit|go(?: to)?|move to|advance to|proceed to) (?:on )?(?:the )?[‘’'\"“]?next\b", text))


@dataclass
class AccessibleNext:
    """A Chromium accessibility button inside a closed web component."""
    page: object
    node_id: int
    disabled: bool

    def is_enabled(self):
        return not self.disabled

    def activate(self):
        client = self.page.context.new_cdp_session(self.page)
        try:
            node = client.send("DOM.resolveNode", {"backendNodeId": self.node_id})
            # Check caption, visibility, occlusion and identity again on the
            # original node, so a changed footer cannot turn Next into Submit.
            result = client.send("Runtime.callFunctionOn", {
                "objectId": node["object"]["objectId"],
                "arguments": [{"value": _NEXT_SOURCE}],
                "functionDeclaration": """function(pattern) {
                    if (!this.isConnected || this.disabled || this.closest('[aria-disabled=true]')) return false;
                    if (!this.matches('button, [role=button], input[type=button], input[type=submit]')) return false;
                    const caption = (this.innerText || this.value || this.textContent || '').trim();
                    if (!new RegExp(pattern, 'i').test(caption) || /submit|finish/i.test(this.ariaLabel || '')) return false;
                    this.scrollIntoView({block:'nearest'});
                    const r = this.getBoundingClientRect();
                    const x = r.x + r.width/2, y = r.y + r.height/2;
                    if (!r.width || !r.height) return false;
                    let node = this;
                    while (node) {
                        const root = node.getRootNode();
                        if (!node.contains(root.elementFromPoint(x,y))) return false;
                        node = root.host;
                    }
                    this.click();
                    return true;
                }""",
                "returnByValue": True,
            })
            return result.get("result", {}).get("value") is True
        finally:
            client.detach()


def accessible_next(page):
    if not getattr(page, "context", None):
        return []
    try:
        client = page.context.new_cdp_session(page)
        try:
            nodes = client.send("Accessibility.getFullAXTree")["nodes"]
            return [
                AccessibleNext(page, node["backendDOMNodeId"], any(
                    prop["name"] == "disabled" and prop["value"].get("value")
                    for prop in node.get("properties", [])
                ))
                for node in nodes if not node.get("ignored") and node.get("backendDOMNodeId")
                and node.get("role", {}).get("value") == "button"
                and NEXT.fullmatch(node.get("name", {}).get("value", "").strip())
            ]
        finally:
            client.detach()
    except BrowserError:
        return []


def controls(page, pattern):
    matches = []
    for frame in page.frames:
        try:
            if not frame.is_detached():
                matches.extend(_frame_controls(frame, pattern))
        except BrowserError:
            if frame == page.main_frame:
                raise
            continue  # An advert or widget frame went away while the page was loading.
    if pattern is NEXT and matches and not all(map(_worded, matches)) and len(controls(page, FINAL)) == 1:
        # A wordless “Next” beside a Submit button is the arrow of a picture carousel, not another step.
        matches = [button for button in matches if _worded(button)]
        if not matches:
            return []
    return accessible_next(page) if not matches and pattern is NEXT else matches


def _frame_controls(frame, pattern):
    # Include accessible buttons in web components and form footers inside iframes.
    buttons = frame.get_by_role("button", name=pattern)
    visible = [button for button in buttons.all() if button.is_visible()]
    if not visible:
        # UI5/SAP controls can expose a long accessible name or no role.
        # Read the rendered caption on the actionable host. Never match
        # arbitrary prose or click a fixed position in the screenshot.
        candidates = frame.locator(
            'button:visible, [role=button]:visible, input[type=button]:visible, '
            'input[type=submit]:visible, ui5-button:visible, [ui5-button]:visible, '
            '.sapMBtn:visible, [onclick]:visible, a[href]:visible, [tabindex]:visible'
        )
        indexes = candidates.evaluate_all(r"""(els, pattern) => {
            const match = new RegExp(pattern, 'i');
            return els.flatMap((el,i) => {
                const text = (el.innerText || el.value || el.textContent || el.title || '').trim();
                const aria = el.getAttribute('aria-label') || '';
                if (!match.test(text) || (/^next/i.test(text) && /submit|send application|finish/i.test(aria))) return [];
                if (els.some(other => other !== el && el.contains(other) &&
                    match.test((other.innerText || other.value || '').trim()))) return [];
                return [i];
            });
        }""", pattern.pattern)
        visible = [candidates.nth(i) for i in indexes]
    if not visible and pattern is NEXT:
        for item in frame.get_by_text(pattern).all():
            if item.is_visible() and item.evaluate("""el =>
                getComputedStyle(el).cursor === 'pointer' &&
                !el.closest('[aria-disabled=true],[disabled],[aria-label*="submit" i]')"""):
                visible.append(item)
    return visible


def _words(text):
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").replace("&", " and ").replace("+", " and ")).casefold().split())


def safe_buttons(page):
    """Visible buttons that may be clicked by name, as (caption, locator) pairs."""
    found = []
    for frame in [*page.frames[:1], *application_frames(page)]:
        try:
            buttons = frame.locator(_BUTTONS)
            captions = buttons.evaluate_all("""els => els.map(e =>
                e.closest('nav,header,footer,[role=navigation],[role=banner]') || e.disabled || e.closest('[aria-disabled=true]') ? '' :
                (e.innerText || e.value || e.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim())""")
        except BrowserError:
            continue
        for index, caption in enumerate(captions):
            if SAVE.fullmatch(caption or "") and saving_submits(page) is not None:
                continue
            if caption and len(caption) <= 60 and _words(caption) and not UNSAFE.search(caption):
                found.append((caption, buttons.nth(index)))
    return found


def named_button(page, caption):
    """The one safe button with this caption, ignoring case and punctuation."""
    wanted = _words(caption)
    if not wanted or UNSAFE.search(caption):
        return None
    matches = [button for text, button in safe_buttons(page) if _words(text) == wanted]
    return matches[0] if len(matches) == 1 else None


def mentioned_button(page, message):
    """The caption of a button the user named inside a sentence. The longest match wins."""
    said = f" {_words(message)} "
    captions = {text for text, _ in safe_buttons(page) if f" {_words(text)} " in said}
    return max(captions, key=len, default="")


def review_apply_control(page):
    """SuccessFactors review uses Apply beside Close. That is the final control, not a start-application button."""
    if controls(page, NEXT):
        return None
    apply_buttons = controls(page, REVIEW_APPLY)
    if len(apply_buttons) == 1 and apply_buttons[0].evaluate("""el =>
        el.matches('button[type=submit][data-testid=Apply]') &&
        !!el.form?.querySelector('input[type=file]')"""):
        return apply_buttons[0]
    close_buttons = controls(page, REVIEW_CLOSE)
    if len(apply_buttons) != 1 or len(close_buttons) != 1:
        return None
    try:
        text = (page.inner_text("body") or "").lower()
    except BrowserError:
        return None
    if "apply now" in text and "profile information" not in text:
        return None
    if not re.search(r"profile information|additional information|diversity information", text):
        return None
    return apply_buttons[0]


def saving_submits(page):
    """Avature and similar sites send the whole application with a plain “Save” on the last step."""
    buttons = controls(page, SAVE)
    if len(buttons) != 1 or controls(page, NEXT):
        return None
    return buttons[0] if buttons[0].evaluate(r"""el => {
        if (el.type !== 'submit' || !el.form) return false;
        const last = /\bstep (\d+) of \1\b/i.test(document.body.innerText || '');
        return last || !!el.form.querySelector('input[type=file][required],input[type=file][aria-required=true]');
    }""") else None


def last_step_apply(page):
    """“Apply to Job” starts an application on a job page and submits it beside Back on a filled-in step."""
    buttons = controls(page, APPLY_TO_JOB)
    if len(buttons) != 1 or len(controls(page, BACK)) != 1:
        return None
    fields = page.locator("input:not([type=hidden]):not([type=search]):visible, select:visible, textarea:visible")
    if fields.count():
        return buttons[0]
    # Every answer may already be saved as text. Then the two buttons share one footer.
    footer = """el => [el.parentElement, el.parentElement?.parentElement].some(box => box && box !== document.body &&
        [...box.querySelectorAll('button,[role=button]')].some(b => /^(back|previous)$/i.test(b.innerText.trim())))"""
    return buttons[0] if buttons[0].evaluate(footer) else None


def _worded(button):
    try:
        return bool((button.inner_text(timeout=1000) or button.get_attribute("value") or "").strip())
    except BrowserError:
        return True


def final_control(page):
    if controls(page, NEXT):
        return None
    buttons = controls(page, FINAL)
    if len(buttons) == 1:
        return buttons[0]
    if last := last_step_apply(page):
        return last
    return review_apply_control(page) or saving_submits(page)


def application_frames(page):
    """Ignore hidden frames, authentication widgets and unrelated page embeds."""
    for frame in page.frames:
        if frame == page.main_frame or frame.is_detached():
            continue
        try:
            if re.search(r"captcha|recaptcha|hcaptcha|turnstile|googleads|doubleclick|stripe\.com", frame.url, re.I):
                continue
            host = frame.frame_element()
            if not host.is_visible() or host.evaluate("el => el.closest('[aria-hidden=true],nav,footer,header') !== null"):
                continue
            if frame.locator("input[type=password],input[autocomplete=one-time-code]").count():
                continue
            if frame.locator("form input:visible, form select:visible, form textarea:visible, [aria-required=true]:visible, :required:visible, [role=button]:visible, button:visible").count():
                yield frame
        except BrowserError:
            continue


class Step(tuple):
    """Headings and inputs of a step, plus its wording for steps that show saved answers as plain text."""
    wording = frozenset()

    def __eq__(self, other):
        if not tuple.__eq__(self, other):
            return False
        gone, new = self.wording - getattr(other, "wording", frozenset()), getattr(other, "wording", frozenset()) - self.wording
        # One changed line is a status or a message. A step replaces its content.
        return min(len(gone), len(new)) < 2 or 5 * len(gone) < len(self.wording)

    def __ne__(self, other):
        return not self == other

    __hash__ = tuple.__hash__


def _wording(page):
    try:
        return frozenset(page.main_frame.evaluate(r"""() => {
            const lines = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            while (walk.nextNode()) {
                const text = walk.currentNode.data.replace(/\s+/g, ' ').trim(), el = walk.currentNode.parentElement;
                if (!/[a-z]{2}|\d{3}/i.test(text) || !el.getClientRects().length) continue;
                if (el.closest('script,style,noscript,button,select,textarea,nav,header,footer,[role=alert],[role=status],[role=progressbar],[aria-live],.error')) continue;
                lines.push(text.slice(0, 120));
            }
            return lines.slice(0, 400);
        }"""))
    except BrowserError:
        return frozenset()


def step_signature(page):
    # Mutable labels, validation messages and analytics frames aren't steps.
    signature = []
    for frame in [page.main_frame, *application_frames(page)]:
        try:
            shape = frame.evaluate("""() => Array.from(document.querySelectorAll(
                'h1,h2,h3,[role=heading],[aria-current=step],input:not([type=hidden]),textarea,select'
            )).filter(el=>el.getClientRects().length &&
                !el.closest('[role=alert],[aria-live],.error,[data-automation-id=errorMessage]'))
                .map(el=>el.matches('input,textarea,select') ?
                    [el.tagName,el.type,el.name,el.id,el.getAttribute('aria-label')].join(':') :
                    el.innerText.trim()).join('|')""")
            signature.append((frame.url.split("#")[0].split("?")[0], shape))
        except BrowserError:
            if not frame.is_detached():
                raise
    step = Step(signature)
    step.wording = _wording(page)
    return step


def validation_blocker(page):
    for frame in [page.main_frame, *application_frames(page)]:
        try:
            issue = frame.evaluate(r"""() => {
                const shown = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
                const bad = [...document.querySelectorAll('[aria-invalid=true],input:invalid,textarea:invalid,select:invalid')]
                    .find(e => shown(e) && !e.disabled);
                if (bad) return bad.getAttribute('aria-label') || bad.labels?.[0]?.innerText || bad.name || 'a required field';
                const error = [...document.querySelectorAll('label,[role=alert],.error,[aria-live],[data-automation-id=errorMessage]')]
                    .find(e => shown(e) && /is required|please (enter|select|provide)|invalid (input|value|format)|must be filled/i.test(e.innerText));
                return error?.innerText || '';
            }""")
            if issue:
                return "Check the employer’s validation message for " + " ".join(issue.split())[:140]
        except BrowserError:
            continue
    return ""


def click_back(page):
    """Click the step's one Back button and verify that the step changed."""
    buttons = controls(page, BACK_STEP)
    if len(buttons) != 1:
        return False, "I can't see one Back button on this step. Use the browser window to go back."
    if not buttons[0].is_enabled():
        return False, "The Back button is disabled on this step."
    before = step_signature(page)
    try:
        buttons[0].click(timeout=4000)
        for _ in range(32):
            page.wait_for_timeout(250)
            if step_signature(page) != before:
                return True, "Went back a step."
    except BrowserError:
        return False, "I couldn't go back. Check the browser for a dialog covering the page."
    return False, "Back was clicked but the page did not change steps."


def click_next(page, caption=""):
    """Click the step's Next button, or the safe button named by caption, and verify the step changed."""
    named = named_button(page, caption) if caption and not NEXT.fullmatch(caption.strip()) else None
    if named:
        return _click_named(page, caption, named)
    buttons = controls(page, NEXT)
    if len(buttons) != 1:
        return False, "I couldn't identify one visible Next button. I left the page unchanged." + button_hint(page)
    button = buttons[0]
    if not button.is_enabled():
        return False, "Next is disabled. Check required fields and the resume upload."
    before = step_signature(page)
    if isinstance(button, AccessibleNext):
        if not button.activate():
            return False, "Next is obscured or has changed. Check the application browser."
    else:
        # Re-read after a dropdown re-renders the footer, before the only click.
        for attempt in range(2):
            if attempt:
                page.wait_for_timeout(250)
                refreshed = controls(page, NEXT)
                if len(refreshed) != 1 or isinstance(refreshed[0], AccessibleNext):
                    return False, "Next is no longer uniquely visible. Check the current step."
                button = refreshed[0]
            try:
                handle = button.element_handle(timeout=1500)
                if handle and handle.evaluate(r"""(el, pattern) => {
                    const aria = el.getAttribute('aria-label') || '';
                    const text = (el.innerText || el.value || el.textContent || '').trim();
                    const label = text || aria || el.title;
                    if (!/^next/i.test(label) && (!el.matches('button,[role=button],input[type=button],input[type=submit]') ||
                        el.closest('nav,header,[role=navigation],[role=tablist]'))) return false;
                    if (/submit|send application|finish|agree|consent|confirm|payment/i.test(aria + ' ' + label)) return false;
                    return el.isConnected && new RegExp(pattern, 'i').test(label.trim()) &&
                        !el.closest('[disabled],[aria-disabled=true]');
                }""", _NEXT_SOURCE):
                    break
            except BrowserError:
                continue
        else:
            return False, "Next changed or became disabled. Check required fields and open dropdowns."
        handle.click(timeout=4000)
    return _await_step(page, before)


def _click_named(page, caption, button):
    before = step_signature(page)
    try:
        button.click(timeout=4000)
    except BrowserError:
        return False, f"I found “{caption}” but could not click it. Check for a dialog covering the page."
    advanced, note = _await_step(page, before)
    if not advanced and "did not advance" in note:
        note = f"“{caption}” was clicked but the page did not change steps."
    return advanced, note


def button_hint(page):
    captions = list(dict.fromkeys(text for text, _ in safe_buttons(page)))[:6]
    return " Buttons I can use here: " + ", ".join(f"“{text}”" for text in captions) + ". Tell me which one to click." if captions else ""


def _await_step(page, before):
    for _ in range(24):
        page.wait_for_timeout(250)
        try:
            if blocker := validation_blocker(page):
                if step_signature(page) == before:
                    return False, "Next was clicked. " + blocker
            if final_control(page) is not None:
                return True, "Clicked Next. A submission button is now visible. Review the application before approving."
            after = step_signature(page)
            if after != before and page.locator("body").inner_text().strip():
                page.wait_for_timeout(250)
                if step_signature(page) == after and not page.locator('[aria-invalid=true]:visible, [aria-busy=true]:visible').count():
                    return True, "Clicked Next and detected a new application step."
        except BrowserError:
            if page.is_closed():
                raise
    return False, "Next was clicked but the page did not advance. Check validation messages or the upload status."


def navigation_status(page):
    buttons = controls(page, NEXT)
    if len(buttons) > 1:
        return "There are multiple Next buttons. Choose the one for this step in the browser."
    if buttons:
        if buttons[0].is_enabled():
            return "An enabled Next button is visible. Type “Next” to continue without approving submission."
        return "Next is disabled. Check for missing required answers or an unfinished upload."
    final = final_control(page)
    if final is not None:
        if not final.is_enabled():
            return "The final submission button is disabled. Check required fields and uploads."
        return "The site shows a submission button. Check the live form before approving."
    return "I can't see Next or a final submission button. Check for a dialog or a loading screen." + button_hint(page)
