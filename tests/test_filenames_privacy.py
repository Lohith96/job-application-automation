from __future__ import annotations

import subprocess
from pathlib import Path

from backend.filenames import resume_filename, sanitize_component
from backend.resume_docx import parse_resume

ROOT = Path(__file__).resolve().parent.parent


def test_filename_sanitizes_path_breakers():
    name = resume_filename("Lohith_resume", 'Acme / Cloud: "Inc"', "Senior Cloud Engineer*")
    assert name == "Lohith_resume_Acme_Cloud_Inc_Senior_Cloud_Engineer.docx"
    assert "/" not in name and ":" not in name and "*" not in name
    assert sanitize_component("...") == "unknown"


def test_personal_resume_not_committed(real_resume):
    tracked = subprocess.check_output(
        ["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, text=True
    )
    for line in tracked.splitlines():
        if line.endswith(".docx"):
            assert line.startswith("fixtures/"), f"Unexpected committed docx: {line}"
    fixture = parse_resume(ROOT / "fixtures" / "sample_resume.docx")
    assert fixture.name == "Alex Example"
    if real_resume is None:
        return
    real = parse_resume(real_resume)
    secrets = [
        token
        for token in real.contact_text.replace("•", " ").split()
        if "@" in token or (any(ch.isdigit() for ch in token) and len(token) >= 7)
    ]
    secrets.append(real.contact_text)
    for line in tracked.splitlines():
        path = ROOT / line
        if not path.is_file():
            continue
        raw = path.read_bytes()
        for secret in secrets:
            if secret and secret.encode("utf-8") in raw:
                raise AssertionError(f"Personal resume value leaked into {line}")


def test_readme_covers_platforms():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for token in ("macOS", "Linux", "Windows", "LibreOffice", "profile.json", "start"):
        assert token in readme
