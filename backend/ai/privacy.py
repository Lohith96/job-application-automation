"""Keeps the user's personal data out of every AI request.

Each request must pass through `guard`. It rebuilds the request from an allowlist, so
data that nobody listed here is never sent. Names, contact details, places, employers and
schools inside allowed text become tokens such as [EMPLOYER_1]. `restore` puts the real
values back on this computer.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ..paths import DATA_DIR
from ..profile_contact import EMAIL_RE, contact_from_resume
from ..resume_docx import parse_resume
from ..settings_store import load_profile

NOTE = (
    "Privacy: the candidate's personal details, saved answers and field values are withheld on purpose. "
    "A field value shown as (filled) is already answered. app_has_answer means the app will fill the field itself. "
    "Never ask for withheld details. Copy tokens such as [EMPLOYER_1] or [VALUE_1] exactly where they belong."
)
REMOVED = "[private]"
KINDS = "PERSON|EMAIL|PHONE|LINK|PLACE|EMPLOYER|SCHOOL|VALUE"
TOKEN = re.compile(rf"\[\s*({KINDS})_(\d+)\s*\]", re.I)
LEFTOVER = re.compile(rf"\b(?:{KINDS})_\d+\b|{re.escape(REMOVED)}", re.I)
PHONE = re.compile(r"(?<![\w-])\+?\d?[\s.-]?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\w-])")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
PROFILE_URL = re.compile(r"(?:https?://)?(?:[\w-]+\.)?linkedin\.com/in/[^\s\"'<>)]+", re.I)
STREET = re.compile(
    r"\b\d{1,6}\s+(?:[NSEW]\.?\s+)?(?:[A-Z0-9][\w.'-]*\s+){1,4}"
    r"(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pl|Place|Pkwy|Parkway|Cir|Circle)\b\.?"
    r"(?:,?\s*(?:Apt|Unit|Suite|Ste|#)\s*[\w-]+)?"
)
SCHOOL = re.compile(
    r"(?:[A-Z][\w.&'-]*\s+(?:(?:of|and|&)\s+)?){0,5}(?:University|College|Institute)(?:\s+(?:of|at)(?:\s+[A-Z][\w.&'-]*){1,4})?"
)
COUNTRIES = {"united states", "united states of america", "usa", "us", "u.s.", "india", "canada", "united kingdom"}
COMMON = {
    "about", "advanced", "american", "applied", "business", "capital", "cloud", "consulting", "data", "digital",
    "enterprise", "first", "general", "global", "health", "information", "international", "national", "network",
    "open", "platform", "professional", "security", "service", "services", "software", "solutions", "systems",
    "tech", "technologies", "technology", "united",
}
ROLE = re.compile(r"\b(?:engineer|developer|manager|administrator|admin|analyst|architect|consultant|lead|intern|specialist|director|sre|devops)\b", re.I)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATES_ON = re.compile(rf"\s*(?:\b{_MONTH}\s*)?(?:(?:19|20)\d{{2}}\b.*)?$", re.I)
WHEN = re.compile(r"\b(?:19|20)\d{2}\b|\bpresent\b|\bcurrent\b", re.I)

# Words that may leave in a chat message. Anything else could be an answer, so it becomes a token.
CHAT_WORDS = set(
    "a about above after again all already also am an and any app application apply approve are as ask at attach back be before "
    "below blocked box button can cannot cant change check choose clear click complete continue correct could current cv did do "
    "does doing done dont down edit empty enter error explain field fields file fill filled finish fix for form from get go "
    "going had has have help here how i if in instead into is it its just keep leave let like list look make me missing move my "
    "need next not now of ok on one open option or other out page please press problem proceed put question questions ready "
    "required resume retry review right save say section see select set should show skip start status step still stop stopped "
    "stuck submit tell than that the them then there these they this to try type under up update upload use value was we what "
    "when where which why will with work working would write wrong you your".split()
)


# Everyday words for pages and actions. None of them can be an answer about the user.
PAGE_WORDS = CHAT_WORDS | set(
    "add another anything away bar banner begin bottom bring by card close collapse cookie cookies copy corner cover covering create "
    "delete device different discard dismiss document draft drag drop each else entry error everything existing expand extra first form fresh "
    "gets getting hand header hide home icon item job jobs last later letter line link list load loading longer manual manually many menu "
    "message more most myself new nothing off old only onto open options others over own paste pick pop popup position positions pop-up "
    "previous profile quickly refresh reload remove rid row same screen scroll search second seem send short should side site skip small "
    "something somewhere spinner stay switch tab text thing tile time top turn until used using version wait want way website window without".split()
)


# How people talk about getting on with a task. Left out on purpose: numbers, yes and no, and any word that could
# describe a person or answer a question, such as remote, immediately, single, married or disabled.
EVERYDAY_WORDS = set(
    "fine same thing things first last everything something nothing anything own ahead actually accept accepted agreed ahead alright answer answered answering answers anymore appears asked asking asks away basically because "
    "been being bit bot bro bug came carry cause certain checked checking clicked clicking come comes coming completed confirmed continued "
    "continuing correctly corrected couldnt didnt doesnt dropdown dude easy either enough entered even ever exactly except fact failed failing "
    "figure filling final finally finished fixed follow followed following forget forward found further furthermore gave give given goes gone "
    "gonna good got great guess handle handled happen happened happening hasnt havent hello hey hi hmm hopefully idea ignore incorrect instruction "
    "isnt ive ill im issue keeps kept kindly know lets listen listening little looked looking looks lot made makes making mate maybe mean means "
    "mentioned might mistake mostly move moved moves moving much must nope nvm okay ones opened otherwise own part perfect perfectly picked picking "
    "pls plz pressed pressing probably proceeding properly quick rather read reading really reason repeat repeated repeatedly replied reply request "
    "rest said saved saying says seems seen selected selecting selection shouldnt showed showing shown shows simple simply since skipped skipping so "
    "some someone soon sorry sort speed started starting stays stopping straight struggling stupid such suppose supposed sure take taken takes "
    "talking tapped tells thank thanks theres thats though through told took totally tried tries trouble trying understand understood "
    "unless useless useful usual usually very via waiting wanna wanted wants wasnt way weird went werent whatever whats whenever whether whole wont "
    "wondering worked works worry wouldnt wrongly yeah yep yet youre youve already asap automatically anyways anyway both chosen chose choosing choice choices "
    "leaving left listed marked noticed per pretty reached refused regarding remaining seriously shall stuff them twice why".split()
)


class PrivacyError(RuntimeError):
    pass


class Vault:
    """The user's identifying values, in a fixed order, so a token always means the same thing."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self._seen: set[str] = set()
        self._count: dict[str, int] = {}

    def add(self, kind: str, value: Any) -> None:
        text = re.sub(r"\s+", " ", str(value or "")).strip(" ,;|")
        if len(text) < 3 or text.casefold() in self._seen or text.casefold() in COUNTRIES | {"n/a", "none", "yes"}:
            return
        self._seen.add(text.casefold())
        self._count[kind] = self._count.get(kind, 0) + 1
        self.values[f"[{kind}_{self._count[kind]}]"] = text

    def hide(self, text: Any, *, kinds: set[str] | None = None) -> str:
        out = str(text or "")
        for token, value in sorted(self.values.items(), key=lambda item: -len(item[1])):
            if kinds and token[1:].rsplit("_", 1)[0] not in kinds:
                continue
            pattern = r"\s+".join(re.escape(part) for part in value.split())
            out = re.sub(rf"(?<!\w){pattern}(?!\w)", lambda _: token, out, flags=re.I)
        for pattern in (EMAIL_RE, PROFILE_URL, SSN, PHONE, STREET):
            out = pattern.sub(REMOVED, out)
        return out


JOB_TITLE = re.compile(
    r"\b(?:nurse|teacher|tutor|professor|lecturer|instructor|accountant|bookkeeper|auditor|cashier|clerk|assistant|associate|coordinator|supervisor|representative|agent|advisor|adviser"
    r"|designer|artist|writer|editor|journalist|photographer|producer|scientist|researcher|technician|technologist|therapist|physician|doctor|dentist|pharmacist|paramedic|caregiver|aide"
    r"|attorney|lawyer|paralegal|recruiter|planner|buyer|broker|banker|teller|trader|underwriter|actuary|economist|statistician|driver|operator|mechanic|electrician|plumber|carpenter|welder"
    r"|chef|cook|baker|barista|server|bartender|host|hostess|stylist|executive|officer|president|head|chief|owner|founder|partner|trainer|coach|counselor|social worker|worker|librarian"
    r"|programmer|tester|strategist|marketer|engineer|developer|manager|administrator|analyst|architect|consultant|specialist|director|intern|lead)s?(?:\s+(?:i{1,3}|iv|v|\d))?$", re.I)


def _beside_dates(paragraphs: list) -> set[int]:
    """Short lines next to a job's dates. Many people write the employer on a line of its own."""
    from ..resume_docx import section_of

    section, lines, found = "", [], set()
    for index, item in enumerate(paragraphs):
        text = str(item.get("text") or "").strip()
        section = section_of(text) or section if item.get("kind") == "heading" else section
        if text:
            lines.append((index, text, section == "experience" and item.get("kind") == "other"))
    for spot, (index, text, header) in enumerate(lines):
        near = [lines[i] for i in (spot - 1, spot + 1, spot + 2) if 0 <= i < len(lines) and (i != spot + 2 or lines[spot + 1][2])]
        if header and len(text.split()) <= 8 and not text.endswith(".") and not WHEN.search(text) and any(ok and len(line) < 200 and WHEN.search(line) for _, line, ok in near):
            found.add(index)
    return found


def _employers(parsed: Any) -> list[str]:
    found = []
    beside = _beside_dates(parsed.paragraphs)
    for index, item in enumerate(parsed.paragraphs):
        text = str(item.get("text") or "").strip()
        client = re.match(r"^client\b(?:\s*\d+)?\s*[:|–-]\s*(.+)", text, re.I)
        if item.get("kind") != "other" or not (client or index in beside or (len(text) < 200 and WHEN.search(text))):
            continue
        parts = re.split(r"\s*[|\t–—•]\s*|\s{2,}|\s+-\s+", client.group(1) if client else text)
        for part in list(parts):
            # “Account Executive, Brightline” and “Nurse at Lakeside” hold the title and the employer together.
            pieces = re.split(r"\s*,\s*|\s+at\s+", part)
            titles = [bool(JOB_TITLE.search(DATES_ON.sub("", piece.strip(), count=1))) for piece in pieces]
            if not client and len(pieces) > 1 and any(titles):
                parts.remove(part)
                parts += [DATES_ON.sub("", piece.strip(), count=1) for piece, title in zip(pieces, titles) if not title]
        for part in parts:
            part = part.strip(" ,:;()")
            if part and not ROLE.search(part) and not JOB_TITLE.search(DATES_ON.sub("", part, count=1)) and not WHEN.search(part) and not SCHOOL.search(part) and re.match(r"[A-Z0-9]", part):
                found.append(part)
                head = re.split(r"\s*[,(]\s*", part)[0]
                found.append(head)
                first = head.split()[0]
                if len(first) >= 4 and first.casefold() not in COMMON:
                    found.append(first)
    return found


SAVED_KINDS = {
    "EMAIL": r"\be-?mail\b", "PHONE": r"\b(?:phone|mobile) number\b|^(?:phone|mobile)$", "LINK": r"\b(?:linkedin|website|github|portfolio)\b",
    "PERSON": r"^(?:(?:legal|preferred|full|first|last|middle|given|family) )*name(?: \(\w+\))?$",
    "PLACE": r"^(?:(?:street|home|mailing|current) )*address\b|^(?:current )?(?:city|state|county|zip|postal)\b",
}


def resume_path() -> Path | None:
    chosen = DATA_DIR / "current_resume.txt"
    path = Path(chosen.read_text(encoding="utf-8").strip()) if chosen.exists() else DATA_DIR / "resumes" / "base_resume.docx"
    return path if path.is_file() else None


def load_answers() -> dict[str, str]:
    from ..apply.answers import load_answers as saved  # the apply package imports this one

    return saved()


def build_vault() -> Vault:
    vault = Vault()
    profile = load_profile()
    path = resume_path()
    contact = contact_from_resume(str(path)) if path else {}
    for source in (profile, contact):
        name = str(source.get("full_name") or "")
        vault.add("PERSON", name)
        for part in name.split():
            vault.add("PERSON", part)
        email = str(source.get("email") or "")
        vault.add("EMAIL", email)
        vault.add("EMAIL", email.split("@")[0])
        vault.add("PHONE", source.get("phone"))
        for key in ("linkedin_url", "website"):
            link = str(source.get(key) or "")
            vault.add("LINK", link)
            vault.add("LINK", re.sub(r"^https?://(?:www\.)?", "", link).rstrip("/"))
            if "/in/" in link:
                vault.add("LINK", link.split("/in/")[1].strip("/"))
    for key in ("address", "city", "state", "postal", "location"):
        text = str(profile.get(key) or "")
        vault.add("PLACE", text)
        for part in text.split(","):
            vault.add("PLACE", part)
    for question, answer in load_answers().items():
        for kind, words in SAVED_KINDS.items():
            if re.search(words, question, re.I) and len(answer) < 120:
                vault.add(kind, answer)
                break
    if path:
        parsed = parse_resume(path)
        for part in re.split(r"[|,•·\t]", parsed.contact_text):
            if not re.search(r"@|https?:|www\.|linkedin|\d{3}", part, re.I) and not ROLE.search(part):
                vault.add("PLACE", part)
        for school in SCHOOL.findall(parsed.full_text):
            vault.add("SCHOOL", school)
        for employer in _employers(parsed):
            vault.add("EMPLOYER", employer)
    return vault


def _values(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [text for item in value.values() for text in _values(item)]
    if isinstance(value, list):
        return [text for item in value for text in _values(item)]
    return [str(value).strip()] if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip() else []


def _hide_answers(text: Any, private: set[str], vault: Vault) -> str:
    """Remove answers, and every listed choice with them, so a missing choice gives nothing away."""
    lines = [line for line in str(text or "").splitlines() if line.strip().casefold() not in private]
    out = "\n".join(lines)
    phrases = sorted((v for v in private if len(v) >= 4 and v not in COUNTRIES), key=len, reverse=True)
    for start in range(0, len(phrases), 200):
        group = "|".join(r"\s+".join(re.escape(part) for part in value.split()) for value in phrases[start:start + 200])
        out = re.sub(rf"(?<!\w)(?:{group})(?!\w)", REMOVED, out, flags=re.I)
    brief = "|".join(re.escape(v) for v in sorted(private, key=len, reverse=True) if len(v) < 4 and re.search(r"\w", v))
    out = re.sub(rf"([?:*]\s*)(?:yes|no{'|' + brief if brief else ''})(?!\w)", rf"\1{REMOVED}", out, flags=re.I)
    # State codes, years and other short answers: match capitalised forms and digits only, so "in" or "or" stay readable.
    short = sorted((form for v in private for form in {v.upper(), v.title()} if len(v) < 4 and v not in COUNTRIES | {"yes", "no"} and re.search(r"\w", v)), key=len, reverse=True)
    if short:
        out = re.sub(rf"(?<!\w)(?:{'|'.join(map(re.escape, short))})(?!\w)", REMOVED, out)
    return vault.hide(out)


def _url(value: Any) -> str:
    parts = urlsplit(str(value or ""))
    return re.sub(r"[\w-]*\d{4,}[\w-]*", "id", f"{parts.scheme}://{parts.netloc}{parts.path}") if parts.netloc else ""


CURRENT = "current_application_answers_override_older_profile_and_saved_answers"
CONTACT = {"PERSON", "EMAIL", "PHONE", "LINK"}


def _question(item: Any, vault: Vault, keys: tuple[str, ...]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key in keys:
        value = item.get(key)
        if isinstance(value, (bool, int)):
            clean[key] = value
        elif isinstance(value, list):
            clean[key] = [vault.hide(option, kinds=CONTACT) for option in value]
        elif value is not None:
            clean[key] = vault.hide(value, kinds=CONTACT)
    return clean


def _deep(value: Any, vault: Vault) -> Any:
    if isinstance(value, dict):
        return {key: _deep(item, vault) for key, item in value.items()}
    if isinstance(value, list):
        return [_deep(item, vault) for item in value]
    return vault.hide(value) if isinstance(value, str) else value


def _resume_request(data: dict, vault: Vault) -> dict:
    clean = {key: _deep(data[key], vault) for key in ("slots", "current", "original", "ats_gaps", "instruction") if key in data}
    return {"jd": data.get("jd") or "", **clean}


FIELD = ("label", "kind", "input_type", "format", "options", "required", "placeholder", "app_has_answer")


STATES = {"closed", "already_applied", "submitted", "working", "needs_correction", "asks_if_finished", "all_parts_needed", "wants_resume"}
CONTROLS = {"text", "textarea", "select", "radio", "checkbox", "checkboxes", "date", "number", "file"}


GREETING = re.compile(r"\b(welcome(?: back)?|hello|hi|hey|dear|(?:signed|logged) in as|profile of|application (?:of|for:))[,:!]?\s+(?!to\b)[^.!?]+", re.I)


def _page_map(entries: Any, private: set[str], labels: set[str], vault: Vault) -> list[str]:
    """The page as short lines. Only known kinds of entry pass, so running page text cannot."""
    lines = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        kind, mark = item.get("kind"), f"[{item['id']}] " if re.fullmatch(r"[bf]\d{1,3}", str(item.get("id") or "")) else ""
        raw = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()[:240]
        where = f" ({item['place']})" if item.get("place") in {"above the screen", "further down"} else ""
        if kind == "question":
            about = [str(item.get("control")) if item.get("control") in CONTROLS else "choice", "filled" if item.get("filled") else "empty"]
            about += [word for word in ("required", "open", "error") if item.get(word) is True]
            lines.append(f"{mark}Question: {vault.hide(raw)} · {' · '.join(about)}{where}")
        elif kind == "upload":
            lines.append(f"Upload box{' for the resume' if item.get('resume') is True else ''}{where}")
        elif kind == "progress" and re.fullmatch(r"[a-z ]{0,10}\d{1,2} ?(?:of|/) ?\d{1,2}[a-z ]{0,12}", raw, re.I):
            lines.append(f"Progress: {raw}")
        elif kind in {"heading", "wording", "error", "button"}:
            # A greeting may hold a name the app does not know.
            if kind == "error":
                # A site may repeat what was typed: “Zelda” is not valid, 85799 is invalid.
                raw = re.sub(r"[“\"‘][^”\"’]*[”\"’]|\d{3,}|\S+@\S+", REMOVED, raw)
            raw = GREETING.sub(lambda m: m.group(1) + " " + REMOVED, raw)
            text = _hide_answers(raw, private - labels, vault) or REMOVED
            name = {"heading": "Heading", "wording": "Asks", "error": "Error", "button": "Button"}[kind]
            lines.append(f"{mark}{name}: {text}{' · disabled' if item.get('disabled') is True else ''}{where}")
    return lines[:160]


def _page_request(data: dict, vault: Vault) -> dict:
    details = [item for item in data.get("field_details") or [] if isinstance(item, dict)]
    private = {text.casefold() for key in ("profile", "saved_answers", CURRENT) for text in _values(data.get(key))}
    private |= {text.casefold() for item in details for key in ("value", "options") for text in _values(item.get(key))}
    clean: dict[str, Any] = {
        "goal": vault.hide(data.get("goal")),
        "url": _url(data.get("url")),
        "page_map": _page_map(data.get("page_map"), private, {str(item.get("label") or "").strip().casefold() for item in details}, vault),
        "page_state": [name for name in data.get("page_state") or [] if name in STATES],
        "jd": data.get("jd") or "",
    }
    labels = {str(item.get("label") or "").strip().casefold() for item in details}
    clean["controls"] = [
        _hide_answers(text, private - labels, vault) for text in data.get("controls") or []
        if str(text).strip().casefold() not in private
    ]
    clean["fields"] = [vault.hide(text) for text in data.get("fields") or []]
    clean["skipped_fields_do_not_fill_or_ask"] = [
        vault.hide(text, kinds=CONTACT) for text in data.get("skipped_fields_do_not_fill_or_ask") or []
    ]
    clean["field_details"] = [
        {**_question(item, vault, FIELD), "value": "(filled)" if str(item.get("value") or "").strip() else ""} for item in details
    ]
    return clean


def _questions_request(data: dict, vault: Vault) -> dict:
    keys = ("question", "field", "placeholder", "kind", "format", "input_type", "options")
    return {
        "questions": [_question(item, vault, keys) for item in data.get("questions") or []],
        "resume": vault.hide(data.get("resume")),
        "jd": data.get("jd") or "",
    }


def _match_request(data: dict, vault: Vault) -> dict:
    return {key: [vault.hide(text, kinds=CONTACT) for text in data.get(key) or []] for key in ("questions", "saved_questions")}


def _choice_request(data: dict, vault: Vault) -> dict:
    return _question(data, vault, ("question", "options"))


def _repair_request(data: dict, vault: Vault) -> dict:
    field = data.get("field") if isinstance(data.get("field"), dict) else {}
    return {
        "field": _question(field, vault, ("label", "kind", "input_type", "format", "placeholder", "pattern")),
        "value_shape": shape(data.get("value_shape")),
        "error": vault.hide(data.get("error")),
    }


def _contact_field_request(data: dict, vault: Vault) -> dict:
    return {
        "labels": list(data.get("labels") or []),
        "fields": [
            {"index": item.get("index"), "box": item.get("box"), "hint": vault.hide(item.get("hint"))}
            for item in data.get("fields") or []
        ],
        "visible_text": [{"text": vault.hide(item.get("text")), "box": item.get("box")} for item in data.get("visible_text") or []],
    }


def _assist_request(data: dict, vault: Vault) -> dict:
    """What the assistant sees: captions and labels, never a value or a choice."""
    fields = [item for item in data.get("fields") or [] if isinstance(item, dict)]
    buttons = [item for item in data.get("buttons") or [] if isinstance(item, dict)]
    page = _page_request({**data, "field_details": fields, "controls": [], "fields": []}, vault)
    private = {text.casefold() for key in ("profile", "saved_answers", CURRENT) for text in _values(data.get(key))}
    private |= {text.casefold() for item in fields for key in ("value", "options") for text in _values(item.get(key))}
    private -= {str(item.get("label") or "").strip().casefold() for item in fields}
    shown = [{"id": str(item.get("id")), "text": _hide_answers(item.get("text"), private, vault) or REMOVED, "disabled": bool(item.get("disabled"))}
             for item in buttons]
    captions = {word for item in shown for word in re.findall(r"[^\W\d_]+", item["text"].casefold())}
    request = _chat_request({"request": data.get("request"), "fields": [{"label": item.get("label"), "options": item.get("options")} for item in fields]},
                            vault, captions | PAGE_WORDS)["request"] if data.get("request") else ""
    return {
        "goal": vault.hide(data.get("goal")), "request": request, "popup": bool(data.get("popup")), "url": page["url"],
        "page_map": page["page_map"], "page_state": page["page_state"],
        "history": [_hide_answers(text, private, vault) for text in data.get("history") or []],
        "lessons": [f"Pressing {_hide_answers(item.get('caption'), private, vault)}: " + ("helped before" if item.get("helped") is True else "did nothing before")
                    for item in data.get("lessons") or [] if isinstance(item, dict)][:8],
        "buttons": shown,
        "fields": [{"id": str(item.get("id")), "filled": bool(item.get("filled")), **_question(item, vault, ("label", "kind", "required"))} for item in fields],
    }


def _own_words(vault: Vault) -> set[str]:
    """Single words that are the user's details or saved answers. They stay hidden even if they are everyday words."""
    return _one_word_answers() | {word for value in vault.values.values() for word in re.findall(r"[^\W\d_]+", value.casefold())}


def _one_word_answers() -> set[str]:
    return {text.strip().casefold() for text in load_answers().values() if re.fullmatch(r"[^\W\d_]{4,}", text.strip())}


def _typo(word: str, everyday: set[str]) -> str:
    """The everyday word a lower-case slip stands for. That word is sent, never what was typed."""
    if len(word) < 6 or not word.isalpha() or not word.islower():
        return ""
    close = [known for known in difflib.get_close_matches(word, everyday, n=1, cutoff=0.85) if known[0] == word[0] and len(known) >= 6]
    return close[0] if close else ""


def _chat_request(data: dict, vault: Vault, captions: set[str] = frozenset()) -> dict:
    fields = [item for item in data.get("fields") or [] if isinstance(item, dict)]
    own = _own_words(vault)
    everyday = EVERYDAY_WORDS - own
    known = CHAT_WORDS | everyday | captions | {word for item in fields for word in re.findall(r"[^\W\d_]+", str(item.get("label") or "").casefold())}
    known -= {word for item in fields for option in item.get("options") or [] for word in re.findall(r"[^\W\d_]+", str(option).casefold())} - CHAT_WORDS
    # “Other” may be the answer to a personal question, even though it is an ordinary word.
    known -= _one_word_answers()
    spellings = (known & (CHAT_WORDS | everyday)) - own
    message, start, last, out = str(data.get("request") or ""), None, 0, []

    def flush(end: int) -> None:
        nonlocal start
        if start is not None:
            token = f"[VALUE_{sum(key.startswith('[VALUE_') for key in vault.values) + 1}]"
            vault.values[token] = message[start:end]
            out.append(token)
            start = None

    for match in re.finditer(r"[^\s]+", message):
        core = match.group().strip(".,!?;:\"'()").casefold().replace("’", "").replace("'", "")
        if core in known or not re.search(r"\w", core):
            flush(last)
            out.append(match.group())
        elif core not in own and (meant := _typo(match.group().strip(".,!?;:\"'()"), spellings)):
            flush(last)
            out.append(meant)
        elif start is None:
            start = match.start() + len(match.group()) - len(match.group().lstrip("\"'("))
        last = match.start() + len(match.group().rstrip(".,!?;:\"')"))
    flush(last)
    return {
        "request": " ".join(out),
        "status": str(data.get("status") or ""),
        "missing": [vault.hide(text, kinds=CONTACT) for text in data.get("missing") or []],
        "navigation": vault.hide(data.get("navigation")),
        "waiting_for": [vault.hide(text, kinds=CONTACT) for text in data.get("waiting_for") or []],
        "fields": [{**_question(item, vault, ("index", "label", "required", "options")), "filled": item.get("filled") is True} for item in fields],
    }


REQUESTS: dict[str, Callable[[dict, Vault], dict]] = {
    "tailor_resume": _resume_request,
    "revise_resume": _resume_request,
    "suggest_resume_changes": _resume_request,
    "answer_application_questions": _questions_request,
    "match_saved_questions": _match_request,
    "choose_portal_option": _choice_request,
    "repair_field_format": _repair_request,
    "identify_contact_fields": _contact_field_request,
    "decide_apply_page": _page_request,
    "decide_apply_action": _page_request,
    "decide_apply_error": _page_request,
    "application_chat": _chat_request,
    "assist_step": _assist_request,
}


def guard(prompt: str) -> tuple[str, Vault]:
    """Return the prompt that may leave this computer. Refuse anything it does not recognise."""
    rules, marker, body = prompt.partition("\nINPUT:\n")
    try:
        data = json.loads(body) if marker else None
    except ValueError:
        data = None
    build = REQUESTS.get(str(data.get("task") or "")) if isinstance(data, dict) else None
    if build is None:
        raise PrivacyError("Stopped an AI request because its contents could not be checked for personal data.")
    try:
        vault = build_vault()
        clean = {"task": data["task"], **build(data, vault)}
    except Exception as exc:
        raise PrivacyError(f"Stopped an AI request because personal data could not be removed ({type(exc).__name__}).") from exc
    return f"{rules.rstrip()}\n\n{NOTE}\n\nINPUT:\n{json.dumps(clean, indent=1)}", vault


def _put_back(value: Any, vault: Vault) -> Any:
    if isinstance(value, dict):
        restored = {key: _put_back(item, vault) for key, item in value.items()}
        return {_put_back(key, vault): item for key, item in restored.items() if item is not None}
    if isinstance(value, list):
        kept = [(_put_back(item, vault), item) for item in value]
        # A suggestion whose token was damaged would lose a real name, so drop it whole.
        return [new for new, old in kept if new is not None and not (isinstance(old, dict) and len(new) < len(old))]
    if isinstance(value, str):
        text = TOKEN.sub(lambda m: vault.values.get(f"[{m.group(1).upper()}_{int(m.group(2))}]", m.group()), value)
        return None if LEFTOVER.search(text) else text
    return value


def restore(reply: str, vault: Vault | None = None) -> str:
    """Put the real values back into a model reply."""
    if not LEFTOVER.search(reply or ""):
        return reply
    from .payload import extract_json_object

    vault = vault or build_vault()
    try:
        return json.dumps(_put_back(extract_json_object(reply), vault))
    except ValueError:
        return TOKEN.sub(lambda m: vault.values.get(f"[{m.group(1).upper()}_{int(m.group(2))}]", REMOVED), reply)


def shape(value: Any) -> str:
    """Describe how a value is written without revealing it: 480-555 becomes 999-999."""
    text = str(value or "")
    if len(text) > 40:
        return f"text of {len(text)} characters"
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "A", text))


def work_history(path: Any) -> str:
    """Only the professional summary, work bullets and skills. No header, employers, dates or education."""
    try:
        slots = parse_resume(path).slots
    except Exception:
        return ""
    return "\n".join(f"{slot.label} {slot.text}".strip() if slot.label else slot.text for slot in slots)[:5000]
