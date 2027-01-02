from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..paths import DATA_DIR, ensure_data_dirs
from .questions import agreement, unnamed


def answers_path() -> Path:
    ensure_data_dirs()
    return DATA_DIR / "apply_answers.json"


def normalize_question(question: str) -> str:
    text = re.sub(r"\s+", " ", (question or "").strip().lower())
    return text.strip(" ?:. *")


def _reuse():
    from . import reuse
    return reuse


_BARE_DATE = re.compile(r"(?:from|to|start|end|start date|end date|from date|to date)(?: \(.*\))?[ *:]*", re.I)
# The day a form is signed is always today, never the day an earlier one was signed.
SIGNED_DATE = re.compile(r"(?:disability (?:status )?(?:last )?(?:updated? )?date|date signed|signature date|signed on|today'?s date)[ *:?]*", re.I)


_PRIVATE_NUMBER = re.compile(
    r"\bssn\b|social security (?:number|no\b|#)|\b(?:passport|driver'?s? licen[cs]e|state id|national id|tax(?:payer)? id\w*|bank account|routing|credit card|debit card) (?:number|no\b|#)", re.I)


def private_number(question: str) -> bool:
    """Numbers the user types on the employer's page only. Never asked for, saved or reused here."""
    return bool(_PRIVATE_NUMBER.search(str(question or "").replace("’", "'")))


def load_answers() -> dict[str, str]:
    path = answers_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    # An answer saved under “Select an item” or an internal code could land in any question.
    # “From” on a school and “From” on a job are different dates, so a bare one is never reused.
    return {str(key): str(value) for key, value in data.items() if str(value).strip() and not unnamed(key) and not private_number(key) and not _BARE_DATE.fullmatch(str(key)) and not SIGNED_DATE.fullmatch(str(key))}


def remembered_answer(question: str) -> str:
    return load_answers().get(normalize_question(question), "")


def remember_answers(answers: dict[str, Any]) -> dict[str, str]:
    stored = load_answers()
    path = answers_path()
    try:
        everything = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except json.JSONDecodeError:
        everything = {}
    stored = {**(everything if isinstance(everything, dict) else {}), **stored}
    for question, answer in (answers or {}).items():
        key = normalize_question(str(question))
        value = str(answer or "").strip()
        if key and value and not unnamed(key) and not private_number(key):
            # The newest answer settles older ones that disagree.
            for old in _reuse().disagreeing(key, value, stored):
                stored[old] = value
            stored[key] = value
    path.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
    return stored


def question_caution(question: str, saved: dict[str, str]) -> str:
    """Explain when a previous answer cannot safely be reused verbatim."""
    text = normalize_question(question).replace("’", "'")
    if re.search(r"\b(?:captcha|prove you are human|verify (?:you are|you're) human|attention check|to show you (?:read|are paying attention))\b", text):
        return "This looks like a personal verification. Read the employer’s instructions and answer it yourself."
    if agreement(question):
        return "This is an agreement or a statement made in your name, so only you can answer it."
    if re.search(r"\b(?:without|unless|except|cannot|unable|ineligible|not|never)\b|n't\b", text):
        if re.search(r"\b(?:are|will|would|do|can|have|is|did|select|confirm|which|must|able|require)\b", text):
            return "Check the wording carefully. A negative or exception can reverse the meaning of your answer."
    if text not in saved and re.search(r"\bauthori[sz]|\bwork\b|\bresiden|\beligib", text):
        sponsored = any("sponsor" in k.lower() and normalize_question(str(v)) == "yes" for k, v in saved.items())
        # Being allowed to work today says nothing about working here permanently or for anyone.
        if re.search(r"\b(?:permanent(?:ly)?|indefinite(?:ly)?|unrestricted)\b", text) and re.search(r"\bauthori[sz]|\bresiden|\bright to work|work permanently|\beligib", text) \
                or sponsored and re.search(r"\bany (?:us |u\.s\. )?employer\b", text):
            return "This asks for more than permission to work today. A visa such as H-1B is temporary and tied to one employer."
    if re.search(r"\bsponsor(?:ship|ed|ing)?\b", text):
        values = {normalize_question(str(v)) for k, v in saved.items()
                  if "sponsor" in k.lower() or "work authorization" in k.lower()}
        if values & {"yes", "need sponsorship", "requires sponsorship"} and values & {"no", "no sponsorship", "no sponsorship required"}:
            return "Your saved answers disagree about sponsorship. Confirm what applies to this job. Work authorization is a separate question."
    if re.search(r"\b(?:weekends?|willing to travel|percentage .*travel|family member|relative employed|previously (?:worked|been employed)|office experience level)\b", text):
        return "This depends on your circumstances or preference for this employer."
    return ""
