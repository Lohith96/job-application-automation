"""A map of the page for the AI, drawn on this computer.

It lists headings, questions, buttons, errors and progress in the order a person meets them. It never
holds what is typed or chosen, and running text is left out. No picture of the page is taken.
"""
import re

from playwright.sync_api import Error as BrowserError

from .questions import unnamed
from .steps import application_frames

# Facts about the whole page, worked out here so its text can stay here.
STATES = {
    "closed": r"no longer (?:accepting|available|open)|(?:job|position|posting|role) (?:is|has been) (?:closed|filled|removed|expired)|this job (?:has )?expired",
    "already_applied": r"\balready (?:applied|submitted)\b",
    "submitted": r"application (?:has been |was )?(?:submitted|received)|thank(?:s| you) for (?:applying|your application)",
    "working": r"\b(?:uploading|parsing|processing|please wait|loading)\b",
    "needs_correction": r"needs corrections?|missing entry for required|please (?:correct|fix)|fields? (?:is|are) required|required fields? (?:is|are) missing",
    "asks_if_finished": r"did you finish applying",
    "all_parts_needed": r"(?:open|read|complete|view) (?:every|each|all) (?:of )?(?:the )?(?:section|part|step|question|field)s?",
    "wants_resume": r"\b(?:upload|attach|drop|import|add) (?:a |an |your |my |the )?(?:resume|résumé|cv)\b",
}

_READ = r"""([buttons, popup]) => {
  const clean = t => String(t || '').replace(/\s+/g, ' ').trim();
  const shown = e => { const s = getComputedStyle(e); return e.getClientRects().length > 0 && s.visibility !== 'hidden' && s.opacity !== '0'; };
  const root = popup || document.body, out = [], used = new Set();
  const place = e => { const r = e.getBoundingClientRect(); return r.bottom < 0 ? 'above the screen' : r.top > innerHeight ? 'further down' : ''; };
  const choice = e => e.closest('[role=listbox],[role=combobox],[role=option],[role=radiogroup],select,label,[aria-haspopup=listbox]');
  const add = (kind, text, e, more) => out.push({kind, text: clean(text).slice(0, 240), place: place(e), ...more});
  const isError = e => e.matches('[role=alert],[class*=error i],[class*=invalid-feedback i],[data-automation-id*=error i],[id*=error i]');
  for (const e of root.querySelectorAll('*')) {
    if (e.closest('nav,header,footer,script,style,noscript') && !popup) continue;
    if (e.matches('[role=combobox]:not(button)') && !e.dataset.studioKey && shown(e)) { add('menu', '', e); continue; }
    const id = buttons.indexOf(e);
    if (id >= 0) { add('button', '', e, {at: id}); continue; }
    if (e.dataset.studioKey) { if (!used.has(e.dataset.studioKey)) { used.add(e.dataset.studioKey); add('question', '', e, {key: e.dataset.studioKey}); } continue; }
    if (e.matches('input[type=file]')) { add('upload', '', e, {resume: /resume|résumé|\bcv\b/i.test(clean((e.closest('div,section,form,fieldset') || e).innerText).slice(0, 400) + e.name + e.id)}); continue; }
    if (!shown(e) || choice(e) || e.closest('button,a,[contenteditable=true]')) continue;
    if (e.matches('h1,h2,h3,h4,h5,h6,[role=heading]')) { add('heading', e.innerText, e); continue; }
    if (e.closest('h1,h2,h3,h4,h5,h6,[role=heading]')) continue;
    if (isError(e) && !e.querySelector('input,select,textarea,button') && clean(e.innerText).length > 3) { if (!e.parentElement.closest('[role=alert]')) add('error', e.innerText, e); continue; }
    if ([...e.children].some(c => clean(c.innerText).length > 0 && !c.matches('b,strong,em,i,span,br'))) continue;
    const text = clean(e.innerText), own = clean([...e.childNodes].filter(n => n.nodeType === 3).map(n => n.data).join(' '));
    if (!own) continue;
    const count = text.match(/\b(?:step|page|section|part)?\s*\d{1,2}\s*(?:of|\/)\s*\d{1,2}\b(?:\s+(?:steps?|pages?|sections?|parts?|questions?|opened|done|completed?|answered|viewed|read))?/i);
    if (count) add('progress', count[0], e);
    else if (text.length < 180 && /\b(?:missing (?:entry|field|value|information)|(?:is|are) (?:required|missing|invalid)|(?:not|isn't) (?:a )?valid|invalid|cannot be (?:blank|empty)|please (?:enter|select|choose|provide|correct|fix|complete|answer)|needs? corrections?|must be|did you finish)\b/i.test(text)) add('error', text, e);
    else if (text.length < 200 && /\?\s*(?:\*|\((?:required|optional)\))?$/.test(text)) add('wording', text, e);
  }
  if (popup && !out.some(o => o.kind === 'heading')) out.unshift({kind: 'heading', text: clean(popup.getAttribute('aria-label') || popup.innerText.split('\n').find(l => clean(l).length > 2)).slice(0, 160), place: ''});
  return out;
}"""


def states(text):
    text = re.sub(r"\s+", " ", str(text or ""))
    return [name for name, pattern in STATES.items() if re.search(pattern, text, re.I)]


def build(page, fields=(), buttons=(), popup=None):
    """Entries in page order. `buttons` are {"id", "handle", "text", ...} as the assistant found them."""
    entries, placed = [], set()
    by_key = {str(field.get("node_key")): index for index, field in enumerate(fields) if field.get("node_key")}

    def question(index):
        placed.add(index)
        field = fields[index]
        return {"kind": "question", "id": f"f{index}", "text": str(field.get("label") or ""), "control": str(field.get("kind") or "text"),
                "filled": bool(str(field.get("value") or "").strip()), "required": bool(field.get("required")),
                "open": bool(field.get("expanded")), "error": bool(field.get("error") or field.get("invalid"))}

    for frame in [page.main_frame] if popup else [page.main_frame, *application_frames(page)]:
        ours = [button for button in buttons if button.get("frame") == frame]
        try:
            found = frame.evaluate(_READ, [[button["handle"] for button in ours], popup])
        except BrowserError:
            continue
        # Menus drawn by the site carry no mark. Both lists are in page order, so pair them when the numbers agree.
        loose = [i for i, field in enumerate(fields) if field.get("managed_choice") and not field.get("node_key")] if frame == page.main_frame else []
        menus = [item for item in found if item["kind"] == "menu"]
        for item, index in zip(menus, loose if len(menus) == len(loose) else []):
            item["index"] = index
        for item in found:
            if item["kind"] == "menu":
                if "index" in item:
                    entries.append({**question(item["index"]), "place": item["place"]})
            elif item["kind"] == "button":
                button = ours[item["at"]]
                entries.append({"kind": "button", "id": button["id"], "text": "(a menu)" if button.get("menu") else button["text"] or "(no text)", "disabled": bool(button.get("disabled")), "place": item["place"]})
            elif item["kind"] == "question":
                index = by_key.get(item["key"])
                if index is not None and index not in placed:
                    entries.append({**question(index), "place": item["place"]})
            else:
                entries.append(item)
    entries += [question(index) for index in range(len(fields)) if index not in placed]
    labels = {" ".join(str(field.get("label") or "").split()).casefold() for field in fields}
    kept = []
    for entry in entries:
        text = entry.get("text", "").casefold()
        if entry["kind"] in {"wording", "heading", "error"} and (not text or text in labels):
            continue
        if entry["kind"] == "question" and unnamed(entry["text"]):
            entry["text"] = "(the page does not say)"
        if kept and entry["kind"] == kept[-1]["kind"] != "question" and entry.get("text") == kept[-1].get("text") and "id" not in entry:
            continue
        kept.append(entry)
    return kept[:160]
