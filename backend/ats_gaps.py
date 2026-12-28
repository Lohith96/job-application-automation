from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

# Canonical JD terms an ATS is likely to scan for, plus resume aliases that
# count as evidence. Sibling tools are not treated as the same skill.
TERM_ALIASES: dict[str, tuple[str, ...]] = {
    "aws": ("amazon web services",),
    "azure": (),
    "gcp": ("google cloud",),
    "kubernetes": ("k8s", "eks", "amazon eks"),
    "eks": ("amazon eks", "kubernetes"),
    "ecs": ("amazon ecs",),
    "docker": ("containerization", "containers"),
    "helm": (),
    "terraform": ("iac", "infrastructure as code"),
    "cloudformation": ("iac", "infrastructure as code"),
    "aws cdk": ("cdk",),
    "ansible": (),
    "jenkins": (),
    "github actions": (),
    "azure devops": (),
    "ci/cd": ("cicd", "continuous integration", "continuous delivery", "jenkins", "github actions"),
    "python": (),
    "linux": (),
    "prometheus": (),
    "grafana": (),
    "splunk": (),
    "cloudwatch": (),
    "iam": ("identity and access management", "least-privilege"),
    "kms": ("encryption",),
    "vpc": (),
    "lambda": ("lambdas", "aws lambda"),
    "lambdas": ("lambda", "aws lambda"),
    "s3": (),
    "ec2": (),
    "rds": ("amazon rds",),
    "rdbms": ("mysql", "postgresql", "postgres", "oracle", "rds", "sql server", "mariadb"),
    "mysql": (),
    "postgresql": ("postgres",),
    "redis": (),
    "sqs": ("amazon sqs",),
    "documentdb": ("document db",),
    "dynamodb": (),
    "devops": (),
    "devsecops": (),
    "sre": ("site reliability",),
    "observability": ("prometheus", "grafana", "splunk", "cloudwatch", "monitoring"),
    "monitoring": ("prometheus", "grafana", "splunk", "cloudwatch", "observability"),
    "alerting": ("alertmanager", "alerts", "monitoring"),
    "infrastructure as code": ("iac", "terraform", "cloudformation"),
    "load balancing": ("load balancer", "elb", "alb"),
    "auto-scaling": ("autoscaling", "auto scaling", "scalability", "scaling"),
    "disaster recovery": (),
    "failover": (),
    "high availability": ("highly available", "availability"),
    "api": ("apis", "api gateway"),
    "api gateway": ("api",),
    "node.js": ("nodejs", "node js"),
    "react": (),
    "clickhouse": (),
    "encryption": ("kms",),
    "network security": ("vpc", "security group", "firewall"),
    "compliance": (),
}

SKILL_CATEGORIES: dict[str, tuple[str, ...]] = {
    "language": ("python", "node.js", "react", "linux"),
    "database": ("rdbms", "mysql", "postgresql", "redis", "documentdb", "dynamodb", "rds", "clickhouse"),
    "cloud": ("aws", "azure", "gcp", "lambda", "lambdas", "sqs", "s3", "ec2", "eks", "ecs", "vpc", "kms", "iam", "cloudwatch"),
    "container": ("kubernetes", "eks", "ecs", "docker", "helm", "ci/cd", "jenkins", "github actions"),
    "iac": ("terraform", "cloudformation", "aws cdk", "ansible", "infrastructure as code"),
    "security": ("iam", "kms", "encryption", "network security", "compliance", "devsecops"),
}

JD_SPELLINGS: dict[str, tuple[str, ...]] = {
    "aws": ("amazon web services",),
    "gcp": ("google cloud",),
    "kubernetes": ("k8s",),
    "lambda": ("lambdas", "aws lambda"),
    "lambdas": ("lambda", "aws lambda"),
    "ci/cd": ("cicd", "continuous integration", "continuous delivery"),
    "node.js": ("nodejs", "node js"),
    "postgresql": ("postgres",),
    "infrastructure as code": ("iac",),
    "auto-scaling": ("autoscaling", "auto scaling"),
    "high availability": ("highly available",),
    "documentdb": ("document db",),
}

DUTY_START = re.compile(
    r"^(design|implement|maintain|automate|define|collaborate|operate|build|"
    r"help|helping|enhance|enhancing|identify|work with|experience|knowledge|"
    r"proficiency|strong|proven|deep|excellent)\b",
    re.I,
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def slots_text(slots: dict[str, Any] | None) -> str:
    if not slots:
        return ""
    parts = [str(slots.get("summary") or "")]
    for item in slots.get("bullets") or []:
        if isinstance(item, dict):
            parts.append(str(item.get("text") or ""))
        else:
            parts.append(str(item))
    for item in slots.get("skills") or []:
        if isinstance(item, dict):
            parts.append(str(item.get("label") or ""))
            parts.append(str(item.get("text") or ""))
        else:
            parts.append(str(item))
    return " ".join(part for part in parts if part)


def term_in_text(term: str, text: str) -> bool:
    needle = _norm(term)
    blob = _norm(text)
    if not needle or not blob:
        return False
    if needle in {"c", "r", "go"}:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", blob))
    if " " in needle or "/" in needle or "." in needle or "-" in needle:
        return needle in blob
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", blob))


def _aliases(term: str) -> tuple[str, ...]:
    key = _norm(term)
    extra = TERM_ALIASES.get(key, ())
    return (key, *extra)


def evidenced_on_resume(term: str, resume_text: str) -> bool:
    return any(term_in_text(alias, resume_text) for alias in _aliases(term))


def exact_on_resume(term: str, resume_text: str) -> bool:
    if term_in_text(term, resume_text):
        return True
    return any(term_in_text(spelling, resume_text) for spelling in JD_SPELLINGS.get(_norm(term), ()))


def extract_jd_terms(jd_text: str) -> list[str]:
    blob = _norm(jd_text)
    found: list[str] = []
    for term in sorted(TERM_ALIASES, key=len, reverse=True):
        spellings = JD_SPELLINGS.get(term, ())
        if term_in_text(term, blob) or any(term_in_text(spelling, blob) for spelling in spellings):
            if term not in found:
                found.append(term)
    return found


def extract_jd_responsibilities(jd_text: str, limit: int = 8) -> list[str]:
    text = re.sub(r"<[^>]+>", " ", jd_text or "")
    chunks = re.split(r"[\n•]+|(?<=[.!?])\s+", text)
    picked: list[str] = []
    for chunk in chunks:
        line = re.sub(r"\s+", " ", chunk).strip(" -*\t")
        if len(line) < 28 or len(line) > 240:
            continue
        lowered = line.lower()
        if any(skip in lowered for skip in ("equal opportunity", "privacy", "compensation", "perks", "healthcare")):
            continue
        if lowered.startswith(("the ", "we ", "this ", "about ", "our ")):
            continue
        if DUTY_START.search(line) or lowered.startswith(("experience", "knowledge", "proficiency")):
            if line not in picked:
                picked.append(line)
        if len(picked) >= limit:
            break
    return picked


def analyze_ats_gaps(jd_text: str, resume_text: str) -> dict[str, Any]:
    jd_terms = extract_jd_terms(jd_text)
    already = [term for term in jd_terms if exact_on_resume(term, resume_text)]
    surface: list[dict[str, str]] = []
    do_not_claim: list[str] = []
    for term in jd_terms:
        if exact_on_resume(term, resume_text):
            continue
        evidence = [alias for alias in _aliases(term)[1:] if term_in_text(alias, resume_text)]
        if evidence or evidenced_on_resume(term, resume_text):
            surface.append({"term": term, "evidence": ", ".join(evidence[:4]) or term})
        else:
            do_not_claim.append(term)
    return {
        "jd_terms": jd_terms,
        "already_on_resume": already,
        "surface_for_ats": surface,
        "do_not_claim": do_not_claim,
        "jd_responsibilities": extract_jd_responsibilities(jd_text),
    }


def similar_text(left: str, right: str) -> float:
    a = _norm(left)
    b = _norm(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _skill_category(label: str, text: str) -> str:
    heading = _norm(label)
    blob = _norm(f"{label} {text}")
    source = heading or blob
    if any(token in source for token in ("language", "programming")):
        return "language"
    if any(token in source for token in ("database", "data store")):
        return "database"
    if any(token in source for token in ("container", "orchestration", "ci/cd")):
        return "container"
    if any(token in source for token in ("infrastructure as code", "iac")):
        return "iac"
    if "security" in source or "network" in source:
        return "security"
    if "cloud" in source:
        return "cloud"
    if any(token in blob for token in ("language", "python", "java", "programming")):
        return "language"
    if any(token in blob for token in ("database", "mysql", "rds", "sql", "dynamodb")):
        return "database"
    if any(token in blob for token in ("container", "kubernetes", "docker", "ci/cd", "jenkins")):
        return "container"
    if any(token in blob for token in ("infrastructure as code", "terraform", "cloudformation", "ansible")):
        return "iac"
    if any(token in blob for token in ("security", "network")):
        return "security"
    if any(token in blob for token in ("cloud", "aws", "azure")):
        return "cloud"
    return ""


def _display_term(term: str) -> str:
    special = {
        "aws": "AWS",
        "gcp": "GCP",
        "iam": "IAM",
        "kms": "KMS",
        "vpc": "VPC",
        "eks": "EKS",
        "ecs": "ECS",
        "rds": "RDS",
        "s3": "S3",
        "ec2": "EC2",
        "sqs": "SQS",
        "ci/cd": "CI/CD",
        "rdbms": "RDBMS",
        "node.js": "Node.js",
        "api": "API",
        "api gateway": "API Gateway",
        "aws cdk": "AWS CDK",
        "github actions": "GitHub Actions",
        "azure devops": "Azure DevOps",
        "cloudformation": "CloudFormation",
        "cloudwatch": "CloudWatch",
        "dynamodb": "DynamoDB",
        "postgresql": "PostgreSQL",
        "documentdb": "DocumentDB",
        "infrastructure as code": "Infrastructure as Code",
        "load balancing": "load balancing",
        "auto-scaling": "auto-scaling",
        "disaster recovery": "disaster recovery",
        "high availability": "high availability",
        "network security": "network security",
    }
    return special.get(term, term[:1].upper() + term[1:] if term else term)


def _weakest_bullets(slots: dict[str, Any], jd_text: str, count: int = 3) -> list[str]:
    jd_terms = extract_jd_terms(jd_text)
    ranked: list[tuple[int, str]] = []
    for item in slots.get("bullets") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        text = str(item.get("text") or "")
        score = sum(1 for term in jd_terms if evidenced_on_resume(term, text) or exact_on_resume(term, text))
        ranked.append((score, str(item["id"])))
    ranked.sort(key=lambda pair: (pair[0], pair[1]))
    return [slot_id for _, slot_id in ranked[:count]]


def _evidence_list(resume_text: str, candidates: list[str], limit: int = 4) -> list[str]:
    found = []
    for term in candidates:
        if evidenced_on_resume(term, resume_text) or exact_on_resume(term, resume_text):
            display = _display_term(term)
            if display not in found:
                found.append(display)
        if len(found) >= limit:
            break
    return found


def build_jd_suggestions(
    slots: dict[str, Any],
    jd_text: str,
    *,
    original: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current_text = slots_text(slots)
    original_text = slots_text(original) or current_text
    resume_text = f"{original_text} {current_text}"
    gaps = analyze_ats_gaps(jd_text, resume_text)
    changes: list[dict[str, str]] = []
    extras: list[dict[str, str]] = []

    skills = [item for item in (slots.get("skills") or []) if isinstance(item, dict)]
    pending_skills: dict[str, dict[str, Any]] = {}
    skill_priority = (
        "rdbms",
        "observability",
        "monitoring",
        "encryption",
        "network security",
        "high availability",
        "auto-scaling",
        "alerting",
        "infrastructure as code",
        "ci/cd",
    )
    ordered_gaps = sorted(
        gaps["surface_for_ats"],
        key=lambda item: skill_priority.index(item["term"]) if item["term"] in skill_priority else 50,
    )
    for gap in ordered_gaps:
        term = gap["term"]
        if term in {"lambdas", "lambda", "api"}:
            continue
        category = next((name for name, terms in SKILL_CATEGORIES.items() if term in terms), "")
        if term in {"observability", "monitoring", "alerting", "auto-scaling", "high availability"}:
            category = "cloud"
        target = None
        for skill in skills:
            if category and _skill_category(str(skill.get("label") or ""), str(skill.get("text") or "")) == category:
                target = skill
                break
        if target is None:
            continue
        slot_id = str(target.get("id"))
        current = str(target.get("text") or "").strip()
        display = _display_term(term)
        entry = pending_skills.setdefault(
            slot_id,
            {"id": slot_id, "text": current, "added": [], "evidence": []},
        )
        if term_in_text(term, entry["text"]) or display.lower() in entry["text"].lower():
            continue
        entry["text"] = entry["text"].rstrip(" .") + f", {display}"
        entry["added"].append(display)
        entry["evidence"].append(gap["evidence"])
    for entry in pending_skills.values():
        if not entry["added"]:
            continue
        changes.append(
            {
                "id": entry["id"],
                "suggested": entry["text"],
                "reason": (
                    "ATS keywords from the job description: add "
                    + ", ".join(entry["added"])
                    + ", already evidenced by "
                    + "; ".join(entry["evidence"])
                    + "."
                ),
            }
        )
        if len(changes) >= 3:
            break

    replace_ids = _weakest_bullets(slots, jd_text)
    extras.extend(_jd_extra_points(slots, resume_text, gaps, replace_ids))

    if not changes:
        summary = str(slots.get("summary") or "").strip()
        missing_summary = [
            _display_term(item["term"])
            for item in gaps["surface_for_ats"]
            if item["term"] not in {"api", "lambda", "lambdas"}
        ][:3]
        evidenced_jd = [_display_term(term) for term in gaps["already_on_resume"][:3]]
        inject = missing_summary or evidenced_jd
        if summary and inject:
            addition = ", ".join(inject)
            if addition.lower() not in summary.lower():
                base = summary if summary.endswith((".", "!", "?")) else summary.rstrip(".") + "."
                changes.append(
                    {
                        "id": "summary",
                        "suggested": f"{base} Experienced with {addition} for this role.",
                        "reason": "Puts job-description keywords into the summary so an ATS can match them.",
                    }
                )

    return {"changes": changes, "extra_points": extras, "ats_gaps": gaps}


def _jd_extra_points(
    slots: dict[str, Any],
    resume_text: str,
    gaps: dict[str, Any],
    replace_ids: list[str],
) -> list[dict[str, str]]:
    extras: list[dict[str, str]] = []
    surface = {item["term"] for item in gaps["surface_for_ats"]}
    claimed_ok = set(gaps["already_on_resume"]) | surface

    def add(text: str, reason: str) -> None:
        if len(extras) >= 3:
            return
        extras.append(
            {
                "id": f"extra_{len(extras) + 1}",
                "text": text,
                "reason": reason,
                "suggested_replace_id": replace_ids[len(extras) % len(replace_ids)] if replace_ids else "",
            }
        )

    monitor_tools = _evidence_list(resume_text, ["prometheus", "grafana", "cloudwatch", "splunk"], limit=4)
    if monitor_tools and ({"monitoring", "observability", "alerting"} & (surface | claimed_ok)):
        add(
            "Instrumented cloud monitoring, alerting, and observability with "
            + ", ".join(monitor_tools)
            + ".",
            "Job description asks for cloud monitoring, alerting, and observability.",
        )

    iac_tools = _evidence_list(resume_text, ["terraform", "cloudformation", "ansible"], limit=3)
    if iac_tools and ({"infrastructure as code", "terraform", "cloudformation"} & claimed_ok):
        add(
            "Automated cloud infrastructure provisioning with Infrastructure as Code using "
            + ", ".join(iac_tools)
            + ".",
            "Job description asks for Infrastructure as Code provisioning.",
        )

    ha_tools = _evidence_list(resume_text, ["aws", "eks", "kubernetes", "vpc"], limit=4)
    if ha_tools and "high availability" in (surface | set(gaps["jd_terms"])):
        security_bits = []
        if evidenced_on_resume("iam", resume_text):
            security_bits.append("IAM")
        if evidenced_on_resume("kms", resume_text) or evidenced_on_resume("encryption", resume_text):
            security_bits.append("encryption")
        suffix = f", including {' and '.join(security_bits)} controls" if security_bits else ""
        add(
            "Designed and maintained scalable, highly available AWS infrastructure with "
            + ", ".join(ha_tools)
            + suffix
            + ".",
            "Job description asks for scalable, highly available, and secure AWS infrastructure.",
        )

    container_tools = _evidence_list(resume_text, ["docker", "kubernetes", "eks", "helm"], limit=4)
    if container_tools and ({"docker", "kubernetes", "eks"} & claimed_ok) and len(extras) < 3:
        add(
            "Deployed containerized services with Docker, Kubernetes, and orchestration tooling already used in production.",
            "Job description asks for containerization and Kubernetes orchestration.",
        )

    db_tools = _evidence_list(resume_text, ["mysql", "rds", "oracle", "dynamodb"], limit=3)
    if db_tools and "rdbms" in surface:
        add(
            "Operated RDBMS platforms including " + ", ".join(db_tools) + " for production applications.",
            "Job description asks for RDBMS experience already evidenced on the resume.",
        )

    if not extras:
        evidenced_jd = [term for term in gaps["jd_terms"] if term not in gaps["do_not_claim"]]
        evidence = _evidence_list(resume_text, evidenced_jd, limit=4)
        if evidence:
            add(
                "Delivered cloud platform work with " + ", ".join(evidence) + " matching the job description requirements.",
                "Adds a resume point using job-description keywords already evidenced on the resume.",
            )
    return extras


def refine_suggestions(
    suggestions: dict[str, Any],
    slots: dict[str, Any],
    jd_text: str,
    *,
    original: dict[str, Any] | None = None,
    allowed_ids: set[str] | None = None,
) -> dict[str, Any]:
    current_text = slots_text(slots)
    original_text = slots_text(original) or current_text
    resume_text = f"{original_text} {current_text}"
    gaps = analyze_ats_gaps(jd_text, resume_text)
    current_by_id = {"summary": str(slots.get("summary") or "")}
    for item in list(slots.get("bullets") or []) + list(slots.get("skills") or []):
        if isinstance(item, dict) and item.get("id"):
            current_by_id[str(item["id"])] = str(item.get("text") or "")
    existing_bullets = [str(item.get("text") or "") for item in (slots.get("bullets") or []) if isinstance(item, dict)]

    def claims_unevidenced(text: str) -> bool:
        for term in gaps["do_not_claim"]:
            if term_in_text(term, text) and not evidenced_on_resume(term, resume_text):
                return True
        return False

    changes = []
    seen_ids: set[str] = set()
    for item in suggestions.get("changes") or []:
        slot_id = str(item.get("id") or "")
        suggested = str(item.get("suggested") or "").strip()
        current = current_by_id.get(slot_id, "")
        if not slot_id or not suggested:
            continue
        if allowed_ids is not None and slot_id not in allowed_ids:
            continue
        added_jd_keyword = any(
            (term_in_text(term, suggested) or term_in_text(_display_term(term), suggested))
            and not (term_in_text(term, current) or term_in_text(_display_term(term), current))
            for term in gaps["jd_terms"]
        )
        if similar_text(current, suggested) >= 0.9 and not added_jd_keyword:
            continue
        if claims_unevidenced(suggested):
            continue
        changes.append(
            {
                "id": slot_id,
                "suggested": suggested,
                "reason": str(item.get("reason") or "").strip(),
            }
        )
        seen_ids.add(slot_id)

    extras = []
    for item in suggestions.get("extra_points") or []:
        text = str(item.get("text") or "").strip()
        if not text or claims_unevidenced(text):
            continue
        if any(similar_text(text, bullet) >= 0.88 for bullet in existing_bullets):
            continue
        extras.append(
            {
                "id": str(item.get("id") or f"extra_{len(extras) + 1}"),
                "text": text,
                "reason": str(item.get("reason") or "").strip(),
                "suggested_replace_id": str(item.get("suggested_replace_id") or ""),
            }
        )

    fallback = build_jd_suggestions(slots, jd_text, original=original)
    if len(changes) < 2:
        for item in fallback["changes"]:
            if item["id"] in seen_ids:
                continue
            if allowed_ids is not None and item["id"] not in allowed_ids and item["id"] != "summary":
                continue
            current = current_by_id.get(item["id"], "")
            if similar_text(current, item["suggested"]) >= 0.98:
                continue
            changes.append(item)
            seen_ids.add(item["id"])
            if len(changes) >= 3:
                break
    if len(extras) < 2:
        for item in fallback["extra_points"]:
            if any(similar_text(item["text"], existing.get("text") or "") >= 0.88 for existing in extras):
                continue
            if any(similar_text(item["text"], bullet) >= 0.88 for bullet in existing_bullets):
                continue
            extras.append(item)
            if len(extras) >= 3:
                break

    return {"changes": changes[:4], "extra_points": extras[:3]}
