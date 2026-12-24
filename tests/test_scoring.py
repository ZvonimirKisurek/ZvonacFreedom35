import json

import httpx
import pytest

from jobradar.heuristic import role_fit
from jobradar.llm import AnthropicLLM, LLMUnavailable, OllamaLLM, Scorer, draft_letter, parse_score
from jobradar.rules import find_caps, office_days_per_month, region, requires_german

GOOD = {
    "overall_score": 91, "verdict": "strong_yes", "role_fit": 95, "domain_fit": 90, "tech_fit": 85, "seniority_fit": 90,
    "location_fit": 100, "language_fit": 100, "work_model_fit": 80,
    "interview_chance": 40, "interview_reason": "Fintech founder.", "blockers": [], "highlights": ["Fintech", "Remote EU"],
    "suggested_angle": "Lead with Lipa.", "tailored_summary": ["a", "b", "c"], "apply_url": "https://evil.example/phish",
}  # fmt: skip


class FakeLLM:
    name = "fake"

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def chat(self, system, messages, schema=None):
        self.calls.append(messages)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


# --- JSON validation ---


def test_parse_accepts_plain_and_wrapped_json():
    text = json.dumps(GOOD)
    assert parse_score(text).overall_score == 91
    assert parse_score(f"Sure!\n```json\n{text}\n```\nHope {{this}} helps").verdict == "strong_yes"


@pytest.mark.parametrize("bad", [
    "", "no json", "[1,2]", '{"overall_score": 5', "{}",
    json.dumps(GOOD | {"overall_score": 140}),
    json.dumps(GOOD | {"overall_score": "high"}),
    json.dumps(GOOD | {"verdict": "strong_yes | yes | maybe | no"}),
    json.dumps(GOOD | {"blockers": "none"}),
    json.dumps(GOOD | {"interview_chance": 101}),
    json.dumps({k: v for k, v in GOOD.items() if k != "role_fit"}),
])  # fmt: skip
def test_parse_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_score(bad)


def test_retry_once_then_success(settings, make_job):
    llm = FakeLLM("not json", json.dumps(GOOD))
    score, by = Scorer(settings, llm).score(make_job())
    assert (score.overall_score, by, len(llm.calls)) == (91, "fake", 2)
    assert "valid JSON only" in llm.calls[1][-1]["content"]
    assert score.apply_url == make_job().url  # never a link invented by the model


@pytest.mark.parametrize("answers", [("junk", "junk"), ("", ""), (LLMUnavailable("down"),)])
def test_falls_back_to_heuristic(settings, make_job, answers):
    score, by = Scorer(settings, FakeLLM(*answers)).score(make_job())
    assert by == "heuristic" and score.overall_score >= 80


def test_unavailable_backend_is_asked_only_once(settings, make_job):
    llm = FakeLLM(LLMUnavailable("down"))
    scorer = Scorer(settings, llm)
    scorer.score(make_job())
    scorer.score(make_job())
    assert len(llm.calls) == 1


def test_caps_override_the_llm(settings, make_job):
    job = make_job(description=make_job().description + "\nFluent German (C1) is required.")
    score, _ = Scorer(settings, FakeLLM(json.dumps(GOOD))).score(job)
    assert (score.overall_score, score.verdict) == (55, "maybe")
    assert "German spoken fluency required" in score.blockers


def test_ollama_request_and_errors(settings, make_job):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": json.dumps(GOOD)}})

    llm = OllamaLLM(settings.config, "http://localhost:11434", httpx.MockTransport(handler))
    assert Scorer(settings, llm).score(make_job())[1] == "ollama"
    assert seen[0]["format"]["type"] == "object" and seen[0]["stream"] is False
    assert "Zvonimir" in seen[0]["messages"][0]["content"] and "{{" not in seen[0]["messages"][0]["content"]

    missing = OllamaLLM(settings.config, "http://x", httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(LLMUnavailable, match="ollama pull"):
        missing.chat("s", [])


def test_anthropic_request_through_the_real_sdk(settings, make_job):
    anthropic = pytest.importorskip("anthropic")
    import httpx2

    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": [{"type": "text", "text": json.dumps(GOOD)}],
        })  # fmt: skip

    client = anthropic.Anthropic(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    score, by = Scorer(settings, AnthropicLLM(settings.config, client)).score(make_job())
    assert (by, score.overall_score) == ("anthropic", 91)
    assert seen[0]["output_config"]["format"]["type"] == "json_schema"


def test_backend_choice(settings, monkeypatch):
    assert settings.llm_backend == "ollama"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert settings.llm_backend == "anthropic"


def test_draft_is_rewritten_when_too_long(settings, make_job):
    llm = FakeLLM("word " * 200, "Short letter. Zvonimir Kišurek")
    assert draft_letter(settings, llm, make_job()).startswith("Short")


# --- heuristic scorer ---


@pytest.mark.parametrize("title, low, high", [
    ("Senior Technical Program Manager", 90, 100), ("Technical Project Manager (m/w/d)", 90, 100), ("TPM, Payments", 90, 100),
    ("Implementation Manager", 80, 90), ("Forward Deployed Engineer", 40, 100), ("Engineering Manager, Mobile", 80, 90),
    ("Senior Product Manager, Developer Experience", 100, 100), ("Product Owner (m/w/d)", 100, 100), ("Head of PMO", 100, 100),
    ("Program Management Lead", 100, 100), ("IT Portfolio Manager", 100, 100), ("Product Marketing Manager", 0, 25),
    ("Investment Portfolio Manager", 0, 25), ("Product Designer", 0, 25), ("Chief of Staff", 40, 60), ("Backend Engineer", 0, 25),
    ("Senior Software Engineer (Go), Secrets Manager", 0, 25), ("Senior AI Engineer", 0, 25), ("Solutions Engineer", 0, 60), ("Accountant", 0, 0), ("Office Manager", 0, 0),
    ("Account Manager", 0, 0), ("Sales Development Representative", 0, 0),
])  # fmt: skip
def test_role_fit(settings, title, low, high):
    assert low <= role_fit(title, settings.config.target_roles) <= high


def test_heuristic_ranks_sensibly(settings, make_job):
    scorer = Scorer(settings, None)
    good = scorer.local(make_job())
    no_jd = scorer.local(make_job(description=""))
    wrong = scorer.local(make_job(title="Accountant"))
    assert good.overall_score >= 80 > no_jd.overall_score > wrong.overall_score
    assert good.verdict in ("yes", "strong_yes") and wrong.verdict == "no"
    assert any("missing" in b for b in no_jd.blockers)


# --- caps ---


def caps(settings, job):
    return {c.limit for c in find_caps(job, settings.config)}


@pytest.mark.parametrize("changes, limit", [
    (dict(location="United States", remote="remote"), 20),
    (dict(location="New York, NY", remote="onsite"), 20),
    (dict(location="New York, NY", remote="unknown", description="Lead programs."), 40),
    (dict(location="Berlin, Germany", remote="onsite"), 55),
    (dict(location="Berlin, Germany", remote="hybrid", description="Hybrid: 3 days per week in the office."), 55),
    (dict(location="London, UK", remote="hybrid"), 40),
    (dict(location="Remote - Canada", remote="remote"), 40),
    (dict(location="Remote", description="You must reside in the United States."), 20),
    (dict(description="An active security clearance is needed."), 20),
    (dict(title="Construction Project Manager"), 35),
    (dict(description="HVAC systems. You know HVAC design."), 35),
    (dict(title="Junior Project Manager"), 45),
    (dict(title="Associate Product Owner"), 45),
    (dict(title="Payroll Implementation Manager"), 50),
    (dict(description="5+ years of payroll implementation experience required."), 50),
    (dict(description="Verhandlungssicheres Deutsch und gutes Englisch"), 55),
    (dict(description="Background at MBB required"), 65),
])  # fmt: skip
def test_caps_apply(settings, make_job, changes, limit):
    assert limit in caps(settings, make_job(**changes))


@pytest.mark.parametrize("changes", [
    {}, dict(location="Berlin, Germany", remote="hybrid", description="We meet in our Berlin office twice a month."),
    dict(description="Salary: €25,000 - €30,000 per year"), dict(location="San Francisco, CA; Dublin, Ireland", remote="hybrid"),
    dict(description="No security clearance required."), dict(title="Associate Director, Program Management"),
    dict(description="Our clients include one construction firm."), dict(description="Fluent German is a plus."),
    dict(description="Fluent in English, German B1 is enough."), dict(description="Fluent English or German."),
    dict(description="We integrate with payroll, HR and billing tools."),
    dict(location="Zagreb, Croatia", description="In the US office you must be authorized to work in the United States."),
    dict(description="We raised €20M and offer a €1,500 learning budget."),
])  # fmt: skip
def test_caps_do_not_misfire(settings, make_job, changes):
    assert caps(settings, make_job(**changes)) == set()


@pytest.mark.parametrize("text, expected", [
    ("Hybrid, 2-3 days a week in the office", 8), ("Two days per week on-site in Berlin", 8), ("You are in the office twice a month.", 2),
    ("We are an office-first company", 20), ("50% in office", 10), ("Office attendance is optional, some come 2 days a week", None),
    ("Our Berlin office has great coffee.", None), ("We ship features every week", None), ("3 Tage pro Woche im Büro", 12),
])  # fmt: skip
def test_office_days(text, expected):
    assert office_days_per_month(text) == expected


def test_unclear_office_presence_is_a_maybe(settings, make_job):
    score = Scorer(settings, None).local(make_job(location="Berlin, Germany", remote="hybrid", description="Lead programs for our fintech payments APIs. " * 12))
    assert score.verdict == "maybe" and any("Office frequency" in b for b in score.blockers)


def test_prompt_comes_from_the_config(settings):
    prompt = Scorer(settings, None).system
    assert "{{" not in prompt and "work_model_fit" in prompt and "comp_fit" not in prompt
    assert "Portfolio Manager" in prompt and 'cap 55, blocker "Frequent on-site"' in prompt


def test_region_and_german():
    assert [region(x) for x in ("Kraków, Poland", "Austin, TX", "Remote - US", "Bengaluru", "Remote", "EMEA")] == [
        "eu", "us", "us", "other", "unknown", "eu"]  # fmt: skip
    assert requires_german("Du sprichst fließend Deutsch.") and not requires_german("English is our language.")
