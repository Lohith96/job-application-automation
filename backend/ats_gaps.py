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
    "tracing": ("distributed tracing", "opentelemetry", "jaeger", "x-ray", "aws x-ray"),
    "encryption": ("kms",),
    "network security": ("vpc", "security group", "firewall"),
    "compliance": (),
}

SKILL_CATEGORIES: dict[str, tuple[str, ...]] = {
    "language": ("python", "node.js", "react", "linux"),
    "database": ("rdbms", "mysql", "postgresql", "redis", "documentdb", "dynamodb", "rds", "clickhouse"),
    "cloud": ("aws", "azure", "gcp", "lambda", "lambdas", "sqs", "s3", "ec2", "eks", "ecs", "vpc", "kms", "iam", "cloudwatch", "tracing"),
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
    "tracing": ("distributed tracing", "opentelemetry"),
}

OPTIONAL_TOOL_TERMS = (
    "node.js",
    "api gateway",
    "sqs",
    "documentdb",
    "redis",
    "postgresql",
    "aws cdk",
    "clickhouse",
    "react",
    "tracing",
    "dynamodb",
    "ecs",
    "helm",
    "ansible",
)

OPTIONAL_BULLETS: dict[str, str] = {
    "node.js": "Build and operate Node.js services for platform APIs, including request handling, background work, and production support.",
    "api gateway": "Design and operate AWS API Gateway for public and internal APIs, including routing, authentication, throttling, and monitoring.",
    "sqs": "Design and operate Amazon SQS queues for asynchronous platform workloads, including retries, dead-letter handling, and monitoring.",
    "documentdb": "Operate Amazon DocumentDB for document workloads, including cluster setup, backups, connectivity, and production support.",
    "redis": "Run Redis for caching and low-latency data access, including cluster operations, replication, and application integration.",
    "postgresql": "Operate PostgreSQL for production applications, including schema changes, backups, performance tuning, and access control.",
    "aws cdk": "Provision cloud infrastructure with AWS CDK, defining reusable stacks for environments, networking, and deployments.",
    "clickhouse": "Operate ClickHouse for analytics workloads, including cluster setup, query performance, data ingestion, and monitoring.",
    "react": "Build internal platform interfaces with React for developer and operator workflows.",
    "tracing": "Instrument distributed tracing across platform services to follow requests, diagnose latency, and support production debugging.",
    "dynamodb": "Operate DynamoDB tables for production workloads, including capacity planning, access patterns, and monitoring.",
    "ecs": "Deploy and operate containerized services on Amazon ECS, including task definitions, scaling, and production support.",
    "helm": "Package and deploy Kubernetes applications with Helm charts across staging and production environments.",
    "ansible": "Automate configuration management with Ansible for repeatable server and platform setup.",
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


def claims_unevidenced_text(text: str, jd_text: str, resume_text: str) -> bool:
    gaps = analyze_ats_gaps(jd_text, resume_text)
    for term in gaps["do_not_claim"]:
        if term_in_text(term, text) and not evidenced_on_resume(term, resume_text):
            return True
    return False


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


STOP_TOKENS = {
    "a", "an", "the", "and", "or", "of", "to", "for", "with", "in", "on", "by",
    "from", "as", "at", "is", "are", "was", "were", "be", "been", "being",
    "this", "that", "using", "used", "use", "into", "over", "after", "before",
    "than", "then", "their", "them", "they", "it", "its", "via", "per", "already",
}


def similar_text(left: str, right: str) -> float:
    a = _norm(left)
    b = _norm(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def content_tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", _norm(text))
        if len(token) > 2 and token not in STOP_TOKENS
    }


def near_duplicate(left: str, right: str) -> bool:
    if similar_text(left, right) >= 0.70:
        return True
    left_tokens = content_tokens(left)
    right_tokens = content_tokens(right)
    if not left_tokens or not right_tokens:
        return False
    shared = left_tokens & right_tokens
    union = left_tokens | right_tokens
    jaccard = len(shared) / len(union)
    left_overlap = len(shared) / len(left_tokens)
    right_overlap = len(shared) / len(right_tokens)
    if jaccard >= 0.38 or left_overlap >= 0.55 or right_overlap >= 0.55:
        return True
    left_metrics = set(re.findall(r"\d+(?:\.\d+)?%", left or ""))
    right_metrics = set(re.findall(r"\d+(?:\.\d+)?%", right or ""))
    return bool(left_metrics & right_metrics and len(shared) >= 4)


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
        "mysql": "MySQL",
        "oracle": "Oracle",
        "documentdb": "DocumentDB",
        "redis": "Redis",
        "clickhouse": "ClickHouse",
        "react": "React",
        "tracing": "tracing",
        "encryption": "encryption",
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


def _join_tools(tools: list[str]) -> str:
    cleaned = [item for item in tools if item]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]
    if len(cleaned) == 2:
        return f"{cleaned[0]} and {cleaned[1]}"
    return ", ".join(cleaned[:-1]) + f", and {cleaned[-1]}"


def _availability_clause(resume_text: str) -> str:
    match = re.search(r"(\d+(?:\.\d+)?%)\s+availability", resume_text or "", re.I)
    if match:
        return f", sustaining {match.group(1)} availability"
    if term_in_text("99.99%", resume_text):
        return ", sustaining 99.99% availability"
    return ""


def is_full_resume_bullet(text: str) -> bool:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) < 80:
        return False
    lowered = cleaned.lower()
    if lowered.startswith("supported this job requirement"):
        return False
    if lowered.startswith("delivered cloud platform work"):
        return False
    return True


def _exact_or_near_copy(left: str, right: str) -> bool:
    return similar_text(left, right) >= 0.92 or _norm(left) == _norm(right)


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
    replace_ids = _weakest_bullets(slots, jd_text)
    extras = _jd_extra_points(slots, resume_text, gaps, replace_ids)
    optional = _optional_jd_points(resume_text, gaps, jd_text, replace_ids)
    return {
        "changes": [],
        "extra_points": extras,
        "optional_points": optional,
        "ats_gaps": gaps,
    }


def _jd_extra_points(
    slots: dict[str, Any],
    resume_text: str,
    gaps: dict[str, Any],
    replace_ids: list[str],
) -> list[dict[str, str]]:
    extras: list[dict[str, str]] = []
    surface = {item["term"] for item in gaps["surface_for_ats"]}
    claimed_ok = set(gaps["already_on_resume"]) | surface
    jd_terms = set(gaps["jd_terms"])
    existing_bullets = [
        str(item.get("text") or "")
        for item in (slots.get("bullets") or [])
        if isinstance(item, dict)
    ]

    def add(text: str, reason: str) -> None:
        if len(extras) >= 8:
            return
        cleaned = re.sub(r"\s+", " ", (text or "").strip())
        if not cleaned.endswith("."):
            cleaned += "."
        if not is_full_resume_bullet(cleaned):
            return
        if any(term_in_text(term, cleaned) for term in gaps["do_not_claim"]):
            return
        if any(_exact_or_near_copy(cleaned, bullet) for bullet in existing_bullets):
            return
        if any(near_duplicate(cleaned, item["text"]) for item in extras):
            return
        extras.append(
            {
                "id": f"extra_{len(extras) + 1}",
                "text": cleaned,
                "reason": reason,
                "suggested_replace_id": replace_ids[len(extras) % len(replace_ids)] if replace_ids else "",
            }
        )

    aws_tools = _evidence_list(resume_text, ["ec2", "eks", "s3", "rds", "lambda", "vpc", "iam"], limit=7)
    if aws_tools and ({"aws", "high availability", "eks"} & (claimed_ok | jd_terms)):
        add(
            "Design, deploy, and maintain secure, highly available AWS infrastructure using "
            + _join_tools(aws_tools)
            + _availability_clause(resume_text),
            "Job description asks for scalable, highly available, and secure AWS infrastructure.",
        )

    container_tools = _evidence_list(resume_text, ["docker", "kubernetes", "eks", "helm"], limit=4)
    if container_tools and ({"docker", "kubernetes", "eks"} & (claimed_ok | jd_terms)):
        add(
            "Deploy and operate containerized services with "
            + _join_tools(container_tools)
            + " for production workloads, including orchestration, scaling, and release support.",
            "Job description asks for containerization technologies and Kubernetes orchestration.",
        )

    iac_tools = _evidence_list(resume_text, ["terraform", "cloudformation", "ansible"], limit=3)
    if iac_tools and ({"infrastructure as code", "terraform", "cloudformation"} & (claimed_ok | jd_terms)):
        add(
            "Automate cloud infrastructure provisioning with Infrastructure as Code using "
            + _join_tools(iac_tools)
            + ", covering environment setup, configuration drift, and repeatable deployments.",
            "Job description asks for Infrastructure as Code provisioning.",
        )

    monitor_tools = _evidence_list(resume_text, ["prometheus", "grafana", "cloudwatch", "splunk"], limit=4)
    if monitor_tools and ({"monitoring", "observability", "alerting"} & (surface | claimed_ok | jd_terms)):
        add(
            "Instrument cloud monitoring, alerting, and observability with "
            + _join_tools(monitor_tools)
            + " to track service reliability, resource usage, and production incidents.",
            "Job description asks for cloud monitoring, alerting, and observability.",
        )

    security_tools = _evidence_list(resume_text, ["iam", "kms", "encryption", "vpc"], limit=4)
    if security_tools and ({"iam", "kms", "encryption", "network security", "compliance"} & (surface | claimed_ok | jd_terms)):
        add(
            "Implement cloud security best practices with "
            + _join_tools(security_tools)
            + ", including identity and access management, network security, encryption, and compliance controls.",
            "Job description asks for IAM, network security, encryption, and compliance controls.",
        )

    scale_tools = _evidence_list(resume_text, ["aws", "eks", "kubernetes", "ec2"], limit=4)
    if scale_tools and ({"auto-scaling", "high availability", "load balancing"} & (surface | jd_terms | claimed_ok)):
        add(
            "Define and implement auto-scaling for cloud environments running on "
            + _join_tools(scale_tools)
            + " so services stay available as workload demand changes.",
            "Job description asks for auto-scaling and highly available cloud infrastructure.",
        )

    api_tools = _evidence_list(resume_text, ["api gateway", "lambda"], limit=2)
    if (api_tools or evidenced_on_resume("api", resume_text)) and ({"api", "api gateway"} & (claimed_ok | jd_terms)):
        using = _join_tools(api_tools) if api_tools else "existing API platforms"
        add(
            "Design and operate large-scale public and internal APIs using "
            + using
            + ", covering integration, scalability, and production support.",
            "Job description asks for experience designing and operating large-scale APIs.",
        )

    db_tools = _evidence_list(resume_text, ["mysql", "rds", "oracle", "dynamodb"], limit=4)
    if db_tools and ("rdbms" in surface or "rdbms" in claimed_ok or "rds" in claimed_ok):
        add(
            "Operate RDBMS platforms including "
            + _join_tools(db_tools)
            + " for production applications, covering availability, backups, and access control.",
            "Job description asks for RDBMS experience already evidenced on the resume.",
        )

    cicd_tools = _evidence_list(resume_text, ["jenkins", "github actions", "azure devops", "ci/cd"], limit=3)
    if cicd_tools and ({"ci/cd", "jenkins", "github actions"} & (claimed_ok | jd_terms)):
        add(
            "Build and maintain CI/CD pipelines with "
            + _join_tools(cicd_tools)
            + " for repeatable cloud releases, including test, security, and deploy stages.",
            "Job description asks for CI/CD pipeline experience.",
        )

    for duty in gaps.get("jd_responsibilities") or []:
        evidenced_jd = [term for term in gaps["jd_terms"] if term not in gaps["do_not_claim"]]
        evidence = _evidence_list(resume_text, evidenced_jd, limit=4)
        if not evidence:
            continue
        duty_text = re.sub(r"\s+", " ", str(duty)).strip().rstrip(".")
        if len(duty_text) < 28:
            continue
        if any(term_in_text(term, duty_text) for term in gaps["do_not_claim"]):
            continue
        rewritten = duty_text[0].upper() + duty_text[1:]
        if rewritten.lower().startswith(("experience", "knowledge", "proficiency", "strong", "proven", "deep", "excellent", "helping")):
            continue
        add(
            f"{rewritten}, using {_join_tools(evidence)}",
            "Job description responsibility already supported by experience on the resume.",
        )

    return extras


def _optional_jd_points(
    resume_text: str,
    gaps: dict[str, Any],
    jd_text: str,
    replace_ids: list[str],
) -> list[dict[str, str]]:
    optional: list[dict[str, str]] = []
    claimed_missing = set(gaps["do_not_claim"])
    jd_terms = set(gaps["jd_terms"])
    blob = _norm(jd_text)

    wanted: list[str] = []
    for term in OPTIONAL_TOOL_TERMS:
        if term in claimed_missing or (
            term in jd_terms and not evidenced_on_resume(term, resume_text) and not exact_on_resume(term, resume_text)
        ):
            if term not in wanted:
                wanted.append(term)
    if (
        "tracing" not in wanted
        and not evidenced_on_resume("tracing", resume_text)
        and (
            "tracing" in jd_terms
            or {"observability", "monitoring"} & jd_terms
            or "observability" in blob
        )
    ):
        wanted.append("tracing")

    for term in wanted:
        text = OPTIONAL_BULLETS.get(term)
        if not text:
            display = _display_term(term)
            text = (
                f"Apply hands-on {display} experience to this role, including design, operations, "
                "and production support for the job-description requirements."
            )
        if any(near_duplicate(text, item["text"]) for item in optional):
            continue
        optional.append(
            {
                "id": f"optional_{len(optional) + 1}",
                "text": text,
                "reason": (
                    f"Job description asks for {_display_term(term)}. "
                    "Include this point only if you have hands-on experience."
                ),
                "suggested_replace_id": replace_ids[len(optional) % len(replace_ids)] if replace_ids else "",
                "tool": term,
            }
        )
        if len(optional) >= 10:
            break
    return optional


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
        if slot_id.startswith("skill_"):
            continue
        if allowed_ids is not None and slot_id not in allowed_ids:
            continue
        if not is_full_resume_bullet(suggested):
            continue
        added_jd_keyword = any(
            (term_in_text(term, suggested) or term_in_text(_display_term(term), suggested))
            and not (term_in_text(term, current) or term_in_text(_display_term(term), current))
            for term in gaps["jd_terms"]
        )
        if (similar_text(current, suggested) >= 0.9 or near_duplicate(current, suggested)) and not added_jd_keyword:
            continue
        if claims_unevidenced(suggested):
            continue
        if any(near_duplicate(suggested, item["suggested"]) for item in changes):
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
    optional = []
    seen_extra_ids: set[str] = set()
    seen_optional_ids: set[str] = set()

    def take_optional(item: dict[str, Any]) -> None:
        text = str(item.get("text") or "").strip()
        if not text:
            return
        if any(near_duplicate(text, existing.get("text") or "") for existing in optional):
            return
        optional_id = str(item.get("id") or f"optional_{len(optional) + 1}")
        if optional_id in seen_optional_ids or not optional_id.startswith("optional_"):
            optional_id = f"optional_{len(optional) + 1}"
        optional.append(
            {
                "id": optional_id,
                "text": text,
                "reason": str(item.get("reason") or "").strip()
                or "Include this JD-specific point only if you have hands-on experience.",
                "suggested_replace_id": str(item.get("suggested_replace_id") or ""),
                "tool": str(item.get("tool") or ""),
            }
        )
        seen_optional_ids.add(optional_id)

    for item in suggestions.get("optional_points") or []:
        if isinstance(item, dict):
            take_optional(item)

    for item in suggestions.get("extra_points") or []:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if claims_unevidenced(text):
            take_optional(item)
            continue
        if not is_full_resume_bullet(text):
            continue
        if any(near_duplicate(text, bullet) or _exact_or_near_copy(text, bullet) for bullet in existing_bullets):
            continue
        if any(near_duplicate(text, existing.get("text") or "") for existing in extras):
            continue
        if any(near_duplicate(text, change.get("suggested") or "") for change in changes):
            continue
        extra_id = str(item.get("id") or f"extra_{len(extras) + 1}")
        if extra_id in seen_extra_ids:
            extra_id = f"extra_{len(extras) + 1}"
        extras.append(
            {
                "id": extra_id,
                "text": text,
                "reason": str(item.get("reason") or "").strip(),
                "suggested_replace_id": str(item.get("suggested_replace_id") or ""),
            }
        )
        seen_extra_ids.add(extra_id)

    fallback = build_jd_suggestions(slots, jd_text, original=original)
    filled_extras = []
    filled_ids: set[str] = set()
    for item in fallback["extra_points"]:
        extra_id = str(item.get("id") or f"extra_{len(filled_extras) + 1}")
        if extra_id in filled_ids:
            extra_id = f"extra_{len(filled_extras) + 1}"
        filled_extras.append({**item, "id": extra_id})
        filled_ids.add(extra_id)
        if len(filled_extras) >= 8:
            break
    for item in extras:
        if len(filled_extras) >= 8:
            break
        if any(near_duplicate(item["text"], existing.get("text") or "") for existing in filled_extras):
            continue
        extra_id = str(item.get("id") or f"extra_{len(filled_extras) + 1}")
        if extra_id in filled_ids:
            extra_id = f"extra_{len(filled_extras) + 1}"
        filled_extras.append({**item, "id": extra_id})
        filled_ids.add(extra_id)
    extras = filled_extras

    model_optional = list(optional)
    optional = []
    seen_optional_ids = set()
    source_optional = fallback["optional_points"] or model_optional
    for item in source_optional:
        take_optional(item)
        if len(optional) >= 10:
            break

    return {
        "changes": changes[:4],
        "extra_points": extras[:8],
        "optional_points": optional[:10],
    }
