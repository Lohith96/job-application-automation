"""Judge values a site filled in itself, usually by parsing the uploaded resume.

A value that means the same thing is left alone, whatever its formatting. Only
the applicant's own contact fields are ever corrected: the same words inside
work history, education or references describe someone or somewhere else.
"""
import re
import unicodedata
from urllib.parse import urlsplit

from .address import address_key

_STATES = dict(pair.split(":") for pair in (
    "alabama:al|alaska:ak|arizona:az|arkansas:ar|california:ca|colorado:co|connecticut:ct|delaware:de|"
    "district of columbia:dc|florida:fl|georgia:ga|hawaii:hi|idaho:id|illinois:il|indiana:in|iowa:ia|"
    "kansas:ks|kentucky:ky|louisiana:la|maine:me|maryland:md|massachusetts:ma|michigan:mi|minnesota:mn|"
    "mississippi:ms|missouri:mo|montana:mt|nebraska:ne|nevada:nv|new hampshire:nh|new jersey:nj|"
    "new mexico:nm|new york:ny|north carolina:nc|north dakota:nd|ohio:oh|oklahoma:ok|oregon:or|"
    "pennsylvania:pa|rhode island:ri|south carolina:sc|south dakota:sd|tennessee:tn|texas:tx|utah:ut|"
    "vermont:vt|virginia:va|washington:wa|west virginia:wv|wisconsin:wi|wyoming:wy"
).split("|"))
_COUNTRY = {"united states", "united states of america", "usa", "us"}
_KEYS = (
    ("first_name", r"(?:legal )?(?:first|given) ?name|first|fname"),
    ("last_name", r"(?:legal )?(?:last|family) ?name|surname|last|lname"),
    ("full_name", r"(?:your |applicant |candidate )?(?:full )?(?:legal )?name|full ?name"),
    ("email", r"(?:your |personal |primary |contact )?e ?mail(?: address| id)?"),
    ("phone", r"(?:your |mobile |cell |home |primary |contact )?(?:phone|telephone|mobile|cell)(?: ?(?:number|no))?"),
    ("linkedin", r"(?:your )?linked ?in(?: (?:profile|url|link|page|account|address))*"),
    ("location", r"(?:your |current )?location(?: city)?"),
)
_SOMEONE_ELSE = re.compile(
    r"\b(?:references?|referr\w+|manager|supervisor|employer|company|school|university|college|emergency|"
    r"recruiter|spouse|preferred|previous|former|alternate|secondary)\b", re.I)

# Whether the nearest heading above a control opens a history or reference section.
HISTORY_JS = r"""el => {
  const doc = el.ownerDocument;
  let last = null;
  for (const h of doc.querySelectorAll('h1,h2,h3,h4,h5,h6,legend,[role=heading]')) {
    if (!(h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
    if (h.getClientRects().length && !(h.matches('legend') && !h.parentElement.contains(el))) last = h;
  }
  return !!last && /\b(experience|employment|work history|job history|education|school|references?|emergency)\b/i.test(last.innerText || '');
}"""

# Visible answers plus a sign that the site is still reading the file.
STATE_JS = r"""() => {
  const shown = e => e.getClientRects().length > 0;
  const values = [...document.querySelectorAll('input,textarea,select')]
    .filter(e => !['hidden','file','password','submit','button'].includes(e.type) && shown(e))
    .map(e => ['checkbox','radio'].includes(e.type) ? String(e.checked) : e.value);
  const busy = [...document.querySelectorAll('[aria-busy=true],[role=status],[role=progressbar],[role=alert],p,span,div')].some(e =>
    shown(e) && (e.getAttribute('aria-busy') === 'true' || ((e.innerText || '').length < 90 &&
      /\b(pars|analy[sz]|read|process|upload|import|extract)ing\b.{0,30}\b(resume|résumé|cv|file|information|data)\b|\bauto-?filling\b/i.test(e.innerText || ''))));
  return {values, busy};
}"""


def contact_key(*names):
    """Which applicant detail a control asks for. Uses the first name that identifies one."""
    if any(_SOMEONE_ELSE.search(str(name or "")) for name in names[:1]):
        return ""
    for name in names:
        text = re.sub(r"\([^)]*\)|[*:]", " ", str(name or "")).casefold()
        text = re.sub(r"^_?systemfield|[-_/\s]+", " ", text).strip()
        if not text or _SOMEONE_ELSE.search(text):
            continue
        for key, pattern in _KEYS:
            if re.fullmatch(pattern, text):
                return key
        if (key := address_key(text)) and key not in {"country", "address2"}:
            return key
    return ""


def _plain(text):
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def _phone(text):
    digits = re.sub(r"\D", "", re.sub(r"(?i)\s*(?:ext|x)\.?\s*\d+\s*$", "", str(text or "")))
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits


def _link(text):
    text = str(text or "").strip().casefold()
    parts = urlsplit(text if "://" in text else "https://" + text)
    return parts.netloc.removeprefix("www.") + parts.path.rstrip("/")


def _place(text):
    parts = []
    for part in re.split(r"[,|/]", str(text or "")):
        part = _plain(part)
        if part and part not in _COUNTRY:
            parts.append(_STATES.get(part, part))
    return parts


def same_value(key, current, wanted):
    """True when the site's value already means what the applicant's value means."""
    if not str(current or "").strip() or not str(wanted or "").strip():
        return False
    if key == "email":
        return str(current).strip().casefold() == str(wanted).strip().casefold()
    if key == "phone":
        have, want = _phone(current), _phone(wanted)
        # The country code may live in a separate selector.
        return have == want or (len(have) >= 10 and len(want) - len(have) in {1, 2, 3} and want.endswith(have))
    if key == "linkedin":
        return _link(current) == _link(wanted)
    if key == "postal":
        have, want = re.sub(r"\W", "", str(current)).casefold(), re.sub(r"\W", "", str(wanted)).casefold()
        return have == want or (have.isdigit() and want.isdigit() and min(len(have), len(want)) == 5 and have[:5] == want[:5])
    if key in {"city", "state", "location"}:
        have, want = _place(current), _place(wanted)
        if not have or not want:
            return _plain(current) == _plain(wanted)
        if key == "location":
            shorter, longer = sorted((have, want), key=len)
            return shorter[0] == longer[0] and set(shorter) <= set(longer)
        return have[0] == want[0]
    return _plain(current) == _plain(wanted)


def same_place(one, other):
    """“Reno, NV, USA” is “Reno, Nevada, United States”. City and state must both be there."""
    def parts(text):
        words = [part.strip().casefold().replace(".", "") for part in str(text or "").split(",") if part.strip()]
        if len(words) == 3 and words[2] in {"us", "usa", "united states", "united states of america"}:
            words.pop()
        return [words[0], _STATES.get(words[1], words[1])] if len(words) == 2 else None
    first = parts(one)
    return first is not None and first == parts(other)
