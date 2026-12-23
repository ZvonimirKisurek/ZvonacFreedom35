"""Structured profile, read once from the CV and kept in profile.json."""

import json
import re
import unicodedata
from pathlib import Path

from pydantic import BaseModel

FILE = "profile.json"


class Experience(BaseModel):
    company: str
    role: str
    dates: str
    highlights: list[str]


class Skills(BaseModel):
    languages_programming: list[str]
    frameworks: list[str]
    cloud_data: list[str]
    devops_qa: list[str]
    pm_methods: list[str]
    ai_tools: list[str]


class Language(BaseModel):
    language: str
    level: str


class Education(BaseModel):
    degree: str
    institution: str
    dates: str
    thesis: str


class CvProfile(BaseModel):
    """What the LLM returns. Preferences are not in here: they come from config.yaml, not from the CV."""

    name: str
    location: str
    work_rights: str
    summary: str
    experience: list[Experience]
    skills: Skills
    languages: list[Language]
    education: list[Education]
    metrics: list[str]


def read_cv(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        text = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    elif path.suffix.lower() in {".txt", ".md"}:
        text = path.read_text(encoding="utf-8")
    else:
        raise ValueError("Give the CV as .pdf, .txt or .md")
    text = unicodedata.normalize("NFKC", text)  # PDFs often store "fi" and "ff" as one character
    if len(text.split()) < 50:
        raise ValueError("Almost no text in this file. A scanned PDF must be converted to text first.")
    return text


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[.,\s](?=\d{3}\b)", "", n).rstrip(".,") for n in re.findall(r"\d[\d.,]*", text)}


def drop_invented_numbers(profile: CvProfile, cv: str) -> list[str]:
    """Remove metrics and highlights with a number that is not in the CV. Returns what was removed."""
    known, removed = _numbers(cv), []

    def keep(items: list[str]) -> list[str]:
        bad = [item for item in items if not _numbers(item) <= known]
        removed.extend(bad)
        return [item for item in items if item not in bad]

    profile.metrics = keep(profile.metrics)
    for job in profile.experience:
        job.highlights = keep(job.highlights)
    return removed


def save_profile(home: Path, profile: CvProfile, preferences: dict, preferred_roles: list[str]) -> Path:
    data = profile.model_dump() | {
        "languages": {entry.language: entry.level for entry in profile.languages},
        "preferred_roles": preferred_roles,
        "work_model_preferences": preferences.get("work_model", {}),
        "salary_constraint": bool((preferences.get("salary") or {}).get("constraint", False)),
    }
    path = home / FILE
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def load_profile(home: Path) -> dict:
    """The CV facts for the prompt. Languages and preferences stay with config.yaml, which you edit."""
    path = home / FILE
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: data[k] for k in ("summary", "experience", "skills", "education", "metrics") if data.get(k)}
