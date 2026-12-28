from __future__ import annotations

import json
import re
from typing import Any

from ..ats_gaps import analyze_ats_gaps, slots_text

FORBIDDEN_MARKERS = (
    "<html",
    "<div",
    "<w:r",
    "<w:t",
    "word/document.xml",
    "<?xml",
    "base-search-card",
    "<!doctype",
)

SYSTEM_PROMPT = """You tailor a one-page resume. You receive ONLY existing resume slots and cleaned job-description text.
Rules:
- Return JSON only, no markdown.
- Change only the provided slot ids. Do not invent new bullets, jobs, or skill categories.
- Keep each replacement similar in length to the original so the resume stays one page.
- Do not add technologies that are not already evidenced on the resume unless the original slot already mentions a close equivalent.
- Preserve measurable results when they still fit.
JSON shape:
{"summary":"...","bullets":[{"id":"bullet_7","text":"..."}],"skills":[{"id":"skill_30","text":"..."}]}
"""

SUGGEST_PROMPT = """You write ATS resume suggestions from the JOB DESCRIPTION, not by paraphrasing the current resume.
Goal: help this one-page resume pass an ATS screen for this job.
Rules:
- Return JSON only, no markdown.
- Start from the job description: required skills, tools, and responsibilities an ATS would look for.
- Use ats_gaps.surface_for_ats for JD terms the resume already supports under another name. Put those exact JD keywords into a skill line, summary, or bullet.
- Use ats_gaps.jd_responsibilities to write extra resume points that cover missing JD duties, using only work already evidenced on the resume.
- Do not invent employers, titles, metrics, tools, or duties. If a JD skill is in ats_gaps.do_not_claim, do not add it to the resume.
- Do not return near-paraphrases of existing bullets or unchanged skill lines. If a line already covers the JD point, skip it.
- Return 6 to 8 extra resume points. Each extra point must cover a different job-description duty or keyword cluster.
- Extra points must not repeat each other, even with different wording. Do not reuse the same id.
- Suggest changes only for existing slot ids.
- Extra points can be added to the resume or used to replace a weaker bullet. Keep each point concise so the resume can stay one page.
- In each reason, name the job-description requirement the suggestion covers.
JSON shape:
{"changes":[{"id":"bullet_7","suggested":"...","reason":"..."}],"extra_points":[{"id":"extra_1","text":"...","reason":"...","suggested_replace_id":"bullet_12"}]}
"""


def clean_jd_text(jd: str, limit: int = 6000) -> str:
    text = jd or ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def build_tailor_payload(
    slots: dict[str, Any],
    jd_text: str,
    *,
    instruction: str | None = None,
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "task": "revise_resume" if instruction else "tailor_resume",
        "jd": clean_jd_text(jd_text),
        "slots": {
            "summary": slots.get("summary") or "",
            "bullets": slots.get("bullets") or [],
            "skills": slots.get("skills") or [],
        },
    }
    if current:
        payload["current"] = current
    if instruction:
        payload["instruction"] = instruction.strip()
    blob = json.dumps(payload)
    lowered = blob.lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise ValueError(f"Refusing to send raw markup to the model ({marker})")
    return payload


def payload_token_estimate(payload: dict[str, Any]) -> int:
    return max(1, len(json.dumps(payload)) // 4)


def extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip()
        raw = re.sub(r"```$", "", raw).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValueError("Model response did not contain JSON")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("Model JSON was not an object")
    return data


def validate_tailor_json(data: dict[str, Any], allowed_ids: set[str]) -> dict[str, Any]:
    clean: dict[str, Any] = {"bullets": [], "skills": []}
    if isinstance(data.get("summary"), str):
        clean["summary"] = data["summary"].strip()
    for item in data.get("bullets") or []:
        if isinstance(item, dict) and str(item.get("id")) in allowed_ids and isinstance(item.get("text"), str):
            clean["bullets"].append({"id": str(item["id"]), "text": item["text"].strip()})
    for item in data.get("skills") or []:
        if isinstance(item, dict) and str(item.get("id")) in allowed_ids and isinstance(item.get("text"), str):
            clean["skills"].append({"id": str(item["id"]), "text": item["text"].strip()})
    return clean


def build_prompt(payload: dict[str, Any]) -> str:
    return SYSTEM_PROMPT + "\n\nINPUT:\n" + json.dumps(payload, indent=2)


def build_suggest_payload(
    slots: dict[str, Any],
    jd_text: str,
    *,
    original: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resume_text = f"{slots_text(original)} {slots_text(slots)}".strip()
    payload = {
        "task": "suggest_resume_changes",
        "jd": clean_jd_text(jd_text),
        "slots": {
            "summary": slots.get("summary") or "",
            "bullets": slots.get("bullets") or [],
            "skills": slots.get("skills") or [],
        },
        "ats_gaps": analyze_ats_gaps(jd_text, resume_text),
    }
    if original:
        payload["original"] = original
    blob = json.dumps(payload)
    lowered = blob.lower()
    for marker in FORBIDDEN_MARKERS:
        if marker in lowered:
            raise ValueError(f"Refusing to send raw markup to the model ({marker})")
    return payload


def build_suggest_prompt(payload: dict[str, Any]) -> str:
    return SUGGEST_PROMPT + "\n\nINPUT:\n" + json.dumps(payload, indent=2)


def validate_suggestions_json(data: dict[str, Any], allowed_ids: set[str]) -> dict[str, Any]:
    changes = []
    for item in data.get("changes") or []:
        if not isinstance(item, dict):
            continue
        slot_id = str(item.get("id") or "")
        suggested = item.get("suggested")
        if slot_id in allowed_ids and isinstance(suggested, str) and suggested.strip():
            changes.append(
                {
                    "id": slot_id,
                    "suggested": suggested.strip(),
                    "reason": str(item.get("reason") or "").strip(),
                }
            )
    extras = []
    bullet_ids = {slot_id for slot_id in allowed_ids if slot_id.startswith("bullet_")}
    for index, item in enumerate(data.get("extra_points") or [], start=1):
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        replace_id = str(item.get("suggested_replace_id") or "")
        extras.append(
            {
                "id": str(item.get("id") or f"extra_{index}"),
                "text": text.strip(),
                "reason": str(item.get("reason") or "").strip(),
                "suggested_replace_id": replace_id if replace_id in bullet_ids else "",
            }
        )
    return {"changes": changes, "extra_points": extras}
