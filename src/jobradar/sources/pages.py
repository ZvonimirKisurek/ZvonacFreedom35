"""Fill in a job from its web page. LinkedIn and headless browsing need ENABLE_PUBLIC_SCRAPE=true."""

import json
import logging
import re

from bs4 import BeautifulSoup

from ..config import Settings
from ..db import FULL_JD
from ..http import USER_AGENT, Fetcher
from ..models import Job, is_linkedin
from ..rules import detect_remote
from .ats import fetch_by_url, html_to_text

log = logging.getLogger(__name__)


class PageNotAllowed(Exception):
    pass


def _job_posting(soup: BeautifulSoup) -> dict | None:
    """The schema.org JobPosting that most career pages embed for search engines."""
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.get_text())
        except ValueError:
            continue
        queue = data if isinstance(data, list) else [data]
        while queue:
            item = queue.pop(0)
            if not isinstance(item, dict):
                continue
            kind = item.get("@type")
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                return item
            graph = item.get("@graph")
            queue += graph if isinstance(graph, list) else []
    return None


def _places(posting: dict) -> str:
    names = []
    for key in ("jobLocation", "applicantLocationRequirements"):
        value = posting.get(key) or []
        for place in value if isinstance(value, list) else [value]:
            if not isinstance(place, dict):
                continue
            address = place.get("address") or place
            if isinstance(address, str):
                names.append(address)
                continue
            bits = [address.get("addressLocality"), address.get("addressCountry")] if "address" in place else [place.get("name")]
            bits = [b.get("name") if isinstance(b, dict) else b for b in bits]
            names.append(", ".join(b for b in bits if isinstance(b, str)))
    return "; ".join(dict.fromkeys(n for n in names if n))


def parse_page(markup: str, url: str, source: str) -> Job:
    soup = BeautifulSoup(markup, "html.parser")
    posting = _job_posting(soup)
    if posting:
        organization = posting.get("hiringOrganization") or {}
        company = organization.get("name") if isinstance(organization, dict) else organization
        title, location = str(posting.get("title") or "").strip(), _places(posting)
        description = html_to_text(str(posting.get("description") or ""))
        telecommute = "TELECOMMUTE" in str(posting.get("jobLocationType") or "")
        remote = "remote" if telecommute else detect_remote(location, title, description)
        return Job(source=source, url=url, company=str(company or ""), title=title, location=location,
                   remote=remote, description=description, posted_at=posting.get("datePosted"),
                   raw=posting | {"description": None})  # fmt: skip
    heading = soup.find("meta", property="og:title")
    title = (heading.get("content") if heading else None) or (soup.title.get_text() if soup.title else "")
    for tag in soup(["nav", "header", "footer", "form", "noscript"]):
        tag.decompose()
    description = html_to_text(str(soup.find("main") or soup.body or soup))
    title = re.sub(r"\s+", " ", title).strip()
    return Job(source=source, url=url, title=title, remote=detect_remote("", title, description), description=description)


def render(url: str) -> str:
    """Headless page load with a fresh, signed-out browser."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise PageNotAllowed("Run: pip install 'job-radar[browser]' && playwright install chromium") from exc
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(user_agent=USER_AGENT)
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(1500)
            return page.content()
        finally:
            browser.close()


def fetch_job(url: str, settings: Settings, fetcher: Fetcher, source: str = "manual") -> Job:
    """ATS API first, then a plain page request, then a headless browser if that is switched on."""
    job = fetch_by_url(url, fetcher, settings.config.companies)
    if job:
        return job.model_copy(update={"source": source})
    scrape = settings.flag("ENABLE_PUBLIC_SCRAPE")
    if is_linkedin(url) and not scrape:
        raise PageNotAllowed("LinkedIn pages are not fetched (ENABLE_PUBLIC_SCRAPE is off)")
    job = parse_page(fetcher.get_page(url), url, source)  # get_page checks robots.txt and the rate limit
    if len(job.description) < FULL_JD and scrape:
        key = f"rendered:{url}"
        markup = fetcher.cached(key, settings.config.http.page_cache_hours * 3600)
        if markup is None:
            fetcher._throttle(url)
            markup = render(url)
            fetcher.store(key, markup)
        job = parse_page(markup, url, source)
    return job
