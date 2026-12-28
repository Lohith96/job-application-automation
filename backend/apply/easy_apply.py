from __future__ import annotations

import re
from typing import Any

EASY_APPLY_ROOT_SELECTORS = (
    ".jobs-easy-apply-modal",
    ".jobs-easy-apply-modal__content",
    ".jobs-easy-apply-content",
    "[data-test-modal-id='easy-apply-modal']",
    "[data-sdui-screen*='EasyApply']",
    "dialog[data-testid='dialog'][open]",
    "dialog[open]",
    "[role='dialog']",
)

APPLY_QUESTIONS_PROMPT = """You answer job application questions from the candidate profile, resume, saved answers, and job description.
Rules:
- Return JSON only, no markdown.
- Use only facts already present in the profile, resume, saved answers, or job description.
- Do not invent employers, titles, years, tools, degrees, metrics, or work authorization.
- If a saved answer matches the question, reuse it.
- For yes/no or multiple-choice questions, answer with one of the given options.
- If the materials do not support an answer, set unknown to true and leave answer empty.
JSON shape:
{"answers":[{"question":"...","answer":"...","unknown":false}]}
"""


def is_linkedin_easy_apply_url(url: str) -> bool:
    return bool(re.search(r"linkedin\.com/jobs/view/\d+/apply\b", url or "", re.I))


def national_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("1") and len(digits) == 11:
        return digits[1:]
    return digits


def country_code_label(phone: str, location: str = "") -> str:
    digits = re.sub(r"\D", "", phone or "")
    blob = f"{phone} {location}".lower()
    if (phone or "").strip().startswith("+1") or (digits.startswith("1") and len(digits) == 11) or "united states" in blob:
        return "United States (+1)"
    return ""


def profile_value_for_field(label: str, profile: dict[str, Any]) -> str:
    hay = (label or "").lower()
    if "country" in hay and "code" in hay:
        return country_code_label(str(profile.get("phone") or ""), str(profile.get("location") or ""))
    if any(token in hay for token in ("mobile", "phone number", "phone", "tel")):
        phone = str(profile.get("phone") or "")
        national = national_phone(phone)
        return national or phone
    if "email" in hay or "e-mail" in hay:
        return str(profile.get("email") or "")
    if any(token in hay for token in ("full name", "first name", "last name")) or hay.strip() in {"name", "your name"}:
        return str(profile.get("full_name") or "")
    if "linkedin" in hay:
        return str(profile.get("linkedin_url") or "")
    if "city" in hay or "location" in hay:
        return str(profile.get("location") or "")
    return ""


def option_matches(label: str, option: str) -> bool:
    hay = re.sub(r"\s+", " ", (label or "").strip().lower())
    wanted = re.sub(r"\s+", " ", (option or "").strip().lower())
    if not hay or not wanted:
        return False
    if hay == wanted:
        return True
    if len(hay) > 40:
        return False
    return bool(re.search(rf"\b{re.escape(wanted)}\b", hay))


def choose_option(answer: str, options: list[str]) -> str:
    wanted = (answer or "").strip().lower()
    if not wanted:
        return ""
    cleaned = [str(option).strip() for option in options if str(option).strip()]
    for option in cleaned:
        if option.lower() == wanted:
            return option
    for option in cleaned:
        lowered = option.lower()
        if ":" in lowered or lowered.startswith("urn"):
            continue
        if re.search(rf"\b{re.escape(wanted)}\b", lowered) or re.search(rf"\b{re.escape(lowered)}\b", wanted):
            return option
    if wanted in {"yes", "y", "true"} or wanted.startswith("authorized") or "authorized to work" in wanted:
        for option in cleaned:
            if option.lower() in {"yes", "y", "true"}:
                return option
    if wanted in {"no", "n", "false"} or "not authorized" in wanted:
        for option in cleaned:
            if option.lower() in {"no", "n", "false"}:
                return option
    return ""
