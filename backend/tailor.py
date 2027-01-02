from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .ai.adapter import AIAdapter, PasteRequired, prompt_for_payload
from .ats_gaps import claims_unevidenced_text
from .ai.payload import build_tailor_payload, validate_tailor_json
from .paths import DATA_DIR
from .pdf_pages import render_and_count
from .resume_docx import (
    ParsedResume,
    apply_slot_replacements,
    build_diff,
    current_replacements,
    parse_resume,
    replacements_from_model,
)


class TailorError(RuntimeError):
    pass


def _finish_sentence(text: str) -> str:
    trimmed = (text or "").strip().rstrip(",;: ")
    if trimmed and trimmed[-1] not in ".!?":
        trimmed += "."
    return trimmed


def shorten_text(text: str, pct: float = 0.12) -> str:
    raw = (text or "").strip()
    words = raw.split()
    if len(words) <= 8:
        return raw
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", raw) if part.strip()]
    if len(sentences) > 1:
        return " ".join(sentences[:-1])
    for separator in ("; ", ", "):
        if separator in raw:
            head = raw.rsplit(separator, 1)[0].strip()
            if 8 <= len(head.split()) < len(words):
                return _finish_sentence(head)
    keep = max(8, int(round(len(words) * (1.0 - pct))))
    if keep >= len(words):
        keep = len(words) - 1
    clipped = words[:keep]
    while len(clipped) > 8 and re.fullmatch(r"\d+(?:\.\d+)?%?", clipped[-1].rstrip(".,;:")):
        clipped.pop()
    return _finish_sentence(" ".join(clipped))


def _working_docx(job_id: str) -> Path:
    path = DATA_DIR / "tailored" / f"{job_id}.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _working_pdf(job_id: str) -> Path:
    path = DATA_DIR / "pdfs" / f"{job_id}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def enforce_one_page(
    source_docx: Path,
    dest_docx: Path,
    replacements: dict[str, str],
    *,
    job_id: str,
    max_iters: int = 14,
) -> dict[str, Any]:
    current = dict(replacements)
    history = []
    parsed = apply_slot_replacements(source_docx, dest_docx, current)
    pdf, pages = render_and_count(dest_docx, _working_pdf(job_id))
    history.append({"iteration": 0, "pages": pages, "action": "initial"})
    iteration = 0
    while pages > 1 and iteration < max_iters:
        iteration += 1
        # Shorten the longest modified slots by 10-15%.
        ranked = sorted(current.items(), key=lambda kv: len(kv[1].split()), reverse=True)
        changed = False
        for slot_id, text in ranked[:3]:
            shorter = shorten_text(text, 0.12)
            if shorter != text:
                current[slot_id] = shorter
                changed = True
        if not changed:
            # Last resort: also trim the longest remaining bullets.
            for slot_id, text in ranked:
                shorter = shorten_text(text, 0.15)
                if shorter != text:
                    current[slot_id] = shorter
                    changed = True
                    break
        if not changed:
            break
        parsed = apply_slot_replacements(source_docx, dest_docx, current)
        pdf, pages = render_and_count(dest_docx, _working_pdf(job_id))
        history.append({"iteration": iteration, "pages": pages, "action": "trim_12pct"})
    if pages != 1:
        raise TailorError(
            f"Resume PDF is {pages} pages after tightening; strict 1-page guarantee failed"
        )
    return {
        "pages": pages,
        "pdf_path": str(pdf),
        "replacements": current,
        "parsed": parsed,
        "history": history,
    }


def tailor_resume(
    *,
    base_docx: Path,
    job_id: str,
    jd_text: str,
    adapter: AIAdapter,
    instruction: str | None = None,
    current_slots: dict[str, Any] | None = None,
    pasted_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    parsed = parse_resume(base_docx)
    payload = build_tailor_payload(
        parsed.payload_slots(),
        jd_text,
        instruction=instruction,
        current=current_slots,
    )
    prompt = prompt_for_payload(payload)
    allowed = {s.id for s in parsed.slots}
    if pasted_json is not None:
        model_json = validate_tailor_json(pasted_json, allowed)
    else:
        try:
            raw = adapter.complete_json(prompt)
        except PasteRequired:
            raise
        model_json = validate_tailor_json(raw, allowed)
    replacements = replacements_from_model(parsed, model_json)
    if instruction is None:
        # The AI may only reword. A line naming a skill from the job that the resume never mentions goes back to the original.
        originals = current_replacements(parsed)
        for slot_id, text in list(replacements.items()):
            if text != originals.get(slot_id) and claims_unevidenced_text(text, jd_text, parsed.full_text):
                replacements[slot_id] = originals[slot_id]
    if not replacements:
        replacements = current_replacements(parsed)
    dest = _working_docx(job_id)
    tightened = enforce_one_page(base_docx, dest, replacements, job_id=job_id)
    tailored_parsed: ParsedResume = tightened["parsed"]
    diff = build_diff(parsed, tailored_parsed)
    return {
        "docx_path": str(dest),
        "pdf_path": tightened["pdf_path"],
        "pages": tightened["pages"],
        "replacements": tightened["replacements"],
        "slots": tailored_parsed.payload_slots(),
        "preview": tailored_parsed.paragraphs,
        "diff": diff,
        "history": tightened["history"],
        "prompt": prompt,
        "payload": payload,
        "model_json": model_json,
    }


def preview_payload(docx_path: Path) -> dict[str, Any]:
    parsed = parse_resume(docx_path)
    return {
        "name": parsed.name,
        "paragraphs": parsed.paragraphs,
        "slots": parsed.payload_slots(),
        "full_text": parsed.full_text,
    }
