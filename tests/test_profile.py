import json

import pytest

from jobradar.llm import LLMBadOutput, Scorer, extract_profile
from jobradar.profile import drop_invented_numbers, read_cv, save_profile
from tests.test_scoring import FakeLLM

CV = "Tales of Mello reached 100,000+ downloads. Lipa has 22% conversion. Led 6 developers. " * 5
ANSWER = {
    "name": "Z", "location": "Croatia", "work_rights": "", "summary": "PM", "education": [],
    "experience": [{"company": "Daaidream", "role": "CIO", "dates": "", "highlights": ["100000+ downloads", "Grew sales 300%"]}],
    "skills": {k: [] for k in ("languages_programming", "frameworks", "cloud_data", "devops_qa", "pm_methods", "ai_tools")},
    "languages": [{"language": "English", "level": "C2"}], "metrics": ["22% conversion", "95% retention"],
}  # fmt: skip


def test_profile_is_extracted_checked_and_used_for_scoring(settings):
    profile = extract_profile(FakeLLM("junk", json.dumps(ANSWER)), CV)
    assert drop_invented_numbers(profile, CV) == ["95% retention", "Grew sales 300%"]
    path = save_profile(settings.home, profile, settings.config.preferences.model_dump(), ["Project Manager"])
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["languages"] == {"English": "C2"} and saved["salary_constraint"] is False
    assert saved["work_model_preferences"]["max_office_days_per_month"] == 2
    prompt = Scorer(settings, None).system
    assert "Daaidream" in prompt and "Croatia Osiguranje" not in prompt and "german_spoken" in prompt


def test_unusable_profile_answer(settings):
    with pytest.raises(LLMBadOutput):
        extract_profile(FakeLLM("junk", "{}"), CV)


def test_read_cv_rejects_empty_and_unknown_files(tmp_path):
    (tmp_path / "a.txt").write_text("too short")
    (tmp_path / "a.docx").write_text(CV)
    for name in ("a.txt", "a.docx"):
        with pytest.raises(ValueError):
            read_cv(tmp_path / name)
    (tmp_path / "cv.md").write_text(CV + " \ufb01ntech", encoding="utf-8")
    assert read_cv(tmp_path / "cv.md").endswith("fintech")
