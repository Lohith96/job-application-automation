from __future__ import annotations

from backend.resume_docx import parse_resume
from backend.scoring import evaluate_job
from backend.settings_store import load_config


def test_staffing_and_clearance_are_filtered(fixture_resume):
    parsed = parse_resume(fixture_resume)
    cfg = load_config()
    staffing = evaluate_job(
        parsed,
        company="Tata Consultancy Services",
        role="Sr. AWS Cloud Engineer",
        jd="Looking for a Senior Cloud Engineer with AWS and Kubernetes.",
        config=cfg,
    )
    assert staffing["filtered_out"] is True
    assert any("staffing" in flag or "consulting" in flag for flag in staffing["filter_flags"])

    clearance = evaluate_job(
        parsed,
        company="Accenture Federal Services",
        role="Cloud Engineer (AI) - Senior (Active Top Secret required)",
        jd="Active Top Secret clearance required. US citizenship required.",
        config=cfg,
    )
    assert clearance["filtered_out"] is True
    assert any("clearance" in flag for flag in clearance["filter_flags"])


def test_fit_score_rewards_matching_cloud_jd(fixture_resume):
    parsed = parse_resume(fixture_resume)
    cfg = load_config()
    good = evaluate_job(
        parsed,
        company="Early Warning",
        role="Senior Cloud Engineer",
        jd=(
            "We need a Senior Cloud Engineer with AWS, Kubernetes, Terraform, Docker, "
            "Jenkins, IAM, and CI/CD experience. Python is a plus."
        ),
        config=cfg,
    )
    weak = evaluate_job(
        parsed,
        company="Retail Co",
        role="Store Manager",
        jd="Manage a retail store, inventory, and weekend staffing schedules.",
        config=cfg,
    )
    assert good["filtered_out"] is False
    assert good["fit_score"] > weak["fit_score"]
    assert good["fit_score"] >= 40
    assert any("Matched skills" in reason or "Title alignment" in reason for reason in good["fit_reasons"])


def test_dealbreaker_filter(fixture_resume):
    parsed = parse_resume(fixture_resume)
    cfg = load_config()
    result = evaluate_job(
        parsed,
        company="Acme",
        role="Senior Cloud Engineer",
        jd="This role requires a polygraph and AWS experience.",
        config=cfg,
    )
    assert result["filtered_out"] is True
    assert any("dealbreaker" in flag for flag in result["filter_flags"])
