from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from pypdf import PdfReader

from .paths import DATA_DIR, ensure_data_dirs


class PdfRenderError(RuntimeError):
    pass


def find_soffice() -> str:
    env = os.environ.get("LIBREOFFICE_PATH") or os.environ.get("SOFFICE_PATH")
    candidates = [
        env,
        shutil.which("soffice"),
        shutil.which("libreoffice"),
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    raise PdfRenderError(
        "LibreOffice (soffice) was not found. Install LibreOffice and ensure "
        "`soffice` is on PATH, or set LIBREOFFICE_PATH."
    )


def convert_docx_to_pdf(docx_path: Path | str, pdf_path: Path | str | None = None) -> Path:
    ensure_data_dirs()
    source = Path(docx_path).resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    soffice = find_soffice()
    out_dir = Path(pdf_path).resolve().parent if pdf_path else Path(tempfile.mkdtemp(prefix="resume-pdf-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = DATA_DIR / "lo_profile" / uuid.uuid4().hex
    profile.mkdir(parents=True, exist_ok=True)
    cmd = [
        soffice,
        "--headless",
        "--nologo",
        "--nofirststartwizard",
        "--norestore",
        f"-env:UserInstallation={profile.resolve().as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(out_dir),
        str(source),
    ]
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise PdfRenderError("LibreOffice conversion timed out") from exc
    produced = out_dir / (source.stem + ".pdf")
    if proc.returncode != 0 or not produced.exists():
        raise PdfRenderError(
            "LibreOffice failed to convert resume to PDF: "
            + (proc.stderr or proc.stdout or f"exit {proc.returncode}")
        )
    target = Path(pdf_path).resolve() if pdf_path else produced
    if pdf_path and produced != target:
        shutil.copy2(produced, target)
        produced = target
    shutil.rmtree(profile, ignore_errors=True)
    return produced


def count_pdf_pages(pdf_path: Path | str) -> int:
    reader = PdfReader(str(pdf_path))
    return len(reader.pages)


def render_and_count(docx_path: Path | str, pdf_path: Path | str | None = None) -> tuple[Path, int]:
    pdf = convert_docx_to_pdf(docx_path, pdf_path)
    return pdf, count_pdf_pages(pdf)


def pdfinfo_pages(pdf_path: Path | str) -> int | None:
    exe = shutil.which("pdfinfo")
    if not exe:
        return None
    proc = subprocess.run([exe, str(pdf_path)], capture_output=True, text=True, check=False)
    for line in proc.stdout.splitlines():
        if line.lower().startswith("pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None
