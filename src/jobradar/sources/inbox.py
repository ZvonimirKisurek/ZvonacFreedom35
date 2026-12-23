"""Watched folder: drop .url, .txt, .md or saved .eml alert emails into inbox/."""

import logging
import re
from pathlib import Path

from ..models import Job
from ..rules import detect_remote
from .imap_alerts import parse_message

log = logging.getLogger(__name__)
URL = re.compile(r"https?://[^\s<>()\"'\]]+")
FIELD = re.compile(r"^(title|company|location):\s*(.+)$", re.I)


def parse_file(path: Path) -> list[Job]:
    """Several links give several jobs. One link plus text gives one job with that description."""
    if path.suffix.lower() == ".eml":
        return parse_message(path.read_bytes(), None, [])
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".url":
        match = re.search(r"^URL=(\S+)", text, re.M | re.I)
        return [Job(source="manual", url=match[1])] if match else []
    fields, urls, body = {}, [], []
    for line in text.splitlines():
        bare = line.strip().lstrip("-*").strip()
        if field := FIELD.match(bare):
            fields.setdefault(field[1].lower(), field[2].strip())
        elif URL.fullmatch(bare) or (bare.startswith("[") and URL.search(bare) and len(bare.split("](")) == 2):
            urls.append(URL.search(bare)[0].rstrip(".,"))
        else:
            body.append(line)
    description = "\n".join(body).strip()
    if not urls and (match := URL.search(description)):
        urls = [match[0].rstrip(".,")]
    if len(urls) != 1:
        return [Job(source="manual", url=url) for url in dict.fromkeys(urls)]
    remote = detect_remote(fields.get("location", ""), fields.get("title", ""), description)
    return [Job(source="manual", url=urls[0], description=description, remote=remote, **fields)]


class InboxSource:
    name = "inbox"

    def __init__(self, folder: Path):
        self.folder = folder
        self.done: list[Path] = []

    def fetch(self) -> list[Job]:
        jobs = []
        files = sorted(self.folder.glob("*")) if self.folder.is_dir() else []
        for path in files:
            if not path.is_file() or path.suffix.lower() not in {".url", ".txt", ".md", ".eml"}:
                continue
            found = parse_file(path)
            if found:
                jobs += found
                self.done.append(path)
            else:
                log.warning("No link found in inbox/%s", path.name)
        return jobs

    def commit(self) -> None:
        target = self.folder / "processed"
        for path in self.done:
            target.mkdir(exist_ok=True)
            destination, n = target / path.name, 1
            while destination.exists():
                destination, n = target / f"{path.stem}-{n}{path.suffix}", n + 1
            path.rename(destination)
        self.done = []
