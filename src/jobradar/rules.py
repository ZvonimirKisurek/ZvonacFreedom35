"""Deterministic checks: location, salary, language, and the score caps built on them."""

import re
from dataclasses import dataclass

from .config import Config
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
AMOUNT = r"(\d{1,3}(?:[.,\s]\d{3})+|\d+(?:[.,]\d+)?)\s?(k\b)?"
SYMBOL = r"(€|EUR|\$|USD|£|GBP|CHF|PLN)"
SALARY = re.compile(rf"(?:{SYMBOL}\s?{AMOUNT}(?:\s?(?:-|–|—|to|bis)\s?{SYMBOL}?\s?{AMOUNT})?)|"
                    rf"(?:{AMOUNT}\s?(?:(?:-|–|—|to|bis)\s?{AMOUNT})?\s?{SYMBOL})", re.I)  # fmt: skip
SALARY_WORDS = re.compile(r"salary|compensation|gehalt|base pay|pay range|annual|per (year|month)|/ ?(yr|year|month)|p\.a\.|brutto|gross|OTE", re.I)
MONTHLY = re.compile(r"per month|/ ?month|monthly|pro monat|monatlich", re.I)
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
    if re.search(r"\b(fully|100 ?%|full) remote\b|\bremote[- ]first\b|\bwork from anywhere\b", description, re.I):
        return "remote"
    if re.search(r"\bhybrid (work|role|model|setup|position|schedule|office)", description, re.I):
        return "hybrid"
    return "unknown"


def salary_eur(text: str, rates: dict[str, float]) -> int | None:
    """Top of the stated yearly salary range in EUR, or None. Only reads lines about pay."""
    best = None
    codes = {"€": "EUR", "$": "USD", "£": "GBP"}
    for line in sentences(text):
        for match in SALARY.finditer(line):
            g = match.groups()
            symbol = g[0] or g[10]
            pairs = [(g[1], g[2]), (g[4], g[5])] if g[0] else [(g[6], g[7]), (g[8], g[9])]
            is_range = all(number for number, _ in pairs)
            around = line[max(0, match.start() - 60) : match.end() + 25]
            if not is_range and not SALARY_WORDS.search(around):
                continue
            rate = rates.get(codes.get(symbol, symbol.upper()))
            if rate is None:
                continue
            thousands = any(k for _, k in pairs)
            for number, _ in pairs:
                if not number:
                    continue
                if re.search(r"[.,\s]\d{3}\b", number):
                    value = float(re.sub(r"\D", "", number))
                else:
                    value = float(number.replace(",", ".")) * (1000 if thousands else 1)
                if MONTHLY.search(line[match.end() : match.end() + 25]) and 1000 <= value < 30000:
                    value *= 12
                euros = round(value * rate)
                if 15_000 <= euros <= 1_000_000:  # less is a bonus, a budget or a stipend
                    best = max(best or 0, euros)
    return best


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
    caps, words, limits = [], config.negative_keywords, config.caps
    text, where = f"{job.title}\n{job.description}", region(job.location)
    remote = job.remote if job.remote != "unknown" else detect_remote(job.location, job.title, job.description)

    if _hits(words.us_clearance, text):
        caps.append(Cap(limits.us_only, "Security clearance required", hard=True))
    if where != "eu" and US_ONLY.search(job.description):
        caps.append(Cap(limits.us_only, "US work authorization or residence required", hard=True))
    elif where == "us" and remote == "remote":
        caps.append(Cap(limits.us_only, "US-only remote", hard=True))
    elif where in ("us", "other") and remote != "remote":
        caps.append(Cap(limits.onsite_outside_eu, "On-site outside the EU, no remote option"))
    elif where == "other":
        caps.append(Cap(limits.onsite_outside_eu, "Remote, but tied to a location outside the EU"))

    title_hit = _hits(words.industry, job.title)
    body_hits = _hits(words.industry, job.description)
    if title_hit or len(body_hits) >= 2:
        caps.append(Cap(limits.industry, f"Excluded industry: {(title_hit or body_hits)[0].lower()}"))
    if requires_german(text):
        caps.append(Cap(limits.german_fluency, "German spoken fluency required"))

    lines = sentences(job.description)
    if _hits(words.payroll, job.title) or any(
        _hits(words.payroll, s) and re.search(r"experience|implementation", s, re.I) and REQUIRED.search(s)
        and not OPTIONAL.search(s) for s in lines
    ):  # fmt: skip
        caps.append(Cap(limits.payroll, "Payroll domain experience required"))
    if _hits(words.junior_title, job.title):
        caps.append(Cap(limits.junior_or_low_pay, "Junior or associate level"))
    salary = salary_eur(job.description, config.eur_rates)
    if salary and salary < config.salary_floor_eur:
        caps.append(Cap(limits.junior_or_low_pay, f"Stated salary tops out near €{salary:,}"))
    operator = re.search(r"\boperators?\b|startup experience|start-up experience", text, re.I)
    if not operator and any(
        _hits(words.top_consulting, s) and not OPTIONAL.search(s) and not re.search(r"\bor\b.{3,}", s, re.I)
        for s in lines
    ):
        caps.append(Cap(limits.top_consulting, "Top-tier consulting or PE background required"))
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
    known = " ".join(score.blockers).lower()
    added = [cap.blocker for cap in caps if cap.blocker.lower() not in known]
    return score.model_copy(update={
        "overall_score": total, "verdict": verdict, "blockers": added + score.blockers, "apply_url": job.url,
    })  # fmt: skip
