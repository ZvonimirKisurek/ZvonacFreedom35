"""Deterministic checks: location, salary, language, and the score caps built on them."""

import re
from dataclasses import dataclass

from .config import Config, Rule
from .models import Job, Remote, Score, Verdict

EU = re.compile(
    r"\b(austria|österreich|belgium|bulgaria|croatia|hrvatska|cyprus|czechia|czech republic|denmark|estonia|finland|"
    r"france|germany|deutschland|greece|hungary|ireland|italy|latvia|lithuania|luxembourg|malta|netherlands|"
    r"poland|portugal|romania|slovakia|slovenia|spain|españa|sweden|norway|iceland|liechtenstein|"
    r"europe|european union|eea|emea|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|düsseldorf|"
    r"leipzig|vienna|wien|amsterdam|rotterdam|utrecht|the hague|eindhoven|madrid|barcelona|valencia|málaga|"
    r"malaga|cracow|krak[oó]w|warsaw|warszawa|wroc[lł]aw|gda[nń]sk|prague|praha|brno|budapest|bucharest|"
    r"cluj|sofia|zagreb|split|rijeka|osijek|ljubljana|lisbon|lisboa|porto|paris|lyon|dublin|copenhagen|"
    r"stockholm|gothenburg|malmö|helsinki|oslo|tallinn|riga|vilnius|brussels|antwerp|milan|milano|rome|"
    r"athens|bratislava)\b",
    re.I,
)
EU_CODE = re.compile(r"\bEU\b")
ANYWHERE = re.compile(r"\b(worldwide|anywhere|global(ly)?)\b", re.I)
US = re.compile(
    r"\b(united states|usa|new york|nyc|san francisco|bay area|los angeles|seattle|boston|chicago|austin|"
    r"denver|atlanta|miami|dallas|houston|philadelphia|washington|california|texas|florida|virginia)\b",
    re.I,
)
US_CODE = re.compile(
    r"\bU\.?S\.?\b|,\s*(AL|AK|AZ|AR|CA|CO|CT|DC|FL|GA|HI|IA|ID|IL|KS|KY|LA|MA|MD|ME|MI|MN|MO|MS|MT|NC|ND|NE|NH|"
    r"NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VA|VT|WA|WI|WV|WY)\b"
)
OTHER = re.compile(
    r"\b(united kingdom|uk|england|scotland|london|manchester|edinburgh|switzerland|zurich|zürich|geneva|"
    r"canada|toronto|vancouver|montreal|india|bangalore|bengaluru|mumbai|delhi|hyderabad|pune|singapore|"
    r"japan|tokyo|china|shanghai|beijing|hong kong|south korea|seoul|australia|sydney|melbourne|"
    r"new zealand|brazil|são paulo|sao paulo|mexico|argentina|colombia|chile|israel|tel aviv|uae|dubai|"
    r"abu dhabi|saudi arabia|riyadh|qatar|egypt|south africa|nigeria|kenya|turkey|istanbul|ukraine|serbia|"
    r"philippines|manila|indonesia|jakarta|vietnam|thailand|malaysia|pakistan|apac|latam|amer|americas|north america)\b",
    re.I,
)
NEGATION = re.compile(r"\b(no|not|without|isn't|don't|doesn't|kein\w*|nicht)\b[^.;\n]{0,25}$", re.I)
OPTIONAL = re.compile(
    r"nice[- ]to[- ]have|\bplus\b|advantage|von vorteil|preferred|\bideally|bonus|wünschenswert|desirable|"
    r"not (required|necessary|needed)|optional|helpful|wäre (schön|toll)",
    re.I,
)
REQUIRED = re.compile(r"required|require|must|mandatory|essential|proven|\d\+? ?years|need|you have|you bring", re.I)
FLUENT = r"(?:fluen\w*|flie(?:ß|ss)end\w*|verhandlungssicher\w*|native\w*|muttersprach\w*|C1|C2|proficien\w*|perfekt\w*|excellent|sehr gute)"
GERMAN = r"(?:german(?:[- ]speaking)?|deutsch\w*)"
GERMAN_REQUIRED = re.compile(rf"\b{FLUENT}\b[^.;\n]{{0,40}}\b{GERMAN}\b|\b{GERMAN}\b[^.;\n]{{0,30}}\b{FLUENT}\b", re.I)
GERMAN_LOWER = re.compile(rf"\b{GERMAN}\W{{0,3}}(?:skills |level |at )?\(?(?:A1|A2|B1|B2)\b", re.I)
GERMAN_OR = re.compile(rf"\b{GERMAN}\b[^.;\n]{{0,20}}\b(?:or|oder)\b|\b(?:or|oder)\b[^.;\n]{{0,20}}\b{GERMAN}\b", re.I)
US_ONLY = re.compile(
    r"\b(?:US|U\.S\.|USA|United States)[- ]only\b|"
    r"(?i:\b(?:must|required to) (?:reside|live|be (?:located|based|a resident))[^.\n]{0,25}(?:united states|\bUSA?\b))|"
    r"(?i:authori[sz]ed to work in the (?:united states|u\.?s\.?a?\b))|"
    r"(?i:\b(?:u\.?s\.?|united states|american) citizen(?:s|ship)? (?:is |are )?(?:required|only))"
)
NUMBER = r"(\d|one|two|three|four|five|ein\w*|zwei|drei|vier|fünf)"
WEEKLY = re.compile(
    rf"{NUMBER}(?:\s?(?:-|–|to|or|bis)\s?{NUMBER})?\+?\s?(?:x|times|days?|tage?n?)?\s?(?:a|per|each|every|/|pro|in der|die)\s?(?:week|woche)|"
    rf"\b(?:once|twice) (?:a|per) week|\bweekly (?:in|on|at)\b|\b(?:mondays?|tuesdays?|wednesdays?|thursdays?)\b", re.I)  # fmt: skip
MONTHLY = re.compile(rf"(?:{NUMBER}\s?(?:x|times|days?)?|\b(once|twice)) (?:a|per|each|every) month", re.I)
OFFICE = re.compile(r"\boffices?\b|\bon-?site\b|\bin[- ]person\b|\bhybrid\b|\bhubs?\b|\bbüro\b|\bvor ort\b", re.I)
SHARE = re.compile(r"\b(\d{2,3}) ?% (?:of (?:the|your) time )?(?:in|at|from|on)[- ](?:the |our )?(?:office|site)", re.I)
OFFICE_FIRST = re.compile(
    r"\boffice[- ](?:first|based|centric)\b|\bin[- ]office (?:first|culture|role|position|company)|\b(?:fully|100 ?%) (?:on-?site|in[- ]office)|"
    r"\bon-?site (?:role|position|only)\b|\b(?:this|the) (?:role|position) is (?:based )?(?:on-?site|in[- ]office)|"
    r"\b(?:do not|don't|not) offer remote|\bnot (?:a )?remote\b|\bno remote\b", re.I)  # fmt: skip
VOLUNTARY = re.compile(r"optional|if you (like|want|prefer)|not (required|mandatory)|voluntar|remote[- ]first|you('re| are) welcome", re.I)
COUNT = {"one": 1, "once": 1, "two": 2, "twice": 2, "three": 3, "four": 4, "five": 5, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5}
GERMAN_WORDS = re.compile(r"\b(und|der|die|das|für|mit|wir|du|deine|ist|bei|eine|zu)\b", re.I)


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"[\n;•]|(?<=[a-zäöüß\d)][.!?])\s+", text) if s.strip()]


def region(location: str) -> str:
    """eu, us, other or unknown. A location list that includes the EU counts as eu."""
    if EU.search(location) or EU_CODE.search(location) or ANYWHERE.search(location):
        return "eu"
    if US.search(location) or US_CODE.search(location):
        return "us"
    return "other" if OTHER.search(location) else "unknown"


def detect_remote(location: str, title: str = "", description: str = "") -> Remote:
    head = f"{location} {title}"
    if re.search(r"\bhybrid\b", head, re.I):
        return "hybrid"
    if re.search(r"\bremote\b", head, re.I):
        return "remote"
    if re.search(r"\bon-?site\b", head, re.I):
        return "onsite"
    if re.search(r"\b(fully|100 ?%|full) remote\b|\bremote[- ]first\b|\bwork from anywhere\b|\bdistributed (?:company|by design|workforce)|\ball (?:of )?our roles are remote\b", description, re.I):
        return "remote"
    if re.search(r"\bhybrid (work|role|model|setup|position|schedule|office)", description, re.I):
        return "hybrid"
    return "unknown"


def office_days_per_month(text: str) -> int | None:
    """Stated office presence, or None when the posting does not say. Weekly counts as 4 or more."""
    found = []
    for line in sentences(text):
        if VOLUNTARY.search(line):
            continue
        if OFFICE_FIRST.search(line):
            found.append(20)
        if not OFFICE.search(line):
            continue
        if share := SHARE.search(line):
            found.append(round(int(share[1]) / 5))
        if weekly := WEEKLY.search(line):
            word = (weekly[1] or "one").lower()
            found.append(4 * (int(word) if word.isdigit() else COUNT.get(word, 1)))
        elif monthly := MONTHLY.search(line):
            word = (monthly[1] or monthly[2]).lower()
            found.append(int(word) if word.isdigit() else COUNT.get(word, 1))
    return max(found) if found else None


def workplace(job: Job) -> tuple[Remote, int | None]:
    """Work model, and stated office days per month if there are any."""
    remote = job.remote if job.remote != "unknown" else detect_remote(job.location, job.title, job.description)
    if remote == "remote":
        return remote, 0
    return remote, 20 if remote == "onsite" else office_days_per_month(job.description)


def requires_german(text: str) -> bool:
    return any(
        GERMAN_REQUIRED.search(s) and not (OPTIONAL.search(s) or GERMAN_LOWER.search(s) or GERMAN_OR.search(s))
        for s in sentences(text)
    )


def written_in_german(text: str) -> bool:
    words = len(text.split())
    return words > 60 and len(GERMAN_WORDS.findall(text)) / words > 0.08


@dataclass(frozen=True)
class Cap:
    limit: int
    blocker: str
    hard: bool = False


def _hits(patterns: list[str], text: str) -> list[str]:
    found = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            if not NEGATION.search(text[max(0, match.start() - 40) : match.start()]):
                found.append(match[0])
    return found


def find_caps(job: Job, config: Config) -> list[Cap]:
    caps: list[Cap] = []
    words, blockers = config.negative_keywords, config.blockers
    text, where = f"{job.title}\n{job.description}", region(job.location)
    remote, office_days = workplace(job)
    # One day above the limit is still "roughly" the limit.
    frequent = office_days is not None and office_days > config.preferences.work_model.max_office_days_per_month + 1

    def hard(label: str) -> None:
        caps.append(Cap(blockers.hard_cap, label, hard=True))

    def soft(rule: Rule, detail: str = "") -> None:
        if blocker := blockers.rule(rule):
            caps.append(Cap(blocker.cap, blocker.label + (f": {detail}" if detail else "")))

    if _hits(words.us_clearance, text):
        hard("Security clearance required")
    if where != "eu" and US_ONLY.search(job.description):
        hard("US work authorization or residence required")
    elif where == "us" and remote == "remote":
        hard("US-only remote")
    elif where in ("us", "other"):
        if frequent:
            hard("Frequent on-site outside the EU")
        else:
            soft("outside_eu")
    elif frequent:
        soft("frequent_onsite")

    title_hit = _hits(words.industry, job.title)
    body_hits = _hits(words.industry, job.description)
    if title_hit or len(body_hits) >= 2:
        soft("industry", (title_hit or body_hits)[0].lower())
    if requires_german(text):
        soft("german_fluency")

    lines = sentences(job.description)
    if _hits(words.payroll, job.title) or any(
        _hits(words.payroll, s) and re.search(r"experience|implementation", s, re.I) and REQUIRED.search(s)
        and not OPTIONAL.search(s) for s in lines
    ):  # fmt: skip
        soft("payroll")
    if _hits(words.junior_title, job.title):
        soft("junior")
    if any(
        _hits(words.top_consulting, s) and not OPTIONAL.search(s) and not re.search(r"\bor\b.{3,}", s, re.I)
        for s in lines
    ):
        soft("top_consulting")
    return caps


VERDICTS: list[Verdict] = ["no", "maybe", "yes", "strong_yes"]


def verdict_for(score: int) -> Verdict:
    return "strong_yes" if score >= 85 else "yes" if score >= 70 else "maybe" if score >= 45 else "no"


def apply_caps(score: Score, job: Job, config: Config) -> Score:
    """Enforce the caps, whatever the scorer said, and keep verdict and URL consistent."""
    caps = find_caps(job, config)
    total = min([score.overall_score, *(cap.limit for cap in caps)])
    verdict = min(score.verdict, verdict_for(total), key=VERDICTS.index)
    if any(cap.hard for cap in caps):
        verdict = "no"
    if verdict == "no":  # a "no" from the scorer must not sit in the digest with a high number
        total = min(total, 44)
    chance = score.interview_chance
    if chance is not None:  # a capped job cannot be a likely interview
        chance = min([chance, *(cap.limit for cap in caps)])
    known = " ".join(score.blockers).lower()
    added = [cap.blocker for cap in caps if cap.blocker.lower() not in known]
    return score.model_copy(update={
        "overall_score": total, "verdict": verdict, "blockers": added + score.blockers, "apply_url": job.url,
        "interview_chance": chance,
    })  # fmt: skip
