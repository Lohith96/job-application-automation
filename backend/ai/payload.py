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

APPLY_QUESTIONS_PROMPT = """You answer job application questions from the candidate profile, resume, saved answers, and job description.
Rules:
- Return JSON only, no markdown.
- Use only facts already present in the profile, resume, saved answers, or job description.
- Do not invent employers, titles, years, tools, degrees, metrics, or work authorization.
- If a saved answer matches the question, reuse it.
- For yes/no or multiple-choice questions, answer with one of the given options.
- For a date field, answer in that control's format.
- Do not choose Decline to answer, -- No answer --, or a similar placeholder unless a saved answer already says that.
- Do not guess gender, race, ethnicity, veteran status, disability, or a citizenship category such as US Citizen, Green Card, or EAD.
- Do not put a country such as United States into Address, City, State, or Postal.
- First name and last name are different fields. Do not put the full name into both.
- Do not treat willing_to_relocate as an answer to a hybrid, in-office, or onsite question.
- If the materials do not support an answer, set unknown to true and leave answer empty.
JSON shape:
{"answers":[{"question":"...","answer":"...","unknown":false}]}
"""

APPLY_ERROR_PROMPT = """You decide the next Apply step after a job application page failed or returned an error.
Rules:
- Return JSON only, no markdown.
- Use only the page text, profile, resume, and saved answers.
- Do not invent a city, work authorization, sponsorship, or any other fact.
- Do not choose submit. A failed submit must go back to review.
- If a required field is missing and the materials contain a value for it, use fix_field.
- If the page asks whether the application was finished and the form still shows an error, click No.
- If the form is not open and the page shows Application or Apply for this Job, click that control.
- If the materials do not support a fix, use ask_user or stop.
JSON shape:
{"decision":"fix_field","field":"Location","value":"","click":"","reason":""}
"""

APPLY_ACTION_PROMPT = """You decide the next Apply action from the current job page.
Rules:
- Return JSON only, no markdown.
- Read the goal, page text, and visible controls.
- Choose one action: click, fill, upload, ask_user, wait, or stop.
- Click only a control that is listed on the page.
- To open an application, click Apply, Apply Now, Apply for this Job, or Application.
- Do not click Back, Back to Jobs, Share, or Submit.
- Do not submit the application. Filling and review happen before any submit.
- Do not invent a field value. Use only the profile or resume.
- If the application form is already visible, use wait.
JSON shape:
{"action":"click","target":"Apply Now","value":"","reason":""}
"""

APPLY_PAGE_PROMPT = """You decide the next Apply step from the current application page.
Rules:
- Return JSON only, no markdown.
- Read the goal, page text, visible controls, and each field's label, kind, format, value, and options.
- Choose one action: click, fill, upload, ask_user, verify, wait, review, or stop.
- Click only a control that is listed on the page.
- To open an application, click Apply, Apply Now, Apply for this Job, Application, Next, Continue, or Review.
- Do not click Back, Back to Jobs, Share, or Submit.
- Do not submit the application. Filling and review happen before any submit.
- Fill only with values already present in the profile, resume, or saved answers.
- Do not invent location, work authorization, hybrid willingness, gender, race, veteran status, or disability.
- If a required answer is not in those materials, use ask_user and name that field.
- If fields were just filled, use verify.
- If the form is filled and the required answers are present, use review.
- Sign-in, 2FA, and CAPTCHA are not yours to complete. Use wait.
- A date field must keep that control's format.
JSON shape:
{"action":"fill","target":"","value":"","fields":[{"label":"First name","value":""}],"reason":""}
"""

APPLY_VERIFY_PROMPT = """You verify each filled application field on the current page.
Rules:
- Return JSON only, no markdown.
- Check every listed field.
- A field is ok only when its value matches the resume, profile, saved answers, or the answer the candidate just gave.
- Do not invent a replacement value.
- Do not guess gender, race, ethnicity, veteran status, disability, location, work authorization, or hybrid willingness.
- First name and last name must stay split. Do not accept the full name in both boxes.
- Do not accept a country such as United States in Address, City, State, or Postal.
- A date field is ok only when the value uses that control's format.
- If a field is wrong and the materials contain the correct value, set ok to false and put that known value in expected.
- If a field is wrong and the materials do not contain the answer, set ok to false and leave expected empty.
JSON shape:
{"fields":[{"label":"First name","ok":true,"value":"","expected":"","reason":""}],"action":"review"}
"""

APPLY_REPAIR_PROMPT = """You reformat one application field so the control accepts the same answer.
Rules:
- Return JSON only, no markdown.
- Reformat the SAME answer so the control accepts it.
- Never change its meaning or invent facts.
- Dates follow the control's format.
- Phones follow the placeholder or pattern.
- Choices must be exactly one of the allowed options.
- Numeric fields get digits only.
- If it cannot be made valid, return an empty value.
JSON shape:
{"value":"","reason":""}
"""

SUGGEST_PROMPT = """You write resume suggestions from the JOB DESCRIPTION as full resume bullets, not short skill-line rewrites.
Goal: give the candidate several complete bullets they can add or use to replace a weaker line.
Rules:
- Return JSON only, no markdown.
- Write extra_points as full resume bullets taken from the job description, in this style: "Design, deploy, and maintain secure, highly available AWS infrastructure using EC2, EKS, S3, RDS, Lambda, VPC, and IAM, sustaining 99.99% availability."
- Each extra point must be a complete bullet: action, job-description duty, evidenced tools, and an outcome when the resume already has one.
- Use only tools and duties already evidenced on the resume for extra_points. Reuse metrics already on the resume. Do not invent employers, titles, or new metrics.
- Do not return short skill rewrites such as adding one keyword to a skills line.
- Return 6 to 8 extra resume points. Each extra point must cover a different job-description duty or keyword cluster.
- Extra points must not repeat each other, even with different wording. Do not reuse the same id.
- Put JD tools or duties that are not evidenced on the resume in optional_points. Do not put those tools in extra_points or changes.
- Write each optional point as a full resume bullet. In the reason, say to include it only if the candidate has hands-on experience.
- changes may rewrite an existing experience bullet into a full JD-based bullet. Do not change skill lines.
- Extra points and optional points can be added to the resume or used to replace a weaker bullet.
- In each reason, name the job-description requirement the suggestion covers.
JSON shape:
{"changes":[{"id":"bullet_7","suggested":"...","reason":"..."}],"extra_points":[{"id":"extra_1","text":"...","reason":"...","suggested_replace_id":"bullet_12"}],"optional_points":[{"id":"optional_1","text":"...","reason":"...","suggested_replace_id":"bullet_12","tool":"node.js"}]}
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
    optional = []
    for index, item in enumerate(data.get("optional_points") or [], start=1):
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        replace_id = str(item.get("suggested_replace_id") or "")
        optional.append(
            {
                "id": str(item.get("id") or f"optional_{index}"),
                "text": text.strip(),
                "reason": str(item.get("reason") or "").strip(),
                "suggested_replace_id": replace_id if replace_id in bullet_ids else "",
                "tool": str(item.get("tool") or "").strip(),
            }
        )
    return {"changes": changes, "extra_points": extras, "optional_points": optional}
