from __future__ import annotations

import json
import re
from typing import Any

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
