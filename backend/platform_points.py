"""Offline platform engineering suggestions grounded in individual resume bullets."""
from __future__ import annotations

import re


def platform_points(source: dict, jd: str) -> tuple[list[str], list[str]]:
    bullets = [b["text"] for b in source.get("bullets", []) if b.get("text")]
    core, optional = [], []

    def matches(pattern, text):
        return re.search(pattern, text, re.I)

    def achievement(topic, evidence, template):
        if not matches(topic, jd):
            return
        for bullet in bullets:
            match = matches(evidence, bullet)
            if match:
                core.append(template.format(*match.groups()))
                return

    achievement(r"\bAWS\b", r"highly available AWS infrastructure \(([^)]+)\).*?sustaining ([\d.]+%) availability",
                "Design and operate highly available AWS infrastructure using {0}, sustaining {1} availability.")
    achievement(r"Terraform|infrastructure as code", r"Automate (\d+%) of infrastructure provisioning with Terraform modules, cutting setup time by (\d+%)",
                "Develop reusable Terraform modules to automate {0} of infrastructure provisioning and reduce environment setup time by {1}.")
    achievement(r"Kubernetes|\bEKS\b", r"containerized microservices using Kubernetes, Docker, Amazon EKS, and Helm.*?reducing infrastructure costs by (\d+%)",
                "Manage Kubernetes workloads on Amazon EKS with Docker and Helm, improving microservice scalability and cutting infrastructure costs by {0}.")
    achievement(r"CI/?CD|pipelines", r"Jenkins CI/CD pipelines.*?build, test.*?security-scan.*?increasing deployment frequency by (\d+%) and reducing release failures by (\d+%)",
                "Automate builds, testing and security scans in Jenkins CI/CD pipelines, increasing deployment frequency by {0} and reducing release failures by {1}.")
    achievement(r"\bAPIs?\b|microservices|Lambda", r"AWS Lambda.*?S3, DynamoDB, API Gateway.*?throughput by (\d+%)",
                "Build serverless applications with AWS Lambda, API Gateway, S3 and DynamoDB, improving processing throughput by {0}.")
    achievement(r"security|\bIAM\b|governance", r"least-privilege IAM, KMS, secrets management, image scanning.*?closing (\d+%) of high-severity findings within SLA",
                "Integrate least-privilege IAM, KMS, secrets management and image scanning into delivery pipelines, closing {0} of high-severity findings within SLA.")
    achievement(r"observability|monitoring|alerting", r"Splunk, Prometheus, Grafana, and Alertmanager.*?runbooks.*?reduce MTTD and MTTR by (\d+%)",
                "Connect Prometheus, Grafana, Splunk and Alertmanager alerts to incident runbooks, reducing MTTD and MTTR by {0}.")
    achievement(r"platform engineering|mentoring|leadership", r"Lead a team of (\d+) DevSecOps engineers.*?review code and pipelines.*?mentor.*?delivery velocity by (\d+%)",
                "Lead {0} DevSecOps engineers through sprint planning, code reviews and mentoring, improving delivery velocity by {1}.")
    achievement(r"automation|workflows|Kubernetes", r"Argo Workflows on Amazon EKS.*?multi-step DevOps",
                "Orchestrate multi-step DevOps automation on Amazon EKS with Argo Workflows to coordinate Kubernetes tasks.")
    achievement(r"\bAI\b|inference|scalability", r"ML inference, LLM-powered applications, and API workloads.*?resource pools.*?workload isolation.*?independent scaling",
                "Isolate ML inference, LLM applications and API workloads in dedicated resource pools so each service can scale independently.")

    def option(pattern, text):
        if matches(pattern, jd):
            optional.append(text)

    option(r"\bFlux(?:CD)?\b", "Implement GitOps delivery with Flux CD to reconcile Kubernetes deployments with version-controlled configuration and correct drift.")
    option(r"\bGitLab\b", "Build GitLab CI/CD pipelines with reusable YAML templates, automated tests, security gates and environment promotion workflows.")
    option(r"\b(?:LGTM|LTGM)\b|(?=.*Loki)(?=.*Tempo)(?=.*Mimir)", "Correlate logs, metrics and distributed traces in Grafana using Loki, Mimir and Tempo to diagnose service failures.")
    option(r"self[- ]service|developer portal", "Build self-service provisioning workflows and reusable infrastructure templates to simplify application onboarding for development teams.")
    option(r"control plane|platform roadmaps?", "Define cloud control plane interfaces and prioritize platform roadmap features to support application migration across environments.")
    option(r"(?is)(?=.*\bPython\b)(?=.*\bGo\b)(?=.*microservices)", "Develop platform APIs and microservices in Python and Go with modular components and automated integration tests.")
    option(r"authentication|authorization", "Implement service authentication and authorization using OAuth 2.0, OpenID Connect and role-based access controls.")
    option(r"(?is)(?=.*Linux)(?=.*networking)(?=.*load balancing)", "Troubleshoot Linux connectivity, DNS resolution and load balancer routing to restore communication between distributed services.")
    option(r"AI (?:from|coding|assistants?|tools)|AI-powered", "Use AI coding assistants to draft infrastructure automation, generate test cases and investigate pipeline failures.")
    option(r"enterprise governance|governance frameworks", "Document reusable platform engineering standards and embed governance checks into provisioning workflows so teams can deploy independently.")
    return core, optional
