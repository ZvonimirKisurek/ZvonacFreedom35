"""Local scorer. Used as a prefilter, and as the fallback when no LLM answers."""

import re

from .config import Config
from .db import FULL_JD
from .models import Job, Score, normalize_title
from .rules import detect_remote, region, requires_german, salary_eur, verdict_for, written_in_german

GENERIC = {"senior", "lead", "of", "the", "and", "a", "for", "in", "staff", "principal", "head", "global", "ii", "iii"}
SYNONYMS = {
    "programme": "program", "tpm": "technical program manager", "po": "product owner", "tech": "technology",
    "technical": "technology", "implementations": "implementation", "solution": "solutions", "ml": "ai",
    "genai": "ai", "deployment": "deployed", "onboarding": "implementation",
}  # fmt: skip
DOMAIN = r"fintech|payments?|banking|insurance|insurtech|saas|b2b|gdpr|compliance|regulated|\bai\b|machine learning|llms?|edtech|education|subscriptions?|billing|mobile apps?|start-?up"
TECH = r"\bapis?\b|integrations?|cloud|\baws\b|\bgcp\b|azure|ci/cd|devops|\bsdlc\b|\bsql\b|postgres\w*|supabase|firebase|python|java\b|kotlin|swift|android|\bios\b|github|jira|agile|scrum|data pipelines?|microservices|webhooks?"
# Hands-on roles. "Engineering Manager" and "Forward Deployed Engineer" are not in here.
HANDS_ON = re.compile(
    r"\b(engineer|developer|designer|scientist|researcher|analyst|recruiter|accountant|counsel|architect|"
    r"account (executive|manager))\b", re.I)  # fmt: skip
LEADS = re.compile(
    r"\b(engineering (manager|lead)|(program|programme|project|delivery|implementation) (manager|lead)|team lead|"
    r"head|director|forward[- ]deployed|(solutions?|implementation|deployment) (engineer|architect|consultant))\b", re.I)  # fmt: skip
SENIOR = r"\b(senior|sr|lead|principal|head|director|manager|owner|chief|staff|vp)\b"


def tokens(title: str) -> set[str]:
    words = [SYNONYMS.get(w, w) for w in normalize_title(title).split()]
    words = " ".join(words).split()
    return {SYNONYMS.get(w, w) for w in words} - GENERIC


def role_fit(title: str, target_roles: list[str]) -> int:
    """How much of the closest target role appears in the title. The role noun alone counts little."""
    have, best = tokens(title), 0
    nouns = {"manager", "management", "consultant", "owner", "chief"}
    for role in target_roles:
        want = tokens(role)
        weights = {w: 1.0 if w in nouns else 2.0 for w in want}
        # "Solutions Lead" and similar keep only one word once generic words are gone.
        if len(want) == 1 and not re.search(r"\b(lead|manager|head|consultant|director)\b", title, re.I):
            continue
        if not want & have - nouns:
            continue
        best = max(best, round(100 * sum(weights[w] for w in want & have) / sum(weights.values())))
    if HANDS_ON.search(title) and not LEADS.search(title):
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
    remote = job.remote if job.remote != "unknown" else detect_remote(job.location, job.title, job.description)
    role = role_fit(job.title, config.target_roles)
    domain = keyword_fit(DOMAIN, text, 5) if has_jd else 40
    tech = keyword_fit(TECH, text, 6) if has_jd else 40
    seniority = 85 if re.search(SENIOR, job.title, re.I) else 45

    cities = config.location_preferences.preferred_hybrid_cities
    preferred = any(city.lower() in job.location.lower() for city in cities)
    if where == "eu":
        place = 100 if remote == "remote" else 85 if preferred else 70 if remote == "hybrid" else 60
    elif where == "unknown":
        place = 70 if remote == "remote" else 50
    else:
        place = 40 if remote == "remote" else 10
    language = 20 if requires_german(text) else 40 if written_in_german(job.description) else 90
    salary = salary_eur(job.description, config.eur_rates)
    comp = 60 if salary is None else 100 if salary >= config.min_salary_eur else 50 if salary >= config.salary_floor_eur else 10

    total = round(role * 0.40 + domain * 0.13 + tech * 0.13 + seniority * 0.08 + place * 0.16 + language * 0.05 + comp * 0.05)
    total = min(total, role + 30)  # good surroundings do not make up for the wrong job
    blockers, highlights = [], []
    if not has_jd:
        total = min(total, 70)
        blockers.append("Full job description missing, scored on title and location")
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
    if salary and salary >= config.min_salary_eur:
        highlights.append(f"Stated salary reaches about €{salary:,}")
    return Score(
        overall_score=total, verdict=verdict_for(total), role_fit=role, domain_fit=domain, tech_fit=tech,
        seniority_fit=seniority, location_fit=place, language_fit=language, comp_fit=comp, blockers=blockers,
        highlights=highlights, suggested_angle="", tailored_summary=[], apply_url=job.url,
    )  # fmt: skip
