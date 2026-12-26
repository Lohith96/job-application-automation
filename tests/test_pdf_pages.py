from __future__ import annotations

from pathlib import Path

import pytest

from backend.pdf_pages import (
    MISSING_RENDERER,
    PdfRenderError,
    convert_docx_to_pdf,
    locate_soffice,
    renderer_name,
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
