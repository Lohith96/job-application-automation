"""Identify visible application controls independently of the automation state."""
import re
from dataclasses import dataclass
from playwright.sync_api import Error as BrowserError

NEXT = re.compile(r"^(?:next(?: step| page)?|continue|save (?:and|&) continue|continue to next step|review your application)$", re.I)
FINAL = re.compile(r"^(?:submit(?: (?:my |the )?application)?|send application)$", re.I)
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
                "functionDeclaration": """function() {
                    if (!this.isConnected || this.disabled || this.closest('[aria-disabled=true]')) return false;
                    if (!this.matches('button, [role=button], input[type=button], input[type=submit]')) return false;
                    const caption = (this.innerText || this.value || this.textContent || '').trim();
                    if (!/^(?:next( step| page)?|continue|save (and|&) continue|continue to next step|review your application)$/i.test(caption) || /submit|finish/i.test(this.ariaLabel || '')) return false;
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
        if frame.is_detached():
            continue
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
        matches.extend(visible)
    return accessible_next(page) if not matches and pattern is NEXT else matches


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


def final_control(page):
    if controls(page, NEXT):
        return None
    buttons = controls(page, FINAL)
    if len(buttons) == 1:
        return buttons[0]
    return review_apply_control(page)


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
    return tuple(signature)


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


def click_next(page):
    buttons = controls(page, NEXT)
    if len(buttons) != 1:
        return False, "I couldn't identify one visible Next button. I left the page unchanged."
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
                if handle and handle.evaluate(r"""el => {
                    const aria = el.getAttribute('aria-label') || '';
                    const text = (el.innerText || el.value || el.textContent || '').trim();
                    const label = text || aria || el.title;
                    if (!/^next/i.test(label) && (!el.matches('button,[role=button],input[type=button],input[type=submit]') ||
                        el.closest('nav,header,[role=navigation],[role=tablist]'))) return false;
                    if (/submit|send application|finish|agree|consent|confirm|payment/i.test(aria + ' ' + label)) return false;
                    return el.isConnected && /^(?:next( step| page)?|continue|save (and|&) continue|continue to next step|review your application)$/i.test(label.trim()) &&
                        !el.closest('[disabled],[aria-disabled=true]');
                }"""):
                    break
            except BrowserError:
                continue
        else:
            return False, "Next changed or became disabled. Check required fields and open dropdowns."
        handle.click(timeout=4000)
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
    return "I can't see Next or a final submission button. Check for a dialog or a loading screen."
