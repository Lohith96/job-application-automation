from __future__ import annotations

import re
import unicodedata


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SPACES = re.compile(r"\s+")
_MULTI_UNDERSCORE = re.compile(r"_+")


def sanitize_component(value: str, fallback: str = "unknown", max_len: int = 60) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = text.encode("ascii", "ignore").decode("ascii")
    text = _UNSAFE.sub("", text)
    text = text.replace("&", " and ")
    text = _SPACES.sub("_", text.strip())
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", text)
    text = _MULTI_UNDERSCORE.sub("_", text).strip("._-")
    if not text:
        text = fallback
    return text[:max_len]


def name_prefix(*names: str) -> str:
    """“Ann Lee” saves files as “Ann_resume_…”. The first name that is filled in counts."""
    for name in names:
        first = sanitize_component((str(name or "").split() or [""])[0], fallback="", max_len=30)
        if first:
            return f"{first.capitalize() if first.isupper() or first.islower() else first}_resume"
    return "My_resume"


def name_in_file(filename: str) -> str:
    """“Ann_Lee-Resume (2).docx” names Ann. Empty when the file is only called “resume”."""
    words = re.findall(r"[^\W\d_]{2,}", re.sub(r"\.[A-Za-z]{2,5}$", "", str(filename or "")))
    return next((w for w in words if w.lower() not in {"my", "the", "resume", "résumé", "cv", "final", "updated", "new", "copy", "base", "latest", "version", "curriculum", "vitae", "sample"}), "")


def resume_filename(prefix: str, company: str, role: str, ext: str = ".docx") -> str:
    safe_prefix = sanitize_component(prefix, fallback="My_resume", max_len=40)
    safe_company = sanitize_component(company, fallback="Company")
    safe_role = sanitize_component(role, fallback="Role")
    if not ext.startswith("."):
        ext = "." + ext
    return f"{safe_prefix}_{safe_company}_{safe_role}{ext}"
