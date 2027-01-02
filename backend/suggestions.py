from __future__ import annotations

import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .ai.adapter import AIAdapter, PasteRequired
from .ai.payload import build_suggest_payload, build_suggest_prompt, validate_suggestions_json
from .ats_gaps import claims_unevidenced_text, refine_suggestions
from .pdf_pages import render_and_count
from .resume_docx import (
    apply_slot_replacements,
    build_diff,
    insert_bullet,
    parse_resume,
    remove_bullet,
    replace_paragraph_text,
)
from .tailor import TailorError, _working_docx, _working_pdf, enforce_one_page

_RESUME_EDIT_LOCK = threading.Lock()


def suggestion_prompt(slots: dict[str, Any], jd_text: str, original: dict[str, Any] | None = None) -> str:
    return build_suggest_prompt(build_suggest_payload(slots, jd_text, original=original))


def _offline_duties(jd_text: str) -> list[dict[str, str]]:
    """Keep action-led JD sentences as unverified options in offline mode."""
    points = []
    for sentence in re.split(r"[\n•]+|(?<=[.;])\s+", jd_text):
        text = re.sub(r"^\s*(?:[-*–—]|\d+[.)])?\s*", "", sentence).strip().rstrip(".;")
        if not 55 <= len(text) <= 300 or re.search(r"\d%|https?://|@", text):
            continue
        if re.match(
            r"^(?:Design|Build|Develop|Maintain|Manage|Implement|Automate|Integrate|Configure|"
            r"Deploy|Monitor|Optimize|Troubleshoot|Support|Collaborate|Create|Establish|"
            r"Improve|Standardize|Migrate|Lead|Work|Partner|Ensure|Perform|Test|Document|"
            r"Enable|Deliver|Architect|Secure|Review|Analyze|Resolve|Enforce|Define|Operate)\b",
            text, re.I,
        ):
            points.append({"text": text[0].upper() + text[1:] + "."})
    return points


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
        validated = validate_suggestions_json(pasted_json, allowed_ids)
    else:
        prompt = suggestion_prompt(slots, jd_text, original=original)
        try:
            raw = adapter.complete_json(prompt)
        except PasteRequired:
            raise
        validated = validate_suggestions_json(raw, allowed_ids)
        if getattr(adapter, "provider", None) == "mock":
            validated["optional_points"].extend(_offline_duties(jd_text))
    return refine_suggestions(
        validated,
        slots,
        jd_text,
        original=original,
        allowed_ids=allowed_ids,
    )


def _result_payload(base_docx: Path, tailored_path: Path, job_id: str, pages: int, pdf_path: str) -> dict[str, Any]:
    base = parse_resume(base_docx)
    parsed = parse_resume(tailored_path)
    return {
        "docx_path": str(tailored_path),
        "pdf_path": pdf_path,
        "pages": pages,
        "slots": parsed.payload_slots(),
        "preview": parsed.paragraphs,
        "diff": build_diff(base, parsed),
        "history": [{"iteration": 0, "pages": pages, "action": "preview"}],
        "over_page": pages > 1,
    }


def prepare_manual_preview(base_docx: Path, job_id: str) -> dict[str, Any]:
    with _RESUME_EDIT_LOCK:
        tailored_path = _working_docx(job_id)
        if not tailored_path.exists():
            shutil.copyfile(base_docx, tailored_path)
        pdf, pages = render_and_count(tailored_path, _working_pdf(job_id))
        return _result_payload(base_docx, tailored_path, job_id, pages, str(pdf))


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
        "over_page": False,
    }


def _edit_line_index(parsed, target_id: str) -> int:
    target_id = (target_id or "").strip()
    if target_id.startswith("para_"):
        try:
            return int(target_id[5:])
        except ValueError as exc:
            raise TailorError("Choose a resume line to edit.") from exc
    slot = parsed.slot_map().get(target_id)
    if slot is None:
        raise TailorError("Choose a resume line to edit.")
    return slot.para_index


def apply_resume_point(
    *,
    base_docx: Path,
    job_id: str,
    action: str,
    text: str = "",
    target_id: str = "",
    jd_text: str = "",
) -> dict[str, Any]:
    tailored_path = _working_docx(job_id)
    if not tailored_path.exists():
        raise TailorError("Tailor the resume before editing resume points")
    with _RESUME_EDIT_LOCK:
        return _apply_resume_point_locked(
            base_docx=base_docx,
            job_id=job_id,
            action=action,
            text=text,
            target_id=target_id,
            jd_text=jd_text,
            tailored_path=tailored_path,
        )


def _apply_resume_point_locked(
    *,
    base_docx: Path,
    job_id: str,
    action: str,
    text: str,
    target_id: str,
    jd_text: str,
    tailored_path: Path,
) -> dict[str, Any]:
    parsed = parse_resume(tailored_path)
    original = parse_resume(base_docx)
    resume_text = original.full_text + " " + parsed.full_text
    cleaned = (text or "").strip()
    action = (action or "").strip().lower()
    target_id = (target_id or "").strip()

    if action in {"add", "replace", "apply_line"}:
        if not cleaned:
            raise TailorError("Each resume point needs text before it can be placed.")
        if action == "apply_line" and jd_text and claims_unevidenced_text(cleaned, jd_text, resume_text):
            raise TailorError("That point adds a tool or skill the resume does not already support.")
    if action == "edit_line" and not cleaned:
        raise TailorError("Each resume line needs text before it can be saved.")

    if action == "add":
        insert_bullet(tailored_path, tailored_path, cleaned, after_slot_id=target_id)
    elif action == "remove":
        if not target_id.startswith("bullet_"):
            raise TailorError("Drag a resume bullet off to remove it.")
        bullets = [slot for slot in parsed.slots if slot.kind == "bullet"]
        if len(bullets) <= 1:
            raise TailorError("Keep at least one bullet on the resume.")
        remove_bullet(tailored_path, tailored_path, target_id)
    elif action in {"replace", "apply_line"}:
        slot_map = parsed.slot_map()
        slot = slot_map.get(target_id)
        if slot is None:
            raise TailorError("Drop the point onto a resume line.")
        if action == "replace" and slot.kind != "bullet":
            raise TailorError("Drop extra points onto a resume bullet.")
        apply_slot_replacements(tailored_path, tailored_path, {target_id: cleaned})
    elif action == "edit_line":
        para_index = _edit_line_index(parsed, target_id)
        try:
            replace_paragraph_text(tailored_path, tailored_path, para_index, cleaned)
        except ValueError as exc:
            raise TailorError(str(exc)) from exc
    else:
        raise TailorError("Unknown resume point action.")

    pdf, pages = render_and_count(tailored_path, _working_pdf(job_id))
    return _result_payload(base_docx, tailored_path, job_id, pages, str(pdf))
