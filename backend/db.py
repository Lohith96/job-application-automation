from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .paths import db_path, ensure_data_dirs

STATUSES = (
    "new",
    "approved_jd",
    "tailored",
    "resume_approved",
    "applied",
    "skipped",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    company TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    linkedin_url TEXT NOT NULL DEFAULT '',
    job_url TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    jd_snapshot TEXT NOT NULL DEFAULT '',
    fit_score REAL NOT NULL DEFAULT 0,
    fit_reasons TEXT NOT NULL DEFAULT '[]',
    filter_flags TEXT NOT NULL DEFAULT '[]',
    filtered_out INTEGER NOT NULL DEFAULT 0,
    saved_resume_path TEXT NOT NULL DEFAULT '',
    saved_pdf_path TEXT NOT NULL DEFAULT '',
    diff_json TEXT NOT NULL DEFAULT '{}',
    tailored_slots TEXT NOT NULL DEFAULT '{}',
    suggestions_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'new',
    confirmation_notes TEXT NOT NULL DEFAULT '',
    confirmation_screenshot TEXT NOT NULL DEFAULT '',
    time_filter TEXT NOT NULL DEFAULT '',
    search_rank INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    reviewed_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS seen_jobs (
    job_id TEXT PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS apply_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_apply (
    day TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_filtered ON jobs(filtered_out);
"""


def _linkedin_url_for(job: dict[str, Any]) -> str:
    url = str(job.get("url") or "")
    if "linkedin.com/" in url:
        return url
    job_id = str(job.get("job_id") or "")
    if job_id.isdigit():
        return f"https://www.linkedin.com/jobs/view/{job_id}"
    return ""


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_stamp() -> str:
    return datetime.now(timezone.utc).date().isoformat()


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    ensure_data_dirs()
    db = path or db_path()
    conn = sqlite3.connect(str(db), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Path | None = None) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        if "search_rank" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN search_rank INTEGER NOT NULL DEFAULT 0")
        if "suggestions_json" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN suggestions_json TEXT NOT NULL DEFAULT '{}'")
        if "comments" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN comments TEXT NOT NULL DEFAULT ''")
        if "linkedin_url" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN linkedin_url TEXT NOT NULL DEFAULT ''")
        if "job_url" not in columns:
            conn.execute("ALTER TABLE jobs ADD COLUMN job_url TEXT NOT NULL DEFAULT ''")
        conn.execute(
            """
            UPDATE jobs
            SET linkedin_url = CASE
                WHEN url LIKE '%linkedin.com/%' THEN url
                WHEN job_id GLOB '[0-9]*' THEN 'https://www.linkedin.com/jobs/view/' || job_id
                ELSE linkedin_url
            END
            WHERE linkedin_url = ''
            """
        )
        conn.execute(
            """
            UPDATE jobs
            SET job_url = CASE
                WHEN url != '' THEN url
                ELSE linkedin_url
            END
            WHERE job_url = ''
            """
        )


def _row_to_job(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    job = dict(row)
    job["fit_reasons"] = json.loads(job.get("fit_reasons") or "[]")
    job["filter_flags"] = json.loads(job.get("filter_flags") or "[]")
    job["diff_json"] = json.loads(job.get("diff_json") or "{}")
    job["tailored_slots"] = json.loads(job.get("tailored_slots") or "{}")
    job["suggestions_json"] = json.loads(job.get("suggestions_json") or "{}")
    job["filtered_out"] = bool(job.get("filtered_out"))
    return job


def seen_job_ids(path: Path | None = None) -> set[str]:
    with connect(path) as conn:
        rows = conn.execute("SELECT job_id FROM seen_jobs").fetchall()
        existing = conn.execute("SELECT job_id FROM jobs").fetchall()
    return {r["job_id"] for r in rows} | {r["job_id"] for r in existing}


def mark_seen(job_id: str, path: Path | None = None) -> None:
    now = utcnow()
    with connect(path) as conn:
        conn.execute(
            """
            INSERT INTO seen_jobs(job_id, first_seen_at, last_seen_at)
            VALUES (?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET last_seen_at = excluded.last_seen_at
            """,
            (job_id, now, now),
        )


def upsert_job(job: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    now = utcnow()
    payload = {
        "job_id": str(job["job_id"]),
        "company": job.get("company") or "",
        "role": job.get("role") or "",
        "url": job.get("url") or "",
        "linkedin_url": job.get("linkedin_url") or _linkedin_url_for(job),
        "job_url": job.get("job_url") or job.get("url") or _linkedin_url_for(job),
        "location": job.get("location") or "",
        "jd_snapshot": job.get("jd_snapshot") or "",
        "fit_score": float(job.get("fit_score") or 0),
        "fit_reasons": json.dumps(job.get("fit_reasons") or []),
        "filter_flags": json.dumps(job.get("filter_flags") or []),
        "filtered_out": 1 if job.get("filtered_out") else 0,
        "saved_resume_path": job.get("saved_resume_path") or "",
        "saved_pdf_path": job.get("saved_pdf_path") or "",
        "diff_json": json.dumps(job.get("diff_json") or {}),
        "tailored_slots": json.dumps(job.get("tailored_slots") or {}),
        "suggestions_json": json.dumps(job.get("suggestions_json") or {}),
        "status": job.get("status") or "new",
        "confirmation_notes": job.get("confirmation_notes") or "",
        "confirmation_screenshot": job.get("confirmation_screenshot") or "",
        "time_filter": job.get("time_filter") or "",
        "search_rank": int(job.get("search_rank") or 0),
        "created_at": job.get("created_at") or now,
        "updated_at": now,
        "reviewed_at": job.get("reviewed_at") or "",
    }
    with connect(path) as conn:
        existing = conn.execute(
            "SELECT created_at, status, search_rank, suggestions_json, tailored_slots, diff_json, linkedin_url, job_url FROM jobs WHERE job_id = ?",
            (payload["job_id"],),
        ).fetchone()
        if existing:
            payload["created_at"] = existing["created_at"]
            if not job.get("status"):
                payload["status"] = existing["status"]
            if "search_rank" not in job:
                payload["search_rank"] = int(existing["search_rank"] or 0)
            if "suggestions_json" not in job:
                payload["suggestions_json"] = existing["suggestions_json"] or "{}"
            if "tailored_slots" not in job:
                payload["tailored_slots"] = existing["tailored_slots"] or "{}"
            if "diff_json" not in job:
                payload["diff_json"] = existing["diff_json"] or "{}"
            if not job.get("linkedin_url") and existing["linkedin_url"]:
                payload["linkedin_url"] = existing["linkedin_url"]
            if not job.get("job_url") and existing["job_url"]:
                payload["job_url"] = existing["job_url"]
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, company, role, url, linkedin_url, job_url, location, jd_snapshot, fit_score, fit_reasons,
                filter_flags, filtered_out, saved_resume_path, saved_pdf_path, diff_json,
                tailored_slots, suggestions_json, status, confirmation_notes, confirmation_screenshot,
                time_filter, search_rank, created_at, updated_at, reviewed_at
            ) VALUES (
                :job_id, :company, :role, :url, :linkedin_url, :job_url, :location, :jd_snapshot, :fit_score, :fit_reasons,
                :filter_flags, :filtered_out, :saved_resume_path, :saved_pdf_path, :diff_json,
                :tailored_slots, :suggestions_json, :status, :confirmation_notes, :confirmation_screenshot,
                :time_filter, :search_rank, :created_at, :updated_at, :reviewed_at
            )
            ON CONFLICT(job_id) DO UPDATE SET
                company = excluded.company,
                role = excluded.role,
                url = excluded.url,
                linkedin_url = excluded.linkedin_url,
                job_url = excluded.job_url,
                location = excluded.location,
                jd_snapshot = excluded.jd_snapshot,
                fit_score = excluded.fit_score,
                fit_reasons = excluded.fit_reasons,
                filter_flags = excluded.filter_flags,
                filtered_out = excluded.filtered_out,
                saved_resume_path = excluded.saved_resume_path,
                saved_pdf_path = excluded.saved_pdf_path,
                diff_json = excluded.diff_json,
                tailored_slots = excluded.tailored_slots,
                suggestions_json = excluded.suggestions_json,
                status = excluded.status,
                confirmation_notes = excluded.confirmation_notes,
                confirmation_screenshot = excluded.confirmation_screenshot,
                time_filter = excluded.time_filter,
                search_rank = excluded.search_rank,
                updated_at = excluded.updated_at,
                reviewed_at = excluded.reviewed_at
            """,
            payload,
        )
        now_seen = utcnow()
        conn.execute(
            """
            INSERT INTO seen_jobs(job_id, first_seen_at, last_seen_at)
            VALUES (?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET last_seen_at = excluded.last_seen_at
            """,
            (payload["job_id"], now_seen, now_seen),
        )
    stored = get_job(payload["job_id"], path)
    assert stored is not None
    return stored


def save_comments(job_id: str, comments: str, path: Path | None = None) -> bool:
    """The user's own notes. Kept apart from upsert_job, so fetching or tailoring never overwrites them."""
    with connect(path) as conn:
        return conn.execute("UPDATE jobs SET comments = ? WHERE job_id = ?", (comments, str(job_id))).rowcount == 1


def get_job(job_id: str, path: Path | None = None) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    return _row_to_job(row)


def list_jobs(
    *,
    status: str | None = None,
    include_filtered: bool = True,
    include_reviewed: bool = True,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    clauses = ["1=1"]
    args: list[Any] = []
    if status:
        clauses.append("status = ?")
        args.append(status)
    if not include_filtered:
        clauses.append("filtered_out = 0")
    if not include_reviewed:
        clauses.append("status = 'new'")
    sql = (
        f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} "
        "ORDER BY CASE WHEN search_rank > 0 THEN 0 ELSE 1 END, search_rank ASC, created_at DESC"
    )
    with connect(path) as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_row_to_job(r) for r in rows if r is not None]  # type: ignore[misc]


def remember_search_order(job_ids: list[str], path: Path | None = None, first: int = 1) -> None:
    """Keep LinkedIn's order. A later page goes below the earlier ones, so their places stay."""
    with connect(path) as conn:
        conn.execute("UPDATE jobs SET search_rank = 0 WHERE search_rank >= ?", (first if first > 1 else 0,))
        for rank, job_id in enumerate(job_ids, start=first):
            conn.execute(
                "UPDATE jobs SET search_rank = ? WHERE job_id = ?",
                (rank, str(job_id)),
            )


def update_job(job_id: str, path: Path | None = None, **fields: Any) -> dict[str, Any]:
    current = get_job(job_id, path)
    if current is None:
        raise KeyError(job_id)
    current.update(fields)
    return upsert_job(current, path)


def log_apply_event(job_id: str, event: str, detail: str = "", path: Path | None = None) -> None:
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO apply_events(job_id, event, detail, created_at) VALUES (?, ?, ?, ?)",
            (job_id, event, detail, utcnow()),
        )


def apply_events(job_id: str, path: Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM apply_events WHERE job_id = ? ORDER BY id ASC", (job_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def bot_health(limit: int = 20, path: Path | None = None) -> dict[str, Any]:
    """How often the bot needed help in recent applications. Counts only, kept on this computer."""
    with connect(path) as conn:
        rows = conn.execute(
            """
            SELECT e.job_id, COALESCE(j.company, '') AS company, COALESCE(j.role, '') AS role, MAX(e.id) AS last, MAX(e.created_at) AS at,
                   SUM(e.event IN ('stuck', 'answer_not_accepted', 'error')) AS stuck,
                   SUM(e.event = 'correction') AS corrections,
                   SUM(e.event = 'questions') AS asked,
                   SUM(e.event = 'submitted') AS submitted
            FROM apply_events e LEFT JOIN jobs j ON j.job_id = e.job_id
            WHERE e.job_id IN (SELECT job_id FROM apply_events WHERE event = 'help_counted')
            GROUP BY e.job_id ORDER BY last DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    jobs = [{**dict(row), "submitted": bool(row["submitted"])} for row in rows]
    for job in jobs:
        job.pop("last")

    def average(group: list[dict[str, Any]]) -> dict[str, float] | None:
        return {key: round(sum(job[key] for job in group) / len(group), 1) for key in ("stuck", "corrections", "asked")} if group else None

    return {"jobs": jobs, "recent": average(jobs[:10]), "before": average(jobs[10:20])}


def daily_apply_count(path: Path | None = None) -> int:
    day = today_stamp()
    with connect(path) as conn:
        row = conn.execute("SELECT count FROM daily_apply WHERE day = ?", (day,)).fetchone()
    return int(row["count"]) if row else 0


def increment_daily_apply(path: Path | None = None) -> int:
    day = today_stamp()
    with connect(path) as conn:
        conn.execute(
            """
            INSERT INTO daily_apply(day, count) VALUES (?, 1)
            ON CONFLICT(day) DO UPDATE SET count = count + 1
            """,
            (day,),
        )
        row = conn.execute("SELECT count FROM daily_apply WHERE day = ?", (day,)).fetchone()
    return int(row["count"]) if row else 1


def export_rows(path: Path | None = None) -> list[dict[str, Any]]:
    jobs = list_jobs(include_filtered=True, path=path)
    rows = []
    for job in jobs:
        rows.append(
            {
                "job_id": job["job_id"],
                "company": job["company"],
                "role": job["role"],
                "url": job["url"],
                "linkedin_url": job.get("linkedin_url") or "",
                "job_url": job.get("job_url") or "",
                "location": job["location"],
                "fit_score": job["fit_score"],
                "filter_flags": "; ".join(job["filter_flags"]),
                "status": job["status"],
                "saved_resume_path": job["saved_resume_path"],
                "saved_pdf_path": job["saved_pdf_path"],
                "confirmation_notes": job["confirmation_notes"],
                "comments": job["comments"],
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
                "reviewed_at": job["reviewed_at"],
                "jd_snapshot": job["jd_snapshot"],
            }
        )
    return rows
