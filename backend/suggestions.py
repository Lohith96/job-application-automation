from __future__ import annotations

from pathlib import Path
from typing import Any

from .ai.adapter import AIAdapter, PasteRequired
from .ai.payload import build_suggest_payload, build_suggest_prompt, validate_suggestions_json
from .ats_gaps import refine_suggestions
from .resume_docx import build_diff, parse_resume
from .tailor import TailorError, _working_docx, enforce_one_page


def suggestion_prompt(slots: dict[str, Any], jd_text: str, original: dict[str, Any] | None = None) -> str:
    return build_suggest_prompt(build_suggest_payload(slots, jd_text, original=original))


def generate_suggestions(
    *,
    slots: dict[str, Any],
    jd_text: str,
    adapter: AIAdapter,
    allowed_ids: set[str],
    original: dict[str, Any] | None = None,
    pasted_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if pasted_json is not None:
        return validate_suggestions_json(pasted_json, allowed_ids)
    prompt = suggestion_prompt(slots, jd_text, original=original)
    try:
        raw = adapter.complete_json(prompt)
    except PasteRequired:
        raise
    validated = validate_suggestions_json(raw, allowed_ids)
    return refine_suggestions(
        validated,
        slots,
        jd_text,
        original=original,
        allowed_ids=allowed_ids,
    )


def apply_suggestion_choices(
    *,
    base_docx: Path,
    job_id: str,
    choices: dict[str, Any],
) -> dict[str, Any]:
    tailored_path = _working_docx(job_id)
    if not tailored_path.exists():
        raise TailorError("Tailor the resume before applying suggestions")
    base = parse_resume(base_docx)
    tailored = parse_resume(tailored_path)
    replacements = {slot.id: slot.text for slot in tailored.slots}
    allowed = set(replacements)
    for item in choices.get("changes") or []:
        if not isinstance(item, dict) or item.get("action") != "replace":
            continue
        slot_id = str(item.get("id") or "")
        text = str(item.get("text") or "").strip()
        if slot_id in allowed and text:
            replacements[slot_id] = text
    bullet_ids = {slot.id for slot in tailored.slots if slot.kind == "bullet"}
    for item in choices.get("extras") or []:
        if not isinstance(item, dict) or item.get("action") != "replace":
            continue
        replace_id = str(item.get("replace_id") or "")
        text = str(item.get("text") or "").strip()
        if replace_id in bullet_ids and text:
            replacements[replace_id] = text
    tightened = enforce_one_page(base_docx, tailored_path, replacements, job_id=job_id)
    parsed = tightened["parsed"]
    return {
        "docx_path": str(tailored_path),
        "pdf_path": tightened["pdf_path"],
        "pages": tightened["pages"],
        "slots": parsed.payload_slots(),
        "preview": parsed.paragraphs,
        "diff": build_diff(base, parsed),
        "history": tightened["history"],
    }
