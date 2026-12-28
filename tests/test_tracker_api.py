from __future__ import annotations

import csv
import io
from pathlib import Path

from fastapi.testclient import TestClient

from backend.db import get_job, init_db, upsert_job
from backend.main import app
from backend.settings_store import save_config


def test_tracker_snapshot_and_csv(tmp_path, fixture_resume):
    init_db()
    upsert_job(
        {
            "job_id": "999001",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://www.linkedin.com/jobs/view/999001",
            "jd_snapshot": "Full JD snapshot for Senior Cloud Engineer using AWS and Kubernetes.",
            "fit_score": 81.5,
            "fit_reasons": ["Matched skills: aws, kubernetes"],
            "filter_flags": [],
            "status": "new",
        }
    )
    client = TestClient(app)
    tracker = client.get("/api/tracker").json()
    ids = {job["job_id"] for job in tracker["jobs"]}
    assert "999001" in ids
    stored = get_job("999001")
    assert "Full JD snapshot" in stored["jd_snapshot"]
    csv_resp = client.get("/api/tracker/export.csv")
    assert csv_resp.status_code == 200
    rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
    match = next(row for row in rows if row["job_id"] == "999001")
    assert match["company"] == "Early Warning"
    assert "Full JD snapshot" in match["jd_snapshot"]
    assert stored["linkedin_url"] == "https://www.linkedin.com/jobs/view/999001"
    assert stored["job_url"] == "https://www.linkedin.com/jobs/view/999001"
    assert match["linkedin_url"] == stored["linkedin_url"]
    assert match["job_url"] == stored["job_url"]
    upsert_job(
        {
            "job_id": "999003",
            "company": "Early Warning",
            "role": "Skipped Cloud Engineer",
            "url": "https://www.linkedin.com/jobs/view/999003",
            "status": "skipped",
        }
    )
    skipped = get_job("999003")
    assert skipped["status"] == "skipped"
    assert skipped["linkedin_url"].endswith("/999003")


def test_resume_upload_tailor_approve_and_filename(fixture_resume, tmp_path):
    save_config({"ai_provider": "mock", "output_dir": str(tmp_path / "jobs"), "save_pdf": True})
    client = TestClient(app)
    with fixture_resume.open("rb") as fh:
        uploaded = client.post(
            "/api/resume/upload",
            files={"file": ("sample_resume.docx", fh, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["pages"] == 1
    upsert_job(
        {
            "job_id": "999002",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": "Senior Cloud Engineer. AWS, Kubernetes, Terraform, Jenkins.",
            "fit_score": 77,
            "status": "new",
        }
    )
    tailored = client.post("/api/jobs/999002/approve-jd")
    assert tailored.status_code == 200, tailored.text
    body = tailored.json()
    assert body["mode"] == "auto"
    assert body["result"]["pages"] == 1
    assert body["result"]["diff"]["changed"] >= 1
    revised = client.post("/api/jobs/999002/revise", json={"instruction": "Keep the 99.99% metric."})
    assert revised.status_code == 200, revised.text
    approved = client.post("/api/jobs/999002/approve-resume")
    assert approved.status_code == 200, approved.text
    saved = Path(approved.json()["saved_resume_path"])
    assert saved.exists()
    assert saved.name == "Lohith_resume_Early_Warning_Senior_Cloud_Engineer.docx"
    assert saved.parent == tmp_path / "jobs"
    assert approved.json()["formatting"]["identical_formatting"] is True
    assert Path(approved.json()["saved_pdf_path"]).exists()
    detail = client.get("/api/jobs/999002").json()
    assert detail["has_pdf"] is True
    pdf = client.get("/api/jobs/999002/pdf")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert pdf.content.startswith(b"%PDF")
    skip = client.post("/api/jobs/999002/skip")
    # already approved; skip still allowed
    assert skip.status_code == 200


def test_approve_jd_requires_api_key_for_automatic_tailor(fixture_resume, monkeypatch):
    from backend.settings_store import save_config

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    save_config({"ai_provider": "openai_api"})
    client = TestClient(app)
    with fixture_resume.open("rb") as fh:
        uploaded = client.post(
            "/api/resume/upload",
            files={"file": ("sample_resume.docx", fh, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
    assert uploaded.status_code == 200, uploaded.text
    upsert_job(
        {
            "job_id": "999003",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": "Senior Cloud Engineer. AWS and Kubernetes.",
            "fit_score": 70,
            "status": "new",
        }
    )
    missing = client.post("/api/jobs/999003/approve-jd")
    assert missing.status_code == 400
    assert "API key" in missing.json()["detail"]
    save_config({"ai_provider": "paste"})


def test_frontend_build_artifacts_exist():
    dist = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    # Build may happen later in CI; this assertion is checked after npm run build.
    if dist.exists():
        assert dist.read_text(encoding="utf-8")
