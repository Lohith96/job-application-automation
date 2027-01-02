from __future__ import annotations

import re
from typing import Any

SAMPLE_CONTACT_VALUES = {
    "full_name": {"alex example", "casey applicant"},
    "email": {"alex.example@email.com", "casey.applicant@apply.test"},
    "phone": {"5550100100", "15550100100", "4150148821", "14150148821"},
    "linkedin_url": {
        "https://www.linkedin.com/in/example",
        "https://linkedin.com/in/example",
        "http://www.linkedin.com/in/example",
        "linkedin.com/in/example",
        "https://www.linkedin.com/in/casey-applicant",
        "https://linkedin.com/in/casey-applicant",
        "linkedin.com/in/casey-applicant",
    },
}
CONTACT_FIELDS = ("full_name", "email", "phone", "linkedin_url")
EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(r"((?:\+?\d{1,3}[\s.-]?)?\(\d{3}\)\s?\d[\d\s.-]{5,}\d|\+?\d[\d\s().-]{8,}\d)")
LINKEDIN_RE = re.compile(r"(https?://)?(www\.)?linkedin\.com/in/[A-Za-z0-9_-]+/?", re.I)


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
        return national_phone(text) in {"5550100100", "4150148821"} or digits in {
            "5550100100",
            "15550100100",
            "4150148821",
            "14150148821",
        }
    if field == "email":
        return lowered.endswith("@apply.test") or (lowered.endswith("@email.com") and "example" in lowered)
    if field == "full_name":
        return lowered in {"alex example", "casey applicant"}
    if field == "linkedin_url":
        return "linkedin.com/in/example" in lowered or "linkedin.com/in/casey-applicant" in lowered
    return False


def usable_contact_value(field: str, value: Any) -> str:
    text = str(value or "").strip()
    if is_sample_contact_value(field, text):
        return ""
    return text


def usable_apply_profile(profile: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(profile or {})
    resume_fields = {str(item) for item in (cleaned.get("_resume_contact_fields") or [])}
    for field in CONTACT_FIELDS:
        if field in resume_fields:
            continue
        cleaned[field] = usable_contact_value(field, cleaned.get(field))
    return cleaned


def _normalize_linkedin(value: str) -> str:
    text = (value or "").strip().rstrip("/")
    if not text:
        return ""
    if text.startswith("http://") or text.startswith("https://"):
        return text
    if text.startswith("www."):
        return "https://" + text
    if text.startswith("linkedin.com/"):
        return "https://www." + text
    return text


def _resume_hyperlinks(docx_path: str) -> list[str]:
    import zipfile
    from pathlib import Path

    path = Path(docx_path)
    if not path.exists():
        return []
    try:
        with zipfile.ZipFile(path) as archive:
            rels = archive.read("word/_rels/document.xml.rels")
    except Exception:
        return []
    return re.findall(r'Target="([^"]+)"', rels.decode("utf-8", "ignore"))


def contact_from_resume(resume_path: str | None) -> dict[str, str]:
    path = str(resume_path or "").strip()
    if not path:
        return {}
    try:
        from .resume_docx import parse_resume

        parsed = parse_resume(path)
    except Exception:
        return {}
    blob = " ".join(part for part in (parsed.name, parsed.contact_text, parsed.full_text[:400]) if part)
    email_match = EMAIL_RE.search(parsed.contact_text or "") or EMAIL_RE.search(blob)
    phone_match = PHONE_RE.search(parsed.contact_text or "") or PHONE_RE.search(blob)
    linkedin_match = LINKEDIN_RE.search(blob)
    linkedin = linkedin_match.group(0) if linkedin_match else ""
    if not linkedin:
        for target in _resume_hyperlinks(path):
            found = LINKEDIN_RE.search(target)
            if found:
                linkedin = found.group(0)
                break
    contact = {
        "full_name": str(parsed.name or "").strip(),
        "email": email_match.group(0).strip() if email_match else "",
        "phone": phone_match.group(0).strip() if phone_match else "",
        "linkedin_url": _normalize_linkedin(linkedin),
    }
    return {field: value for field, value in contact.items() if value}


def apply_profile_from_resume(profile: dict[str, Any], resume_path: str | None) -> dict[str, Any]:
    merged = usable_apply_profile(profile)
    contact = contact_from_resume(resume_path)
    used: list[str] = []
    for field in CONTACT_FIELDS:
        value = contact.get(field) or ""
        if value:
            merged[field] = value
            used.append(field)
    if used:
        merged["_resume_contact_fields"] = used
    return merged
