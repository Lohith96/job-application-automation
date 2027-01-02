from __future__ import annotations

from pathlib import Path

import pytest

from backend.pdf_pages import (
    MISSING_RENDERER,
    WORD_APPLESCRIPT,
    PdfRenderError,
    convert_docx_to_pdf,
    locate_soffice,
    renderer_name,
    word_stage_dir,
)


def test_libreoffice_is_used_when_installed():
    if not locate_soffice():
        pytest.skip("LibreOffice is not installed")
    assert renderer_name() == "libreoffice"


def test_missing_renderer_explains_word_or_libreoffice(monkeypatch, fixture_resume, tmp_path):
    monkeypatch.setattr("backend.pdf_pages.locate_soffice", lambda: None)
    monkeypatch.setattr("backend.pdf_pages.locate_msword", lambda: None)
    monkeypatch.setattr("backend.pdf_pages.sys.platform", "darwin")
    with pytest.raises(PdfRenderError, match="Microsoft Word or LibreOffice") as caught:
        convert_docx_to_pdf(fixture_resume, tmp_path / "missing.pdf")
    assert str(caught.value) == MISSING_RENDERER


def test_macos_uses_word_when_libreoffice_is_missing(monkeypatch, fixture_resume, tmp_path):
    produced = tmp_path / "from-word.pdf"

    def fake_word(source: Path, pdf_path):
        produced.write_bytes(b"%PDF-1.4 word")
        return produced

    monkeypatch.setattr("backend.pdf_pages.locate_soffice", lambda: None)
    monkeypatch.setattr("backend.pdf_pages.locate_msword", lambda: Path("/Applications/Microsoft Word.app"))
    monkeypatch.setattr("backend.pdf_pages.sys.platform", "darwin")
    monkeypatch.setattr("backend.pdf_pages._convert_with_word", fake_word)
    result = convert_docx_to_pdf(fixture_resume, tmp_path / "resume.pdf")
    assert result == produced
    assert produced.exists()


def test_word_applescript_opens_staged_copy_by_name():
    assert "Grant File Access" not in WORD_APPLESCRIPT
    assert "document docName" in WORD_APPLESCRIPT
    assert "active document" not in WORD_APPLESCRIPT
    assert "open inputAlias" in WORD_APPLESCRIPT


def test_word_conversion_stages_inside_sandbox(monkeypatch, fixture_resume, tmp_path):
    stage = tmp_path / "word-stage"
    seen: dict[str, str] = {}

    def fake_run(cmd, input, check, capture_output, text, timeout):
        seen["input"] = cmd[2]
        seen["output"] = cmd[3]
        seen["name"] = cmd[4]
        Path(cmd[3]).write_bytes(b"%PDF-1.4 staged")

        class Result:
            returncode = 0
            stderr = ""
            stdout = ""

        return Result()

    monkeypatch.setattr("backend.pdf_pages.locate_soffice", lambda: None)
    monkeypatch.setattr("backend.pdf_pages.locate_msword", lambda: Path("/Applications/Microsoft Word.app"))
    monkeypatch.setattr("backend.pdf_pages.sys.platform", "darwin")
    monkeypatch.setattr("backend.pdf_pages.word_stage_dir", lambda: stage)
    monkeypatch.setattr("backend.pdf_pages.subprocess.run", fake_run)

    target = tmp_path / "resume.pdf"
    result = convert_docx_to_pdf(fixture_resume, target)
    assert result == target.resolve()
    assert target.read_bytes() == b"%PDF-1.4 staged"
    assert Path(seen["input"]).parent == stage
    assert Path(seen["output"]).parent == stage
    assert seen["name"].endswith(".docx")
    assert Path(seen["input"]).name == seen["name"]
    assert str(fixture_resume.resolve()) not in seen["input"]
    assert not any(stage.glob("*"))


def test_pytest_refuses_real_word_conversion(monkeypatch, fixture_resume, tmp_path):
    monkeypatch.setattr("backend.pdf_pages.locate_soffice", lambda: None)
    monkeypatch.setattr("backend.pdf_pages.locate_msword", lambda: Path("/Applications/Microsoft Word.app"))
    monkeypatch.setattr("backend.pdf_pages.sys.platform", "darwin")
    with pytest.raises(PdfRenderError, match="must not convert resumes with Microsoft Word"):
        convert_docx_to_pdf(fixture_resume, tmp_path / "blocked.pdf")


def test_word_stage_dir_is_inside_word_container():
    stage = word_stage_dir()
    assert stage.as_posix().endswith(
        "Library/Containers/com.microsoft.Word/Data/Documents/job-search-studio"
    )
