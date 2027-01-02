from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(__file__).resolve().parent
FRONTEND_DIST = ROOT / "frontend" / "dist"
FIXTURES_DIR = ROOT / "fixtures"
DATA_DIR = Path(os.environ.get("JOBSEARCH_DATA_DIR", ROOT / "data")).expanduser()


def ensure_data_dirs() -> None:
    for path in (
        DATA_DIR,
        DATA_DIR / "resumes",
        DATA_DIR / "tailored",
        DATA_DIR / "pdfs",
        DATA_DIR / "screenshots",
        DATA_DIR / "browser" / "apply",
        DATA_DIR / "browser" / "linkedin",
        DATA_DIR / "browser" / "chatgpt",
        DATA_DIR / "browser" / "claude",
        DATA_DIR / "browser" / "grok",
        DATA_DIR / "lo_profile",
    ):
        path.mkdir(parents=True, exist_ok=True)


def db_path() -> Path:
    ensure_data_dirs()
    return DATA_DIR / "jobs.sqlite"


def profile_path() -> Path:
    return Path(os.environ.get("JOBSEARCH_PROFILE", ROOT / "profile.json")).expanduser()


def config_path() -> Path:
    return Path(os.environ.get("JOBSEARCH_CONFIG", ROOT / "config.json")).expanduser()


def headed_context_options(headed: bool) -> dict[str, int]:
    # Playwright defaults headed Chromium to scale 1. On a Mac Retina display that
    # makes every screenshot zoom the visible page and then snap it back.
    if headed and sys.platform == "darwin":
        return {"device_scale_factor": 2}
    return {}
