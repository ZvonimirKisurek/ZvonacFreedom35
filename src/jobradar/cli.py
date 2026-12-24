"""Command line entry point."""

import argparse
import json
import logging
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import llm as llm_module
from .config import Settings, redact
from .db import Database
from .models import STATUSES, Job, canonical_url
from .notify import LABELS, NotifyError, chance_text, plain, short_location
from .pipeline import Pipeline, Report, to_job
from .rules import detect_remote

log = logging.getLogger(__name__)


class Busy(Exception):
    pass


@contextmanager
def run_lock(home: Path) -> Iterator[None]:
    """Stops a cron run from overlapping a slow earlier one."""
    path = home / "data" / "run.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        try:
            import fcntl
        except ImportError:  # Windows: no lock
            yield
            return
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Busy("Another job-radar run is still working") from exc
        yield


def print_report(report: Report) -> None:
    scored = ", ".join(f"{count} by {who}" for who, count in report.scored.items()) or "0"
    print(f"Fetched {report.fetched}, new {report.new}, scored {scored}, alerts sent {report.alerts}")
    if report.waiting:
        print(f"{report.waiting} jobs wait for the next run (llm.max_jobs_per_run)")
    if report.unsent:
        print(f"Alerts not sent yet: {report.unsent}. See `jobradar list --min-score 80`")
    for error in report.errors:
        print(f"Error: {error}", file=sys.stderr)


def cmd_run_once(args, settings: Settings, db: Database) -> int:
    with run_lock(settings.home):
        report = Pipeline(settings, db).run_once()
    print_report(report)
    return 0


def cmd_add(args, settings: Settings, db: Database) -> int:
    canonical_url(args.url)  # rejects anything that is not a web address
    if args.text_file:
        text = sys.stdin.read() if args.text_file == "-" else Path(args.text_file).read_text(encoding="utf-8")
    else:
        text = ""
    url = args.url if "://" in args.url else f"https://{args.url}"
    job = Job(source="manual", url=url, title=args.title, company=args.company, location=args.location,
              remote=detect_remote(args.location, args.title, text), description=text.strip())  # fmt: skip
    job_id, state = db.upsert(job)
    pipeline = Pipeline(settings, db, sources=[])
    report = Report()
    pipeline.score_pending(report, only=[job_id])
    pipeline.send_alerts(report)
    print({"new": "Added", "updated": "Updated", "unchanged": "Already stored"}[state])
    row = db.find(job_id)
    show(row)
    if len(row["description"] or "") < 400:
        print("\nNo full description. Paste it for a better score:")
        print(f"  jobradar add {row['url']} --text-file jd.txt")
    return 0


def cmd_list(args, settings: Settings, db: Database) -> int:
    rows = db.list_jobs(args.min_score, args.status, args.limit, args.min_chance)
    if not rows:
        print("No jobs match.")
    for row in rows:
        score = "--" if row["score"] is None else row["score"]
        chance = "" if row["interview_chance"] is None else f"{row['interview_chance']}%"
        print(f"{row['id'][:8]}  {score:>3}  {chance:>4}  {row['verdict'] or 'unscored':<10}  {row['status']:<11}  "
              f"{row['title'] or 'Untitled'} | {row['company'] or '?'} | {short_location(row['location'])}")  # fmt: skip
    return 0


def show(row, full: bool = False) -> None:
    print(f"{row['title'] or 'Untitled'}\n{row['company'] or 'Unknown company'} | "
          f"{row['location'] or 'location not stated'} | {row['remote']}")  # fmt: skip
    print(row["url"])
    print(f"id {row['id'][:8]} | status {row['status']} | source {row['source']} | posted {row['posted_at'] or '?'}")
    if row["score"] is None:
        print("Not scored yet")
    else:
        print(f"\nScore {row['score']} ({LABELS[row['verdict']]}), scored by {row['scored_by']}")
        details = json.loads(row["details_json"])
        print(f"Interview chance: {chance_text(row['interview_chance'])}. {details.get('interview_reason', '')}".rstrip())
        print("  " + ", ".join(f"{k[:-4]} {v}" for k, v in details.items() if k.endswith("_fit")))
        for label, items in (("Blockers", details["blockers"]), ("Highlights", details["highlights"]),
                             ("For the letter", details["tailored_summary"])):  # fmt: skip
            if items:
                print(f"{label}:")
                print("\n".join(f"  - {item}" for item in items))
        if row["suggested_angle"]:
            print(f"Angle: {row['suggested_angle']}")
    if full:
        print(f"\n{row['description']}")


def cmd_show(args, settings: Settings, db: Database) -> int:
    show(db.find(args.id), full=True)
    return 0


def cmd_mark(args, settings: Settings, db: Database) -> int:
    row = db.find(args.id)
    db.set_status(row["id"], args.status)
    print(f"{row['title']}: {args.status}")
    return 0


def cmd_digest(args, settings: Settings, db: Database) -> int:
    text, channel = Pipeline(settings, db, sources=[]).digest(args.all, send=not args.dry_run)
    print(plain(text))
    print(f"\nSent by {channel}." if channel else "\nNot sent.")
    return 0


def cmd_test_alert(args, settings: Settings, db: Database) -> int:
    """One message through the real channel, without touching any stored job."""
    channel = Pipeline(settings, db, sources=[]).notifier.send(
        "job-radar test", "<b>job-radar test alert</b>\nAlerts work. Nothing to do."
    )
    print(f"Test alert sent by {channel}.")
    return 0


def cmd_parse_email(args, settings: Settings, db: Database) -> int:
    """Shows what the parser reads from a saved alert email. Stores nothing."""
    from .sources.imap_alerts import parse_message

    jobs = parse_message(Path(args.file).read_bytes(), None, [])
    for job in jobs:
        print(f"{job.title or '(no title)'} | {job.company or '(no company)'} | {job.location or '(no location)'}\n  {job.url}")
    print(f"\n{len(jobs)} jobs found. Nothing was stored.")
    return 0 if jobs else 1


def print_comparison(before: list, settings: Settings, db: Database) -> None:
    scorer = llm_module.Scorer(settings, None)
    print("local  before  now  chance  verdict     scored by  job")
    for old in before:
        row = db.find(old["id"])
        now = "--" if row["score"] is None else row["score"]
        print(f"{scorer.local(to_job(row)).overall_score:>5}  {old['score'] if old['score'] is not None else '--':>6}  {now:>3}  "
              f"{'--' if row['interview_chance'] is None else str(row['interview_chance']) + '%':>6}  "
              f"{row['verdict'] or '':<10}  {row['scored_by'] or '':<9}  {row['title']} | {row['company']}")  # fmt: skip
        for blocker in json.loads(row["blockers_json"] or "[]")[:2]:
            print(f"{'':>19}- {blocker}")


def cmd_rescore(args, settings: Settings, db: Database) -> int:
    if args.ids:
        ids = [db.find(ref)["id"] for ref in args.ids]
    elif args.min_score is not None:
        ids = [r["id"] for r in db.list_jobs(args.min_score, None, -1) if r["status"] in ("new", "shortlisted")][: args.limit]
    else:
        scorers = {"heuristic"} | ({"prefilter", "ollama", "anthropic"} if args.all else set())
        ids = [r["id"] for r in db.list_jobs(None, None, -1) if r["scored_by"] in scorers and r["status"] in ("new", "shortlisted")]
    with run_lock(settings.home):
        before = [db.find(job_id) for job_id in ids]
        db.clear_scores(ids)
        report = Report()
        Pipeline(settings, db, sources=[]).score_pending(report, only=ids)
    if args.ids or args.min_score is not None:
        print_comparison(before, settings, db)
    print_report(report)
    return 0


def cmd_profile(args, settings: Settings, db: Database) -> int:
    from . import profile as cv_profile

    cv = cv_profile.read_cv(Path(args.cv))
    backend = llm_module.make_llm(settings)
    if backend is None:
        raise llm_module.LLMUnavailable("Reading the CV needs Ollama or an Anthropic key")
    result = llm_module.extract_profile(backend, cv)
    removed = cv_profile.drop_invented_numbers(result, cv)
    config = settings.config
    path = cv_profile.save_profile(settings.home, result, config.preferences.model_dump(), config.target_roles.primary)
    print(path.read_text(encoding="utf-8"))
    for item in removed:
        print(f"Left out, its number is not in the CV: {item}")
    print(f"Saved to {path}. Check it, then run `jobradar rescore --all`.")
    return 0


def cmd_draft(args, settings: Settings, db: Database) -> int:
    row = db.find(args.id)
    backend = llm_module.make_llm(settings)
    if backend is None:
        raise llm_module.LLMUnavailable("Drafting needs Ollama or an Anthropic key")
    letter = llm_module.draft_letter(settings, backend, to_job(row))
    folder = settings.home / "drafts"
    folder.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", f"{row['company']} {row['title']}".lower()).strip("-")[:60]
    path = folder / f"{slug or 'job'}-{row['id'][:8]}.md"
    if path.exists():  # keep a draft you may have edited
        path = path.with_stem(f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}")
    path.write_text(f"<!-- {row['title']} at {row['company']}: {row['url']} -->\n\n{letter}\n", encoding="utf-8")
    print(f"{letter}\n\nSaved to {path}. Nothing was sent.")
    return 0


def cmd_prefill(args, settings: Settings, db: Database) -> int:
    from .prefill import prefill

    prefill(settings, db.find(args.id)["url"])
    return 0


def cmd_chat_id(args, settings: Settings, db: Database) -> int:
    if not settings.env("TELEGRAM_BOT_TOKEN"):
        raise NotifyError("Put TELEGRAM_BOT_TOKEN in .env first")
    data = Pipeline(settings, db, sources=[]).notifier.telegram("getUpdates")
    chats = {}
    for update in data["result"]:
        chat = (update.get("message") or {}).get("chat")
        if chat:
            chats[chat["id"]] = chat.get("username") or chat.get("title") or chat.get("first_name", "")
    for chat_id, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={chat_id}   # {name}")
    if not chats:
        print("No messages yet. Send your bot any message in Telegram, then run this again.")
    return 0


def cmd_doctor(args, settings: Settings, db: Database) -> int:
    """Shows what is set up, without printing any secret."""
    env, notifier = settings.env, Pipeline(settings, db, sources=[]).notifier
    boards = [c for c in settings.config.companies if c.ats != "unknown" and c.slug]
    llm = settings.config.llm
    model = {"ollama": llm.ollama_model, "anthropic": llm.anthropic_model}.get(settings.llm_backend, "")
    print(f"Folder           {settings.home}")
    print(f"LLM              {settings.llm_backend} {model}")
    print(f"LinkedIn emails  {'on' if env('IMAP_USER') and env('IMAP_PASSWORD') else 'off, set IMAP_USER and IMAP_PASSWORD'}")
    print(f"Company boards   {', '.join(c.name for c in boards) or 'none'}")
    print(f"Telegram         {'on' if notifier.has_telegram else 'off'}")
    print(f"Email fallback   {'on' if notifier.has_email else 'off'}")
    print(f"Public scraping  {'on' if settings.flag('ENABLE_PUBLIC_SCRAPE') else 'off'}")
    print(f"Browser prefill  {'on' if settings.flag('ENABLE_BROWSER_PREFILL') else 'off'}")
    backend = llm_module.make_llm(settings)
    if backend:
        try:
            backend.chat("Answer with one word.", [{"role": "user", "content": "Say ok."}])
            print("LLM test         ok")
        except (llm_module.LLMUnavailable, llm_module.LLMBadOutput) as exc:
            print(f"LLM test         failed: {exc}")
    return 0


def digest_due(now: datetime, digest_time: str, last_date: str | None) -> bool:
    return now.strftime("%H:%M") >= digest_time and last_date != now.date().isoformat()


def cmd_serve(args, settings: Settings, db: Database) -> int:
    """Alternative to cron: run on the configured interval and send the digest once a day."""
    schedule = settings.config.schedule
    zone = ZoneInfo(settings.config.location_preferences.timezone)
    print(f"Running every {schedule.run_every_minutes} minutes, digest at {schedule.digest_time} {zone.key}. Ctrl+C stops.")
    next_run = 0.0
    while True:
        try:
            if time.monotonic() >= next_run:
                next_run = time.monotonic() + schedule.run_every_minutes * 60
                with run_lock(settings.home):
                    print_report(Pipeline(settings, db).run_once())
            now = datetime.now(zone)
            if digest_due(now, schedule.digest_time, db.get_meta("last_digest")):
                Pipeline(settings, db, sources=[]).digest()
                db.set_meta("last_digest", now.date().isoformat())
        except Exception as exc:  # keep the service alive, the next round retries
            log.exception("Scheduled run failed")
            print(f"Error: {redact(str(exc))}", file=sys.stderr)
        time.sleep(30)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jobradar", description="Find, score and review jobs. Never applies for you.")
    parser.add_argument("-v", "--verbose", action="store_true", help="show progress on screen")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, func, help_text):
        sub = commands.add_parser(name, help=help_text)
        sub.set_defaults(func=func)
        return sub

    command("run-once", cmd_run_once, "check all sources, score new jobs, send alerts")
    add = command("add", cmd_add, "add one job by its link")
    add.add_argument("url")
    for name in ("title", "company", "location"):
        add.add_argument(f"--{name}", default="")
    add.add_argument("--text-file", help="file with the job description, or - to paste it")
    listing = command("list", cmd_list, "list jobs, best first")
    listing.add_argument("--min-score", type=int)
    listing.add_argument("--min-chance", type=int, help="only jobs with at least this estimated interview chance, in percent")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--limit", type=int, default=50)
    command("show", cmd_show, "show one job in full").add_argument("id")
    mark = command("mark", cmd_mark, "set the status of a job")
    mark.add_argument("id")
    mark.add_argument("status", choices=STATUSES)
    digest = command("digest", cmd_digest, "send and print the digest")
    digest.add_argument("--all", action="store_true", help="include jobs from earlier digests")
    digest.add_argument("--dry-run", action="store_true", help="print only")
    rescore = command("rescore", cmd_rescore, "score again, by default the jobs the LLM missed")
    rescore.add_argument("ids", nargs="*")
    rescore.add_argument("--min-score", type=int, help="only jobs at or above this score, and compare before and after")
    rescore.add_argument("--limit", type=int, default=35, help="with --min-score, at most this many (default 35)")
    rescore.add_argument("--all", action="store_true", help="every open job, e.g. after changing the profile")
    command("profile", cmd_profile, "read your CV once into profile.json").add_argument("cv", help=".pdf, .txt or .md")
    command("draft", cmd_draft, "write a short cover letter to drafts/").add_argument("id")
    command("prefill", cmd_prefill, "open a job form in your browser (off by default)").add_argument("id")
    command("serve", cmd_serve, "keep running on the schedule in config.yaml")
    command("doctor", cmd_doctor, "show what is set up and test the LLM")
    command("test-alert", cmd_test_alert, "send one test message")
    command("parse-email", cmd_parse_email, "show what is read from a saved alert email").add_argument("file", help=".eml file")
    command("telegram-chat-id", cmd_chat_id, "find your Telegram chat id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db = None
    try:
        settings = Settings.load()
        from .log import setup_logging

        setup_logging(settings.home, args.verbose)
        db = Database(settings.db_path)
        return args.func(args, settings, db)
    except KeyboardInterrupt:
        return 130
    except (LookupError, ValueError, OSError, Busy, NotifyError, llm_module.LLMUnavailable, llm_module.LLMBadOutput) as exc:
        print(f"Error: {redact(str(exc))}", file=sys.stderr)
        return 1
    finally:
        if db:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
