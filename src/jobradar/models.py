"""Normalized job model, URL canonicalization and dedupe keys."""

import hashlib
import re
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

Remote = Literal["remote", "hybrid", "onsite", "unknown"]
Verdict = Literal["strong_yes", "yes", "maybe", "no"]
STATUSES = ("new", "shortlisted", "skipped", "applied")

TRACKING = re.compile(
    r"^(utm_.*|trk.*|ref|refid|ref_id|referrer|source|src|gh_src|lever-source.*|lever-origin|lipi|midtoken|"
    r"midsig|trackingid|ebp|otptoken|eid|gclid|fbclid|mc_cid|mc_eid|_hs.*|originalsubdomain|position|pagenum)$",
    re.I,
)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def is_linkedin(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def linkedin_job_id(url: str) -> str | None:
    if not is_linkedin(url):
        return None
    parts = urlsplit(url)
    if match := re.search(r"/jobs/view/(?:[^/?#]*?-)?(\d{6,})/?$", parts.path):
        return match[1]
    current = dict(parse_qsl(parts.query)).get("currentJobId", "")
    return current if current.isdigit() else None


def canonical_url(url: str) -> str:
    """One stable address per posting: no tracking, no fragment, no apply suffix."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    if job_id := linkedin_job_id(url):
        return f"https://www.linkedin.com/jobs/view/{job_id}"
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or "." not in host:
        raise ValueError(f"Not a web address: {url!r}")
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/")
    if host == "boards.greenhouse.io":
        host = "job-boards.greenhouse.io"
    elif host.endswith("lever.co"):
        path = path.removesuffix("/apply")
    elif host == "jobs.ashbyhq.com":
        path = path.removesuffix("/application")
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    query = sorted((k, v) for k, v in parse_qsl(parts.query) if not TRACKING.match(k))
    return urlunsplit(("https", host, path, urlencode(query), ""))


def normalize_title(title: str) -> str:
    title = re.sub(r"\((?:all genders?|gn|[mwfdxh](?:\s*[/|,]\s*[mwfdxh*])+)\)", " ", title.lower())
    title = re.sub(r"\bsr\b\.?", "senior", title)
    return " ".join(re.findall(r"[\w+#]+", title))


def fingerprint(company: str, title: str, location: str) -> str | None:
    """Second dedupe key, for the same job seen at two addresses. Needs company and title."""
    if not company.strip() or not title.strip():
        return None
    location = re.sub(r"\((remote|hybrid|on-?site)\)", " ", location.lower())
    parts = (normalize_title(company), normalize_title(title), normalize_title(location))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


class Job(BaseModel):
    source: str
    url: str
    company: str = ""
    title: str = ""
    location: str = ""
    remote: Remote = "unknown"
    description: str = ""
    posted_at: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)

    @property
    def canonical_url(self) -> str:
        return canonical_url(self.url)

    @property
    def id(self) -> str:
        return hashlib.sha256(f"{self.canonical_url}{self.company}{self.title}".encode()).hexdigest()

    @property
    def fingerprint(self) -> str | None:
        return fingerprint(self.company, self.title, self.location)


class Score(BaseModel):
    """The JSON the LLM must return. Unknown keys are ignored, everything else is checked."""

    overall_score: int = Field(ge=0, le=100)
    verdict: Verdict
    role_fit: int = Field(ge=0, le=100)
    domain_fit: int = Field(ge=0, le=100)
    tech_fit: int = Field(ge=0, le=100)
    seniority_fit: int = Field(ge=0, le=100)
    location_fit: int = Field(ge=0, le=100)
    language_fit: int = Field(ge=0, le=100)
    work_model_fit: int = Field(ge=0, le=100)
    interview_chance: int | None = Field(ge=0, le=100)  # None: not estimated
    interview_reason: str
    blockers: list[str]
    highlights: list[str]
    suggested_angle: str
    tailored_summary: list[str]
    apply_url: str = ""
