from __future__ import annotations

import json
import os
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .paths import ROOT, config_path, ensure_data_dirs, profile_path
from .profile_contact import is_sample_contact_value

load_dotenv(ROOT / ".env")

DEFAULT_CONFIG: dict[str, Any] = {
    "keywords": "Senior Cloud Engineer",
    "location": "United States",
    "time_filter": "24h",
    "job_type": "F",
    "ai_provider": "paste",
    "openai_model": "gpt-6-luna",
    "anthropic_model": "claude-haiku-5-5",
    "xai_model": "grok-4.3",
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


def _live_profile_path() -> Path:
    return (ROOT / "profile.json").resolve()


def _writing_live_profile() -> bool:
    try:
        return profile_path().resolve() == _live_profile_path()
    except OSError:
        return False


def load_profile() -> dict[str, Any]:
    path = profile_path()
    if not path.exists():
        _write_json(path, DEFAULT_PROFILE)
    return _read_json(path, DEFAULT_PROFILE)


def save_profile(update: dict[str, Any]) -> dict[str, Any]:
    if os.environ.get("PYTEST_CURRENT_TEST") and _writing_live_profile():
        raise RuntimeError("Tests must not write the live profile.json")
    current = load_profile()
    incoming = dict(update or {})
    if _writing_live_profile():
        for field in ("full_name", "email", "phone", "linkedin_url"):
            if field not in incoming:
                continue
            if is_sample_contact_value(field, incoming.get(field)) and not is_sample_contact_value(
                field, current.get(field)
            ):
                incoming.pop(field)
    current.update(incoming)
    _write_json(profile_path(), current)
    return current


def output_dir() -> Path:
    cfg = load_config()
    path = Path(os.path.expanduser(str(cfg.get("output_dir") or "~/Documents/jobs")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def env_file_path() -> Path:
    return Path(os.environ.get("JOBSEARCH_ENV", ROOT / ".env")).expanduser()


def env_keys() -> dict[str, bool]:
    return {
        "openai": bool(os.environ.get("OPENAI_API_KEY")),
        "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "xai": bool(os.environ.get("XAI_API_KEY")),
    }


def save_env_keys(update: dict[str, str]) -> dict[str, bool]:
    """Write API keys to the local .env file. Blank values leave the saved key unchanged."""
    mapping = {
        "openai_api_key": "OPENAI_API_KEY",
        "anthropic_api_key": "ANTHROPIC_API_KEY",
        "xai_api_key": "XAI_API_KEY",
    }
    path = env_file_path()
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    values = {key: os.environ.get(key, "") for key in mapping.values()}
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        name, _, value = line.partition("=")
        if name.strip() in values and value.strip():
            values[name.strip()] = value.strip()
    for field, env_name in mapping.items():
        incoming = (update.get(field) or "").strip()
        if incoming:
            values[env_name] = incoming
            os.environ[env_name] = incoming
    written = set()
    output: list[str] = []
    for line in lines:
        name = line.partition("=")[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if name in values:
            output.append(f"{name}={values[name]}")
            written.add(name)
        else:
            output.append(line)
    for name, value in values.items():
        if name not in written:
            output.append(f"{name}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
    return env_keys()
