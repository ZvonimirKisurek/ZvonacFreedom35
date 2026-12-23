"""Pluggable job sources. To add one, implement Source and return it from build_sources()."""

from collections.abc import Iterable
from typing import Protocol

from ..config import Settings
from ..db import Database
from ..http import Fetcher
from ..models import Job


class Source(Protocol):
    name: str

    def fetch(self) -> Iterable[Job]:
        """Return normalized jobs. May raise; the pipeline records the error and goes on."""

    def commit(self) -> None:
        """Called once the jobs are stored, e.g. to mark emails as read by job-radar."""


def build_sources(settings: Settings, db: Database, fetcher: Fetcher) -> list[Source]:
    from .ats import AtsSource
    from .imap_alerts import ImapSource
    from .inbox import InboxSource

    sources: list[Source] = [InboxSource(settings.home / "inbox")]
    if settings.config.imap.enabled and settings.env("IMAP_USER") and settings.env("IMAP_PASSWORD"):
        sources.append(ImapSource(settings, db))
    sources += [AtsSource(c, fetcher) for c in settings.config.companies if c.ats != "unknown" and c.slug]
    return sources
