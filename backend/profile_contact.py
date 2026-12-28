from __future__ import annotations

import re
from typing import Any

SAMPLE_CONTACT_VALUES = {
    "full_name": {"alex example"},
    "email": {"alex.example@email.com"},
    "phone": {"5550100100", "15550100100"},
    "linkedin_url": {
        "https://www.linkedin.com/in/example",
        "https://linkedin.com/in/example",
        "http://www.linkedin.com/in/example",
        "linkedin.com/in/example",
    },
}


def national_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("1") and len(digits) == 11:
        return digits[1:]
    return digits


def is_sample_contact_value(field: str, value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    lowered = text.lower().rstrip("/")
    samples = SAMPLE_CONTACT_VALUES.get(field) or set()
    if lowered in samples:
        return True
    if field == "phone":
        digits = re.sub(r"\D", "", text)
        return national_phone(text) == "5550100100" or digits in {"5550100100", "15550100100"}
    if field == "email":
        return lowered.endswith("@email.com") and "example" in lowered
    if field == "full_name":
        return lowered == "alex example"
    if field == "linkedin_url":
        return "linkedin.com/in/example" in lowered
    return False


def usable_contact_value(field: str, value: Any) -> str:
    text = str(value or "").strip()
    if is_sample_contact_value(field, text):
        return ""
    return text


def usable_apply_profile(profile: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(profile or {})
    for field in ("full_name", "email", "phone", "linkedin_url"):
        cleaned[field] = usable_contact_value(field, cleaned.get(field))
    return cleaned
