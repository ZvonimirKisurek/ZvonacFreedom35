import shutil
from pathlib import Path

import pytest

from jobradar.config import Settings
from jobradar.db import Database
from jobradar.models import Job

ROOT = Path(__file__).parent.parent
ENV = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IMAP_USER", "IMAP_PASSWORD", "SMTP_HOST", "SMTP_TO", "SMTP_USER",
       "SMTP_PASSWORD", "ANTHROPIC_API_KEY", "OLLAMA_URL", "ENABLE_PUBLIC_SCRAPE", "ENABLE_BROWSER_PREFILL",
       "JOBRADAR_HOME"]  # fmt: skip
JD = (
    "We are a B2B SaaS fintech building payments APIs. You will lead technical programs across engineering, "
    "integrations and compliance teams, run agile delivery with JIRA, and own cloud and CI/CD rollouts. "
    "You work in English with colleagues across Europe. The role is fully remote within the EU. "
    "You bring years of program management, strong stakeholder management and hands-on SQL and Python. "
    "Salary: €75,000 - €95,000 per year."
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.setenv(name, "")  # set, so a developer's real .env is not loaded over it


@pytest.fixture
def settings(tmp_path):
    shutil.copy(ROOT / "config.yaml", tmp_path)
    loaded = Settings.load(tmp_path)
    loaded.config.http.min_interval_seconds = 0
    return loaded


@pytest.fixture
def db():
    database = Database(":memory:")
    yield database
    database.close()


@pytest.fixture
def make_job():
    def make(**changes) -> Job:
        base = dict(source="ashby", url="https://jobs.ashbyhq.com/acme/1", company="Acme", location="Remote, EU",
                    title="Senior Technical Program Manager", remote="remote", description=JD)  # fmt: skip
        return Job(**(base | changes))

    return make
