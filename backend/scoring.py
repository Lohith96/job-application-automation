from __future__ import annotations

import re
from typing import Any

from .resume_docx import ParsedResume

CLEARANCE_PATTERNS = [
    r"top secret",
    r"ts/?sci",
    r"\bts/sci\b",
    r"security clearance",
    r"active clearance",
    r"secret clearance",
    r"clearance required",
    r"must be (a )?u\.?s\.? citizen",
    r"u\.?s\.? citizenship (is )?required",
    r"citizenship required",
    r"only u\.?s\.? citizens",
    r"polygraph",
    r"public trust clearance",
]

STAFFING_TEXT_PATTERNS = [
    r"\bstaffing\b",
    r"our client is (seeking|looking|hiring)",
    r"on behalf of (our|a) client",
    r"this is a contract (role|position) with our client",
    r"w2 contract",
    r"corp[- ]to[- ]corp",
    r"c2c\b",
]

CITIZENSHIP_ONLY_PATTERNS = [
    r"must be (a )?u\.?s\.? citizen",
    r"u\.?s\.? citizenship (is )?required",
    r"citizenship required",
    r"only u\.?s\.? citizens",
    r"green card holders only",
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9][a-z0-9+.#/-]{1,}", _norm(text)) if len(t) > 1}


SKILL_HINTS = [
    "aws",
    "azure",
    "gcp",
    "kubernetes",
    "eks",
    "ecs",
    "docker",
    "helm",
    "terraform",
    "cloudformation",
    "ansible",
    "jenkins",
    "github actions",
    "azure devops",
    "ci/cd",
    "python",
    "linux",
    "prometheus",
    "grafana",
    "splunk",
    "iam",
    "kms",
    "vpc",
    "lambda",
    "s3",
    "ec2",
    "rds",
    "devops",
    "devsecops",
    "sre",
    "cloud",
    "security",
    "observability",
    "argo",
]


CLOUD_RESUME = {"aws", "azure", "gcp", "kubernetes", "terraform", "devops", "devsecops", "sre", "docker"}
_TITLE_FILLER = {"senior", "sr", "junior", "jr", "lead", "staff", "principal", "ii", "iii", "iv", "the", "and", "of", "for", "in", "to", "or", "with",
                 "remote", "hybrid", "onsite", "full", "part", "time", "contract", "us", "usa"}


def extract_resume_skills(parsed: ParsedResume) -> set[str]:
    blob = parsed.full_text.lower()
    found = set()
    for skill in SKILL_HINTS:
        if skill in blob:
            found.add(skill)
    for slot in parsed.slots:
        if slot.kind == "skill":
            for part in re.split(r"[,;/]| and ", slot.text.lower()):
                token = part.strip(" .()")
                if 1 < len(token) < 40:
                    found.add(token)
    return found


def detect_staffing(company: str, role: str, jd: str, agencies: list[str]) -> str | None:
    company_n = _norm(company)
    blob = _norm(f"{company} {role} {jd}")
    for agency in agencies:
        name = _norm(agency)
        if name and (name == company_n or name in company_n or company_n in name and len(company_n) > 2):
            return f"staffing/consulting firm: {company}"
    for pat in STAFFING_TEXT_PATTERNS:
        if re.search(pat, blob):
            return "staffing-agency language in posting"
    if re.search(r"\b(recruiting|recruitment|staffing)\b", company_n):
        return f"staffing/recruiting company name: {company}"
    return None


def detect_clearance(role: str, jd: str) -> str | None:
    blob = _norm(f"{role} {jd}")
    for pat in CLEARANCE_PATTERNS:
        if re.search(pat, blob):
            return f"clearance/citizenship restriction matched /{pat}/"
    return None


def detect_dealbreakers(role: str, jd: str, dealbreakers: list[str]) -> list[str]:
    blob = _norm(f"{role} {jd}")
    hits = []
    for item in dealbreakers:
        needle = _norm(item)
        if needle and needle in blob:
            hits.append(f"dealbreaker: {item}")
    return hits


def score_fit(parsed: ParsedResume, role: str, jd: str) -> tuple[float, list[str]]:
    resume_skills = extract_resume_skills(parsed)
    jd_n = _norm(jd)
    role_n = _norm(role)
    reasons: list[str] = []
    matched = sorted(s for s in resume_skills if s and s in jd_n)
    missing_core = []
    core = ["aws", "kubernetes", "terraform", "cloud"]
    for skill in core:
        if skill in jd_n and skill not in resume_skills and skill not in parsed.full_text.lower():
            missing_core.append(skill)

    skill_score = 0.0
    if resume_skills:
        skill_score = min(55.0, 55.0 * (len(matched) / max(6, min(len(resume_skills), 18))))
    if matched:
        reasons.append("Matched skills: " + ", ".join(matched[:12]))
    else:
        reasons.append("Few direct skill matches against the resume")

    title_score = 0.0
    title_hits = []
    if len(resume_skills & CLOUD_RESUME) >= 2:
        for word in ("cloud", "devops", "devsecops", "platform", "sre", "infrastructure", "aws", "kubernetes"):
            if word in role_n:
                title_hits.append(word)
        title_score = min(25.0, 8.0 * len(title_hits))
    else:
        # Any other line of work: how many words of this title the resume itself uses.
        asked = [w for w in dict.fromkeys(re.findall(r"[a-z0-9+#]{2,}", role_n)) if w not in _TITLE_FILLER]
        known = set(re.findall(r"[a-z0-9+#]{2,}", parsed.full_text.lower()))
        title_hits = [w for w in asked if w in known or f"{w}s" in known or w.rstrip("s") in known]
        title_score = 25.0 * len(title_hits) / len(asked) if asked else 0.0
    if title_hits:
        reasons.append("Title alignment: " + ", ".join(title_hits))
    else:
        reasons.append("Title is only loosely related to your resume")

    senior_score = 10.0 if re.search(r"\b(senior|sr\.?|lead|staff)\b", role_n) else 4.0
    if senior_score >= 10:
        reasons.append("Seniority matches a senior/lead search")

    overlap = _tokens(parsed.full_text) & _tokens(jd)
    overlap_score = min(10.0, len(overlap) / 8.0)
    reasons.append(f"Keyword overlap: {len(overlap)} shared terms")

    penalty = 8.0 * len(missing_core)
    if missing_core:
        reasons.append("JD asks for skills not evidenced on the resume: " + ", ".join(missing_core))

    score = max(0.0, min(100.0, skill_score + title_score + senior_score + overlap_score - penalty))
    return round(score, 1), reasons


def evaluate_job(
    parsed: ParsedResume,
    *,
    company: str,
    role: str,
    jd: str,
    config: dict[str, Any],
) -> dict[str, Any]:
    flags: list[str] = []
    staffing = detect_staffing(company, role, jd, list(config.get("staffing_agencies") or []))
    if staffing:
        flags.append(staffing)
    clearance = detect_clearance(role, jd)
    if clearance:
        flags.append(clearance)
    flags.extend(detect_dealbreakers(role, jd, list(config.get("dealbreakers") or [])))
    score, reasons = score_fit(parsed, role, jd)
    if flags:
        reasons = [f"Filtered: {flag}" for flag in flags] + reasons
        score = min(score, 35.0)
    min_score = float(config.get("min_fit_score") or 0)
    filtered = bool(flags) or score < min_score
    return {
        "fit_score": score,
        "fit_reasons": reasons,
        "filter_flags": flags,
        "filtered_out": filtered,
    }
