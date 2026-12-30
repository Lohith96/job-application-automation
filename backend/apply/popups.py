"""A popup covering the application. Every click or keystroke behind one is lost."""
import re
from pathlib import Path

from playwright.sync_api import Error as BrowserError

from . import resume_gate
from .steps import UNSAFE

CLOSE = re.compile(r"^(?:close(?: (?:this )?(?:dialog|popup|modal|window))?|dismiss|no,? thanks?|not now|maybe later|skip(?: for now)?|got it|[x×✕✖])$", re.I)
# Only the user may answer these.
PERSONAL = re.compile(r"\b(?:agree|agreement|terms|consent|certify|signature|submit|already applied|delete|withdraw|lose|log ?out)\b", re.I)

_FIND = r"""() => {
  const shown = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  let node = document.elementFromPoint(innerWidth / 2, innerHeight / 2), popup = null;
  for (; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
    const role = node.getAttribute('role');
    const named = role === 'dialog' || role === 'alertdialog' || node.getAttribute('aria-modal') === 'true' || node.tagName === 'DIALOG';
    const styled = /modal|popup|dialog/i.test(node.id + ' ' + node.getAttribute('class')) && getComputedStyle(node).position === 'fixed';
    if (named || styled) popup = node;
  }
  if (!popup || !shown(popup) || popup.querySelector('iframe[src*=captcha]')) return null;
  const typed = e => !['hidden', 'submit', 'button', 'file', 'checkbox', 'image', 'reset'].includes(e.type) && shown(e);
  // A form inside a dialog is the application itself, or a sign-in.
  if ([...popup.querySelectorAll('input,textarea,select')].some(typed)) return null;
  if (!popup.querySelector('button,[role=button],a[href],input[type=file]')) return null;
  return popup;
}"""
_BUTTONS = "button, [role=button], input[type=button], a[href]"


def find(page):
    """The popup in front of the page, or None."""
    try:
        return page.evaluate_handle(_FIND).as_element()
    except BrowserError:
        return None


def text(popup):
    return " ".join((popup.inner_text() or "").split())[:600]


def asks_resume(popup):
    said = text(popup)
    return bool(re.search(r"\b(?:resume|résumé|cv)\b", said, re.I) and re.search(r"\b(?:upload|attach|select|choose|browse|drop)\b", said, re.I))


def unticked(popup):
    """An agreement in the popup that the user has not ticked."""
    return popup.evaluate(r"""e => [...e.querySelectorAll('input[type=checkbox]')].some(c => !c.checked)
        && /\bagree\b|terms|consent|privacy policy/i.test(e.innerText || '')""")


def buttons(popup):
    found = []
    for item in popup.query_selector_all(_BUTTONS):
        if item.is_visible() and item.is_enabled():
            caption = " ".join((item.inner_text() or item.get_attribute("value") or item.get_attribute("aria-label")
                                or item.get_attribute("title") or "").split())
            if caption and len(caption) <= 60:
                found.append((caption, item))
    return found


def attach_resume(page, popup, resume_path):
    """Give the popup the approved resume. Returns the file name used, or ''."""
    target = popup.query_selector("input[type=file]")
    if target is not None:
        chosen = resume_gate.file_for(target.get_attribute("accept"), resume_path)
        target.set_input_files(chosen)
        return Path(chosen).name
    for caption, button in buttons(popup):
        if not resume_gate.BROWSE.fullmatch(caption):
            continue
        with page.expect_file_chooser(timeout=4000) as chooser:
            button.click(timeout=3000)
        chosen = resume_gate.file_for(chooser.value.element.get_attribute("accept"), resume_path)
        chooser.value.set_files(chosen)
        return Path(chosen).name
    return ""


def close_button(popup):
    return next((button for caption, button in buttons(popup) if CLOSE.fullmatch(caption)), None)


def choices(popup):
    """Buttons the AI may pick from."""
    return [(caption, button) for caption, button in buttons(popup) if not UNSAFE.search(caption)]
