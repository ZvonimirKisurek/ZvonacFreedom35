import pytest

from jobradar.db import Database
from jobradar.models import canonical_url, fingerprint
from tests.conftest import JD


@pytest.mark.parametrize("url, expected", [
    ("https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=a&trk=b", "https://www.linkedin.com/jobs/view/4012345678"),
    ("https://de.linkedin.com/jobs/view/senior-tpm-at-acme-4012345678?x=1", "https://www.linkedin.com/jobs/view/4012345678"),
    ("https://www.linkedin.com/jobs/search/?currentJobId=4012345678&keywords=x", "https://www.linkedin.com/jobs/view/4012345678"),
    ("HTTP://Example.com//careers/42/?utm_source=x&b=2&a=1#apply", "https://example.com/careers/42?a=1&b=2"),
    ("https://acme.com/careers?gh_jid=77&gh_src=abc", "https://acme.com/careers?gh_jid=77"),
    ("https://boards.greenhouse.io/acme/jobs/5?gh_src=1", "https://job-boards.greenhouse.io/acme/jobs/5"),
    ("https://jobs.lever.co/acme/uuid/apply?lever-source=LinkedIn", "https://jobs.lever.co/acme/uuid"),
    ("https://jobs.ashbyhq.com/acme/uuid/application", "https://jobs.ashbyhq.com/acme/uuid"),
    ("jobs.lever.co/acme/uuid", "https://jobs.lever.co/acme/uuid"),
])  # fmt: skip
def test_canonical_url(url, expected):
    assert canonical_url(url) == expected
    assert canonical_url(expected) == expected


@pytest.mark.parametrize("bad", ["", "hello", "javascript:alert(1)", "file:///etc/passwd", "ftp://example.com/x"])
def test_canonical_url_rejects_non_web(bad):
    with pytest.raises(ValueError):
        canonical_url(bad)


def test_fingerprint_ignores_cosmetic_differences():
    a = fingerprint("Acme", "Sr. Technical Program Manager (m/f/d)", "Berlin, Germany (Hybrid)")
    assert a == fingerprint("ACME", "Senior Technical Program Manager", "Berlin Germany")
    assert a != fingerprint("Acme", "Senior Technical Program Manager", "Madrid")
    assert fingerprint("", "x", "y") is None


def test_same_url_is_stored_once(db, make_job):
    first = db.upsert(make_job())
    again = db.upsert(make_job(url="https://jobs.ashbyhq.com/acme/1/application?utm_source=x"))
    assert (first[1], again) == ("new", (first[0], "unchanged"))


def test_same_job_at_another_address_is_stored_once(db, make_job):
    job_id, _ = db.upsert(make_job())
    other = make_job(source="linkedin_email", url="https://www.linkedin.com/jobs/view/4012345678", description="short")
    assert db.upsert(other) == (job_id, "unchanged")
    assert db.find(job_id)["description"] == JD


def test_changed_description_updates_and_rescores_without_new_alert(db, make_job, settings):
    from jobradar.llm import Scorer

    job_id, _ = db.upsert(make_job())
    db.save_score(job_id, Scorer(settings, None).local(make_job()), "heuristic")
    db.stamp("notified_at", [job_id])
    assert db.upsert(make_job(description=JD + " New paragraph."))[1] == "updated"
    row = db.find(job_id)
    assert row["score"] is None and row["notified_at"] and row["description"].endswith("New paragraph.")


def test_twin_postings_do_not_flip_flop(db, make_job):
    db.upsert(make_job())
    twin = make_job(url="https://jobs.ashbyhq.com/acme/2", description=JD + " Team B.")
    assert db.upsert(twin)[1] == "unchanged"
    assert db.upsert(make_job())[1] == "unchanged"


def test_find_by_prefix_and_status_check(db, make_job):
    job_id, _ = db.upsert(make_job())
    assert db.find(job_id[:8])["id"] == job_id
    with pytest.raises(LookupError):
        db.find("zzzz")
    with pytest.raises(LookupError):
        db.find("%")
    with pytest.raises(ValueError):
        db.set_status(job_id, "hired")


def test_old_database_gets_the_interview_column(tmp_path, make_job):
    path = tmp_path / "old.db"
    old = Database(path)
    old.upsert(make_job())
    old.conn.execute("ALTER TABLE jobs DROP COLUMN interview_chance")
    old.conn.commit()
    old.close()
    assert Database(path).list_jobs(None, None, 9)[0]["interview_chance"] is None
