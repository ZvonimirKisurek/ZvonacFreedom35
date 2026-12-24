"""Local scorer. Used as a prefilter, and as the fallback when no LLM answers."""

import re

from .config import Config, TargetRoles
from .db import FULL_JD
from .models import Job, Score, normalize_title
from .rules import region, requires_german, verdict_for, workplace, written_in_german

GENERIC = {"senior", "lead", "of", "the", "and", "a", "for", "in", "staff", "principal", "head", "global", "ii", "iii"}
SYNONYMS = {
    "programme": "program", "tpm": "technical program manager", "po": "product owner", "tech": "technology",
    "technical": "technology", "implementations": "implementation", "solution": "solutions", "ml": "ai",
    "genai": "ai", "deployment": "deployed", "onboarding": "implementation", "management": "manager",
}  # fmt: skip
DOMAIN = r"fintech|payments?|banking|insurance|insurtech|saas|b2b|gdpr|compliance|regulated|\bai\b|machine learning|llms?|edtech|education|subscriptions?|billing|mobile apps?|start-?up"
TECH = r"\bapis?\b|integrations?|cloud|\baws\b|\bgcp\b|azure|ci/cd|devops|\bsdlc\b|\bsql\b|postgres\w*|supabase|firebase|python|java\b|kotlin|swift|android|\bios\b|github|jira|agile|scrum|data pipelines?|microservices|webhooks?"
# Hands-on roles. "Engineering Manager" and "Forward Deployed Engineer" are not in here.
HANDS_ON = re.compile(
    r"\b(engineer|developer|designer|scientist|researcher|analyst|recruiter|accountant|counsel|architect|"
    r"account (executive|manager))\b", re.I)  # fmt: skip
LEADS = re.compile(
    r"\b(product (manager|owner|lead|management)|engineering (manager|lead)|(program|programme|project|delivery|implementation) (manager|lead)|team lead|"
    r"head|director|forward[- ]deployed|(solutions?|implementation|deployment) (engineer|architect|consultant))\b", re.I)  # fmt: skip
# Titles that share words with a target role but are another profession.
OTHER_FIELD = re.compile(
    r"\bproduct (marketing|design)|\b(investment|asset|fund|equity|credit|loan|property) portfolio|"
    r"\bportfolio (sales|accounting)|\b(sales|marketing|account|recruiting|people|talent) (project |product )?manager", re.I)  # fmt: skip
NOUNS = {"manager", "consultant", "owner"}
SENIOR = r"\b(senior|sr|lead|principal|head|director|manager|owner|chief|staff|vp)\b"


def tokens(title: str) -> list[str]:
    words = " ".join(SYNONYMS.get(w, w) for w in normalize_title(title).split()).split()
    return [w for w in (SYNONYMS.get(w, w) for w in words) if w not in GENERIC]


def _match(have: list[str], role: str, title: str) -> int:
    want = tokens(role)
    # "PMO Lead" and similar keep only one word once generic words are gone.
    if len(want) == 1 and not re.search(r"\b(lead|manager|head|consultant|director)\b", title, re.I):
        return 0
    common = set(want) & set(have)
    if not common - NOUNS:
        return 0
    weights = {w: 1.0 if w in NOUNS else 2.0 for w in want}
    score = 100 * sum(weights[w] for w in common) / sum(weights.values())
    in_order = any(have[i : i + len(want)] == want for i in range(len(have)))
    # "Product Operations Manager" is not quite a "Product Manager".
    return round(score if in_order or len(common) < len(want) else score * 0.75)


def role_fit(title: str, roles: TargetRoles) -> int:
    """How much of the closest target role appears in the title. Secondary roles count a little less."""
    have = tokens(title)
    best = max([0, *(_match(have, role, title) for role in roles.primary)])
    best = max([best, *(round(_match(have, role, title) * 0.85) for role in roles.secondary)])
    if OTHER_FIELD.search(title) or (HANDS_ON.search(title) and not LEADS.search(title)):
        best = min(best, 25)
    return best


def keyword_fit(pattern: str, text: str, full: int) -> int:
    distinct = {match[0].lower() for match in re.finditer(pattern, text, re.I)}
    return min(100, 25 + round(75 * len(distinct) / full))


def heuristic_score(job: Job, config: Config) -> Score:
    """Uncapped score. The caller applies the caps, as it does for LLM scores."""
    text = f"{job.title}\n{job.description}"
    has_jd = len(job.description) >= FULL_JD
    where = region(job.location)
    remote, office_days = workplace(job)
    role = role_fit(job.title, config.target_roles)
    domain = keyword_fit(DOMAIN, text, 5) if has_jd else 40
    tech = keyword_fit(TECH, text, 6) if has_jd else 40
    seniority = 85 if re.search(SENIOR, job.title, re.I) else 45

    cities = config.location_preferences.preferred_hybrid_cities
    preferred = any(city.lower() in job.location.lower() for city in cities)
    if where == "eu":
        place = 100 if remote == "remote" else 85 if preferred else 75
    elif where == "unknown":
        place = 70 if remote == "remote" else 50
    else:
        place = 40 if remote == "remote" else 10
    limit = config.preferences.work_model.max_office_days_per_month
    if office_days is None:
        model = 50  # hybrid or office, how often is not stated
    else:
        model = 100 if office_days == 0 else 85 if office_days <= limit else 60 if office_days <= limit + 1 else 10
    language = 20 if requires_german(text) else 40 if written_in_german(job.description) else 90

    total = round(role * 0.42 + domain * 0.13 + tech * 0.13 + seniority * 0.08 + place * 0.08 + model * 0.11 + language * 0.05)
    total = min(total, role + 30)  # good surroundings do not make up for the wrong job
    blockers, highlights = [], []
    if not has_jd:
        total = min(total, 70)
        blockers.append("Full job description missing, scored on title and location")
    elif office_days is None:
        total = min(total, 69)  # unclear, so "maybe"
        blockers.append("Office frequency not stated, ask how often you must be on site")
    if written_in_german(job.description):
        blockers.append("Posting is written in German, check the language requirement")
    if role >= 60:
        highlights.append("Title is close to one of your target roles")
    if place >= 85:
        highlights.append(f"Location fits: {job.location or 'remote'}")
    for name, pattern in (("Domain", DOMAIN), ("Tech", TECH)):
        found = list(dict.fromkeys(m[0].lower() for m in re.finditer(pattern, job.description, re.I)))[:4]
        if found:
            highlights.append(f"{name} match: {', '.join(found)}")
    return Score(
        overall_score=total, verdict=verdict_for(total), role_fit=role, domain_fit=domain, tech_fit=tech,
        seniority_fit=seniority, location_fit=place, language_fit=language, work_model_fit=model, blockers=blockers,
        interview_chance=None, interview_reason="",
        highlights=highlights, suggested_angle="", tailored_summary=[], apply_url=job.url,
    )  # fmt: skip
