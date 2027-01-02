"""Keep an application on the job the user chose.

An employer link can land on a page that lists every opening. These checks find the chosen one
there, refuse a click that opens another, and notice a form that belongs to a different job.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urldefrag, urlsplit

from playwright.sync_api import Error as BrowserError

from .steps import application_frames

NOUNS = {"engineer", "developer", "architect", "administrator", "admin", "scientist", "analyst", "manager", "director", "specialist",
         "consultant", "designer", "representative", "recruiter", "accountant", "coordinator", "officer", "counsel", "associate",
         "technician", "intern", "head", "nurse", "attorney", "writer", "researcher", "programmer"}
LEVELS = {"senior", "sr", "junior", "jr", "staff", "principal", "lead", "mid", "level", "entry", "i", "ii", "iii", "iv", "v",
          "remote", "hybrid", "onsite", "us", "usa", "the", "a", "an", "and", "of", "for", "to", "in", "at", "with"}
_ID_NAMES = re.compile(r"^(?:\w+_)?(?:jid|job_?id|req_?id|posting_?id)$", re.I)
_SAME = {"sr": "senior", "jr": "junior", "admin": "administrator", "swe": "software", "sre": "reliability", "infra": "infrastructure"}


def words(title: str) -> list[str]:
    text = re.sub(r"[\[(][^\])]*[\])]", " ", str(title or "").lower())
    return [_SAME.get(word, word) for word in re.findall(r"[a-z0-9+#]+", text)]


def _core(title: str) -> set[str]:
    """The words that tell one job from another: “Senior Cloud Engineer” is about “cloud”."""
    found = words(title)
    return {w for w in found if w not in LEVELS and w not in NOUNS and w != "senior" and w != "junior"} or set(found)


def names_a_job(text: str) -> bool:
    return bool(NOUNS & set(words(text)))


def shared(text: str, role: str) -> float:
    """How much of the chosen job's title is in this text, from 0 to 1."""
    core = _core(role)
    return len(core & set(words(text))) / len(core) if core else 1.0


def opens_another(caption: str, role: str) -> bool:
    """True when a link's caption is the title of a job other than the chosen one."""
    return bool(role) and names_a_job(caption) and shared(caption, role) < 0.6


def _headings(page) -> list[str]:
    found = []
    for frame in [page.main_frame, *application_frames(page)]:
        try:
            found += frame.evaluate("""() => [document.title, ...[...document.querySelectorAll('h1,h2')]
                .filter(e => e.getClientRects().length && !e.closest('a,nav,footer') && !e.querySelector('a[href]')).slice(0, 8).map(e => e.innerText)]
                .map(t => String(t || '').replace(/\\s+/g, ' ').trim()).filter(t => t && t.length < 160)""")
        except BrowserError:
            continue
    return found


def other_form(page, role: str) -> str:
    """The title on this page when it clearly belongs to another job, or nothing."""
    titles = [text for text in _headings(page) if names_a_job(text)]
    if not role or not titles or any(shared(text, role) > 0 for text in titles):
        return ""
    return titles[-1]


def listed(page, role: str) -> str:
    """On a page that lists openings, the address of the chosen one. Nothing when it is not certain."""
    here = urldefrag(page.url or "")[0]
    if not role or any(words(role) == words(text) for text in _headings(page)):
        return ""
    links = []
    for frame in [page.main_frame, *application_frames(page)]:
        try:
            links += frame.evaluate("""() => [...document.querySelectorAll('a[href]')].slice(0, 600).filter(a => a.getClientRects().length)
                .map(a => [(a.querySelector('h1,h2,h3,h4,h5,strong')?.innerText || a.innerText || '').trim().split('\\n')[0].trim(), a.href])""")
        except BrowserError:
            continue
    links = [(text, href) for text, href in links if href.startswith(("http://", "https://")) and urldefrag(href)[0] != here]
    ids = [value for name, value in parse_qsl(urlsplit(here).query) if _ID_NAMES.match(name) and len(value) >= 5]
    for value in ids:
        hits = {urldefrag(href)[0] for text, href in links if re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", href) and not opens_another(text, role)}
        if len(hits) == 1:
            return hits.pop()
    hits = {urldefrag(href)[0] for text, href in links if words(text) == words(role)}
    return hits.pop() if len(hits) == 1 else ""
