import json
from email.message import EmailMessage
from pathlib import Path

import httpx
import pytest

from jobradar.http import Fetcher, RobotsDisallowed
from jobradar.sources.ats import fetch_board, fetch_by_url
from jobradar.sources.imap_alerts import ImapSource, parse_alert, parse_message
from jobradar.sources.inbox import InboxSource
from jobradar.sources.pages import PageNotAllowed, fetch_job, parse_page
from tests.conftest import JD

HTML = (Path(__file__).parent / "fixtures" / "linkedin_alert.html").read_text(encoding="utf-8")
SENDER = "jobalerts-noreply@linkedin.com"


def alert(sender=SENDER) -> bytes:
    message = EmailMessage()
    message["From"], message["Subject"] = f"LinkedIn Job Alerts <{sender}>", "3 new jobs"
    message["Date"] = "Tue, 22 Dec 2026 08:00:00 +0000"
    message.set_content("Your job alert")
    message.add_alternative(HTML, subtype="html")
    return message.as_bytes()


def test_email_html():
    jobs = {j.url.rsplit("/", 1)[1]: j for j in parse_alert(HTML)}
    got = {k: (j.title, j.company, j.location, j.remote) for k, j in jobs.items()}
    assert got == {
        "4012345678": ("Senior Technical Program Manager", "Acme Pay", "Berlin, Germany (Hybrid)", "hybrid"),
        "4099999999": ("AI Program Manager", "Nordic AI AB", "European Union (Remote)", "remote"),
        "4055555555": ("Implementation Manager", "Foo & Co", "Zagreb, Croatia", "unknown"),
    }


def test_email_plain_text():
    text = (
        "Your job alert\n\nTechnical Product Owner\nAcme\nMadrid, Spain\n"
        "View job: https://www.linkedin.com/comm/jobs/view/4000000001/?trk=x\n\n---------------------\n\n"
        "Delivery Lead\nBeta\nRemote\n\nView job: https://www.linkedin.com/comm/jobs/view/4000000002/?trk=x\n"
    )
    jobs = parse_alert("", text)
    assert [(j.title, j.company) for j in jobs] == [("Technical Product Owner", "Acme"), ("Delivery Lead", "Beta")]


def test_email_sender_filter_and_snippet():
    jobs = parse_message(alert(), [SENDER], [])
    assert len(jobs) == 3 and jobs[0].raw["snippet"] and jobs[0].posted_at.startswith("2026-12-22")
    assert parse_message(alert("jobalerts-noreply@linkedin.com.evil.example"), [SENDER], []) == []
    assert parse_message(alert(), [SENDER], ["other subject"]) == []


def test_imap_is_read_only_and_reads_each_mail_once(settings, db):
    log = []

    class FakeImap:
        def __init__(self, *a, **k): ...
        def login(self, *a): ...
        def logout(self): ...
        def response(self, code): return code, [b"7"]

        def select(self, folder, readonly=False):
            assert readonly
            return "OK", [b"1"]

        def uid(self, command, *args):
            log.append((command, args))
            return "OK", [b"5"] if command == "SEARCH" else [(b"5 (BODY[] {1}", alert()), b")"]

    source = ImapSource(settings, db, FakeImap)
    assert len(source.fetch()) == 3
    assert len(source.fetch()) == 3  # not committed yet, so a crash loses nothing
    source.commit()
    assert source.fetch() == []
    assert all("PEEK" in args[1] for command, args in log if command == "FETCH")


def test_saved_and_forwarded_alert_emails(tmp_path):
    forwarded = EmailMessage()
    forwarded["From"], forwarded["Subject"] = "me@example.com", "Fwd: 3 new jobs"
    forwarded.set_content("see attached")
    import email
    from email import policy

    forwarded.add_attachment(email.message_from_bytes(alert(), policy=policy.default))
    (tmp_path / "a.eml").write_bytes(alert("me@example.com"))
    (tmp_path / "b.eml").write_bytes(forwarded.as_bytes())
    jobs = InboxSource(tmp_path).fetch()
    assert len(jobs) == 6 and len({j.url for j in jobs}) == 3


def test_inbox(tmp_path):
    (tmp_path / "a.url").write_text("[InternetShortcut]\nURL=https://acme.com/jobs/1\n")
    (tmp_path / "b.txt").write_text("https://acme.com/jobs/2\nhttps://acme.com/jobs/3\n")
    (tmp_path / "c.md").write_text(f"title: TPM\ncompany: Acme\n\nhttps://www.linkedin.com/jobs/view/4012345678\n\n{JD}\n")
    (tmp_path / "d.pdf").write_text("ignored")
    source = InboxSource(tmp_path)
    jobs = source.fetch()
    assert [j.url[-1] for j in jobs] == ["1", "2", "3", "8"]
    assert jobs[3].title == "TPM" and jobs[3].description == JD
    source.commit()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["d.pdf", "processed"]


BOARDS = {
    "boards-api.greenhouse.io": {"jobs": [{
        "id": 5, "title": "Program Manager", "absolute_url": "https://boards.greenhouse.io/acme/jobs/5",
        "location": {"name": "Remote - Germany"}, "updated_at": "2026-12-01T00:00:00Z",
        "content": "&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;SQL&lt;/li&gt;&lt;/ul&gt;",
    }]},
    "api.lever.co": [{
        "id": "u", "text": "Delivery Lead", "hostedUrl": "https://jobs.lever.co/acme/u", "createdAt": 1764547200000,
        "categories": {"location": "Madrid", "allLocations": ["Madrid", "Berlin"]}, "workplaceType": "hybrid",
        "descriptionPlain": "Intro", "lists": [{"text": "You", "content": "<li>Lead</li>"}],
        "salaryRange": {"min": 70000, "max": 90000, "currency": "EUR", "interval": "per-year-salary"},
    }],
    "api.ashbyhq.com": {"jobs": [
        {"title": "TPM", "jobUrl": "https://jobs.ashbyhq.com/acme/x", "location": "Amsterdam", "isRemote": True,
         "workplaceType": "Hybrid", "descriptionPlain": "Text", "isListed": True, "publishedAt": "2026-12-01"},
        {"title": "Hidden", "jobUrl": "https://jobs.ashbyhq.com/acme/y", "isListed": False},
    ]},
}  # fmt: skip


@pytest.fixture
def boards(settings, tmp_path):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=BOARDS[r.url.host]))
    return Fetcher(settings.config.http, tmp_path / "cache", transport)


def test_ats_adapters(boards):
    [green] = fetch_board("greenhouse", "acme", "Acme", boards)
    assert "Hello & welcome" in green.description and "<" not in green.description and green.remote == "remote"
    [lever] = fetch_board("lever", "acme", "Acme", boards)
    assert (lever.location, lever.remote) == ("Madrid; Berlin", "hybrid") and "90000 per year" in lever.description
    [ashby] = fetch_board("ashby", "acme", "Acme", boards)
    assert ashby.remote == "hybrid"


def test_pasted_ashby_link_uses_the_api(boards):
    assert fetch_by_url("https://jobs.ashbyhq.com/acme/x", boards, []).title == "TPM"
    assert fetch_by_url("https://example.com/jobs/1", boards, []) is None


def test_backoff_cache_and_retry_after(settings, tmp_path):
    answers = [httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(403), httpx.Response(200, text="ok")]
    waits, calls = [], []

    def handler(request):
        calls.append(request.url)
        return answers.pop(0)

    fetcher = Fetcher(settings.config.http, tmp_path, httpx.MockTransport(handler), sleep=waits.append)
    assert fetcher.get("https://x.example/a", 60) == "ok"
    assert waits[0] == 7 and waits[1] >= 2
    assert fetcher.get("https://x.example/a", 60) == "ok" and len(calls) == 3


def test_not_found_is_not_retried(settings, tmp_path):
    calls = []
    fetcher = Fetcher(settings.config.http, tmp_path, httpx.MockTransport(lambda r: calls.append(1) or httpx.Response(404)))
    with pytest.raises(httpx.HTTPStatusError):
        fetcher.get("https://x.example/a", 60)
    assert len(calls) == 1


def test_rate_limit_per_host(settings, tmp_path):
    settings.config.http.min_interval_seconds = 5
    waits = []
    fetcher = Fetcher(settings.config.http, tmp_path, httpx.MockTransport(lambda r: httpx.Response(200)), sleep=waits.append)
    fetcher.get("https://x.example/a", 0)
    fetcher.get("https://y.example/a", 0)
    assert waits == []
    fetcher.get("https://x.example/b", 0)
    assert 4 < waits[0] <= 5


def test_robots_and_linkedin_are_respected(settings, tmp_path):
    def handler(request):
        assert request.url.path == "/robots.txt", "the page itself must not be requested"
        return httpx.Response(200, text="User-agent: *\nDisallow: /")

    fetcher = Fetcher(settings.config.http, tmp_path, httpx.MockTransport(handler))
    with pytest.raises(RobotsDisallowed):
        fetch_job("https://x.example/job", settings, fetcher)
    with pytest.raises(PageNotAllowed):
        fetch_job("https://www.linkedin.com/jobs/view/4012345678", settings, fetcher)


def test_page_with_job_posting_data():
    posting = {"@graph": [{"@type": "JobPosting", "title": "TPM", "description": f"<p>{JD}</p>",
                           "hiringOrganization": {"name": "Acme"}, "jobLocationType": "TELECOMMUTE",
                           "applicantLocationRequirements": {"@type": "Country", "name": "Croatia"}}]}  # fmt: skip
    page = f'<html><script type="application/ld+json">{json.dumps(posting)}</script></html>'
    job = parse_page(page, "https://acme.com/1", "manual")
    assert (job.title, job.company, job.location, job.remote, job.description) == ("TPM", "Acme", "Croatia", "remote", JD)
