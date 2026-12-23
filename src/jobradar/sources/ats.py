"""Greenhouse, Lever and Ashby public job board APIs. No login."""

import html
import re
from datetime import UTC, datetime
from urllib.parse import parse_qsl, quote, urlsplit

from bs4 import BeautifulSoup

from ..config import Company
from ..http import Fetcher
from ..models import Job, Remote
from ..rules import detect_remote

WORKPLACE: dict[str, Remote] = {
    "remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite",
}  # fmt: skip


def html_to_text(markup: str) -> str:
    soup = BeautifulSoup(markup or "", "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    for tag in soup.find_all(["p", "li", "br", "div", "h1", "h2", "h3", "h4", "tr"]):
        tag.append("\n")
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in soup.get_text().splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def slim(item: dict, *drop: str) -> dict:
    """Raw record without the long text that is already in `description`."""
    return {k: v for k, v in item.items() if k not in drop}


def from_greenhouse(item: dict, company: str) -> Job:
    location = (item.get("location") or {}).get("name") or ""
    description = html_to_text(html.unescape(item.get("content") or ""))
    return Job(
        source="greenhouse", url=item["absolute_url"], company=company, title=item["title"].strip(),
        location=location, remote=detect_remote(location, item["title"], description), description=description,
        posted_at=item.get("first_published") or item.get("updated_at"),
        raw=slim(item, "content", "questions", "location_questions", "ai_disclaimer"),
    )  # fmt: skip


def from_lever(item: dict, company: str) -> Job:
    categories = item.get("categories") or {}
    places = categories.get("allLocations") or [categories.get("location") or ""]
    location = "; ".join(p for p in places if p)
    parts = [item.get("descriptionPlain") or html_to_text(item.get("description") or "")]
    parts += [f"{s.get('text', '')}\n{html_to_text(s.get('content', ''))}" for s in item.get("lists") or []]
    parts.append(item.get("additionalPlain") or "")
    pay = item.get("salaryRange") or {}
    if pay.get("min") and pay.get("max"):
        period = "per month" if "month" in str(pay.get("interval")) else "per year"
        if "hour" not in str(pay.get("interval")):
            parts.append(f"Salary: {pay.get('currency', '')} {pay['min']} - {pay['max']} {period}")
    description = "\n\n".join(p.strip() for p in parts if p.strip())
    created = item.get("createdAt")
    return Job(
        source="lever", url=item["hostedUrl"], company=company, title=item["text"].strip(), location=location,
        remote=WORKPLACE.get(str(item.get("workplaceType")).lower())
        or detect_remote(location, item["text"], description),
        description=description,
        posted_at=datetime.fromtimestamp(created / 1000, UTC).isoformat() if created else None,
        raw=slim(item, "description", "descriptionPlain", "descriptionBody", "descriptionBodyPlain", "lists",
                 "additional", "additionalPlain", "opening", "openingPlain"),
    )  # fmt: skip


def from_ashby(item: dict, company: str) -> Job:
    places = [item.get("location") or ""] + [p.get("location") or "" for p in item.get("secondaryLocations") or []]
    location = "; ".join(p for p in places if p)
    description = item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml") or "")
    pay = (item.get("compensation") or {}).get("scrapeableCompensationSalarySummary")
    if pay:
        description += f"\n\nSalary: {pay}"
    # isRemote is also true for hybrid jobs, so workplaceType decides.
    workplace = WORKPLACE.get(str(item.get("workplaceType")).lower())
    return Job(
        source="ashby", url=item["jobUrl"], company=company, title=item["title"].strip(), location=location,
        remote=workplace or detect_remote(location, item["title"], description), description=description,
        posted_at=item.get("publishedAt"), raw=slim(item, "descriptionHtml", "descriptionPlain"),
    )  # fmt: skip


def fetch_board(ats: str, slug: str, company: str, fetcher: Fetcher) -> list[Job]:
    slug = quote(slug, safe="")
    if ats == "greenhouse":
        data = fetcher.get_api(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
        return [from_greenhouse(item, company) for item in data["jobs"]]
    if ats in ("lever", "lever-eu"):
        host = "api.eu.lever.co" if ats == "lever-eu" else "api.lever.co"
        data = fetcher.get_api(f"https://{host}/v0/postings/{slug}?mode=json")
        return [from_lever(item, company) for item in data]
    if ats == "ashby":
        data = fetcher.get_api(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
        return [from_ashby(item, company) for item in data["jobs"] if item.get("isListed", True)]
    raise ValueError(f"Unknown ATS {ats!r}")


class AtsSource:
    def __init__(self, company: Company, fetcher: Fetcher):
        self.company, self.fetcher = company, fetcher
        self.name = f"{company.ats}:{company.slug}"

    def fetch(self) -> list[Job]:
        return fetch_board(self.company.ats, self.company.slug or "", self.company.name, self.fetcher)

    def commit(self) -> None:
        pass


def fetch_by_url(url: str, fetcher: Fetcher, companies: list[Company]) -> Job | None:
    """Look up a pasted Greenhouse, Lever or Ashby address through the API. None for other sites."""
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), [p for p in parts.path.split("/") if p]
    names = {(c.slug or "").lower(): c.name for c in companies}

    def company(slug: str) -> str:
        return names.get(slug.lower()) or slug.replace("-", " ").title()

    if host.endswith("greenhouse.io") and len(path) >= 3 and path[1] == "jobs":
        api = f"https://boards-api.greenhouse.io/v1/boards/{quote(path[0])}/jobs/{quote(path[2])}"
        item = fetcher.get_api(api)
        return from_greenhouse(item, names.get(path[0].lower()) or item.get("company_name") or company(path[0]))
    if host in ("jobs.lever.co", "jobs.eu.lever.co") and len(path) >= 2:
        api_host = host.replace("jobs.", "api.", 1)
        item = fetcher.get_api(f"https://{api_host}/v0/postings/{quote(path[0])}/{quote(path[1])}?mode=json")
        return from_lever(item, company(path[0]))
    if host == "jobs.ashbyhq.com" and len(path) >= 2:
        for job in fetch_board("ashby", path[0], company(path[0]), fetcher):
            if path[1] in job.url:
                return job
        raise LookupError("This job is no longer on the Ashby board")
    # Company career pages that embed Greenhouse keep the job id in ?gh_jid=
    job_id = dict(parse_qsl(parts.query)).get("gh_jid")
    if job_id:
        domain = host.removeprefix("www.").split(".")[0]
        for known in companies:
            if known.ats == "greenhouse" and known.slug and domain in (known.slug.lower(), known.name.lower()):
                api = f"https://boards-api.greenhouse.io/v1/boards/{quote(known.slug)}/jobs/{quote(job_id)}"
                return from_greenhouse(fetcher.get_api(api), known.name)
    return None
