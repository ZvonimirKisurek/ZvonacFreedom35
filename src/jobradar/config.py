"""Settings: config.yaml for preferences, .env for secrets and feature flags."""

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator

SECRET_NAMES = ("TELEGRAM_BOT_TOKEN", "IMAP_PASSWORD", "SMTP_PASSWORD", "ANTHROPIC_API_KEY")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Thresholds(Strict):
    alert_score: int = 80
    digest_score: int = 60
    min_interview_chance: int = Field(default=35, ge=0, le=100)


Rule = Literal[
    "german_fluency", "industry", "frequent_onsite", "outside_eu", "payroll", "top_consulting", "junior"
]


RULE_HINTS: dict[Rule, str] = {
    "german_fluency": r"german", "industry": r"construction|hvac|scada", "outside_eu": r"outside (the )?eu",
    "frequent_onsite": r"on-?site", "payroll": r"payroll", "top_consulting": r"consulting|mbb", "junior": r"junior",
}  # fmt: skip


class SoftBlocker(Strict):
    match: str
    cap: int = Field(ge=0, le=100)
    label: str
    rule: Rule | None = None

    @model_validator(mode="after")
    def infer_rule(self):
        """Entries written without `rule` still get enforced when their text names a known check."""
        if self.rule is None:
            self.rule = next((r for r, hint in RULE_HINTS.items() if re.search(hint, self.match, re.I)), None)
        return self


class Blockers(Strict):
    hard_cap: int = 20
    hard: list[str] = []
    soft: list[SoftBlocker] = []

    def rule(self, name: Rule) -> SoftBlocker | None:
        return next((b for b in self.soft if b.rule == name), None)


class TargetRoles(Strict):
    primary: list[str]
    secondary: list[str] = []


class WorkModel(BaseModel):
    model_config = ConfigDict(extra="allow")
    max_office_days_per_month: int = 2


class Preferences(BaseModel):
    model_config = ConfigDict(extra="allow")
    work_model: WorkModel = WorkModel()


class NegativeKeywords(Strict):
    industry: list[str] = []
    us_clearance: list[str] = []
    junior_title: list[str] = []
    payroll: list[str] = []
    top_consulting: list[str] = []


class Company(Strict):
    name: str
    ats: Literal["greenhouse", "lever", "lever-eu", "ashby", "unknown"] = "unknown"
    slug: str | None = None


class LocationPreferences(Strict):
    timezone: str = "Europe/Zagreb"
    preferred_hybrid_cities: list[str] = []


class Imap(Strict):
    enabled: bool = True
    host: str = "imap.gmail.com"
    port: int = 993
    folder: str = "INBOX"
    lookback_days: int = 7
    senders: list[str] = ["jobalerts-noreply@linkedin.com"]
    subject_contains: list[str] = []


class Telegram(Strict):
    enabled: bool = True
    max_alerts_per_run: int = 10


class Llm(Strict):
    backend: Literal["auto", "ollama", "anthropic", "heuristic"] = "auto"
    ollama_model: str = "llama3.1:8b"
    ollama_num_ctx: int = 8192
    anthropic_model: str = "claude-sonnet-5-6"
    anthropic_effort: str = "low"
    timeout_seconds: float = 180
    max_concurrency: int = Field(2, ge=1, le=2)
    max_jobs_per_run: int = 40
    prefilter_role_fit: int = 40
    max_description_chars: int = 16000
    scoring_prompt_file: str | None = None


class Http(Strict):
    min_interval_seconds: float = 2.0
    max_attempts: int = 4
    api_cache_minutes: float = 20
    page_cache_hours: float = 168
    respect_robots: bool = True


class Schedule(Strict):
    run_every_minutes: int = Field(30, ge=5)
    digest_time: str = Field("08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class Config(Strict):
    profile: dict[str, Any]
    preferences: Preferences = Preferences()
    target_roles: TargetRoles
    location_preferences: LocationPreferences = LocationPreferences()
    thresholds: Thresholds = Thresholds()
    blockers: Blockers = Blockers()
    negative_keywords: NegativeKeywords = NegativeKeywords()
    companies: list[Company] = []
    imap: Imap = Imap()
    telegram: Telegram = Telegram()
    llm: Llm = Llm()
    http: Http = Http()
    schedule: Schedule = Schedule()


class Settings:
    """Config plus the folder it lives in and access to environment values."""

    def __init__(self, home: Path, config: Config):
        self.home = home
        self.config = config

    @classmethod
    def load(cls, home: Path | None = None) -> "Settings":
        home = Path(home or os.environ.get("JOBRADAR_HOME") or Path.cwd()).resolve()
        path = home / "config.yaml"
        if not path.exists():
            raise FileNotFoundError(f"{path} not found. Run from the job-radar folder or set JOBRADAR_HOME.")
        load_dotenv(home / ".env")
        return cls(home, Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))))

    @staticmethod
    def env(name: str, default: str = "") -> str:
        return (os.environ.get(name) or default).strip()

    @classmethod
    def flag(cls, name: str) -> bool:
        return cls.env(name).lower() in {"1", "true", "yes", "on"}

    @property
    def db_path(self) -> Path:
        return self.home / "data" / "jobradar.db"

    @property
    def llm_backend(self) -> str:
        backend = self.config.llm.backend
        if backend == "auto":
            return "anthropic" if self.env("ANTHROPIC_API_KEY") else "ollama"
        return backend


def redact(text: str) -> str:
    """Remove secret values from text that goes to logs, the database or the screen."""
    for name in SECRET_NAMES:
        value = Settings.env(name)
        if len(value) >= 6:
            text = text.replace(value, "[redacted]")
    return text
