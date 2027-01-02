from __future__ import annotations

from backend.ats_gaps import analyze_ats_gaps, build_jd_suggestions, near_duplicate, refine_suggestions
from backend.resume_docx import parse_resume


CLICKHOUSE_JD = """
Design, implement and maintain scalable, highly available, and secure cloud-based infrastructure in AWS (EKS, SQS, DocumentDB, Redis, PostgreSQL, Lambdas)
Experience with containerization technologies (Docker, Kubernetes) and orchestration platforms.
Automate the provisioning of cloud infrastructure using Infrastructure as Code (IaC) tools such as Terraform, AWS CDK, CloudFormation, or ARM templates.
Helping with instrumentation of cloud monitoring and alerting solutions
Strong proficiency in Kubernetes, SQS, RDBMS, Node.JS
"""


def test_ats_gaps_separate_evidenced_keywords_from_unevidenced_tools(fixture_resume):
    parsed = parse_resume(fixture_resume)
    gaps = analyze_ats_gaps(CLICKHOUSE_JD, parsed.full_text)
    surface = {item["term"] for item in gaps["surface_for_ats"]}
    assert "rdbms" in surface
    assert "monitoring" in surface or "observability" in surface
    assert "node.js" in gaps["do_not_claim"]
    assert "sqs" in gaps["do_not_claim"]
    assert "postgresql" in gaps["do_not_claim"]
    assert "kubernetes" in gaps["already_on_resume"]


def test_jd_suggestions_add_missing_ats_keywords_without_inventing_tools(fixture_resume):
    parsed = parse_resume(fixture_resume)
    built = build_jd_suggestions(parsed.payload_slots(), CLICKHOUSE_JD, original=parsed.payload_slots())
    blob = " ".join(
        [item["suggested"] for item in built["changes"]] + [item["text"] for item in built["extra_points"]]
    ).lower()
    optional_blob = " ".join(item["text"] for item in built["optional_points"]).lower()
    assert built["extra_points"]
    assert built["optional_points"]
    assert all(len(item["text"]) >= 80 for item in built["extra_points"])
    assert "highly available aws infrastructure" in blob or "monitoring" in blob or "rdbms" in blob
    assert "node.js" not in blob
    assert "sqs" not in blob
    assert "postgresql" not in blob
    assert "node.js" in optional_blob
    assert "sqs" in optional_blob
    assert "postgresql" in optional_blob
    assert any("hands-on experience" in item["reason"].lower() for item in built["optional_points"])
    assert any("job description" in item["reason"].lower() or "ats" in item["reason"].lower() for item in built["extra_points"])


def test_refine_drops_resume_paraphrases_and_copied_bullets(fixture_resume):
    parsed = parse_resume(fixture_resume)
    slots = parsed.payload_slots()
    skill = slots["skills"][1]
    bullet = slots["bullets"][0]
    refined = refine_suggestions(
        {
            "changes": [
                {
                    "id": skill["id"],
                    "suggested": skill["text"],
                    "reason": "No supported Node.js experience appears on the resume, so retain only evidenced programming languages.",
                }
            ],
            "extra_points": [
                {
                    "id": "extra_1",
                    "text": bullet["text"],
                    "reason": "Copied an existing bullet.",
                    "suggested_replace_id": slots["bullets"][-1]["id"],
                }
            ],
        },
        slots,
        CLICKHOUSE_JD,
        original=slots,
        allowed_ids={slot.id for slot in parsed.slots},
    )
    assert all(item["suggested"] != skill["text"] for item in refined["changes"])
    assert all(item["text"] != bullet["text"] for item in refined["extra_points"])
    blob = " ".join(
        [item["suggested"] for item in refined["changes"]] + [item["text"] for item in refined["extra_points"]]
    ).lower()
    optional_blob = " ".join(item["text"] for item in refined.get("optional_points") or []).lower()
    assert "node.js" not in blob
    assert "node.js" in optional_blob
    assert refined["changes"] or refined["extra_points"]
    extra_ids = [item["id"] for item in refined["extra_points"]]
    extra_texts = [item["text"] for item in refined["extra_points"]]
    assert len(extra_ids) == len(set(extra_ids))
    assert len(extra_texts) == len(set(extra_texts))
    for index, text in enumerate(extra_texts):
        assert all(not near_duplicate(text, other) for other in extra_texts[index + 1 :])
        assert all(text != bullet["text"] for bullet in slots["bullets"])


def test_refine_drops_duplicate_ids_and_repeated_monitoring_points(fixture_resume):
    parsed = parse_resume(fixture_resume)
    slots = parsed.payload_slots()
    refined = refine_suggestions(
        {
            "changes": [],
            "extra_points": [
                {
                    "id": "extra_1",
                    "text": "Instrumented cloud monitoring, alerting, and observability with Prometheus, Grafana, and Alertmanager.",
                    "reason": "Monitoring.",
                    "suggested_replace_id": slots["bullets"][-1]["id"],
                },
                {
                    "id": "extra_1",
                    "text": "Instrumented cloud monitoring, alerting, and observability with Prometheus, Grafana, CloudWatch, Splunk.",
                    "reason": "Same monitoring point.",
                    "suggested_replace_id": slots["bullets"][-1]["id"],
                },
            ],
        },
        slots,
        CLICKHOUSE_JD,
        original=slots,
        allowed_ids={slot.id for slot in parsed.slots},
    )
    texts = [item["text"] for item in refined["extra_points"]]
    ids = [item["id"] for item in refined["extra_points"]]
    assert len(ids) == len(set(ids))
    monitoring = [text for text in texts if "monitoring" in text.lower() and "observability" in text.lower()]
    assert len(monitoring) <= 1


def test_model_bullets_take_priority_over_jd_templates(fixture_resume):
    parsed = parse_resume(fixture_resume)
    slots = parsed.payload_slots()
    extra = "Automate deployment validation with smoke tests to catch failed releases before promoting builds to production."
    optional = "Configure Node.js service health checks to detect unresponsive application instances during rolling deployments."
    refined = refine_suggestions(
        {
            "extra_points": [{"id": "extra_1", "text": extra}],
            "optional_points": [{"id": "optional_1", "text": optional}],
        },
        slots,
        CLICKHOUSE_JD,
        original=slots,
        allowed_ids={slot.id for slot in parsed.slots},
    )
    assert [item["text"] for item in refined["extra_points"]] == [extra]
    assert [item["text"] for item in refined["optional_points"]] == [optional]
