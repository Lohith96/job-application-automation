from __future__ import annotations

import json
import os
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .paths import ROOT, config_path, ensure_data_dirs, profile_path

load_dotenv(ROOT / ".env")

DEFAULT_CONFIG: dict[str, Any] = {
    "keywords": "Senior Cloud Engineer",
    "location": "United States",
    "time_filter": "24h",
    "job_type": "F",
    "ai_provider": "paste",
    "output_dir": "~/Documents/jobs",
    "resume_filename_prefix": "Lohith_resume",
    "save_pdf": True,
    "hide_filtered": True,
    "min_fit_score": 0,
    "dealbreakers": ["unpaid", "commission only", "polygraph"],
    "staffing_agencies": [
        "teksystems",
        "robert half",
        "insight global",
        "apex systems",
        "randstad",
        "kforce",
        "cybercoders",
        "jobot",
        "motion recruitment",
        "collabera",
        "tata consultancy services",
        "tcs",
        "infosys",
        "wipro",
        "cognizant",
        "hcl",
        "conexess",
        "dice",
        "aerotek",
        "adecco",
        "manpower",
        "kelly services",
    ],
    "linkedin_min_interval_seconds": 1.4,
    "apply_daily_cap": 25,
    "apply_delay_ms_min": 450,
    "apply_delay_ms_max": 1400,
    "headed_browser": True,
    "search_mode": "signed_in",
}

DEFAULT_PROFILE: dict[str, Any] = {
    "full_name": "",
    "email": "",
    "phone": "",
    "linkedin_url": "",
    "location": "United States",
    "work_authorization": "",
    "requires_sponsorship": False,
    "salary_expectation": "",
    "willing_to_relocate": False,
    "relocation_preferences": "",
    "years_of_experience": "",
    "notice_period": "",
    "website": "",
}


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return deepcopy(default)
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    merged = deepcopy(default)
    merged.update(data)
    return merged


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    tmp.replace(path)


def load_config() -> dict[str, Any]:
    ensure_data_dirs()
    path = config_path()
    if not path.exists():
        example = ROOT / "config.example.json"
        if example.exists():
            shutil.copy(example, path)
        else:
            _write_json(path, DEFAULT_CONFIG)
    return _read_json(path, DEFAULT_CONFIG)


def save_config(update: dict[str, Any]) -> dict[str, Any]:
    current = load_config()
    current.update(update)
    _write_json(config_path(), current)
    return current


def load_profile() -> dict[str, Any]:
    path = profile_path()
    if not path.exists():
        example = ROOT / "profile.example.json"
        if example.exists():
            shutil.copy(example, path)
        else:
            _write_json(path, DEFAULT_PROFILE)
    return _read_json(path, DEFAULT_PROFILE)


def save_profile(update: dict[str, Any]) -> dict[str, Any]:
    current = load_profile()
    current.update(update)
    _write_json(profile_path(), current)
    return current


def output_dir() -> Path:
    cfg = load_config()
    path = Path(os.path.expanduser(str(cfg.get("output_dir") or "~/Documents/jobs")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def env_keys() -> dict[str, bool]:
    return {
        "openai": bool(os.environ.get("OPENAI_API_KEY")),
        "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "xai": bool(os.environ.get("XAI_API_KEY")),
    }
