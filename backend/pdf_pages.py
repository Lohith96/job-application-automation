from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from pypdf import PdfReader

from .paths import DATA_DIR, ensure_data_dirs

_REAL_SUBPROCESS_RUN = subprocess.run


class PdfRenderError(RuntimeError):
    pass


MISSING_RENDERER = (
    "Microsoft Word or LibreOffice is required to check that the resume stays on one page. "
    "On a Mac, install Microsoft Word or LibreOffice. "
    "If Word is installed, allow Job Search Studio to control it when macOS asks."
)

# Word for Mac is sandboxed. Opening a path outside its container shows
# "Grant File Access" for every new file, including each tailored docx.
# Staging inside Word's own Documents folder lets Word open and save
# without that prompt. Bind the document by staged filename so a failed
# open cannot save or close whatever Word already had in front.
WORD_APPLESCRIPT = """
on run argv
  set inputPath to item 1 of argv
  set outputPath to item 2 of argv
  set docName to item 3 of argv
  set inputAlias to (POSIX file inputPath) as alias
  set outputHFS to (POSIX file outputPath) as string
  tell application "Microsoft Word"
    open inputAlias read only true
    set waited to 0
    repeat until (exists document docName) or waited is greater than or equal to 40
      delay 0.25
      set waited to waited + 1
    end repeat
    if not (exists document docName) then
      error "Microsoft Word did not open " & docName
    end if
    set theDoc to document docName
    save as theDoc file name outputHFS file format format PDF
    close theDoc saving no
  end tell
end run
"""


def locate_soffice() -> str | None:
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
    return None


def find_soffice() -> str:
    soffice = locate_soffice()
    if soffice:
        return soffice
    raise PdfRenderError(MISSING_RENDERER)


def word_container_documents() -> Path:
    return Path.home() / "Library" / "Containers" / "com.microsoft.Word" / "Data" / "Documents"


def word_stage_dir() -> Path:
    return word_container_documents() / "job-search-studio"


def locate_msword() -> Path | None:
    env = os.environ.get("MSWORD_PATH")
    candidates = [
        Path(env) if env else None,
        Path("/Applications/Microsoft Word.app"),
        Path.home() / "Applications" / "Microsoft Word.app",
    ]
    for candidate in candidates:
        if candidate and candidate.exists():
            return candidate
    return None


def renderer_name() -> str | None:
    if locate_soffice():
        return "libreoffice"
    if sys.platform == "darwin" and locate_msword():
        return "msword"
    return None


def convert_docx_to_pdf(docx_path: Path | str, pdf_path: Path | str | None = None) -> Path:
    ensure_data_dirs()
    source = Path(docx_path).resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    if locate_soffice():
        return _convert_with_libreoffice(source, pdf_path)
    if sys.platform == "darwin" and locate_msword():
        return _convert_with_word(source, pdf_path)
    raise PdfRenderError(MISSING_RENDERER)


def _convert_with_libreoffice(source: Path, pdf_path: Path | str | None) -> Path:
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


def _stage_for_word(source: Path) -> tuple[Path, Path, Path]:
    stage_dir = word_stage_dir()
    try:
        stage_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PdfRenderError(
            "Microsoft Word conversion needs a writable folder inside Word's sandbox. "
            "Open Microsoft Word once, then try again."
        ) from exc
    token = uuid.uuid4().hex
    staged_docx = stage_dir / f"{token}.docx"
    staged_pdf = stage_dir / f"{token}.pdf"
    shutil.copy2(source, staged_docx)
    return staged_docx, staged_pdf, stage_dir


def _cleanup_word_stage(staged_docx: Path, staged_pdf: Path, stage_dir: Path) -> None:
    for path in (staged_docx, staged_pdf):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        next(stage_dir.iterdir())
    except (OSError, StopIteration):
        try:
            stage_dir.rmdir()
        except OSError:
            pass


def _word_blocked_for_tests() -> bool:
    if os.environ.get("JOBSEARCH_LIVE_WORD", "").lower() in {"1", "true", "yes"}:
        return False
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("JOBSEARCH_BLOCK_WORD"))


def _convert_with_word(source: Path, pdf_path: Path | str | None) -> Path:
    target = Path(pdf_path).resolve() if pdf_path else Path(tempfile.mkdtemp(prefix="resume-pdf-")) / (source.stem + ".pdf")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    staged_docx, staged_pdf, stage_dir = _stage_for_word(source)
    try:
        if _word_blocked_for_tests() and subprocess.run is _REAL_SUBPROCESS_RUN:
            raise PdfRenderError("Tests must not convert resumes with Microsoft Word")
        proc = subprocess.run(
            ["osascript", "-", str(staged_docx), str(staged_pdf), staged_docx.name],
            input=WORD_APPLESCRIPT,
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise PdfRenderError("Microsoft Word conversion timed out") from exc
    finally:
        produced = staged_pdf.exists()
        if produced:
            shutil.copy2(staged_pdf, target)
        _cleanup_word_stage(staged_docx, staged_pdf, stage_dir)
    if proc.returncode != 0 or not target.exists():
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise PdfRenderError(
            "Microsoft Word failed to convert the resume to PDF. "
            "Allow Job Search Studio to control Word if macOS asks, then try again. "
            + detail
        )
    return target


def count_pdf_pages(pdf_path: Path | str) -> int:
    reader = PdfReader(str(pdf_path))
    return len(reader.pages)


def render_pdf_preview(pdf_path: Path | str, png_path: Path | str, *, scale: float = 1.7) -> Path:
    source = Path(pdf_path)
    target = Path(png_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise PdfRenderError("PDF preview needs the pypdfium2 package. Run ./start.sh again to install it.") from exc
    pdf = pdfium.PdfDocument(str(source))
    try:
        if len(pdf) < 1:
            raise PdfRenderError("The resume PDF has no pages to preview")
        images = [pdf[index].render(scale=scale).to_pil() for index in range(len(pdf))]
        if len(images) == 1:
            image = images[0]
        else:
            from PIL import Image

            width = max(item.width for item in images)
            gap = 16
            height = sum(item.height for item in images) + gap * (len(images) - 1)
            image = Image.new("RGB", (width, height), "white")
            top = 0
            for item in images:
                image.paste(item, (0, top))
                top += item.height + gap
        image.save(target, format="PNG")
    finally:
        pdf.close()
    return target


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
