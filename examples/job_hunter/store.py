"""SQLite tracking for discovered jobs and applications.

Every job ever seen is stored once (keyed by ``source:external_id``) so the
hunter never scores or applies to the same posting twice.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, List, Optional

# Lifecycle of a job row:
#   new -> filtered            (failed title/location pre-filter)
#   new -> low_match           (LLM score below threshold)
#   new -> matched             (good match, cover letter written)
#   matched -> dry_run         (form filled, not submitted: auto_submit = false)
#   matched|dry_run -> applied (submitted and confirmed)
#   matched -> manual          (not a Greenhouse/Lever form: apply yourself)
#   * -> needs_review          (captcha, unanswerable required question, unconfirmed)
#   * -> failed                (error while applying)
STATUSES = (
    "new", "filtered", "low_match", "matched", "dry_run",
    "applied", "manual", "needs_review", "failed",
)


@dataclass
class Job:
    source: str
    external_id: str
    title: str
    company: str
    location: str
    url: str
    description: str = ""
    apply_url: str = ""
    ats: str = ""  # "greenhouse" | "lever" | ""
    # Filled in by the pipeline
    score: Optional[int] = None
    reason: str = ""
    status: str = "new"
    cover_letter_path: str = ""
    notes: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.external_id}"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY,
    source TEXT, external_id TEXT,
    title TEXT, company TEXT, location TEXT,
    url TEXT, apply_url TEXT, ats TEXT,
    description TEXT,
    score INTEGER, reason TEXT,
    status TEXT DEFAULT 'new',
    cover_letter_path TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    created_at TEXT, updated_at TEXT, applied_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_company_title ON jobs(company, title);
"""

_COLUMNS = (
    "source", "external_id", "title", "company", "location", "url",
    "apply_url", "ats", "description", "score", "reason", "status",
    "cover_letter_path", "notes",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # -- writes -------------------------------------------------------------

    def add_new(self, jobs: Iterable[Job]) -> List[Job]:
        """Insert unseen jobs; return only the ones that were new.

        Also skips cross-posted duplicates: the same company + title already
        stored from another source.
        """
        added: List[Job] = []
        for job in jobs:
            if self.conn.execute(
                "SELECT 1 FROM jobs WHERE key = ?", (job.key,)
            ).fetchone():
                continue
            if self.conn.execute(
                "SELECT 1 FROM jobs WHERE lower(company) = lower(?) "
                "AND lower(title) = lower(?)",
                (job.company, job.title),
            ).fetchone():
                continue
            now = _now()
            self.conn.execute(
                "INSERT INTO jobs (key, source, external_id, title, company, "
                "location, url, apply_url, ats, description, status, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job.key, job.source, job.external_id, job.title, job.company,
                 job.location, job.url, job.apply_url, job.ats,
                 job.description, "new", now, now),
            )
            added.append(job)
        self.conn.commit()
        return added

    def update(self, job: Job, **fields) -> None:
        for k, v in fields.items():
            setattr(job, k, v)
        cols = {k: getattr(job, k) for k in _COLUMNS}
        cols["updated_at"] = _now()
        if fields.get("status") == "applied":
            cols["applied_at"] = _now()
        sets = ", ".join(f"{k} = ?" for k in cols)
        self.conn.execute(
            f"UPDATE jobs SET {sets} WHERE key = ?", (*cols.values(), job.key)
        )
        self.conn.commit()

    # -- reads --------------------------------------------------------------

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        return Job(**{k: row[k] for k in _COLUMNS})

    def by_status(self, *statuses: str, order: str = "created_at") -> List[Job]:
        q = ",".join("?" * len(statuses))
        rows = self.conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({q}) ORDER BY {order}",
            statuses,
        ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get(self, key_or_prefix: str) -> Optional[Job]:
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE key = ? OR key LIKE ? LIMIT 1",
            (key_or_prefix, f"%{key_or_prefix}%"),
        ).fetchone()
        return self._row_to_job(row) if row else None

    def ready_to_apply(self, include_dry_run: bool) -> List[Job]:
        statuses = ("matched", "dry_run") if include_dry_run else ("matched",)
        jobs = self.by_status(*statuses, order="score DESC")
        return [j for j in jobs if j.ats in ("greenhouse", "lever")]

    def applied_today(self) -> int:
        start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'applied' "
            "AND applied_at >= ?", (start.isoformat(timespec="seconds"),),
        ).fetchone()[0]

    def applied_to_company_recently(self, company: str, days: int = 30) -> int:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
            timespec="seconds"
        )
        return self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'applied' "
            "AND lower(company) = lower(?) AND applied_at >= ?",
            (company, since),
        ).fetchone()[0]

    def counts(self) -> dict:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) FROM jobs GROUP BY status"
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def recent(self, limit: int = 25) -> List[sqlite3.Row]:
        return self.conn.execute(
            "SELECT key, title, company, score, status, applied_at, notes "
            "FROM jobs WHERE status NOT IN ('filtered','new') "
            "ORDER BY updated_at DESC LIMIT ?", (limit,),
        ).fetchall()
