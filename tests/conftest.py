from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEST_DATA = ROOT / "data" / "pytest"
os.environ["JOBSEARCH_DATA_DIR"] = str(TEST_DATA)
os.environ["JOBSEARCH_CONFIG"] = str(TEST_DATA / "config.json")
os.environ["JOBSEARCH_PROFILE"] = str(TEST_DATA / "profile.json")
os.environ["JOBSEARCH_ENV"] = str(TEST_DATA / ".env")
os.environ["JOBSEARCH_BLOCK_WORD"] = "1"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def _session_data_dir():
    if TEST_DATA.exists():
        shutil.rmtree(TEST_DATA)
    TEST_DATA.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "config.example.json", TEST_DATA / "config.json")
    shutil.copy(ROOT / "profile.example.json", TEST_DATA / "profile.json")
    yield


def _estimated_pages(docx_path: Path) -> int:
    try:
        from backend.resume_docx import parse_resume

        text = parse_resume(docx_path).full_text
    except Exception:
        text = ""
    if len(text) > 4500 or text.lower().count("kubernetes terraform aws observability") >= 20:
        return 2
    return 1


def _write_pdf(pdf_path: Path, pages: int) -> Path:
    from pypdf import PdfWriter

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    for _ in range(max(1, pages)):
        writer.add_blank_page(width=612, height=792)
    with pdf_path.open("wb") as fh:
        writer.write(fh)
    return pdf_path


@pytest.fixture(autouse=True)
def _no_old_lessons():
    """What one test teaches the bot must not help or hurt the next."""
    (TEST_DATA / "lessons.json").unlink(missing_ok=True)
    yield


@pytest.fixture(autouse=True)
def _mock_pdf_conversion(monkeypatch, request):
    module = Path(str(request.node.fspath)).name
    live_word = os.environ.get("JOBSEARCH_LIVE_WORD", "").lower() in {"1", "true", "yes"}
    if module == "test_pdf_pages.py" or (live_word and module == "test_docx_pdf.py"):
        yield
        return

    def fake_convert(docx_path, pdf_path=None):
        source = Path(docx_path)
        target = Path(pdf_path) if pdf_path else source.with_suffix(".pdf")
        return _write_pdf(target, _estimated_pages(source))

    def blocked_word(*_args, **_kwargs):
        raise RuntimeError("Tests must not convert resumes with Microsoft Word")

    monkeypatch.setattr("backend.pdf_pages.convert_docx_to_pdf", fake_convert)
    monkeypatch.setattr("backend.pdf_pages._convert_with_word", blocked_word)
    monkeypatch.setattr("backend.main.convert_docx_to_pdf", fake_convert)
    yield


@pytest.fixture
def fixture_resume() -> Path:
    return ROOT / "fixtures" / "sample_resume.docx"


@pytest.fixture
def real_resume() -> Path | None:
    candidates = [
        os.environ.get("REAL_RESUME_PATH"),
        "/home/ubuntu/.cursor/projects/agent/uploads/4ea1fa33a98df9833be6931b79c5c5dc6fdddf408de92a3305ca0082fe4f81eb_f0eb.docx",
        str(ROOT / "data" / "local" / "resume.docx"),
    ]
    for item in candidates:
        if item and Path(item).exists():
            return Path(item)
    return None


@pytest.fixture(scope="session", autouse=True)
def _tables():
    """Any test may run first, so the test database always has its tables."""
    from backend.db import init_db

    init_db()
