"""SQLite storage and dedupe."""

import json
import sqlite3
from pathlib import Path
from typing import Literal

from .models import STATUSES, Job, Score, canonical_url, fingerprint, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  source TEXT, company TEXT, title TEXT, location TEXT, remote TEXT, url TEXT, description TEXT,
  posted_at TEXT, fetched_at TEXT, raw_json TEXT,
  score INTEGER NULL, verdict TEXT NULL, blockers_json TEXT NULL, highlights_json TEXT NULL,
  status TEXT DEFAULT 'new' CHECK (status IN ('new','shortlisted','skipped','applied')),
  canonical_url TEXT NOT NULL UNIQUE,
  fingerprint TEXT NULL,
  suggested_angle TEXT NULL,
  interview_chance INTEGER NULL,
  details_json TEXT NULL,
  scored_by TEXT NULL,
  scored_at TEXT NULL,
  notified_at TEXT NULL,
  digested_at TEXT NULL
);
CREATE INDEX IF NOT EXISTS jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS jobs_score ON jobs(score);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT, source TEXT, fetched_count INTEGER, new_count INTEGER, errors TEXT
);
CREATE TABLE IF NOT EXISTS seen_emails (key TEXT PRIMARY KEY, seen_at TEXT);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
FULL_JD = 400  # shorter descriptions count as incomplete


class Database:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(jobs)")}
        if "interview_chance" not in columns:  # database from before this column existed
            self.conn.execute("ALTER TABLE jobs ADD COLUMN interview_chance INTEGER NULL")

    def close(self) -> None:
        self.conn.close()

    def upsert(self, job: Job) -> tuple[str, Literal["new", "updated", "unchanged"]]:
        """Store a job once. Matches on canonical URL, then on company + title + location."""
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE canonical_url = ?", (job.canonical_url,)
        ).fetchone()
        same_url = row is not None
        if row is None and job.fingerprint:
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE fingerprint = ? ORDER BY fetched_at LIMIT 1", (job.fingerprint,)
            ).fetchone()
        if row is None:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO jobs (id, source, company, title, location, remote, url, description, posted_at,"
                    " fetched_at, raw_json, canonical_url, fingerprint) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (job.id, job.source, job.company, job.title, job.location, job.remote, job.url,
                     job.description, job.posted_at, now_iso(), json.dumps(job.raw, ensure_ascii=False),
                     job.canonical_url, job.fingerprint),
                )  # fmt: skip
            return job.id, "new"

        old, new = row["description"] or "", job.description
        # An alert email snippet must not replace a full description, and two postings that share a
        # fingerprint must not overwrite each other on every run.
        better = len(new) > len(old) and len(old) < FULL_JD
        changed = new != old and (better or (same_url and len(new) >= FULL_JD))
        fields = {k: getattr(job, k) for k in ("company", "title", "location") if not row[k] and getattr(job, k)}
        if row["remote"] == "unknown" and job.remote != "unknown":
            fields["remote"] = job.remote
        if changed:
            # Rescore. notified_at stays, so an update never causes a second alert.
            fields |= {"description": new, "fetched_at": now_iso(), "score": None, "scored_at": None}
        if not fields:
            return row["id"], "unchanged"
        merged = {k: fields.get(k, row[k]) or "" for k in ("company", "title", "location")}
        fields["fingerprint"] = fingerprint(**merged)
        self._update(row["id"], fields)
        return row["id"], "updated"

    def _update(self, job_id: str, fields: dict) -> None:
        columns = ", ".join(f"{name} = ?" for name in fields)
        with self.conn:
            self.conn.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*fields.values(), job_id))

    def save_score(self, job_id: str, score: Score, scored_by: str) -> None:
        self._update(job_id, {
            "score": score.overall_score, "verdict": score.verdict,
            "blockers_json": json.dumps(score.blockers, ensure_ascii=False),
            "highlights_json": json.dumps(score.highlights, ensure_ascii=False),
            "suggested_angle": score.suggested_angle, "interview_chance": score.interview_chance,
            "details_json": score.model_dump_json(),
            "scored_by": scored_by, "scored_at": now_iso(),
        })  # fmt: skip

    def clear_scores(self, job_ids: list[str]) -> None:
        for job_id in job_ids:
            self._update(job_id, {"score": None})

    def unscored(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM jobs WHERE score IS NULL AND status IN ('new','shortlisted') ORDER BY fetched_at"
        ).fetchall()

    def pending_alerts(self, minimum: int, min_chance: int = 0) -> list[sqlite3.Row]:
        """Unsent alerts from the last week, so a failed send is retried but old jobs stay quiet."""
        return self.conn.execute(
            "SELECT * FROM jobs WHERE score >= ? AND verdict != 'no' AND status = 'new' AND notified_at IS NULL"
            " AND (interview_chance IS NULL OR interview_chance >= ?)"
            " AND datetime(fetched_at) > datetime('now', '-7 days') ORDER BY score DESC",
            (minimum, min_chance),
        ).fetchall()

    def alerted_twin(self, row: sqlite3.Row) -> bool:
        """The same company and title, listed again for another location, was already alerted."""
        return self.conn.execute(
            "SELECT 1 FROM jobs WHERE id != ? AND company = ? AND company != '' AND lower(title) = lower(?)"
            " AND datetime(notified_at) > datetime('now', '-30 days')",
            (row["id"], row["company"], row["title"]),
        ).fetchone() is not None  # fmt: skip

    def digest_jobs(self, minimum: int, include_sent: bool = False, min_chance: int = 0) -> list[sqlite3.Row]:
        unsent = "" if include_sent else " AND digested_at IS NULL"
        return self.conn.execute(
            f"SELECT * FROM jobs WHERE score >= ? AND status IN ('new','shortlisted'){unsent}"
            " AND (interview_chance IS NULL OR interview_chance >= ?)"
            " ORDER BY score DESC",
            (minimum, min_chance),
        ).fetchall()

    def stamp(self, column: Literal["notified_at", "digested_at"], job_ids: list[str]) -> None:
        for job_id in job_ids:
            self._update(job_id, {column: now_iso()})

    def set_status(self, job_id: str, status: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}")
        self._update(job_id, {"status": status})

    def list_jobs(self, min_score: int | None, status: str | None, limit: int, min_chance: int | None = None) -> list[sqlite3.Row]:
        query, args = "SELECT * FROM jobs WHERE 1=1", []
        if min_score is not None:
            query, args = query + " AND score >= ?", [*args, min_score]
        if min_chance is not None:
            query, args = query + " AND interview_chance >= ?", [*args, min_chance]
        if status:
            query, args = query + " AND status = ?", [*args, status]
        return self.conn.execute(f"{query} ORDER BY score DESC, fetched_at DESC LIMIT ?", (*args, limit)).fetchall()

    def find(self, ref: str) -> sqlite3.Row:
        """Look a job up by id, by the first characters of its id, or by URL."""
        if "/" in ref:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE canonical_url = ?", (canonical_url(ref),)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE substr(id, 1, ?) = ? LIMIT 2", (len(ref), ref.lower())
            ).fetchall()
        if not rows:
            raise LookupError(f"No job matches {ref!r}")
        if len(rows) > 1:
            raise LookupError(f"{ref!r} matches several jobs, type more characters")
        return rows[0]

    def add_run(self, started: str, source: str, fetched: int, new: int, errors: str | None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO runs (started_at, finished_at, source, fetched_count, new_count, errors)"
                " VALUES (?,?,?,?,?,?)",
                (started, now_iso(), source, fetched, new, errors),
            )

    def email_seen(self, key: str) -> bool:
        return self.conn.execute("SELECT 1 FROM seen_emails WHERE key = ?", (key,)).fetchone() is not None

    def mark_emails(self, keys: list[str]) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO seen_emails VALUES (?, ?)", [(key, now_iso()) for key in keys]
            )

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
