"""Outbound GETs: per-host rate limit, backoff on 429/403/5xx, disk cache, robots.txt."""

import hashlib
import json
import logging
import random
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import RetryCallState, Retrying, retry_if_exception, stop_after_attempt

from .config import Http

log = logging.getLogger(__name__)
USER_AGENT = "job-radar/0.1 (personal job alerts)"
RETRY_STATUS = {403, 429, 500, 502, 503, 504}
MAX_BYTES = 30_000_000


class RobotsDisallowed(Exception):
    pass


def should_retry(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRY_STATUS
    return isinstance(exc, httpx.TransportError)


def backoff(state: RetryCallState) -> float:
    """Exponential with jitter, or Retry-After when the server sends one (at most 2 minutes)."""
    exc = state.outcome.exception() if state.outcome else None
    if isinstance(exc, httpx.HTTPStatusError):
        after = exc.response.headers.get("retry-after", "")
        if after.isdigit():
            return min(int(after), 120)
    return min(2**state.attempt_number + random.random(), 60)


class Fetcher:
    def __init__(self, config: Http, cache_dir: Path, transport: httpx.BaseTransport | None = None,
                 sleep=time.sleep):  # fmt: skip
        self.config = config
        self.cache_dir = cache_dir
        self.sleep = sleep
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True, transport=transport
        )
        self._next_slot: dict[str, float] = {}
        self._lock = threading.Lock()

    def _throttle(self, url: str) -> None:
        host = urlsplit(url).netloc
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(host, 0))
            self._next_slot[host] = slot + self.config.min_interval_seconds
        if slot > now:
            self.sleep(slot - now)

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()}.json"

    def cached(self, url: str, max_age: float) -> str | None:
        path = self._cache_path(url)
        try:
            if time.time() - path.stat().st_mtime < max_age:
                return json.loads(path.read_text(encoding="utf-8"))["body"]
        except (OSError, ValueError, KeyError):
            pass
        return None

    def store(self, url: str, body: str) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._cache_path(url).write_text(json.dumps({"url": url, "body": body}), encoding="utf-8")

    def prune(self) -> None:
        """Delete cache files that are past the longest cache time."""
        limit = time.time() - max(self.config.page_cache_hours * 3600, self.config.api_cache_minutes * 60)
        for path in self.cache_dir.glob("*.json"):
            if path.stat().st_mtime < limit:
                path.unlink(missing_ok=True)

    def _request(self, url: str) -> str:
        self._throttle(url)
        with self.client.stream("GET", url) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ValueError(f"Response from {urlsplit(url).netloc} is too large")
            return body.decode(response.encoding or "utf-8", errors="replace")

    def get(self, url: str, max_age: float) -> str:
        if (body := self.cached(url, max_age)) is not None:
            return body
        retrying = Retrying(
            retry=retry_if_exception(should_retry), wait=backoff, sleep=self.sleep, reraise=True,
            stop=stop_after_attempt(self.config.max_attempts),
        )  # fmt: skip
        body = retrying(self._request, url)
        self.store(url, body)
        return body

    def get_api(self, url: str):
        return json.loads(self.get(url, self.config.api_cache_minutes * 60))

    def check_robots(self, url: str) -> None:
        if not self.config.respect_robots:
            return
        parts = urlsplit(url)
        parser = RobotFileParser()
        try:
            text = self.get(f"{parts.scheme}://{parts.netloc}/robots.txt", 24 * 3600)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):
                return  # no rules published
            raise RobotsDisallowed(f"{parts.netloc} did not serve robots.txt") from exc
        parser.parse(text.splitlines())
        if not parser.can_fetch(USER_AGENT, url):
            raise RobotsDisallowed(f"robots.txt of {parts.netloc} does not allow this page")

    def get_page(self, url: str) -> str:
        self.check_robots(url)
        return self.get(url, self.config.page_cache_hours * 3600)
