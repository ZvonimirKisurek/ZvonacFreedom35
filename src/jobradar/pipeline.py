"""collect -> store -> complete descriptions -> score -> alert"""

import json
import logging
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx

from .config import Settings, redact
from .db import FULL_JD, Database
from .heuristic import role_fit
from .http import Fetcher, RobotsDisallowed
from .llm import Scorer, make_llm
from .models import Job, now_iso
from .notify import Notifier, NotifyError, alert_text, digest_text
from .rules import find_caps
from .sources import Source, build_sources
from .sources.pages import PageNotAllowed, fetch_job

log = logging.getLogger(__name__)


@dataclass
class Report:
    fetched: int = 0
    new: int = 0
    scored: Counter = field(default_factory=Counter)
    waiting: int = 0
    alerts: int = 0
    unsent: int = 0
    errors: list[str] = field(default_factory=list)


def to_job(row: sqlite3.Row) -> Job:
    keys = ("source", "url", "company", "title", "location", "remote", "description", "posted_at")
    return Job(**{k: row[k] for k in keys if row[k] is not None}, raw=json.loads(row["raw_json"] or "{}"))


def describe(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} from {exc.request.url.host}"
    return redact(f"{type(exc).__name__}: {exc}")


class Pipeline:
    def __init__(self, settings: Settings, db: Database, fetcher: Fetcher | None = None,
                 scorer: Scorer | None = None, notifier: Notifier | None = None,
                 sources: list[Source] | None = None):  # fmt: skip
        self.settings, self.db = settings, db
        self.fetcher = fetcher or Fetcher(settings.config.http, settings.home / "data" / "cache")
        self.scorer = scorer or Scorer(settings, make_llm(settings))
        self.notifier = notifier or Notifier(settings)
        self.sources = build_sources(settings, db, self.fetcher) if sources is None else sources

    def run_once(self) -> Report:
        report = Report()
        self.fetcher.prune()
        for source in self.sources:
            self.collect(source, report)
        self.score_pending(report)
        self.send_alerts(report)
        return report

    def collect(self, source: Source, report: Report) -> None:
        started, fetched, new, error = now_iso(), 0, 0, None
        try:
            for job in source.fetch():
                fetched += 1
                try:
                    new += self.db.upsert(job)[1] == "new"
                except ValueError as exc:  # one bad link must not lose the rest
                    log.warning("%s: skipped a job, %s", source.name, exc)
            source.commit()
        except Exception as exc:
            error = describe(exc)
            log.exception("Source %s failed", source.name)
            report.errors.append(f"{source.name}: {error}")
        self.db.add_run(started, source.name, fetched, new, error)
        report.fetched += fetched
        report.new += new

    def complete(self, row: sqlite3.Row) -> sqlite3.Row:
        """Fetch the full description when the stored one is short."""
        if len(row["description"] or "") >= FULL_JD:
            return row
        try:
            full = fetch_job(row["url"], self.settings, self.fetcher, row["source"])
        except (PageNotAllowed, RobotsDisallowed, LookupError) as exc:
            log.info("No full description for %s: %s", row["url"], exc)
            return row
        except Exception as exc:
            log.warning("Could not fetch %s: %s", row["url"], describe(exc))
            return row
        self.db.upsert(full.model_copy(update={"url": row["url"]}))
        return self.db.find(row["id"])

    def score_pending(self, report: Report, only: list[str] | None = None) -> None:
        config = self.settings.config.llm
        queue: list[tuple[str, Job]] = []
        targets = self.settings.config.target_roles
        rows = sorted(self.db.unscored(), key=lambda r: -role_fit(r["title"] or "", targets))
        for row in rows:
            if only is not None and row["id"] not in only:
                continue
            # Most jobs on a company board are far from any target role, or capped so low that no answer
            # could bring them into the digest. Do not spend LLM time on them.
            job, fit = to_job(row), role_fit(row["title"] or "", targets)
            hopeless = any(cap.limit < self.settings.config.thresholds.digest_score for cap in find_caps(job, self.settings.config))
            if row["source"] != "manual" and (hopeless or fit < config.prefilter_role_fit):
                self.db.save_score(row["id"], self.scorer.local(job), "prefilter")
                report.scored["prefilter"] += 1
                continue
            if len(queue) >= config.max_jobs_per_run:
                report.waiting += 1
                continue
            queue.append((row["id"], to_job(self.complete(row))))
        with ThreadPoolExecutor(max_workers=config.max_concurrency) as pool:
            results = pool.map(self._score, (job for _, job in queue))
            for (job_id, _), result in zip(queue, results, strict=True):
                if result is None:
                    continue
                self.db.save_score(job_id, *result)
                report.scored[result[1]] += 1

    def _score(self, job: Job):
        try:
            return self.scorer.score(job)
        except Exception:
            log.exception("Scoring failed for %s", job.url)
            return None

    def send_alerts(self, report: Report) -> None:
        config = self.settings.config
        rows = self.db.pending_alerts(config.thresholds.alert_score, config.thresholds.min_interview_chance)
        if rows and not self.notifier.ready:
            report.unsent = len(rows)
            return
        for done, row in enumerate(rows):
            if self.db.alerted_twin(row):
                self.db.stamp("notified_at", [row["id"]])
                continue
            if report.alerts >= config.telegram.max_alerts_per_run:
                report.unsent = len(rows) - done
                return
            try:
                self.notifier.send(f"Job {row['score']}: {row['title']} at {row['company']}", alert_text(row))
            except NotifyError as exc:
                log.error("Alert not sent, will retry next run: %s", exc)
                report.errors.append(redact(str(exc)))
                report.unsent = len(rows) - done
                return
            self.db.stamp("notified_at", [row["id"]])
            report.alerts += 1

    def digest(self, include_sent: bool = False, send: bool = True) -> tuple[str, str | None]:
        """Returns the text and the channel it went to, None if it was not sent."""
        limits = self.settings.config.thresholds
        rows = self.db.digest_jobs(limits.digest_score, include_sent, limits.min_interview_chance)
        text = digest_text(rows)
        if not (send and rows and self.notifier.ready):
            return text, None
        channel = self.notifier.send(f"job-radar digest: {len(rows)} jobs", text)
        self.db.stamp("digested_at", [row["id"] for row in rows])
        return text, channel
