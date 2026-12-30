from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..paths import DATA_DIR, ensure_data_dirs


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
