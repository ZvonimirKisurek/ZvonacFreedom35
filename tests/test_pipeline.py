import ast
import json
import logging
from datetime import datetime
from pathlib import Path

import httpx
import pytest

import jobradar
from jobradar import cli
from jobradar.http import Fetcher
from jobradar.llm import Scorer
from jobradar.log import setup_logging
from jobradar.models import now_iso
from jobradar.notify import Notifier, NotifyError, chunks, digest_text
from jobradar.pipeline import Pipeline
from tests.test_scoring import GOOD, FakeLLM

TOKEN = "123456:SECRET-TOKEN"


class ListSource:
    name = "test"

    def __init__(self, *jobs):
        self.jobs = jobs

    def fetch(self):
        for job in self.jobs:
            if isinstance(job, Exception):
                raise job
            yield job

    def commit(self): ...


@pytest.fixture
def telegram(settings, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    sent, state = [], {"ok": True}

    def handler(request):
        if not state["ok"]:
            raise httpx.ConnectError(f"cannot reach {request.url}")
        sent.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True, "result": {}})

    return Notifier(settings, httpx.MockTransport(handler), sleep=lambda s: None), sent, state


def pipeline(settings, db, notifier, *jobs, llm=None):
    offline = Fetcher(settings.config.http, settings.home / "cache", httpx.MockTransport(lambda r: httpx.Response(404)))
    return Pipeline(settings, db, offline, scorer=Scorer(settings, llm), notifier=notifier, sources=[ListSource(*jobs)])


def test_run_stores_scores_and_alerts_once(settings, db, telegram, make_job):
    notifier, sent, _ = telegram
    jobs = [make_job(title="Senior <Technical> Program Manager"), make_job(url="https://acme.com/2", title="Accountant")]
    report = pipeline(settings, db, notifier, *jobs, llm=FakeLLM(json.dumps(GOOD))).run_once()
    assert (report.new, report.alerts, dict(report.scored)) == (2, 1, {"fake": 1, "prefilter": 1})
    assert "&lt;Technical&gt;" in sent[0] and "Score 91" in sent[0] and jobs[0].url in sent[0]
    again = pipeline(settings, db, notifier, *jobs).run_once()
    assert (again.new, again.alerts, len(sent)) == (0, 0, 1)
    assert db.conn.execute("SELECT count(*), sum(new_count) FROM runs").fetchone()[:] == (2, 2)


def test_failed_alert_is_retried(settings, db, telegram, make_job):
    notifier, sent, state = telegram
    state["ok"] = False
    report = pipeline(settings, db, notifier, make_job()).run_once()
    assert report.alerts == 0 and report.unsent == 1 and TOKEN not in str(report.errors)
    state["ok"] = True
    assert pipeline(settings, db, notifier).run_once().alerts == 1


def test_one_broken_source_does_not_stop_the_run(settings, db, telegram, make_job):
    notifier, _, _ = telegram
    run = pipeline(settings, db, notifier)
    run.sources = [ListSource(make_job(url="nonsense"), make_job(), RuntimeError(f"boom {TOKEN}")), ListSource(make_job(url="https://acme.com/3", company="B"))]
    report = run.run_once()
    assert report.new == 2 and len(report.errors) == 1
    assert "[redacted]" in db.conn.execute("SELECT errors FROM runs WHERE errors IS NOT NULL").fetchone()[0]


def test_hard_blocker_never_alerts(settings, db, telegram, make_job):
    notifier, sent, _ = telegram
    job = make_job(source="manual", location="United States")
    pipeline(settings, db, notifier, job, llm=FakeLLM(json.dumps(GOOD))).run_once()
    assert sent == [] and db.find(job.id)["score"] == 20 and db.find(job.id)["verdict"] == "no"


def test_one_alert_for_a_role_listed_per_country(settings, db, telegram, make_job):
    notifier, sent, _ = telegram
    jobs = [make_job(url=f"https://acme.com/{n}", location=f"Remote, {place}") for n, place in enumerate(["Spain", "Poland"])]
    run = pipeline(settings, db, notifier, *jobs)
    assert run.run_once().alerts == 1 and len(sent) == 1
    assert "+1 more locations" in run.digest()[0]


def test_job_limit_leaves_the_rest_for_the_next_run(settings, db, telegram, make_job):
    settings.config.llm.max_jobs_per_run = 1
    jobs = [make_job(url=f"https://acme.com/{n}", company=f"C{n}") for n in range(3)]
    report = pipeline(settings, db, telegram[0], *jobs).run_once()
    assert report.waiting == 2 and len(db.unscored()) == 2


def test_digest_groups_and_does_not_repeat(settings, db, telegram, make_job):
    notifier, sent, _ = telegram
    run = pipeline(settings, db, notifier, make_job(), make_job(url="https://acme.com/2", company="B", description=""))
    run.run_once()
    sent.clear()
    text, channel = run.digest()
    assert channel == "telegram" and "Acme" in text and len(sent) == 1
    assert run.digest()[1] is None and len(sent) == 1
    assert "Acme" in run.digest(include_sent=True, send=False)[0]
    assert "nothing new" in digest_text([])


def test_email_fallback(settings, telegram, monkeypatch):
    notifier, _, state = telegram
    state["ok"] = False
    with pytest.raises(NotifyError) as error:
        notifier.send("s", "t")
    assert TOKEN not in str(error.value)
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_TO", "me@example.com")
    mails = []
    monkeypatch.setattr(notifier, "_email_send", lambda *a: mails.append(a))
    assert notifier.send("s", "t") == "email" and len(mails) == 1


def test_long_messages_are_split():
    parts = chunks("\n\n".join(["x" * 900] * 12))
    assert len(parts) == 3 and all(len(p) <= 4000 for p in parts)


def test_secrets_never_reach_the_log(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    handlers = logging.getLogger().handlers[:]
    setup_logging(tmp_path)
    try:
        raise RuntimeError(f"https://api.telegram.org/bot{TOKEN}/x")
    except RuntimeError:
        logging.getLogger("t").exception("failed for %s", TOKEN)
    finally:
        logging.getLogger().handlers[:] = handlers
    text = (tmp_path / "logs" / "jobradar.log").read_text()
    assert TOKEN not in text and "[redacted]" in text


def test_cli_review_flow(settings, monkeypatch, capsys):
    settings.config.llm.backend = "heuristic"
    monkeypatch.setattr(cli.Settings, "load", lambda: settings)
    jd = settings.home / "jd.txt"
    jd.write_text("Lead payments API programs at a SaaS fintech in the EU. " * 10)
    url = "https://www.linkedin.com/jobs/view/4012345678"
    assert cli.main(["add", url, "--title", "Technical Program Manager", "--company", "Acme",
                     "--location", "Remote, EU", "--text-file", str(jd)]) == 0  # fmt: skip
    job_id = capsys.readouterr().out.split("id ")[1][:8]
    assert cli.main(["list", "--min-score", "60"]) == 0 and job_id in capsys.readouterr().out
    assert cli.main(["mark", job_id, "applied"]) == 0
    assert cli.main(["show", job_id]) == 0 and "status applied" in capsys.readouterr().out
    assert cli.main(["show", "ffffffffff"]) == 1
    assert cli.main(["add", "nonsense"]) == 1
    assert cli.main(["prefill", job_id]) == 1 and "Off by default" in capsys.readouterr().err


def test_cli_checks(settings, db, monkeypatch, capsys, telegram, make_job, tmp_path):
    from jobradar.db import Database
    from tests.test_sources import alert

    monkeypatch.setattr(cli.Settings, "load", lambda: settings)
    monkeypatch.setattr("jobradar.pipeline.Notifier", lambda s: telegram[0])
    assert cli.main(["test-alert"]) == 0 and len(telegram[1]) == 1
    (tmp_path / "a.eml").write_bytes(alert())
    assert cli.main(["parse-email", str(tmp_path / "a.eml")]) == 0 and "3 jobs found" in capsys.readouterr().out
    file_db = Database(settings.db_path)
    pipeline(settings, file_db, telegram[0], make_job(), make_job(url="https://acme.com/9", title="Accountant")).run_once()
    file_db.close()
    monkeypatch.setattr("jobradar.pipeline.make_llm", lambda s: FakeLLM(json.dumps(GOOD | {"overall_score": 72})))
    assert cli.main(["rescore", "--min-score", "80"]) == 0
    out = capsys.readouterr().out
    assert " 72     40%  yes" in out and "Accountant" not in out


def test_digest_schedule():
    at = lambda h, m: datetime(2026, 12, 23, h, m)  # noqa: E731
    assert not cli.digest_due(at(7, 59), "08:00", None)
    assert cli.digest_due(at(8, 0), "08:00", "2026-12-22")
    assert not cli.digest_due(at(9, 0), "08:00", "2026-12-23")


def test_no_login_or_submit_automation():
    """The browser code may open pages and fill fields. It must never click, press or submit."""
    for path in Path(jobradar.__file__).parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        calls = {n.func.attr for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        if "playwright" in text:
            assert not calls & {"click", "dblclick", "press", "tap", "submit", "dispatch_event", "check"}, path
        assert "linkedin.com/login" not in text and "LINKEDIN_PASSWORD" not in text
    assert now_iso()


@pytest.mark.parametrize("chance, alerts, note", [(34, 0, ""), (35, 1, "about 35%"), (None, 1, "not estimated")])
def test_interview_cutoff(settings, db, telegram, make_job, chance, alerts, note):
    notifier, sent, _ = telegram
    llm = FakeLLM(json.dumps(GOOD | {"interview_chance": chance}))
    pipe = pipeline(settings, db, notifier, make_job(), llm=llm)
    assert pipe.run_once().alerts == alerts
    assert all(note in text for text in sent)
    assert ("nothing new" in pipe.digest(send=False)[0]) == (alerts == 0)
    assert len(db.list_jobs(80, None, 9)) == 1  # still listed
    assert len(db.list_jobs(80, None, 9, min_chance=35)) == (chance == 35)
