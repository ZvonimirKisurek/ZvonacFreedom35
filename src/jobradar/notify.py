"""Telegram first, email over SMTP as the fallback."""

import html
import json
import logging
import smtplib
import sqlite3
import time
from email.message import EmailMessage

import httpx

from .config import Settings

log = logging.getLogger(__name__)
TELEGRAM_LIMIT = 4000
LABELS = {"strong_yes": "Strong yes", "yes": "Yes", "maybe": "Maybe", "no": "No"}


class NotifyError(Exception):
    pass


def _reason(job: sqlite3.Row) -> list[str]:
    return json.loads(job["highlights_json"] or "[]")[:2]


def chance_text(chance: int | None) -> str:
    return "not estimated" if chance is None else f"about {chance}%"


def short_location(location: str | None) -> str:
    """Some boards list 25 countries."""
    places = [p.strip() for p in (location or "location not stated").split(";")]
    return "; ".join(places[:3]) + (f" +{len(places) - 3}" if len(places) > 3 else "")


def alert_text(job: sqlite3.Row) -> str:
    e = html.escape
    lines = [
        f"<b>{e(job['title'] or 'Untitled job')}</b>",
        f"{e(job['company'] or 'Unknown company')} · {e(short_location(job['location']))} ({job['remote']})",
        f"Score {job['score']} · {LABELS[job['verdict']]} · Interview chance {chance_text(job['interview_chance'])}",
        *(f"• {e(line)}" for line in _reason(job)),
        e(job["url"]),
        f"<code>jobradar show {job['id'][:8]}</code>",
    ]
    return "\n".join(lines)


def digest_text(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "job-radar digest: nothing new above your digest score."
    # One line per role, also when a company lists it once per country. Rows come best first.
    twins: dict[tuple, list[sqlite3.Row]] = {}
    for row in rows:
        key = (row["company"], row["title"].lower()) if row["company"] and row["title"] else (row["id"],)
        twins.setdefault(key, []).append(row)
    jobs = [group[0] for group in twins.values()]
    more = {group[0]["id"]: len(group) - 1 for group in twins.values()}
    e = html.escape
    blocks = [f"<b>job-radar digest</b>: {len(jobs)} job{'s' if len(jobs) != 1 else ''}"]
    for verdict, label in LABELS.items():
        group = [job for job in jobs if job["verdict"] == verdict]
        if not group:
            continue
        blocks.append(f"<b>{label}</b>")
        for job in group:
            reason = _reason(job)
            extra = f" (+{more[job['id']]} more locations)" if more[job["id"]] else ""
            blocks.append("\n".join(filter(None, [
                f"{job['score']} · {e(job['title'] or 'Untitled job')} · {e(job['company'] or '?')} · {e(short_location(job['location']))}{extra}",
                f"Interview chance {chance_text(job['interview_chance'])}",
                e(reason[0]) if reason else "",
                f"{e(job['url'])} [{job['id'][:8]}]",
            ])))  # fmt: skip
    return "\n\n".join(blocks)


def plain(text: str) -> str:
    for tag in ("b", "code"):
        text = text.replace(f"<{tag}>", "").replace(f"</{tag}>", "")
    return html.unescape(text)


def chunks(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split between blocks, so no HTML tag or link is ever cut."""
    parts, current = [], ""
    for block in text.split("\n\n"):
        block = block[:limit]
        if current and len(current) + len(block) + 2 > limit:
            parts.append(current)
            current = block
        else:
            current = f"{current}\n\n{block}" if current else block
    return [*parts, current]


class Notifier:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None, sleep=time.sleep):
        self.settings, self.sleep = settings, sleep
        self.client = httpx.Client(timeout=30, transport=transport)

    @property
    def has_telegram(self) -> bool:
        s = self.settings
        return s.config.telegram.enabled and bool(s.env("TELEGRAM_BOT_TOKEN") and s.env("TELEGRAM_CHAT_ID"))

    @property
    def has_email(self) -> bool:
        return bool(self.settings.env("SMTP_HOST") and self.settings.env("SMTP_TO"))

    @property
    def ready(self) -> bool:
        return self.has_telegram or self.has_email

    def telegram(self, method: str, payload: dict | None = None) -> dict:
        url = f"https://api.telegram.org/bot{self.settings.env('TELEGRAM_BOT_TOKEN')}/{method}"
        problem = ""
        for attempt in range(4):
            try:
                response = self.client.post(url, json=payload or {})
                data = response.json()
            except (httpx.TransportError, ValueError) as exc:
                problem = type(exc).__name__  # the message could contain the URL, which holds the token
                self.sleep(2**attempt)
                continue
            if data.get("ok"):
                return data
            problem = f"HTTP {response.status_code}: {data.get('description', '')}"
            if response.status_code != 429 and response.status_code < 500:
                break
            self.sleep(min((data.get("parameters") or {}).get("retry_after", 2**attempt), 60))
        raise NotifyError(f"Telegram {method} failed, {problem}")

    def _telegram_send(self, text: str) -> None:
        for part in chunks(text):
            self.telegram("sendMessage", {
                "chat_id": self.settings.env("TELEGRAM_CHAT_ID"), "text": part, "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            })  # fmt: skip

    def _email_send(self, subject: str, text: str) -> None:
        env = self.settings.env
        message = EmailMessage()
        message["Subject"] = " ".join(subject.split())
        message["From"] = env("SMTP_USER") or env("SMTP_TO")
        message["To"] = env("SMTP_TO")
        message.set_content(plain(text))
        port = int(env("SMTP_PORT", "587"))
        try:
            if port == 465:
                server = smtplib.SMTP_SSL(env("SMTP_HOST"), port, timeout=30)
            else:
                server = smtplib.SMTP(env("SMTP_HOST"), port, timeout=30)
            with server:
                if port != 465:
                    server.starttls()
                if env("SMTP_USER"):
                    server.login(env("SMTP_USER"), env("SMTP_PASSWORD"))
                server.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            raise NotifyError(f"Email failed, {type(exc).__name__}") from exc

    def send(self, subject: str, text: str) -> str:
        """Returns the channel used. Raises NotifyError when nothing got through."""
        if self.has_telegram:
            try:
                self._telegram_send(text)
                return "telegram"
            except NotifyError as exc:
                if not self.has_email:
                    raise
                log.warning("%s. Trying email.", exc)
        if self.has_email:
            self._email_send(subject, text)
            return "email"
        raise NotifyError("No notification channel is set up in .env")
