from __future__ import annotations

import json

from backend.ai.adapter import (
    CHATGPT_ATTACHMENT_INSTRUCTION,
    PROVIDERS,
    _chatgpt_prompt_became_attachment,
    available_providers,
    get_adapter,
)
from backend.ai.payload import (
    FORBIDDEN_MARKERS,
    build_prompt,
    build_suggest_payload,
    build_suggest_prompt,
    build_tailor_payload,
    payload_token_estimate,
    validate_tailor_json,
)
from backend.resume_docx import parse_resume


def test_payload_contains_slots_not_markup(fixture_resume):
    parsed = parse_resume(fixture_resume)
    jd = "<html><body><div>Senior Cloud Engineer AWS Kubernetes</div></body></html>"
    payload = build_tailor_payload(parsed.payload_slots(), jd)
    blob = json.dumps(payload).lower()
    for marker in FORBIDDEN_MARKERS:
        assert marker not in blob
    assert "bullet_" in blob
    assert "aws" in payload["jd"].lower()
    assert payload_token_estimate(payload) < 2500
    prompt = build_prompt(payload)
    assert "word/document.xml" not in prompt
    assert "<w:r" not in prompt


def test_suggest_payload_is_driven_by_jd_ats_gaps(fixture_resume):
    parsed = parse_resume(fixture_resume)
    payload = build_suggest_payload(
        parsed.payload_slots(),
        "Need Kubernetes, RDBMS, Node.JS, monitoring, and SQS.",
        original=parsed.payload_slots(),
    )
    prompt = build_suggest_prompt(payload)
    assert payload["task"] == "suggest_resume_changes"
    assert "ats_gaps" in payload
    assert "do_not_claim" in payload["ats_gaps"]
    assert "JOB DESCRIPTION" in prompt
    assert "ats_gaps" in prompt
    assert "optional_points" in prompt
    assert "full resume bullets" in prompt


def test_validate_tailor_json_drops_unknown_slots():
    clean = validate_tailor_json(
        {
            "summary": "Hello",
            "bullets": [{"id": "bullet_6", "text": "Did work"}, {"id": "invented", "text": "Nope"}],
            "skills": [{"id": "skill_18", "text": "AWS"}],
        },
        {"summary", "bullet_6", "skill_18"},
    )
    assert clean["bullets"] == [{"id": "bullet_6", "text": "Did work"}]
    assert all(item["id"] != "invented" for item in clean["bullets"])


def test_all_required_providers_are_registered():
    ids = {p["id"] for p in available_providers()}
    required = {
        "paste",
        "openai_api",
        "anthropic_api",
        "xai_api",
        "codex_cli",
        "chatgpt_web",
        "claude_cli",
        "claude_web",
        "grok_web",
    }
    assert required <= ids
    assert set(PROVIDERS) >= required


def test_chatgpt_attachment_prompt_asks_for_json_only():
    assert "attached text" in CHATGPT_ATTACHMENT_INSTRUCTION
    assert "JSON" in CHATGPT_ATTACHMENT_INSTRUCTION

    class Page:
        def inner_text(self, _selector):
            return "Pasted text.txt Document\nWhat would you like me to do with the attached text?"

    assert _chatgpt_prompt_became_attachment(Page())


def test_mock_adapter_returns_slot_json(fixture_resume):
    parsed = parse_resume(fixture_resume)
    payload = build_tailor_payload(parsed.payload_slots(), "Senior Cloud Engineer AWS Kubernetes Terraform")
    adapter = get_adapter("mock")
    data = adapter.complete_json(build_prompt(payload))
    assert "bullets" in data
    assert data["bullets"][0]["id"].startswith("bullet_")
