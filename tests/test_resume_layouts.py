"""Resumes as other people write them. All names are made up."""
import pytest
from docx import Document
from playwright.sync_api import sync_playwright

from backend.ai.privacy import _employers, work_history
from backend.apply import lessons
from backend.apply.employment import latest_title
from backend.resume_docx import apply_slot_replacements, compare_formatting, insert_bullet, parse_resume, remove_bullet

WORK = ["Managed a team of 15 people.", "Cut waste by 18 percent."]


def _resume(path, job, heads=("Summary", "Experience", "Skills"), mark="", table=False, one_line=False):
    doc = Document()
    for text in ("Ana Petrova | ana@example.test | (555) 010-9090",) if one_line else ("Ana Petrova", "ana@example.test | (555) 010-9090"):
        doc.add_paragraph(text)
    for text in (heads[0], "Careful and friendly.", heads[1], *job):
        doc.add_paragraph(text)
    for text in WORK:
        doc.add_paragraph(mark + text, style=None if mark else "List Bullet")
    doc.add_paragraph(heads[2])
    if table:
        cells = doc.add_table(1, 2).rows[0].cells
        cells[0].text, cells[1].text = "Scheduling, Inventory", "Hiring, Training"
    else:
        doc.add_paragraph("Tools: Excel, Inventory")
    doc.save(path)
    return path


@pytest.mark.parametrize("job, title, employer", [
    (["Corner Cafe | Store Manager May 2017 – Present"], "Store Manager", "Corner Cafe"),
    (["Store Manager, Corner Cafe  May 2017 – Present"], "Store Manager", "Corner Cafe"),
    (["Store Manager, Corner Cafe May 2017 – Present"], "Store Manager", "Corner Cafe"),
    (["Registered Nurse at Lakeside Hospital (2019 - Present)"], "Registered Nurse", "Lakeside Hospital"),
    (["Corner Cafe", "Store Manager", "05/2017 – Present"], "Store Manager", "Corner Cafe"),
    (["Store Manager\tMay 2017 – Present", "Corner Cafe"], "Store Manager", "Corner Cafe"),
])
def test_job_lines_in_any_order(tmp_path, job, title, employer):
    path = _resume(tmp_path / "r.docx", job)
    parsed = parse_resume(path)
    assert latest_title(parsed) == title
    assert employer in _employers(parsed) and employer not in work_history(path)
    assert [s.text for s in parsed.slots if s.kind == "bullet"] == WORK


@pytest.mark.parametrize("kind", [
    {}, {"mark": "• "}, {"mark": "•\t"}, {"mark": "- "}, {"table": True}, {"one_line": True},
    {"heads": ("PROFILE", "Employment History:", "Core Competencies")}, {"heads": ("About Me", "WORK HISTORY", "Skills & Tools")},
])
def test_every_layout_can_be_tailored_and_keeps_its_look(tmp_path, kind):
    path = _resume(tmp_path / "r.docx", ["Corner Cafe | Store Manager May 2017 – Present"], **kind)
    parsed = parse_resume(path)
    bullets = [slot for slot in parsed.slots if slot.kind == "bullet"]
    assert parsed.name == "Ana Petrova" and "ana@example.test" in parsed.contact_text
    assert [slot.text for slot in bullets] == WORK
    assert [s.text for s in parsed.slots if s.kind == "summary"] == ["Careful and friendly."]
    assert any(s.kind == "skill" and "Inventory" in s.text for s in parsed.slots)
    out = tmp_path / "out.docx"
    after = apply_slot_replacements(path, out, {bullets[0].id: "Led 15 people across two shops."})
    assert compare_formatting(path, out)["identical_formatting"]
    line = next(item["text"] for item in after.paragraphs if item["slot_id"] == bullets[0].id)
    assert line == kind.get("mark", "").strip("\t") + "Led 15 people across two shops."
    more = insert_bullet(path, out, "Opened a shop.", after_slot_id=bullets[1].id)
    assert [s.text for s in more.slots if s.kind == "bullet"] == [*WORK, "Opened a shop."]
    assert [s.text for s in remove_bullet(path, out, bullets[0].id).slots if s.kind == "bullet"] == WORK[1:]


def test_a_refused_upload_keeps_the_old_resume(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    old = tmp_path / "resumes" / "base_resume.docx"
    old.parent.mkdir()
    old.write_bytes(b"old")
    answer = TestClient(main.app).post("/api/resume/upload", files={"file": ("new.docx", b"not a word file")})
    assert answer.status_code == 400 and "Save it as .docx" in answer.text
    assert old.read_bytes() == b"old" and [p.name for p in old.parent.iterdir()] == ["base_resume.docx"]


def test_a_date_box_is_one_question_in_the_sites_own_format():
    from backend.apply.engine import ENGINE
    with sync_playwright() as play:
        page = play.chromium.launch().new_page()
        page.set_content("<form id=apply-form><label>Start date <input type=date id=a></label>"
                         "<label>Available from <input id=b placeholder='DD/MM/YYYY'></label></form>")
        fields = ENGINE._read_easy_apply_fields(page)
        assert [field["label"] for field in fields] == ["Start date", "Available from"]
        assert all(ENGINE._fill_easy_apply_field(page, field, "2030-05-17") for field in fields)
        assert (page.input_value("#a"), page.input_value("#b")) == ("2030-05-17", "17/05/2030")


# ---- lessons that come with the app -------------------------------------------
BOX = {"kind": "select", "role": "", "searchable": True, "label": "Anything"}


def test_shared_lessons_hold_nothing_about_anyone():
    import json
    raw = json.loads(lessons.SHARED.read_text())
    assert raw and raw == lessons.shared() and all(set(row) == {"system", "shape", "method"} for row in raw)
    mine = [{"kind": "box", "system": place, "shape": "select||searchable", "method": "open", "question": "Do you work at Corner Cafe?",
             "worked": 2, "failed": 0, "at": "2026-01-01"} for place in ("Lever", "cornercafe.test")]
    mine += [{"kind": "answer", "question": "Salary?"}, {"kind": "box", "system": "Lever", "shape": "Ana Petrova", "method": "open", "worked": 1, "failed": 0}]
    assert lessons.shareable(mine) == [{"system": "Lever", "shape": "select||searchable", "method": "open"}]


def test_a_new_user_starts_with_shared_lessons_and_their_own_come_first(tmp_path):
    own = lessons.Lessons(tmp_path / "lessons.json")
    assert own.method("Greenhouse", BOX) == "open" and own.method("cornercafe.test", BOX) == ""
    assert own.all() == []
    own.box("Greenhouse", BOX, "open", False)
    assert own.method("Greenhouse", BOX) == ""
    own.box("Greenhouse", BOX, "type", True)
    assert own.method("Greenhouse", BOX) == "type"
