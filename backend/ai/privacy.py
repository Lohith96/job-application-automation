"""Keeps the user's personal data out of every AI request.

Each request must pass through `guard`. It rebuilds the request from an allowlist, so
data that nobody listed here is never sent. Names, contact details, places, employers and
schools inside allowed text become tokens such as [EMPLOYER_1]. `restore` puts the real
values back on this computer.
"""
from __future__ import annotations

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


def _employers(parsed: Any) -> list[str]:
    found = []
    for item in parsed.paragraphs:
        text = str(item.get("text") or "").strip()
        client = re.match(r"^client\b(?:\s*\d+)?\s*[:|–-]\s*(.+)", text, re.I)
        if item.get("kind") != "other" or not (client or (len(text) < 200 and WHEN.search(text))):
            continue
        for part in re.split(r"\s*[|\t–—•]\s*|\s{2,}|\s+-\s+", client.group(1) if client else text):
            part = part.strip(" ,:;()")
            if part and not ROLE.search(part) and not WHEN.search(part) and not SCHOOL.search(part) and re.match(r"[A-Z0-9]", part):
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


def _page_request(data: dict, vault: Vault) -> dict:
    details = [item for item in data.get("field_details") or [] if isinstance(item, dict)]
    private = {text.casefold() for key in ("profile", "saved_answers", CURRENT) for text in _values(data.get(key))}
    private |= {text.casefold() for item in details for key in ("value", "options") for text in _values(item.get(key))}
    clean: dict[str, Any] = {
        "goal": vault.hide(data.get("goal")),
        "url": _url(data.get("url")),
        "page": _hide_answers(data.get("page"), private, vault),
        "jd": data.get("jd") or "",
    }
    if data.get("problem"):
        clean["problem"] = _hide_answers(data["problem"], private, vault)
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
        "goal": vault.hide(data.get("goal")), "request": request, "popup": bool(data.get("popup")), "url": page["url"], "page": page["page"],
        "history": [_hide_answers(text, private, vault) for text in data.get("history") or []],
        "buttons": shown,
        "fields": [{"id": str(item.get("id")), "filled": bool(item.get("filled")), **_question(item, vault, ("label", "kind", "required"))} for item in fields],
    }


def _chat_request(data: dict, vault: Vault, captions: set[str] = frozenset()) -> dict:
    fields = [item for item in data.get("fields") or [] if isinstance(item, dict)]
    known = CHAT_WORDS | captions | {word for item in fields for word in re.findall(r"[^\W\d_]+", str(item.get("label") or "").casefold())}
    known -= {word for item in fields for option in item.get("options") or [] for word in re.findall(r"[^\W\d_]+", str(option).casefold())} - CHAT_WORDS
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
        elif start is None:
            start = match.start() + len(match.group()) - len(match.group().lstrip("\"'("))
        last = match.start() + len(match.group().rstrip(".,!?;:\"')"))
    flush(last)
    return {
        "request": " ".join(out),
        "status": str(data.get("status") or ""),
        "missing": [vault.hide(text, kinds=CONTACT) for text in data.get("missing") or []],
        "navigation": vault.hide(data.get("navigation")),
        "fields": [_question(item, vault, ("index", "label", "required", "options")) for item in fields],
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
