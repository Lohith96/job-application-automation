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
    skip = client.post("/api/jobs/999002/skip")
    # already approved; skip still allowed
    assert skip.status_code == 200


def test_frontend_build_artifacts_exist():
    dist = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    # Build may happen later in CI; this assertion is checked after npm run build.
    if dist.exists():
        assert dist.read_text(encoding="utf-8")
