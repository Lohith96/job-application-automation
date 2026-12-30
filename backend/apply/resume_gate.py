"""Application pages whose first step is only a resume drop zone.

Ladders and similar sites hide the file input behind a "Browse Files" button and
show no text fields until a resume is uploaded, so there is no form to detect.
"""
import re
from pathlib import Path

from playwright.sync_api import Error as BrowserError

from .steps import application_frames

BROWSE = re.compile(
    r"^(?:browse(?: (?:files?|computer|device))?|(?:choose|select) (?:a )?file"
    r"|(?:upload|attach|add|choose|select)(?: your| my| a)? (?:resume|résumé|cv)(?:/cv)?)$",
    re.I,
)

_PROBE = r"""() => {
  const shown = e => {
    if (!e) return false;
    if (!e.getClientRects().length) return false;
    const s = getComputedStyle(e);
    return s.visibility !== 'hidden' && s.display !== 'none';
  };
  const text = e => String(e?.innerText || '').replace(/\s+/g, ' ').trim();
  const wantsResume = t => /\b(resume|résumé|cv)\b/i.test(t);
  const asksUpload = t => /\b(upload|drag|drop|browse|attach|choose|select)\b/i.test(t);
  const chrome = e => e.closest('header,nav,footer,[role=search],[role=banner]');
  // Text or radio answers mean this is an ordinary form, which the filler already handles.
  const typed = [...document.querySelectorAll('input,textarea,select')].filter(e =>
    !['hidden','submit','button','file','checkbox','image','reset'].includes(e.type)
    && (shown(e) || (e.type === 'radio' && shown(e.labels?.[0] || e.parentElement))) && !chrome(e)
    && !/search|keyword|job alert|chat/i.test([e.name, e.id, e.placeholder, e.ariaLabel].join(' ')));
  if (typed.length) return null;
  let input = -1;
  let area = null;
  [...document.querySelectorAll('input[type=file]')].forEach((e, i) => {
    if (input >= 0 || e.disabled || chrome(e)) return;
    if (/image/i.test(e.accept) && !/pdf|doc/i.test(e.accept)) return;
    let node = e.parentElement;
    for (let up = 0; up < 5 && node; up++, node = node.parentElement) {
      const t = text(node);
      // A hidden input inside a closed dialog has no visible drop zone around it.
      if (shown(node) && t.length < 1200 && wantsResume(t) && asksUpload(t)) { input = i; area = node; return; }
    }
  });
  if (input < 0) {
    // Some drop zones create the file input only after the button is clicked.
    area = [...document.querySelectorAll('div,section,label,form')].find(e => {
      const t = text(e);
      return t.length < 400 && shown(e) && wantsResume(t) && /drag\b.{0,20}\bdrop|drop your/i.test(t);
    });
    if (!area) return null;
  }
  const consent = [...document.querySelectorAll('input[type=checkbox]')].map(e => {
    let node = e.labels?.[0] || e.parentElement;
    for (let up = 0; up < 3 && node && !text(node); up++) node = node.parentElement;
    return {checked: e.checked, text: text(node).slice(0, 240)};
  }).filter(c => /terms|\bagree\b|consent|privacy policy/i.test(c.text));
  return {input, consent};
}"""


def find(page):
    """Return the resume drop zone as {frame, input, consent}, or None."""
    for frame in [*page.frames[:1], *application_frames(page)]:
        try:
            if frame.locator("input[type=password]:visible").count():
                continue
            result = frame.evaluate(_PROBE)
        except BrowserError:
            continue
        if result:
            return {**result, "frame": frame}
    return None


def pending_consent(gate):
    """Agreements the user has not ticked. The app never ticks these itself."""
    return [item["text"] for item in gate["consent"] if not item["checked"]]


def accepted_consent(gate):
    return [item["text"] for item in gate["consent"] if item["checked"]]


def file_for(accept, resume_path):
    """Use the matching PDF when the site refuses Word files."""
    path = Path(resume_path)
    allowed = str(accept or "").casefold()
    if path.suffix.casefold() == ".pdf" or not allowed or "pdf" not in allowed:
        return str(path)
    if re.search(r"\.docx|wordprocessingml|\*/\*", allowed):
        return str(path)
    pdf = path.with_suffix(".pdf")
    return str(pdf) if pdf.is_file() else str(path)


def attach(page, gate, resume_path):
    """Give the approved resume to the drop zone. Returns the file name used, or ''."""
    frame = gate["frame"]
    if gate["input"] >= 0:
        target = frame.locator("input[type=file]").nth(gate["input"])
        chosen = file_for(target.get_attribute("accept"), resume_path)
        target.set_input_files(chosen)
        return Path(chosen).name
    for button in frame.locator("button:visible, [role=button]:visible, label:visible, a:visible").all():
        if not BROWSE.fullmatch(" ".join((button.inner_text() or "").split())):
            continue
        try:
            with page.expect_file_chooser(timeout=4000) as chooser:
                button.click(timeout=3000)
        except BrowserError:
            return ""
        accept = chooser.value.element.get_attribute("accept")
        chosen = file_for(accept, resume_path)
        chooser.value.set_files(chosen)
        return Path(chosen).name
    return ""


def shows_file(gate, name):
    """True while the drop zone still displays the file it was given."""
    try:
        return bool(gate["frame"].evaluate(
            """name => (document.body.innerText || '').includes(name) ||
                [...document.querySelectorAll('input[type=file]')].some(e => e.files[0]?.name === name)""",
            name,
        ))
    except BrowserError:
        return False


def upload_error(gate):
    try:
        return gate["frame"].evaluate(r"""() => {
            const e = [...document.querySelectorAll('[role=alert],[class*=error i],[aria-live]')].find(e =>
                e.getClientRects().length && /fail|error|unable|could ?n.t|unsupported|too large|try again|invalid/i.test(e.innerText || ''));
            return e ? e.innerText.replace(/\s+/g, ' ').trim().slice(0, 200) : '';
        }""")
    except BrowserError:
        return ""
