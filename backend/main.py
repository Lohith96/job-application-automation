from __future__ import annotations

import csv
import io
import json
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from contextlib import asynccontextmanager

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai.adapter import AIError, PasteRequired, available_providers, get_adapter
from .ai.privacy import guard, restore
from .ai.payload import (
    build_tailor_payload,
    extract_json_object,
    payload_token_estimate,
    validate_tailor_json,
)
from .apply.engine import ENGINE
from . import track
from .ai import playbook
from .apply.lessons import Lessons
from .db import (
    bot_health,
    export_rows,
    get_job,
    init_db,
    list_jobs,
    remember_search_order,
    save_comments,
    seen_job_ids,
    update_job,
    upsert_job,
    utcnow,
)
from .apply.employment import latest_title
from .filenames import name_in_file, name_prefix, resume_filename
from .linkedin_client import LinkedInClient, LinkedInError, LinkedInRateLimited, jd_is_complete, stub_jd
from .linkedin_signed import LinkedInBusy, SESSION, LinkedInLoginRequired
from .paths import DATA_DIR, FRONTEND_DIST, ensure_data_dirs
from .pdf_pages import PdfRenderError, convert_docx_to_pdf, count_pdf_pages, render_pdf_preview
from .resume_docx import compare_formatting, parse_resume
from .scoring import evaluate_job
from .profile_contact import contact_from_resume, usable_contact_value
from .settings_store import (
    env_keys,
    load_config,
    load_profile,
    output_dir,
    save_config,
    save_env_keys,
    save_profile,
)
from .suggestions import apply_resume_point, apply_suggestion_choices, generate_suggestions, prepare_manual_preview, suggestion_prompt
from .tailor import TailorError, preview_payload, tailor_resume

ensure_data_dirs()
init_db()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    try:
        ENGINE.stop()
    except Exception:
        pass
    try:
        SESSION.close()
    except Exception:
        pass


app = FastAPI(title="Job Search Automation", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(PdfRenderError)
async def pdf_render_error(_request, exc: PdfRenderError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": str(exc)})


class FetchRequest(BaseModel):
    keywords: str | None = None
    location: str | None = None
    time_filter: str | None = None
    fetch_details: bool = True
    page: int = Field(1, ge=1, le=40)


class ConfigUpdate(BaseModel):
    data: dict[str, Any]


class SecretsUpdate(BaseModel):
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    xai_api_key: str | None = None


class ProfileUpdate(BaseModel):
    data: dict[str, Any]


class ReviseRequest(BaseModel):
    instruction: str = Field(min_length=1)


class PasteRequest(BaseModel):
    json_text: str


class ApplyRequest(BaseModel):
    apply_url: str | None = None
    headless: bool | None = None


class SuggestionChoice(BaseModel):
    id: str
    action: str
    text: str = ""
    replace_id: str = ""


class ApplySuggestionsRequest(BaseModel):
    changes: list[SuggestionChoice] = Field(default_factory=list)
    extras: list[SuggestionChoice] = Field(default_factory=list)


class ResumePointRequest(BaseModel):
    action: str
    text: str = ""
    target_id: str = ""


def _refresh_suggestions(job_id: str, slots: dict[str, Any], jd_text: str) -> dict[str, Any]:
    resume_path = current_resume_path()
    parsed = parse_resume(resume_path)
    allowed = {slot.id for slot in parsed.slots}
    tailored_path = DATA_DIR / "tailored" / f"{job_id}.docx"
    if tailored_path.exists():
        allowed |= {slot.id for slot in parse_resume(tailored_path).slots}
    adapter = get_adapter()
    try:
        suggestions = generate_suggestions(
            slots=slots,
            jd_text=jd_text,
            adapter=adapter,
            allowed_ids=allowed,
            original=parsed.payload_slots(),
        )
    except PasteRequired:
        update_job(job_id, suggestions_json={})
        return {"mode": "paste", "prompt": guard(suggestion_prompt(slots, jd_text, parsed.payload_slots()))[0]}
    except (AIError, ValueError, TailorError) as exc:
        update_job(job_id, suggestions_json={"changes": [], "extra_points": [], "optional_points": []})
        return {"mode": "error", "detail": str(exc), "changes": [], "extra_points": [], "optional_points": []}
    update_job(job_id, suggestions_json=suggestions)
    return {"mode": "auto", **suggestions}


def current_resume_path() -> Path:
    cfg_path = DATA_DIR / "current_resume.txt"
    if cfg_path.exists():
        path = Path(cfg_path.read_text(encoding="utf-8").strip())
        if path.exists():
            return path
    raise HTTPException(400, "Upload a .docx resume first")


def set_current_resume(path: Path) -> None:
    (DATA_DIR / "current_resume.txt").write_text(str(path), encoding="utf-8")


def require_job(job_id: str) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, f"Unknown job {job_id}")
    return job


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "job-search-automation"}


@app.get("/api/providers")
def providers() -> dict[str, Any]:
    return {"providers": available_providers(), "keys": env_keys(), "active": load_config().get("ai_provider")}


@app.get("/api/config")
def get_config() -> dict[str, Any]:
    return load_config()


@app.put("/api/config")
def put_config(body: ConfigUpdate) -> dict[str, Any]:
    return save_config(body.data)


def _require_api_key_if_needed() -> None:
    provider = load_config().get("ai_provider") or "paste"
    keys = env_keys()
    needed = {
        "openai_api": ("openai", "OpenAI"),
        "anthropic_api": ("anthropic", "Anthropic"),
        "xai_api": ("xai", "xAI"),
    }
    if provider in needed and not keys[needed[provider][0]]:
        raise HTTPException(
            400,
            f"Save an {needed[provider][1]} API key in Settings to tailor automatically after Approve JD.",
        )


@app.put("/api/secrets")
def put_secrets(body: SecretsUpdate) -> dict[str, Any]:
    incoming = body.model_dump()
    keys = save_env_keys(incoming)
    switched = None
    if (load_config().get("ai_provider") or "paste") == "paste":
        if (incoming.get("openai_api_key") or "").strip() and keys["openai"]:
            switched = "openai_api"
        elif (incoming.get("anthropic_api_key") or "").strip() and keys["anthropic"]:
            switched = "anthropic_api"
        elif (incoming.get("xai_api_key") or "").strip() and keys["xai"]:
            switched = "xai_api"
        if switched:
            save_config({"ai_provider": switched})
    return {
        "keys": keys,
        "ai_provider": load_config().get("ai_provider"),
        "switched": switched,
    }


@app.get("/api/profile")
def get_profile() -> dict[str, Any]:
    return load_profile()


@app.put("/api/profile")
def put_profile(body: ProfileUpdate) -> dict[str, Any]:
    return save_profile(body.data)


def _learn_from_resume(path: Path, parsed: Any, filename: str) -> None:
    """A new user's own details and latest job title fill the settings they left empty. Nothing already set changes."""
    profile = load_profile()
    missing = {field: value for field, value in contact_from_resume(str(path)).items()
               if not usable_contact_value(field, profile.get(field))}
    if missing:
        save_profile(missing)
    update = {"uploaded_resume_name": filename}
    if not str(load_config().get("keywords") or "").strip():
        update["keywords"] = latest_title(parsed)
    save_config(update)


@app.post("/api/resume/upload")
async def upload_resume(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".docx"):
        raise HTTPException(400, "Resume must be a .docx file")
    dest = DATA_DIR / "resumes" / "base_resume.docx"
    dest.parent.mkdir(parents=True, exist_ok=True)
    fresh = dest.with_name("new_upload.docx")  # A file the app can't use must not replace the resume already there.
    try:
        with fresh.open("wb") as fh:
            shutil.copyfileobj(file.file, fh)
        try:
            parsed = parse_resume(fresh)
        except Exception as exc:
            raise HTTPException(400, "This file could not be opened as a Word resume. Save it as .docx in Word and upload it again.") from exc
        if not parsed.slots:
            raise HTTPException(400, "No bullets, summary or skills were found in this resume. Give those sections a heading such as "
                                     "Summary, Experience or Skills, then upload it again.")
        fresh.replace(dest)
    finally:
        fresh.unlink(missing_ok=True)
    set_current_resume(dest)
    _learn_from_resume(dest, parsed, file.filename)
    pdf = convert_docx_to_pdf(dest, DATA_DIR / "pdfs" / "base_resume.pdf")
    from .pdf_pages import count_pdf_pages

    pages = count_pdf_pages(pdf)
    return {
        "path": str(dest),
        "name": parsed.name,
        "slot_count": len(parsed.slots),
        "pages": pages,
        "preview": parsed.paragraphs,
        "slots": parsed.payload_slots(),
    }


@app.get("/api/resume/current")
def resume_current() -> dict[str, Any]:
    try:
        path = current_resume_path()
    except HTTPException:
        return {"loaded": False}
    parsed = parse_resume(path)
    return {
        "loaded": True,
        "path": str(path),
        "name": parsed.name,
        "preview": parsed.paragraphs,
        "slots": parsed.payload_slots(),
    }


@app.get("/api/linkedin/status")
def linkedin_status() -> dict[str, Any]:
    return SESSION.snapshot()


@app.post("/api/linkedin/login")
def linkedin_login() -> dict[str, Any]:
    try:
        return SESSION.start_login()
    except LinkedInError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/linkedin/resume")
def linkedin_resume() -> dict[str, Any]:
    try:
        return SESSION.confirm_login()
    except LinkedInError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/jobs/fetch")
def fetch_jobs(body: FetchRequest) -> dict[str, Any]:
    cfg = load_config()
    keywords = str(body.keywords or cfg.get("keywords") or "").strip()
    if not keywords:
        raise HTTPException(400, "Type the job title to search for, or upload your resume to use your latest one.")
    location = body.location or cfg.get("location") or "United States"
    time_filter = body.time_filter or cfg.get("time_filter") or "24h"
    try:
        resume = parse_resume(current_resume_path())
    except HTTPException:
        resume = None
    client = LinkedInClient(min_interval=float(cfg.get("linkedin_min_interval_seconds") or 1.4))
    skip = seen_job_ids()
    try:
        cards = SESSION.search_page1(
            keywords=keywords,
            location=location,
            time_filter=time_filter,
            job_type=str(cfg.get("job_type") or "F"),
            **({"page_number": body.page} if body.page > 1 else {}),
        )
    except LinkedInLoginRequired as exc:
        SESSION.start_login()
        raise HTTPException(401, str(exc)) from exc
    except LinkedInRateLimited as exc:
        raise HTTPException(429, str(exc)) from exc
    except LinkedInBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except LinkedInError as exc:
        raise HTTPException(502, str(exc)) from exc

    page1_ids = [c.job_id for c in cards]
    first_rank = (body.page - 1) * 25 + 1
    ranks = {job_id: index for index, job_id in enumerate(page1_ids, start=first_rank)}
    new_cards = [c for c in cards if c.job_id not in skip]
    stored = []
    errors = []

    def store_card(card, jd: str) -> dict[str, Any]:
        evaluation = {
            "fit_score": 0,
            "fit_reasons": ["Upload a resume to score this posting"],
            "filter_flags": [],
            "filtered_out": False,
        }
        if resume is not None:
            evaluation = evaluate_job(
                resume, company=card.company, role=card.role, jd=jd, config=cfg
            )
        return upsert_job(
            {
                "job_id": card.job_id,
                "company": card.company,
                "role": card.role,
                "url": card.url,
                "location": card.location,
                "jd_snapshot": jd,
                "time_filter": time_filter,
                "search_rank": ranks.get(card.job_id, 0),
                "status": "new",
                **evaluation,
            }
        )

    # Save the search cards first so the page can show them while descriptions download.
    SESSION._set(message=f"Found {len(cards)} jobs. Saving them now.")
    for card in new_cards:
        jd = card.jd_snapshot or stub_jd(card.role, card.company, card.location)
        stored.append(store_card(card, jd))
    remember_search_order(page1_ids, first=first_rank)

    pending = []
    if body.fetch_details:
        for card in cards:
            current = get_job(card.job_id)
            role = (current or {}).get("role") or card.role
            company = (current or {}).get("company") or card.company
            place = (current or {}).get("location") or card.location
            jd = (current or {}).get("jd_snapshot") or card.jd_snapshot or ""
            if current is None or not jd_is_complete(jd, role, company, place):
                pending.append(
                    {
                        "job_id": card.job_id,
                        "role": role,
                        "company": company,
                        "location": place,
                        "url": card.url,
                    }
                )
    details_pending = bool(pending)
    if details_pending:
        threading.Thread(
            target=_enrich_job_details,
            args=(pending, time_filter),
            daemon=True,
        ).start()
        SESSION._set(message=f"Saved {len(stored)} jobs. Descriptions are downloading in the background.")
    return {
        "keywords": keywords,
        "location": location,
        "time_filter": time_filter,
        "search_mode": "signed_in",
        "page": body.page,
        "page1_count": len(cards),
        "page1_ids": page1_ids,
        "new_count": len(stored),
        "skipped_duplicates": len(cards) - len(new_cards),
        "jobs": stored,
        "errors": errors,
        "details_pending": details_pending,
    }


def _download_job_detail(job_id: str) -> dict[str, str]:
    cfg = load_config()
    client = LinkedInClient(
        min_interval=min(0.6, float(cfg.get("linkedin_min_interval_seconds") or 1.4)),
        timeout=15.0,
    )
    detail: dict[str, str] = {}
    try:
        detail = client.fetch_detail(job_id, retries=3)
    except LinkedInRateLimited:
        raise
    except LinkedInError:
        detail = {}
    jd = detail.get("jd_snapshot") or ""
    if jd_is_complete(jd, detail.get("role") or "", detail.get("company") or "", detail.get("location") or ""):
        return detail
    signed_fetch = getattr(SESSION, "fetch_detail", None)
    if callable(signed_fetch):
        try:
            signed = signed_fetch(job_id) or {}
        except Exception:
            signed = {}
        signed_jd = signed.get("jd_snapshot") or ""
        if jd_is_complete(
            signed_jd,
            signed.get("role") or "",
            signed.get("company") or "",
            signed.get("location") or "",
        ):
            return signed
        if signed_jd and not jd:
            return signed
    if detail:
        return detail
    raise LinkedInError(f"Could not download the job description for {job_id}")


def _apply_job_detail(job_id: str, detail: dict[str, str], time_filter: str = "") -> dict[str, Any] | None:
    current = get_job(job_id)
    if current is None:
        return None
    try:
        resume = parse_resume(current_resume_path())
    except HTTPException:
        resume = None
    role = detail.get("role") or current.get("role") or ""
    company = detail.get("company") or current.get("company") or ""
    parsed_location = detail.get("location") or ""
    current_location = current.get("location") or ""
    if parsed_location and company and parsed_location.lower() == company.lower() and current_location:
        location = current_location
    else:
        location = parsed_location or current_location
    jd = detail.get("jd_snapshot") or current.get("jd_snapshot") or ""
    if not jd_is_complete(jd, role, company, location) and jd_is_complete(
        current.get("jd_snapshot") or "",
        current.get("role") or "",
        current.get("company") or "",
        current.get("location") or "",
    ):
        jd = current.get("jd_snapshot") or jd
    evaluation = {
        "fit_score": current.get("fit_score") or 0,
        "fit_reasons": current.get("fit_reasons") or ["Upload a resume to score this posting"],
        "filter_flags": current.get("filter_flags") or [],
        "filtered_out": bool(current.get("filtered_out")),
    }
    if resume is not None and jd:
        evaluation = evaluate_job(resume, company=company, role=role, jd=jd, config=load_config())
    fields: dict[str, Any] = {
        "role": role,
        "company": company,
        "location": location,
        "jd_snapshot": jd,
        **evaluation,
    }
    if time_filter:
        fields["time_filter"] = time_filter
    return update_job(job_id, **fields)


def ensure_job_description(job_id: str) -> dict[str, Any]:
    job = require_job(job_id)
    if not re.fullmatch(r"\d{8,}", str(job_id)):
        return job
    if jd_is_complete(
        job.get("jd_snapshot") or "",
        job.get("role") or "",
        job.get("company") or "",
        job.get("location") or "",
    ):
        return job
    try:
        detail = _download_job_detail(job_id)
    except LinkedInRateLimited as exc:
        raise HTTPException(429, str(exc)) from exc
    except LinkedInError:
        return job
    return _apply_job_detail(job_id, detail) or job


def _enrich_job_details(cards: list[dict[str, str]], time_filter: str) -> None:
    for index, card in enumerate(cards, start=1):
        SESSION._set(
            message=f"Jobs are listed. Downloading description {index} of {len(cards)}."
        )
        try:
            detail = _download_job_detail(card["job_id"])
        except LinkedInRateLimited:
            SESSION._set(message="Jobs are listed. LinkedIn paused description downloads.")
            return
        except LinkedInError:
            continue
        _apply_job_detail(card["job_id"], detail, time_filter=time_filter)
    SESSION._set(message="Job descriptions are up to date.")


class TrackRequest(BaseModel):
    link: str = Field(min_length=8, max_length=2000)
    applied: bool = True
    note: str = Field(default="", max_length=300)


@app.post("/api/jobs/track")
def track_job(body: TrackRequest) -> dict[str, Any]:
    if not track.LINK.fullmatch(body.link.strip()):
        raise HTTPException(422, "Paste the full link to the job, starting with https://")
    return {"reply": track.track(f"{body.link.strip()} {body.note}", "applied" if body.applied else "new"), "jobs": list_jobs()}


@app.get("/api/jobs")
def jobs(include_filtered: bool = True, status: str | None = None) -> dict[str, Any]:
    return {"jobs": list_jobs(status=status, include_filtered=include_filtered)}


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: str) -> dict[str, Any]:
    job = ensure_job_description(job_id)
    base = None
    tailored = None
    try:
        base = preview_payload(current_resume_path())
    except HTTPException:
        base = None
    tailored_path = DATA_DIR / "tailored" / f"{job_id}.docx"
    pdf_path = DATA_DIR / "pdfs" / f"{job_id}.pdf"
    pages = None
    if tailored_path.exists():
        tailored = preview_payload(tailored_path)
        if pdf_path.exists():
            pages = count_pdf_pages(pdf_path)
            tailored["pages"] = pages
            tailored["over_page"] = pages > 1
    return {
        "job": job,
        "base_resume": base,
        "tailored_resume": tailored,
        "has_pdf": pdf_path.exists() or tailored_path.exists(),
        "pdf_url": f"/api/jobs/{job_id}/pdf",
        "pages": pages,
        "over_page": bool(pages and pages > 1),
    }


class CommentsRequest(BaseModel):
    comments: str = Field(max_length=5000)


@app.put("/api/jobs/{job_id}/comments")
def job_comments(job_id: str, body: CommentsRequest) -> dict[str, Any]:
    if not save_comments(job_id, body.comments.strip()):
        raise HTTPException(404, "That job is no longer on your list.")
    return {"comments": body.comments.strip()}


@app.post("/api/jobs/{job_id}/skip")
def skip_job(job_id: str) -> dict[str, Any]:
    require_job(job_id)
    return update_job(job_id, status="skipped", reviewed_at=utcnow())


@app.post("/api/jobs/{job_id}/description")
def refresh_job_description(job_id: str) -> dict[str, Any]:
    job = ensure_job_description(job_id)
    return {
        "job": job,
        "jd_complete": jd_is_complete(
            job.get("jd_snapshot") or "",
            job.get("role") or "",
            job.get("company") or "",
            job.get("location") or "",
        ),
    }


@app.post("/api/jobs/{job_id}/approve-jd")
def approve_jd(job_id: str, manual: bool = False) -> dict[str, Any]:
    job = ensure_job_description(job_id)
    base = current_resume_path()
    _require_api_key_if_needed()
    update_job(job_id, status="approved_jd", reviewed_at=utcnow())
    try:
        if manual:
            result = prepare_manual_preview(base, job_id)
        else:
            result = tailor_resume(
                base_docx=base,
                job_id=job_id,
                jd_text=job["jd_snapshot"],
                adapter=get_adapter(),
            )
    except PasteRequired as exc:
        parsed = parse_resume(base)
        payload = build_tailor_payload(parsed.payload_slots(), job["jd_snapshot"])
        return {
            "mode": "paste",
            "prompt": exc.prompt,
            "payload": payload,
            "token_estimate": payload_token_estimate(payload),
            "job": get_job(job_id),
        }
    except TailorError as exc:
        raise HTTPException(500, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc
    job = update_job(
        job_id,
        status="tailored",
        tailored_slots=result["slots"],
        diff_json=result["diff"],
    )
    suggestions = _refresh_suggestions(job_id, result["slots"], job["jd_snapshot"])
    job = get_job(job_id) or job
    return {"mode": "auto", "job": job, "result": _public_tailor(result), "suggestions": suggestions}


@app.post("/api/jobs/{job_id}/paste-tailor")
def paste_tailor(job_id: str, body: PasteRequest) -> dict[str, Any]:
    job = require_job(job_id)
    try:
        pasted = extract_json_object(restore(body.json_text))
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(
            400,
            "Paste ChatGPT's JSON reply here, not the prompt. The reply should start with {\"summary\":.",
        ) from exc
    if "slots" in pasted or pasted.get("task") in {"tailor_resume", "revise_resume"}:
        raise HTTPException(
            400,
            "That paste is the prompt, not ChatGPT's reply. Send the prompt to ChatGPT, then paste the JSON it returns.",
        )
    if not (
        isinstance(pasted.get("summary"), str)
        or pasted.get("bullets")
        or pasted.get("skills")
    ):
        raise HTTPException(
            400,
            "The pasted JSON has no summary, bullets, or skills. Paste ChatGPT's reply, which uses those fields.",
        )
    resume_path = current_resume_path()
    allowed = {slot.id for slot in parse_resume(resume_path).slots}
    matched = validate_tailor_json(pasted, allowed)
    if not matched.get("summary") and not matched["bullets"] and not matched["skills"]:
        raise HTTPException(
            400,
            "The pasted JSON did not match any resume slots. Copy the ids from the prompt, such as bullet_7 and skill_30.",
        )
    try:
        result = tailor_resume(
            base_docx=resume_path,
            job_id=job_id,
            jd_text=job["jd_snapshot"],
            adapter=get_adapter("paste"),
            pasted_json=pasted,
        )
    except TailorError as exc:
        raise HTTPException(500, str(exc)) from exc
    job = update_job(
        job_id,
        status="tailored",
        tailored_slots=result["slots"],
        diff_json=result["diff"],
    )
    suggestions = _refresh_suggestions(job_id, result["slots"], job["jd_snapshot"])
    job = get_job(job_id) or job
    return {"mode": "paste", "job": job, "result": _public_tailor(result), "suggestions": suggestions}


@app.post("/api/jobs/{job_id}/revise")
def revise_job(job_id: str, body: ReviseRequest) -> dict[str, Any]:
    job = require_job(job_id)
    _require_api_key_if_needed()
    adapter = get_adapter()
    current = job.get("tailored_slots") or parse_resume(current_resume_path()).payload_slots()
    try:
        result = tailor_resume(
            base_docx=current_resume_path(),
            job_id=job_id,
            jd_text=job["jd_snapshot"],
            adapter=adapter,
            instruction=body.instruction,
            current_slots=current,
        )
    except PasteRequired as exc:
        return {
            "mode": "paste",
            "prompt": exc.prompt,
            "job": job,
        }
    except TailorError as exc:
        raise HTTPException(500, str(exc)) from exc
    job = update_job(
        job_id,
        status="tailored",
        tailored_slots=result["slots"],
        diff_json=result["diff"],
    )
    suggestions = _refresh_suggestions(job_id, result["slots"], job["jd_snapshot"])
    job = get_job(job_id) or job
    return {"mode": "auto", "job": job, "result": _public_tailor(result), "suggestions": suggestions}


@app.post("/api/jobs/{job_id}/paste-revise")
def paste_revise(job_id: str, body: PasteRequest) -> dict[str, Any]:
    return paste_tailor(job_id, body)


@app.post("/api/jobs/{job_id}/suggestions")
def job_suggestions(job_id: str) -> dict[str, Any]:
    job = require_job(job_id)
    tailored = DATA_DIR / "tailored" / f"{job_id}.docx"
    if not tailored.exists():
        raise HTTPException(400, "Tailor the resume before requesting suggestions")
    _require_api_key_if_needed()
    slots = job.get("tailored_slots") or parse_resume(tailored).payload_slots()
    suggestions = _refresh_suggestions(job_id, slots, job["jd_snapshot"])
    return {"job": get_job(job_id), "suggestions": suggestions}


@app.post("/api/jobs/{job_id}/paste-suggestions")
def paste_suggestions(job_id: str, body: PasteRequest) -> dict[str, Any]:
    job = require_job(job_id)
    tailored = DATA_DIR / "tailored" / f"{job_id}.docx"
    if not tailored.exists():
        raise HTTPException(400, "Tailor the resume before pasting suggestions")
    try:
        pasted = extract_json_object(restore(body.json_text))
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Paste the suggestions JSON reply, starting with {\"changes\":.") from exc
    allowed = {slot.id for slot in parse_resume(current_resume_path()).slots}
    allowed |= {slot.id for slot in parse_resume(tailored).slots}
    suggestions = generate_suggestions(
        slots=job.get("tailored_slots") or {},
        jd_text=job["jd_snapshot"],
        adapter=get_adapter("paste"),
        allowed_ids=allowed,
        pasted_json=pasted,
    )
    if not suggestions["changes"] and not suggestions["extra_points"] and not suggestions.get("optional_points"):
        raise HTTPException(400, "The pasted suggestions JSON did not include any usable changes or extra points.")
    job = update_job(job_id, suggestions_json=suggestions)
    return {"job": job, "suggestions": {"mode": "paste", **suggestions}}


@app.post("/api/jobs/{job_id}/apply-suggestions")
def apply_suggestions(job_id: str, body: ApplySuggestionsRequest) -> dict[str, Any]:
    job = require_job(job_id)
    for item in body.extras:
        if item.action == "replace" and not item.replace_id.strip():
            raise HTTPException(400, "Choose which bullet each extra point should replace.")
        if item.action == "replace" and not item.text.strip():
            raise HTTPException(400, "Each extra point needs text before it can replace a bullet.")
    for item in body.changes:
        if item.action == "replace" and not item.text.strip():
            raise HTTPException(400, "Each replacement needs the suggested text.")
    try:
        result = apply_suggestion_choices(
            base_docx=current_resume_path(),
            job_id=job_id,
            choices={
                "changes": [item.model_dump() for item in body.changes],
                "extras": [item.model_dump() for item in body.extras],
            },
        )
    except TailorError as exc:
        raise HTTPException(500, str(exc)) from exc
    job = update_job(
        job_id,
        status="tailored",
        tailored_slots=result["slots"],
        diff_json=result["diff"],
    )
    return {"job": job, "result": _public_tailor(result)}


@app.post("/api/jobs/{job_id}/resume-points")
def edit_resume_points(job_id: str, body: ResumePointRequest) -> dict[str, Any]:
    job = require_job(job_id)
    try:
        result = apply_resume_point(
            base_docx=current_resume_path(),
            job_id=job_id,
            action=body.action,
            text=body.text,
            target_id=body.target_id,
            jd_text=job.get("jd_snapshot") or "",
        )
    except TailorError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    job = update_job(
        job_id,
        status="tailored",
        tailored_slots=result["slots"],
        diff_json=result["diff"],
    )
    return {"job": job, "result": _public_tailor(result)}


@app.post("/api/jobs/{job_id}/approve-resume")
def approve_resume(job_id: str) -> dict[str, Any]:
    job = require_job(job_id)
    tailored = DATA_DIR / "tailored" / f"{job_id}.docx"
    if not tailored.exists():
        raise HTTPException(400, "Tailor the resume before approving it")
    pdf_path = DATA_DIR / "pdfs" / f"{job_id}.pdf"
    if not pdf_path.exists():
        convert_docx_to_pdf(tailored, pdf_path)
    pages = count_pdf_pages(pdf_path)
    if pages != 1:
        raise HTTPException(
            400,
            f"This resume is {pages} pages. Drag points off the resume until the preview fits on one page.",
        )
    cfg = load_config()
    prefix = str(cfg.get("resume_filename_prefix") or "").strip() or name_prefix(
        usable_contact_value("full_name", load_profile().get("full_name")), parse_resume(current_resume_path()).name,
        name_in_file(cfg.get("uploaded_resume_name") or ""))
    filename = resume_filename(
        prefix,
        job["company"],
        job["role"],
        ".docx",
    )
    dest = output_dir() / filename
    shutil.copy2(tailored, dest)
    pdf_dest = ""
    if cfg.get("save_pdf", True):
        pdf_name = resume_filename(
            prefix,
            job["company"],
            job["role"],
            ".pdf",
        )
        pdf_path = output_dir() / pdf_name
        convert_docx_to_pdf(dest, pdf_path)
        pdf_dest = str(pdf_path)
    fmt = compare_formatting(current_resume_path(), dest)
    job = update_job(
        job_id,
        status="resume_approved",
        saved_resume_path=str(dest),
        saved_pdf_path=pdf_dest,
    )
    return {"job": job, "saved_resume_path": str(dest), "saved_pdf_path": pdf_dest, "formatting": fmt}


@app.get("/api/jobs/{job_id}/preview")
def job_preview(job_id: str) -> dict[str, Any]:
    require_job(job_id)
    tailored = DATA_DIR / "tailored" / f"{job_id}.docx"
    path = tailored if tailored.exists() else current_resume_path()
    return preview_payload(path)


@app.get("/api/jobs/{job_id}/pdf")
def job_pdf(job_id: str):
    require_job(job_id)
    pdf = DATA_DIR / "pdfs" / f"{job_id}.pdf"
    if not pdf.exists():
        tailored = DATA_DIR / "tailored" / f"{job_id}.docx"
        source = tailored if tailored.exists() else current_resume_path()
        convert_docx_to_pdf(source, pdf)
    return FileResponse(
        pdf,
        media_type="application/pdf",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/jobs/{job_id}/pdf-preview.png")
def job_pdf_preview(job_id: str):
    require_job(job_id)
    pdf = DATA_DIR / "pdfs" / f"{job_id}.pdf"
    if not pdf.exists():
        tailored = DATA_DIR / "tailored" / f"{job_id}.docx"
        source = tailored if tailored.exists() else current_resume_path()
        convert_docx_to_pdf(source, pdf)
    png = DATA_DIR / "pdfs" / f"{job_id}.png"
    render_pdf_preview(pdf, png)
    return FileResponse(
        png,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/jobs/{job_id}/apply")
def apply_job(job_id: str, body: ApplyRequest) -> dict[str, Any]:
    job = require_job(job_id)
    if job["status"] not in {"resume_approved", "applied"}:
        raise HTTPException(400, "Approve the resume before applying")
    resume_path = job.get("saved_resume_path") or ""
    if not resume_path or not Path(resume_path).exists():
        raise HTTPException(400, "Saved resume file is missing")
    url = body.apply_url or job.get("url")
    try:
        state = ENGINE.start(
            job_id=job_id,
            apply_url=url,
            resume_path=resume_path,
            jd_text=job.get("jd_snapshot") or "",
            headless=body.headless,
        )
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    return state


@app.get("/api/apply/status")
def apply_status() -> dict[str, Any]:
    return ENGINE.snapshot()


class ApplyChatRequest(BaseModel):
    session_id: str
    message: str = Field(default="", max_length=1500)
    token: str = ""
    remember: bool = False


@app.post("/api/apply/chat")
def apply_chat(body: ApplyChatRequest) -> dict[str, Any]:
    try:
        result = ENGINE.chat.ask(body.session_id, body.message.strip(), body.token, body.remember)
        return {**result, "state": ENGINE.snapshot()}
    except (ValueError, TimeoutError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Could not complete the request. Check the browser and provider settings.") from exc


@app.post("/api/apply/resume")
def apply_resume() -> dict[str, Any]:
    return ENGINE.resume_after_user()


class ApplyAnswersRequest(BaseModel):
    question_id: str = Field(min_length=1)
    remember: bool = False
    answers: dict[str, str]
    skipped: list[str] | None = None


@app.get("/api/apply/answers")
def apply_answers() -> dict[str, Any]:
    from .apply.answers import load_answers

    return {"answers": load_answers()}


@app.post("/api/apply/answers")
def submit_apply_answers(body: ApplyAnswersRequest) -> dict[str, Any]:
    try:
        return ENGINE.submit_answers(body.answers, body.skipped, question_id=body.question_id, remember=body.remember)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


class ApplyReviewRequest(BaseModel):
    fields: dict[str, str] = Field(default_factory=dict)


@app.post("/api/apply/approve")
def approve_apply_review(body: ApplyReviewRequest) -> dict[str, Any]:
    try:
        return ENGINE.approve_review(body.fields)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/apply/review-screenshot")
def apply_review_screenshot():
    state = ENGINE.snapshot()
    path = Path((state.get("review") or {}).get("screenshot") or state.get("screenshot") or "")
    if not path.exists():
        raise HTTPException(404, "No application review screenshot yet")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/apply/live-screenshot")
def apply_live_screenshot():
    state = ENGINE.snapshot()
    path = Path(state.get("live_screenshot") or state.get("screenshot") or "")
    if not path.exists():
        raise HTTPException(404, "No live application screenshot yet")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/apply/stop")
def apply_stop() -> dict[str, Any]:
    return ENGINE.stop()


@app.get("/api/apply/lessons")
def apply_lessons() -> dict[str, Any]:
    return {"lessons": Lessons().shown(), "taught": playbook.shown()}


@app.delete("/api/apply/lessons/{lesson_id}")
def forget_lesson(lesson_id: str) -> dict[str, Any]:
    if not Lessons().forget(lesson_id):
        raise HTTPException(404, "That lesson is already gone.")
    return {"lessons": Lessons().shown(), "taught": playbook.shown()}


@app.delete("/api/apply/lessons")
def forget_lessons() -> dict[str, Any]:
    Lessons().forget_all()
    return {"lessons": [], "taught": playbook.shown()}


@app.get("/api/apply/health")
def apply_health() -> dict[str, Any]:
    return bot_health()


@app.get("/api/tracker")
def tracker() -> dict[str, Any]:
    jobs = list_jobs(include_filtered=True)
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job["status"]] = counts.get(job["status"], 0) + 1
    return {"jobs": jobs, "counts": counts}


@app.get("/api/tracker/export.csv")
def tracker_csv():
    rows = export_rows()
    buf = io.StringIO()
    fieldnames = [
        "job_id",
        "company",
        "role",
        "url",
        "linkedin_url",
        "job_url",
        "location",
        "fit_score",
        "filter_flags",
        "status",
        "saved_resume_path",
        "saved_pdf_path",
        "confirmation_notes",
        "comments",
        "created_at",
        "updated_at",
        "reviewed_at",
        "jd_snapshot",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=job_tracker.csv"},
    )


def _public_tailor(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "docx_path": result["docx_path"],
        "pdf_path": result["pdf_path"],
        "pages": result["pages"],
        "slots": result["slots"],
        "preview": result["preview"],
        "diff": result["diff"],
        "history": result["history"],
        "over_page": bool(result.get("over_page") or (result.get("pages") or 1) > 1),
    }


if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        index = FRONTEND_DIST / "index.html"
        file_path = FRONTEND_DIST / full_path
        if full_path and file_path.exists() and file_path.is_file():
            return FileResponse(file_path)
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse("<h1>Frontend is not built</h1>", status_code=503)
else:

    @app.get("/")
    def root():
        return {
            "ok": True,
            "message": "Backend is running. Build the frontend with `npm run build` in frontend/.",
        }
