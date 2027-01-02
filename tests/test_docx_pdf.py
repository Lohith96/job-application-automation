from __future__ import annotations

from pathlib import Path

from backend.pdf_pages import render_and_count
from backend.resume_docx import apply_slot_replacements, compare_formatting, parse_resume
from backend.tailor import enforce_one_page, shorten_text


def _modest_replacements(parsed):
    replacements = {}
    for slot in parsed.slots:
        if slot.kind == "bullet":
            replacements[slot.id] = slot.text.replace("AWS", "AWS cloud")
        elif slot.kind == "skill":
            replacements[slot.id] = slot.text
        elif slot.kind == "summary":
            replacements[slot.id] = slot.text
    return replacements


def test_run_level_edit_preserves_formatting(fixture_resume, tmp_path):
    parsed = parse_resume(fixture_resume)
    dest = tmp_path / "tailored.docx"
    apply_slot_replacements(fixture_resume, dest, _modest_replacements(parsed))
    report = compare_formatting(fixture_resume, dest)
    assert report["identical_formatting"], report["mismatches"]
    after = parse_resume(dest)
    assert after.slots[1].text != parsed.slots[1].text or "AWS cloud" in after.full_text


def test_real_resume_formatting_and_one_page(real_resume, tmp_path):
    if real_resume is None:
        return
    parsed = parse_resume(real_resume)
    dest = tmp_path / "real_tailored.docx"
    replacements = {}
    for slot in parsed.slots:
        if slot.kind == "summary":
            replacements[slot.id] = slot.text.replace("Lead DevSecOps", "Senior Cloud / DevSecOps")
        elif slot.kind == "bullet":
            replacements[slot.id] = slot.text.replace("AWS", "AWS cloud", 1)
    apply_slot_replacements(real_resume, dest, replacements)
    report = compare_formatting(real_resume, dest)
    assert report["identical_formatting"], report["mismatches"]
    _, pages = render_and_count(dest, tmp_path / "real_tailored.pdf")
    assert pages == 1


def test_oversized_edit_triggers_trim_loop(fixture_resume, tmp_path):
    parsed = parse_resume(fixture_resume)
    huge = " ".join(["Kubernetes Terraform AWS observability platform engineering"] * 80)
    replacements = {slot.id: slot.text for slot in parsed.slots}
    bullet_ids = [s.id for s in parsed.slots if s.kind == "bullet"]
    replacements[bullet_ids[0]] = huge
    dest = tmp_path / "trimmed.docx"
    # Confirm the oversized file actually overflows before trimming.
    apply_slot_replacements(fixture_resume, tmp_path / "huge.docx", replacements)
    _, huge_pages = render_and_count(tmp_path / "huge.docx", tmp_path / "huge.pdf")
    assert huge_pages > 1
    result = enforce_one_page(fixture_resume, dest, replacements, job_id="trim-test")
    assert result["pages"] == 1
    assert any(step["action"] == "trim_12pct" for step in result["history"])
    _, pages = render_and_count(dest, tmp_path / "trimmed.pdf")
    assert pages == 1


def test_real_resume_oversized_trim(real_resume, tmp_path):
    if real_resume is None:
        return
    parsed = parse_resume(real_resume)
    huge = " ".join(["cloud infrastructure automation reliability engineering"] * 90)
    replacements = {slot.id: slot.text for slot in parsed.slots}
    bullet_ids = [s.id for s in parsed.slots if s.kind == "bullet"]
    replacements[bullet_ids[0]] = huge
    dest = tmp_path / "real_trimmed.docx"
    result = enforce_one_page(real_resume, dest, replacements, job_id="real-trim")
    assert result["pages"] == 1
    report = compare_formatting(real_resume, dest)
    assert report["identical_formatting"], report["mismatches"]


def test_shorten_text_reduces_length():
    text = " ".join(["word"] * 40)
    shorter = shorten_text(text, 0.12)
    assert len(shorter.split()) < len(text.split())


def test_shorten_text_keeps_complete_sentences_and_metrics():
    summary = (
        "Lead DevSecOps Engineer with 6+ years of experience in cloud security, "
        "Kubernetes, infrastructure automation, and CI/CD. Runs a group of 7 engineers, "
        "securing production workloads, strengthening compliance controls, and maintaining "
        "99.99% availability. Experienced in AI/ML infrastructure. Speaks Spanish and French."
    )
    shorter = shorten_text(summary, 0.12)
    assert "99.99% availability." in shorter
    assert "Speaks Spanish and French." not in shorter
    assert "99.99%." not in shorter
    tighter = shorten_text(shorten_text(shorter, 0.12), 0.12)
    assert tighter.endswith(".")
    assert "99.99%." not in tighter
    assert "availability" in shorter
    bullet = (
        "Run a group of 7 platform engineers, driving secure engineering practices, "
        "reviewing code and pipelines, and mentoring engineers, improving delivery "
        "velocity by 30% and meeting 100% of release commitments."
    )
    trimmed = shorten_text(bullet, 0.12)
    assert trimmed.endswith(".")
    assert not trimmed.endswith("100%.")
    assert len(trimmed.split()) < len(bullet.split())
