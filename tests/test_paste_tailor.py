from __future__ import annotations

import json

from fastapi.testclient import TestClient

from backend.db import init_db, upsert_job
from backend.main import app
from backend.resume_docx import parse_resume
from backend.settings_store import save_config


def _ready_job(fixture_resume, tmp_path, job_id: str) -> TestClient:
    init_db()
    save_config({"ai_provider": "paste", "output_dir": str(tmp_path / "jobs"), "save_pdf": True})
    client = TestClient(app)
    with fixture_resume.open("rb") as fh:
        uploaded = client.post(
            "/api/resume/upload",
            files={
                "file": (
                    "sample_resume.docx",
                    fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
    assert uploaded.status_code == 200, uploaded.text
    upsert_job(
        {
            "job_id": job_id,
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": "Senior Cloud Engineer. AWS, Kubernetes, Terraform, Jenkins.",
            "fit_score": 77,
            "status": "new",
        }
    )
    approved = client.post(f"/api/jobs/{job_id}/approve-jd")
    assert approved.status_code == 200, approved.text
    assert approved.json()["mode"] == "paste"
    return client


def test_pasting_the_prompt_does_not_change_the_resume(fixture_resume, tmp_path):
    client = _ready_job(fixture_resume, tmp_path, "999101")
    prompt = client.post("/api/jobs/999101/approve-jd").json()["prompt"]
    rejected = client.post("/api/jobs/999101/paste-tailor", json={"json_text": prompt})
    assert rejected.status_code == 400, rejected.text
    assert "prompt" in rejected.json()["detail"].lower()
    detail = client.get("/api/jobs/999101").json()
    assert detail["tailored_resume"] is None


def test_pasting_chatgpt_json_updates_the_resume_preview(fixture_resume, tmp_path):
    client = _ready_job(fixture_resume, tmp_path, "999102")
    parsed = parse_resume(fixture_resume)
    slots = parsed.payload_slots()
    reply = {
        "summary": slots["summary"],
        "bullets": [
            {
                "id": slots["bullets"][0]["id"],
                "text": slots["bullets"][0]["text"].rstrip(".") + " for AWS platforms.",
            }
        ],
        "skills": [],
    }
    applied = client.post(
        "/api/jobs/999102/paste-tailor",
        json={"json_text": "```json\n" + json.dumps(reply) + "\n```"},
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["result"]["pages"] == 1
    assert body["result"]["diff"]["changed"] >= 1
    detail = client.get("/api/jobs/999102").json()
    assert detail["tailored_resume"] is not None
    preview = " ".join(line["text"] for line in detail["tailored_resume"]["paragraphs"])
    assert "for AWS platforms." in preview
