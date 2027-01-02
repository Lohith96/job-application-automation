"""The app belongs to whoever uses it: names, search and matching come from their details."""
import json

from docx import Document
from fastapi.testclient import TestClient

from backend.filenames import name_in_file, name_prefix


def test_file_names_use_the_persons_own_name():
    assert name_prefix("Priya Shah", "Ann Lee") == "Priya_resume"
    assert name_prefix("", "ANN LEE") == "Ann_resume"
    assert name_prefix("", "", name_in_file("maria-gomez_Resume (2).docx")) == "Maria_resume"
    assert name_in_file("my_resume_final.docx") == "" and name_prefix("", "", "") == "My_resume"


def test_no_default_carries_someones_name_or_job():
    from backend.settings_store import DEFAULT_CONFIG, DEFAULT_PROFILE, ROOT
    shipped = json.loads((ROOT / "config.example.json").read_text())
    for config in (DEFAULT_CONFIG, shipped):
        assert config["keywords"] == "" == config["resume_filename_prefix"]
    assert DEFAULT_PROFILE["full_name"] == "" == DEFAULT_PROFILE["salary_expectation"]
    windows = (ROOT / "start.bat").read_text()
    assert all("call npm" in line for line in windows.splitlines() if "npm " in line and "where" not in line)


def _nurse(path):
    doc = Document()
    for text in ("Maria Gomez", "maria@example.test | (555) 010-7788 | linkedin.com/in/maria-g-test", "PROFESSIONAL SUMMARY",
                 "Registered nurse with five years of intensive care experience.", "PROFESSIONAL EXPERIENCE",
                 "Lakeside Hospital | Registered Nurse Mar 2021 – Present"):
        doc.add_paragraph(text)
    for text in ("Cared for patients in a 20-bed intensive care unit.", "Trained new nurses on patient safety and charting."):
        doc.add_paragraph(text, style="List Bullet")
    doc.add_paragraph("SKILLS")
    doc.add_paragraph("Clinical: Patient care, Triage, Charting, Medication administration, IV therapy, Patient education")
    doc.save(path)


def test_a_new_users_resume_fills_only_what_is_empty(tmp_path, monkeypatch):
    import backend.main as main
    monkeypatch.setenv("JOBSEARCH_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("JOBSEARCH_PROFILE", str(tmp_path / "profile.json"))
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "set_current_resume", lambda path: None)
    monkeypatch.setattr(main, "convert_docx_to_pdf", lambda source, out: out)
    monkeypatch.setattr("backend.pdf_pages.count_pdf_pages", lambda path: 1)
    _nurse(tmp_path / "Maria Resume.docx")
    client = TestClient(main.app)
    def upload():
        with (tmp_path / "Maria Resume.docx").open("rb") as handle:
            response = client.post("/api/resume/upload", files={"file": ("Maria Resume.docx", handle)})
        assert response.status_code == 200, response.text
    upload()
    profile, config = main.load_profile(), main.load_config()
    assert profile["full_name"] == "Maria Gomez" and profile["email"] == "maria@example.test"
    assert config["keywords"] == "Registered Nurse" and config["uploaded_resume_name"] == "Maria Resume.docx"
    main.save_profile({"full_name": "Maria G. Ruiz"})
    main.save_config({"keywords": "Nurse Manager"})
    upload()
    assert main.load_profile()["full_name"] == "Maria G. Ruiz" and main.load_config()["keywords"] == "Nurse Manager"


def test_matching_follows_the_resume_not_one_line_of_work(tmp_path):
    from backend.resume_docx import parse_resume
    from backend.scoring import score_fit
    _nurse(tmp_path / "r.docx")
    parsed = parse_resume(tmp_path / "r.docx")
    jd = "Registered nurse for our intensive care unit. Patient care, triage, charting, medication administration, IV therapy and patient education."
    fit, reasons = score_fit(parsed, "Senior Registered Nurse", jd)
    other, _ = score_fit(parsed, "Senior Cloud Engineer", "Run AWS, Kubernetes and Terraform in the cloud.")
    assert fit > 70 and other < 30, (fit, other, reasons)


def test_a_phone_number_keeps_its_bracket():
    from backend.profile_contact import PHONE_RE
    for text in ("(555) 010-7788", "+1 (555) 010-7788", "555-010-7788", "+91 98765 43210"):
        assert PHONE_RE.search(f"Ann | {text} | x")[0] == text
