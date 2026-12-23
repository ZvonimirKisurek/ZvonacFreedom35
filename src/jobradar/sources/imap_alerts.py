"""LinkedIn job alert emails over IMAP. Read-only: messages stay unread and unchanged."""

import email
import imaplib
import logging
import re
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime

from bs4 import BeautifulSoup, Tag

from ..config import Settings
from ..db import Database
from ..models import Job, canonical_url, linkedin_job_id
from ..rules import detect_remote

log = logging.getLogger(__name__)
NOISE = re.compile(
    r"^(·|\||new|promoted|easy apply|apply( now)?|view( job| all jobs)?|see all jobs|save|be an early applicant|"
    r"actively (recruiting|hiring)|fast growing|top applicant|viewed|remote|hybrid|on-?site|"
    r"\d+[\w ,+]*(connection|alum|applicant|school|ago|benefit)s?.*|.*\b(school alum|connection)s?\b.*|"
    r"(?:[€$£]|EUR|USD|GBP).*\d.*|this company is.*|your profile matches.*)$",
    re.I,
)
LINK = re.compile(r"https?://[^\s<>\"')]*linkedin\.com/[^\s<>\"')]+", re.I)
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _lines(text: str) -> list[str]:
    lines = [re.sub(r"\s+", " ", line).strip(" \u200c\u00ad\u2007\u034f") for line in text.splitlines()]
    joined: list[str] = []
    for line in filter(None, lines):
        # "Company", "·", "Location" can arrive as three pieces.
        if joined and (line.startswith("·") or joined[-1].endswith("·")):
            joined[-1] = f"{joined[-1]} {line}"
        else:
            joined.append(line)
    return [line for line in joined if not NOISE.match(line)]


def _details(lines: list[str]) -> tuple[str, str, str]:
    """Title, company, location from the text of one job card."""
    title = lines[0] if lines else ""
    rest = [line for line in lines[1:] if line != title]
    for line in rest[:2]:
        if " · " in line:
            company, location = line.split(" · ", 1)
            return title, company.strip(), location.split(" · ")[0].strip()
    return title, rest[0] if rest else "", rest[1] if len(rest) > 1 and len(rest[1]) < 80 else ""


def _card(anchor: Tag, job_id: str) -> Tag:
    """The largest element around the link that mentions no other job."""
    card = anchor
    for parent in anchor.parents:
        if parent.name in ("body", "html", "[document]"):
            break
        links = (linkedin_job_id(a["href"]) for a in parent.find_all("a", href=True))
        if any(link and link != job_id for link in links):
            break
        card = parent
    return card


def parse_alert(html: str, text: str = "") -> list[Job]:
    """Extract jobs from the HTML body, or from the plain text body if there is no HTML."""
    found: dict[str, tuple[str, str, str]] = {}
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    anchors: dict[str, list[Tag]] = {}
    for anchor in soup.find_all("a", href=True):
        if job_id := linkedin_job_id(anchor["href"]):
            anchors.setdefault(job_id, []).append(anchor)
    for job_id, links in anchors.items():
        labels = [lines for a in links if (lines := _lines(a.get_text("\n")))]
        if not labels:
            continue  # e.g. only a logo
        lines = _lines(_card(links[0], job_id).get_text("\n"))
        title = labels[0][0]
        if title in lines:
            lines = lines[lines.index(title) :]  # drop a greeting above a single-job email
        found[job_id] = _details(lines)
    if not anchors:
        block: list[str] = []  # text lines since the last blank line
        previous: list[str] = []  # the block before that
        for raw in text.splitlines():
            match = LINK.search(raw)
            job_id = linkedin_job_id(match[0]) if match else None
            if job_id:
                found.setdefault(job_id, _details(_lines("\n".join(block or previous))))
                block, previous = [], []
            elif raw.strip(" -=_*\t"):
                block.append(raw)
            elif block:
                block, previous = [], block
    jobs = []
    for job_id, (title, company, location) in found.items():
        jobs.append(Job(
            source="linkedin_email", url=canonical_url(f"https://www.linkedin.com/jobs/view/{job_id}"),
            title=title, company=company, location=location, remote=detect_remote(location, title),
            description=" | ".join(p for p in (title, company, location) if p),
        ))  # fmt: skip
    return jobs


def parse_message(raw: bytes, senders: list[str] | None, subjects: list[str]) -> list[Job]:
    """senders=None accepts any sender, for emails you saved or forwarded yourself."""
    message: EmailMessage = email.message_from_bytes(raw, policy=policy.default)
    sender = parseaddr(str(message.get("From", "")))[1].lower()
    subject = str(message.get("Subject", ""))
    if senders is not None and sender not in {s.lower() for s in senders}:
        return []
    if subjects and not any(s.lower() in subject.lower() for s in subjects):
        return []
    bodies = {}
    for kind in ("html", "plain"):
        part = message.get_body(preferencelist=(kind,))
        bodies[kind] = part.get_content() if part else ""
    jobs = parse_alert(bodies["html"], bodies["plain"])
    if not jobs and senders is None:  # forwarded as an attachment
        for part in message.walk():
            if part.get_content_type() == "message/rfc822":
                jobs += parse_message(part.get_payload(0).as_bytes(), None, subjects)
        return jobs
    try:
        posted = parsedate_to_datetime(str(message["Date"])).isoformat()
    except (TypeError, ValueError):
        posted = None
    snippet = re.sub(r"\s+", " ", bodies["plain"] or BeautifulSoup(bodies["html"], "html.parser").get_text(" "))
    for job in jobs:
        job.posted_at = posted
        job.raw = {"subject": subject, "from": sender, "date": posted, "snippet": snippet.strip()[:1000]}
    return jobs


class ImapSource:
    name = "linkedin_email"

    def __init__(self, settings: Settings, db: Database, connect=imaplib.IMAP4_SSL):
        self.settings, self.config, self.db, self.connect = settings, settings.config.imap, db, connect
        self.done: list[str] = []

    def fetch(self) -> list[Job]:
        day = datetime.now(UTC) - timedelta(days=self.config.lookback_days)
        since = f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"
        jobs: list[Job] = []
        client = self.connect(self.config.host, self.config.port, timeout=30)
        try:
            client.login(self.settings.env("IMAP_USER"), self.settings.env("IMAP_PASSWORD").replace(" ", ""))
            status, _ = client.select(f'"{self.config.folder}"', readonly=True)
            if status != "OK":
                raise RuntimeError(f"Mail folder {self.config.folder!r} not found")
            validity = (client.response("UIDVALIDITY")[1] or [b"0"])[0] or b"0"
            uids: list[bytes] = []
            for sender in self.config.senders:
                _, data = client.uid("SEARCH", "SINCE", since, "FROM", f'"{sender}"')
                uids += (data[0] or b"").split()
            for uid in dict.fromkeys(uids):
                key = f"{self.config.folder}:{validity.decode()}:{uid.decode()}"
                if self.db.email_seen(key):
                    continue
                _, data = client.uid("FETCH", uid.decode(), "(BODY.PEEK[])")
                raw = next((part[1] for part in data if isinstance(part, tuple)), None)
                if raw is None:
                    continue
                try:
                    found = parse_message(raw, self.config.senders, self.config.subject_contains)
                except Exception:
                    log.exception("Could not read alert email %s", key)
                    found = []
                if not found:
                    log.info("No jobs in alert email %s", key)
                jobs += found
                self.done.append(key)
        finally:
            try:
                client.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
        return jobs

    def commit(self) -> None:
        self.db.mark_emails(self.done)
        self.done = []
