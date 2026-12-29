#!/usr/bin/env python3
"""Build a sanitized 1-page .docx fixture that mirrors run-level resume structure."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor, Twips

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "fixtures" / "sample_resume.docx"


def set_run_font(run, *, size=9.5, bold=False, italic=False, color="262626", name="Calibri"):
    run.bold = bold
    run.italic = italic
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor.from_string(color)
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:ascii"), name)
    rfonts.set(qn("w:hAnsi"), name)


def add_bottom_border(paragraph):
    ppr = paragraph._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "1F3864")
    pbdr.append(bottom)
    ppr.append(pbdr)


def shade_heading(paragraph):
    ppr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), "E7EEF7")
    shd.set(qn("w:val"), "clear")
    ppr.append(shd)


def add_numbering(paragraph):
    ppr = paragraph._p.get_or_add_pPr()
    numpr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), "0")
    numid = OxmlElement("w:numId")
    numid.set(qn("w:val"), "1")
    numpr.append(ilvl)
    numpr.append(numid)
    ppr.append(numpr)


def compact(paragraph, after=40, before=0):
    pf = paragraph.paragraph_format
    pf.space_before = Twips(before)
    pf.space_after = Twips(after)
    pf.line_spacing_rule = WD_LINE_SPACING.SINGLE
    pf.line_spacing = 1.0


def add_heading(doc, text):
    p = doc.add_paragraph()
    compact(p, after=40, before=80)
    shade_heading(p)
    add_bottom_border(p)
    run = p.add_run(text)
    set_run_font(run, size=11, bold=True, color="1F3864")
    return p


def add_bullet(doc, parts):
    p = doc.add_paragraph()
    compact(p, after=20)
    add_numbering(p)
    p.paragraph_format.left_indent = Inches(0.25)
    for text, kwargs in parts:
        run = p.add_run(text)
        set_run_font(run, **kwargs)
    return p


def add_skill(doc, label, value):
    p = doc.add_paragraph()
    compact(p, after=20)
    r1 = p.add_run(label)
    set_run_font(r1, size=9.5, bold=True, color="1F3864")
    r2 = p.add_run(" " + value)
    set_run_font(r2, size=9.5, color="000000")
    return p


def ensure_numbering(doc):
    # python-docx creates numbering when a list style is used; inject a simple abstract num.
    numbering_xml = doc.part.numbering_part._element
    # If numbering already exists, leave it.
    if numbering_xml.find(qn("w:num")) is not None:
        return
    abstract = OxmlElement("w:abstractNum")
    abstract.set(qn("w:abstractNumId"), "0")
    lvl = OxmlElement("w:lvl")
    lvl.set(qn("w:ilvl"), "0")
    start = OxmlElement("w:start")
    start.set(qn("w:val"), "1")
    numfmt = OxmlElement("w:numFmt")
    numfmt.set(qn("w:val"), "bullet")
    lvltext = OxmlElement("w:lvlText")
    lvltext.set(qn("w:val"), "•")
    lvl.append(start)
    lvl.append(numfmt)
    lvl.append(lvltext)
    abstract.append(lvl)
    numbering_xml.append(abstract)
    num = OxmlElement("w:num")
    num.set(qn("w:numId"), "1")
    absid = OxmlElement("w:abstractNumId")
    absid.set(qn("w:val"), "0")
    num.append(absid)
    numbering_xml.append(num)


def build() -> Path:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(0.4)
    section.bottom_margin = Inches(0.4)
    section.left_margin = Inches(0.6)
    section.right_margin = Inches(0.6)

    name = doc.add_paragraph()
    name.alignment = WD_ALIGN_PARAGRAPH.CENTER
    compact(name, after=20)
    run = name.add_run("Alex Example")
    set_run_font(run, size=16, bold=True, color="1F3864")

    contact = doc.add_paragraph()
    contact.alignment = WD_ALIGN_PARAGRAPH.CENTER
    compact(contact, after=60)
    run = contact.add_run("+1 (555) 010-0100  •  alex.example@email.com  •  https://www.linkedin.com/in/example")
    set_run_font(run, size=10, color="404040")

    add_heading(doc, "PROFESSIONAL SUMMARY")
    summary = doc.add_paragraph()
    compact(summary, after=40)
    parts = [
        ("Lead ", {"bold": True}),
        ("DevSecOps", {"bold": True}),
        (" Engineer", {"bold": True}),
        (" with ", {}),
        ("6+ years", {"bold": True}),
        (
            " in cloud (AWS, Azure), DevOps, and security. Leads a team of 4 delivering AWS, Kubernetes, Helm, and Jenkins platforms, with proven gains in release automation, 99.99% availability, and cost optimization.",
            {},
        ),
    ]
    for text, kwargs in parts:
        run = summary.add_run(text)
        set_run_font(run, size=9.5, **kwargs)

    add_heading(doc, "PROFESSIONAL EXPERIENCE")
    role = doc.add_paragraph()
    compact(role, after=20)
    r = role.add_run("Northwind Cloud")
    set_run_font(r, size=11, bold=True, color="1F3864")
    r = role.add_run("  |  ")
    set_run_font(r, size=10, color="7F7F7F")
    r = role.add_run("Lead DevSecOps Engineer")
    set_run_font(r, size=10, bold=True, italic=True, color="404040")
    r = role.add_run("    Apr 2024 – Present")
    set_run_font(r, size=10, color="404040")

    bullets = [
        [
            ("Lead a ", {}),
            ("team of 4", {"bold": True}),
            (" engineers: plan sprints, review pipelines, and mentor juniors, improving delivery velocity by ", {}),
            ("30%", {"bold": True}),
            (" and meeting ", {}),
            ("100%", {"bold": True}),
            (" of release commitments.", {}),
        ],
        [
            ("Architect secure AWS infrastructure (", {}),
            ("EC2, EKS, S3, RDS, VPC, IAM, KMS", {"bold": True}),
            (") sustaining ", {}),
            ("99.99%", {"bold": True}),
            (" availability and improving scalability by ", {}),
            ("40%", {"bold": True}),
            (".", {}),
        ],
        [
            ("Deploy containerized microservices using ", {}),
            ("Kubernetes, Docker, Amazon EKS, and Helm", {"bold": True}),
            (", reducing infrastructure costs by ", {}),
            ("25%", {"bold": True}),
            (".", {}),
        ],
        [
            ("Optimize ", {}),
            ("Jenkins CI/CD", {"bold": True}),
            (" pipelines with security-scan and Helm deploy stages, increasing deployment frequency by ", {}),
            ("35%", {"bold": True}),
            (".", {}),
        ],
        [
            ("Automate ", {}),
            ("95%", {"bold": True}),
            (" of infrastructure provisioning with ", {}),
            ("Terraform", {"bold": True}),
            (" modules and monitor with Prometheus, Grafana, and Alertmanager.", {}),
        ],
        [
            ("Embed DevSecOps controls (least-privilege IAM, KMS, image scanning) into pipelines, closing ", {}),
            ("90%", {"bold": True}),
            (" of high-severity findings within SLA.", {}),
        ],
    ]
    for parts in bullets:
        add_bullet(doc, [(t, {**kw, "size": 9.5}) for t, kw in parts])

    role2 = doc.add_paragraph()
    compact(role2, after=20)
    r = role2.add_run("Contoso Systems")
    set_run_font(r, size=11, bold=True, color="1F3864")
    r = role2.add_run("  |  Software Engineer    Jul 2023 – Mar 2024")
    set_run_font(r, size=10, italic=True, color="404040")
    add_bullet(
        doc,
        [
            ("Built infrastructure as code with Terraform and CloudFormation, reducing provisioning time by ", {"size": 9.5}),
            ("80%", {"size": 9.5, "bold": True}),
            (".", {"size": 9.5}),
        ],
    )
    add_bullet(
        doc,
        [
            ("Deployed AWS Lambda serverless solutions (S3, DynamoDB, API Gateway), improving throughput by ", {"size": 9.5}),
            ("60%", {"size": 9.5, "bold": True}),
            (".", {"size": 9.5}),
        ],
    )

    add_heading(doc, "EDUCATION")
    edu = doc.add_paragraph()
    compact(edu, after=20)
    r = edu.add_run("B.S. in Computer Science, State University")
    set_run_font(r, size=10.5, bold=True, color="1F3864")
    r = edu.add_run("    2016 – 2020")
    set_run_font(r, size=10, color="404040")

    add_heading(doc, "TECHNICAL SKILLS")
    add_skill(doc, "Containers, Orchestration & CI/CD:", "Kubernetes (EKS), Helm, Docker, Jenkins, GitHub Actions, Azure DevOps, Git")
    add_skill(doc, "Programming Languages:", "Python, Shell Scripting, Bash, Java")
    add_skill(doc, "Cloud:", "AWS (EC2, S3, IAM, Lambda, RDS, EKS, ECS, VPC, KMS), Azure (hands-on)")
    add_skill(doc, "Infrastructure as Code:", "Terraform, CloudFormation, Ansible")
    add_skill(doc, "Security & Networking:", "IAM, KMS, VPC, OWASP, TCP/IP, DNS, VPN")

    ensure_numbering(doc)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(OUT)
    return OUT


if __name__ == "__main__":
    path = build()
    print(path)
