from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..paths import DATA_DIR, ensure_data_dirs
from .questions import agreement


def answers_path() -> Path:
    ensure_data_dirs()
    return DATA_DIR / "apply_answers.json"


def normalize_question(question: str) -> str:
    text = re.sub(r"\s+", " ", (question or "").strip().lower())
    return text.strip(" ?:. *")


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
    return {str(key): str(value) for key, value in data.items() if str(value).strip()}


def remembered_answer(question: str) -> str:
    return load_answers().get(normalize_question(question), "")


def remember_answers(answers: dict[str, Any]) -> dict[str, str]:
    stored = load_answers()
    for question, answer in (answers or {}).items():
        key = normalize_question(str(question))
        value = str(answer or "").strip()
        if key and value:
            stored[key] = value
    path = answers_path()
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
    if re.search(r"\bsponsor(?:ship|ed|ing)?\b", text):
        values = {normalize_question(str(v)) for k, v in saved.items()
                  if "sponsor" in k.lower() or "work authorization" in k.lower()}
        if values & {"yes", "need sponsorship", "requires sponsorship"} and values & {"no", "no sponsorship", "no sponsorship required"}:
            return "Your saved answers disagree about sponsorship. Confirm what applies to this job. Work authorization is a separate question."
    if re.search(r"\b(?:weekends?|willing to travel|percentage .*travel|family member|relative employed|previously (?:worked|been employed)|office experience level)\b", text):
        return "This depends on your circumstances or preference for this employer."
    return ""
