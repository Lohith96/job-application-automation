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
