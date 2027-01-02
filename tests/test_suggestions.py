from __future__ import annotations

from fastapi.testclient import TestClient

from backend.db import init_db, upsert_job
from tests.test_ats_gaps import CLICKHOUSE_JD
from backend.main import app
from backend.resume_docx import compare_formatting, parse_resume
from backend.settings_store import save_config


def test_suggestions_keep_and_replace_update_the_docx(fixture_resume, tmp_path):
    init_db()
    save_config({"ai_provider": "mock", "output_dir": str(tmp_path / "jobs"), "save_pdf": True})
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
            "job_id": "999201",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": "Senior Cloud Engineer. AWS, Kubernetes, Terraform.",
            "fit_score": 80,
            "status": "new",
        }
    )
    tailored = client.post("/api/jobs/999201/approve-jd?manual=true")
    assert tailored.status_code == 200, tailored.text
    suggestions = tailored.json()["suggestions"]
    assert suggestions["mode"] == "auto"
    assert suggestions["extra_points"]
    extra = suggestions["extra_points"][0]
    assert "suggested_replace_id" not in extra
    assert tailored.json()["result"]["diff"]["changed"] == 0
    replace_id = parse_resume(fixture_resume).payload_slots()["bullets"][0]["id"]
    before = client.get("/api/jobs/999201").json()
    original_extra_target = next(
        line["text"] for line in before["tailored_resume"]["paragraphs"] if line.get("slot_id") == replace_id
    )
    kept_first = client.post(
        "/api/jobs/999201/apply-suggestions",
        json={
            "changes": [],
            "extras": [{"id": extra["id"], "action": "skip", "replace_id": replace_id, "text": extra["text"]}],
        },
    )
    assert kept_first.status_code == 200, kept_first.text
    after_keep_first = " ".join(
        line["text"] for line in client.get("/api/jobs/999201").json()["tailored_resume"]["paragraphs"]
    )
    assert original_extra_target in after_keep_first
    assert extra["text"] not in after_keep_first
    applied = client.post(
        "/api/jobs/999201/apply-suggestions",
        json={
            "changes": [],
            "extras": [
                {
                    "id": extra["id"],
                    "action": "replace",
                    "replace_id": replace_id,
                    "text": extra["text"],
                }
            ],
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["result"]["pages"] == 1
    detail = client.get("/api/jobs/999201").json()
    preview = " ".join(line["text"] for line in detail["tailored_resume"]["paragraphs"])
    assert extra["text"] in preview
    kept = client.post(
        "/api/jobs/999201/apply-suggestions",
        json={
            "changes": [],
            "extras": [{"id": extra["id"], "action": "skip", "replace_id": replace_id, "text": extra["text"]}],
        },
    )
    assert kept.status_code == 200, kept.text
    after_keep = " ".join(
        line["text"] for line in client.get("/api/jobs/999201").json()["tailored_resume"]["paragraphs"]
    )
    assert extra["text"] in after_keep
    preview = client.get("/api/jobs/999201/pdf-preview.png")
    assert preview.status_code == 200, preview.text
    assert preview.headers["content-type"].startswith("image/png")
    assert preview.content.startswith(b"\x89PNG")
    approved = client.post("/api/jobs/999201/approve-resume")
    assert approved.status_code == 200, approved.text
    assert approved.json()["saved_pdf_path"]
    parsed = parse_resume(approved.json()["saved_resume_path"])
    assert extra["text"] in parsed.full_text


def test_paste_mode_loads_suggestion_json(fixture_resume, tmp_path):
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
            "job_id": "999202",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": "Senior Cloud Engineer. AWS, Kubernetes, Terraform.",
            "fit_score": 80,
            "status": "new",
        }
    )
    approve = client.post("/api/jobs/999202/approve-jd")
    assert approve.status_code == 200, approve.text
    assert approve.json()["mode"] == "paste"
    pasted = client.post(
        "/api/jobs/999202/paste-tailor",
        json={
            "json_text": (
                '{"summary":"Lead DevSecOps Engineer focused on AWS and Kubernetes platforms.",'
                '"bullets":[{"id":"bullet_6","text":"Lead a team of 4 engineers on AWS and Kubernetes delivery."}],'
                '"skills":[{"id":"skill_18","text":"Kubernetes (EKS), Helm, Docker, Jenkins"}]}'
            )
        },
    )
    assert pasted.status_code == 200, pasted.text
    assert pasted.json()["suggestions"]["mode"] == "paste"
    assert "suggest_resume_changes" in pasted.json()["suggestions"]["prompt"]
    loaded = client.post(
        "/api/jobs/999202/paste-suggestions",
        json={
            "json_text": (
                '{"changes":[{"id":"bullet_6","suggested":"Lead a team of 4 engineers delivering AWS platforms.",'
                '"reason":"Match the role."}],'
                '"extra_points":[{"id":"extra_1","text":"Documented incident runbooks for faster recovery.",'
                '"reason":"Adds an operating detail.","suggested_replace_id":"bullet_14"}]}'
            )
        },
    )
    assert loaded.status_code == 200, loaded.text
    stored = loaded.json()["job"]["suggestions_json"]
    assert any(item["id"] == "bullet_6" for item in stored["changes"]) or stored["extra_points"]
    assert stored["extra_points"]
    assert stored["extra_points"][0]["text"]
    missing = client.post(
        "/api/jobs/999202/apply-suggestions",
        json={
            "changes": [],
            "extras": [{"id": "extra_1", "action": "replace", "text": "Documented incident runbooks for faster recovery."}],
        },
    )
    assert missing.status_code == 400
    save_config({"ai_provider": "mock"})


def test_drag_resume_points_update_preview_and_page_count(fixture_resume, tmp_path):
    init_db()
    save_config({"ai_provider": "mock", "output_dir": str(tmp_path / "jobs"), "save_pdf": True})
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
            "job_id": "999203",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": CLICKHOUSE_JD,
            "fit_score": 80,
            "status": "new",
        }
    )
    tailored = client.post("/api/jobs/999203/approve-jd")
    assert tailored.status_code == 200, tailored.text
    extras = tailored.json()["suggestions"]["extra_points"]
    optional = tailored.json()["suggestions"].get("optional_points") or []
    assert extras
    assert optional
    preview_before = " ".join(
        line["text"] for line in client.get("/api/jobs/999203").json()["tailored_resume"]["paragraphs"]
    )
    assert "Node.js" not in preview_before
    point = extras[0]["text"]
    edited = f"{point.rstrip('.')} Edited for this role."
    added = client.post(
        "/api/jobs/999203/resume-points",
        json={"action": "add", "text": edited, "target_id": ""},
    )
    assert added.status_code == 200, added.text
    preview = " ".join(line["text"] for line in client.get("/api/jobs/999203").json()["tailored_resume"]["paragraphs"])
    assert edited in preview
    point = edited
    bullets = [
        line for line in client.get("/api/jobs/999203").json()["tailored_resume"]["paragraphs"]
        if str(line.get("slot_id") or "").startswith("bullet_")
    ]
    added_bullet = next(line for line in bullets if point in line["text"])
    removed = client.post(
        "/api/jobs/999203/resume-points",
        json={"action": "remove", "text": point, "target_id": added_bullet["slot_id"]},
    )
    assert removed.status_code == 200, removed.text
    after = " ".join(line["text"] for line in client.get("/api/jobs/999203").json()["tailored_resume"]["paragraphs"])
    assert point not in after
    overflow = client.post(
        "/api/jobs/999203/resume-points",
        json={
            "action": "replace",
            "text": " ".join(["Kubernetes Terraform AWS observability platform engineering"] * 80),
            "target_id": bullets[0]["slot_id"],
        },
    )
    assert overflow.status_code == 200, overflow.text
    assert overflow.json()["result"]["pages"] > 1
    assert overflow.json()["result"]["over_page"] is True
    detail = client.get("/api/jobs/999203").json()
    assert detail["over_page"] is True
    blocked = client.post("/api/jobs/999203/approve-resume")
    assert blocked.status_code == 400
    restored = client.post(
        "/api/jobs/999203/resume-points",
        json={"action": "remove", "text": bullets[0]["text"], "target_id": bullets[0]["slot_id"]},
    )
    assert restored.status_code == 200, restored.text
    chosen = optional[0]["text"]
    invented = client.post(
        "/api/jobs/999203/resume-points",
        json={"action": "add", "text": chosen, "target_id": ""},
    )
    assert invented.status_code == 200, invented.text
    after_optional = " ".join(
        line["text"] for line in client.get("/api/jobs/999203").json()["tailored_resume"]["paragraphs"]
    )
    assert chosen in after_optional


def test_preview_line_edit_updates_docx_preview_and_page_count(fixture_resume, tmp_path):
    init_db()
    save_config({"ai_provider": "mock", "output_dir": str(tmp_path / "jobs"), "save_pdf": True})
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
            "job_id": "999204",
            "company": "Early Warning",
            "role": "Senior Cloud Engineer",
            "url": "https://example.com/apply",
            "jd_snapshot": CLICKHOUSE_JD,
            "fit_score": 80,
            "status": "new",
        }
    )
    tailored = client.post("/api/jobs/999204/approve-jd")
    assert tailored.status_code == 200, tailored.text
    before = client.get("/api/jobs/999204").json()
    bullet = next(
        line for line in before["tailored_resume"]["paragraphs"]
        if str(line.get("slot_id") or "").startswith("bullet_")
    )
    edited = f"{bullet['text'].rstrip('.')} Edited on the preview."
    saved = client.post(
        "/api/jobs/999204/resume-points",
        json={"action": "edit_line", "text": edited, "target_id": bullet["slot_id"]},
    )
    assert saved.status_code == 200, saved.text
    preview = " ".join(line["text"] for line in client.get("/api/jobs/999204").json()["tailored_resume"]["paragraphs"])
    assert edited in preview
    from backend.paths import DATA_DIR

    tailored_path = DATA_DIR / "tailored" / "999204.docx"
    parsed = parse_resume(tailored_path)
    assert edited in parsed.full_text
    report = compare_formatting(fixture_resume, tailored_path)
    assert report["identical_formatting"], report["mismatches"]
    header = next(
        line for line in before["tailored_resume"]["paragraphs"]
        if line.get("kind") == "other" and str(line.get("text") or "").strip()
    )
    header_edit = f"{header['text'].rstrip()} Preview header edit"
    header_saved = client.post(
        "/api/jobs/999204/resume-points",
        json={"action": "edit_line", "text": header_edit, "target_id": f"para_{header['index']}"},
    )
    assert header_saved.status_code == 200, header_saved.text
    after_header = " ".join(
        line["text"] for line in client.get("/api/jobs/999204").json()["tailored_resume"]["paragraphs"]
    )
    assert header_edit in after_header
    overflow = client.post(
        "/api/jobs/999204/resume-points",
        json={
            "action": "edit_line",
            "text": " ".join(["Kubernetes Terraform AWS observability platform engineering"] * 80),
            "target_id": bullet["slot_id"],
        },
    )
    assert overflow.status_code == 200, overflow.text
    assert overflow.json()["result"]["pages"] > 1
    assert overflow.json()["result"]["over_page"] is True
    empty = client.post(
        "/api/jobs/999204/resume-points",
        json={"action": "edit_line", "text": "   ", "target_id": bullet["slot_id"]},
    )
    assert empty.status_code == 400
    heading = next(line for line in before["tailored_resume"]["paragraphs"] if line.get("kind") == "heading")
    blocked = client.post(
        "/api/jobs/999204/resume-points",
        json={"action": "edit_line", "text": "CHANGED HEADING", "target_id": f"para_{heading['index']}"},
    )
    assert blocked.status_code == 400


def test_offline_duties_beyond_ten_remain_unassigned(fixture_resume):
    from backend.ai.adapter import AIAdapter
    from backend.suggestions import generate_suggestions

    jd = """Design disaster recovery plans for geographically distributed cloud services.
Build reusable deployment pipelines with automatic rollback checks.
Maintain centralized dashboards for customer support response times.
Implement encryption controls for confidential data stored in databases.
Automate routine certificate renewal across internal application gateways.
Monitor resource utilization and adjust compute capacity for peak demand.
Document on-call procedures for handling critical production outages.
Collaborate with network engineers to troubleshoot connectivity issues.
Optimize database indexes for high volume transaction processing.
Review source code for adherence to internal development standards.
Develop integration tests for asynchronous message delivery failures.
Configure identity federation to replace long-lived service credentials."""
    parsed = parse_resume(fixture_resume)
    result = generate_suggestions(
        slots=parsed.payload_slots(), jd_text=jd, adapter=AIAdapter("mock"),
        allowed_ids={slot.id for slot in parsed.slots},
    )
    points = result["optional_points"]
    assert set(jd.splitlines()) <= {point["text"] for point in points}
    assert len({point["id"] for point in points}) == len(points)
    assert all("suggested_replace_id" not in point for point in points)


def test_offline_platform_metrics_and_specialized_options():
    from backend.ai.adapter import AIAdapter
    from backend.suggestions import generate_suggestions

    slots = {"bullets": [{"id": "bullet_1", "text":
        "Automate 82% of infrastructure provisioning with Terraform modules, cutting setup time by 42%."}]}
    jd = """Infrastructure as Code using Terraform. Kubernetes (EKS, Docker, Helm, Flux).
    CICD, particularly using Gitlab. Observability using LTGM (Grafana, Loki, Mimir/Prometheus, Tempo).
    User experiences for self-service. Cloud control plane. Enterprise governance frameworks.
    Python and/or Go for microservices. Modern authentication and authorization.
    Linux, networking and load balancing. Experience using AI from a productivity standpoint."""
    result = generate_suggestions(slots=slots, jd_text=jd, adapter=AIAdapter("mock"), allowed_ids={"bullet_1"})
    main = result["extra_points"][0]["text"]
    assert "82%" in main and "42%" in main
    options = result["optional_points"]
    assert len(options) == 10
    assert all(any(term in item["text"] for item in options) for term in ("Flux CD", "GitLab", "Mimir", "OAuth"))
    assert all("%" not in item["text"] for item in options)
