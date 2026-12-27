"""Decide whether a posting is relevant, what level it is, and the free fit score.

Everything here is plain keyword logic, so it is fast and costs nothing. Claude
scoring (score.py) refines the ranking for the most promising jobs.
"""

import re
import time

# ── Title filters ────────────────────────────────────────────────────────────

_SW_TITLE = re.compile(
    r"software|developer|\bswe\b|\bsde\b|full[- ]?stack|back[- ]?end|front[- ]?end|"
    r"\bweb\b|platform|infrastructure|devops|dev ops|site reliability|\bsre\b|cloud|"
    r"machine learning|\bml\b|\bai\b|artificial intelligence|data engineer|data scien|"
    r"security engineer|cyber|application (?:engineer|developer)|mobile|\bios\b|android|"
    r"firmware|embedded software|programmer|computer science|graphics|"
    r"game (?:dev|engineer|programmer)|tools? engineer|automation engineer|"
    r"test automation|\bsdet\b|\bqa engineer|research engineer|product engineer|"
    r"forward deployed|founding engineer|systems software|"
    r"(?:engineering|technology|tech|computer|it|software|coding) (?:intern|co-?op|apprentice)|"
    r"(?:intern|co-?op),? (?:engineering|software|technology)",
    re.I,
)

# Seniority words. Dropped everywhere except at companies on your Connections list, where a
# senior or staff role is kept and judged by the years it actually asks for.
_SENIORITY = re.compile(
    r"\bsenior\b|\bsr\.?\b|\bstaff\b|principal|\blead\b|distinguished|\bfellow\b|"
    r"group product|senior manager|\biii\b|\biv\b",
    re.I,
)
# "Architect" is senior for software titles, but "Solutions Architect" is an ordinary people-track role.
_SW_ARCHITECT = re.compile(r"architect", re.I)
_EXCLUDE_TITLE = re.compile(
    r"\bmanager\b|\bmgr\b|director|head of|\bvp\b|vice president|"
    r"sales|account executive|recruit|marketing|counsel|attorney|paralegal|nurse|"
    r"technician|mechanic|accountant|customer success|support specialist|"
    r"advocate|evangelist|developer relations|devrel",
    re.I,
)

# Second track: people-facing technical roles (project / program / product
# management, sales and solutions engineering, implementation, consulting).
_PEOPLE_TITLE = re.compile(
    r"project manag|program manag|product manag|\bapm\b|\btpm\b|"
    r"project (?:coordinator|analyst|associate|assistant|specialist)|"
    r"program (?:coordinator|analyst|associate|assistant|specialist)|"
    r"scrum master|agile coach|delivery (?:manager|associate|consultant)|"
    r"sales engineer|solutions? (?:engineer|consultant|architect|specialist|analyst)|pre-?sales|"
    r"customer engineer|technical account manag|customer success (?:engineer|manager)|"
    r"implementation (?:engineer|consultant|specialist|manager|analyst)|"
    r"onboarding (?:engineer|specialist|manager)|"
    r"(?:technical|technology|associate|it) consultant|consulting (?:analyst|associate)|"
    r"developer (?:advocate|relations|evangelist)|devrel|technical trainer|"
    r"product (?:owner|operations|analyst|specialist)|deployment strategist|"
    r"technology (?:leadership|rotational)|rotational program|leadership development program",
    re.I,
)
_PEOPLE_EXCLUDE = re.compile(
    r"director|head of|\bvp\b|vice president|"
    r"account executive|sales development|business development|\bsdr\b|\bbdr\b|recruit|"
    r"construction|facilit|civil|mechanical|electrical|clinical|nurs|real estate|"
    r"capital project|manufacturing|supply chain|procurement|hvac|mining|pharma",
    re.I,
)
_SENIOR = re.compile(
    r"\bsenior\b|\bsr\.?\b|\bstaff\b|principal|\blead\b|director|head of|\bvp\b|"
    r"vice president|distinguished|\bfellow\b|group product|senior manager|"
    r"engineering manager|\biii\b|\biv\b",
    re.I,
)

_INTERN = re.compile(
    r"\bintern(?:ship)?s?\b|\bco-?op\b|\bstudent\b|\bapprentice|"
    r"\b(?:summer|fall|spring|winter|autumn) 20\d\d\b",
    re.I,
)
_NEWGRAD = re.compile(
    r"new[- ]grad|new graduate|\bgraduate\b|university grad|recent grad|college grad|"
    r"early[- ]career|entry[- ]level|\bjunior\b|\bjr\.?\b|\bassociate\b|"
    r"\b(?:engineer|developer|sde|swe|programmer|manager|consultant|architect)\s*(?:i|1)\b(?![\w.])|"
    r"\blevel 1\b|\bgrad\b|campus|class of 20\d\d|university|residency|"
    r"\bapm\b|coordinator|\bassistant\b|rotational|leadership development",
    re.I,
)
_MID_TITLE = re.compile(r"\b(?:engineer|developer|sde|swe|manager|consultant)\s*(?:ii|2)\b", re.I)


def track_of(title, any_level=False):
    """'swe' for software engineering, 'people' for PM / sales-engineering style roles,
    or None if the title is neither. any_level keeps senior / staff titles."""
    t = title or ""
    if not any_level and _SENIORITY.search(t):
        return None
    if _SW_TITLE.search(t) and not _EXCLUDE_TITLE.search(t) and (any_level or not _SW_ARCHITECT.search(t)):
        return "swe"
    if _PEOPLE_TITLE.search(t) and not _PEOPLE_EXCLUDE.search(t):
        return "people"
    return None


def relevant_title(title, any_level=False):
    return track_of(title, any_level) is not None


# ── Level / experience / clearance ──────────────────────────────────────────

_YEARS = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?years?"
    r"(?:[^.\n]{0,60}?)(?:experience|exp\b|industry|professional|working)",
    re.I,
)


_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split())}
_WORD_THEN_DIGITS = re.compile(r"\b(?:" + "|".join(_NUMBER_WORDS) + r")\s*\((\d{1,2}\+?)\)", re.I)
_DIGITS_IN_PARENS = re.compile(r"\((\d{1,2}\+?)\)(?=\s*(?:\+|plus)?\s*(?:-|–|to)?\s*\d{0,2}\s*\+?\s*years?)", re.I)
_WORD_YEARS = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")(?=\s*(?:\+|plus)?\s*(?:-|–|to)?\s*\w*\s*\+?\s*years?)", re.I)


def _spell_out_numbers(d):
    """'Eight (8) years', '(8) years' and 'eight years' all become '8 years'."""
    d = _WORD_THEN_DIGITS.sub(r"\1", d)
    d = _DIGITS_IN_PARENS.sub(r"\1", d)
    return _WORD_YEARS.sub(lambda m: str(_NUMBER_WORDS[m.group(1).lower()]), d)


_YEAR_WORD = re.compile(r"years?", re.I)


def years_required(desc):
    """Smallest 'N years of experience' requirement in the description, if any.
    Only the text around each "year" is read, which keeps this fast on long descriptions."""
    d = desc or ""
    found = []
    for y in _YEAR_WORD.finditer(d):
        start = max(0, y.start() - 40)
        while start > 0 and not d[start - 1].isspace():   # don't cut "15" down to "5"
            start -= 1
        for m in _YEARS.finditer(_spell_out_numbers(d[start: y.end() + 90])):
            n = int(m.group(1))
            if 0 < n <= 15:
                found.append(n)
    return min(found) if found else None


_CLEAR_REQ = re.compile(
    r"(?:active|current|existing|must (?:have|possess|hold)|requires? an?)\s+"
    r"(?:(?:u\.?s\.?|dod|top|ts|secret|ts/sci|government|federal)[\s/-]*)*"
    r"(?:security )?clearance|clearance (?:is )?required|ts/sci",
    re.I,
)
_CLEAR_ANY = re.compile(r"clearance", re.I)


def clearance(desc):
    d = desc or ""
    if _CLEAR_REQ.search(d):
        return "required"
    if _CLEAR_ANY.search(d):
        return "obtainable"
    return None


def level_of(title, desc="", terms=()):
    t = title or ""
    if _SENIOR.search(t):
        return "senior"
    if _INTERN.search(t) or any(_INTERN.search(x or "") for x in terms):
        return "intern"
    if _NEWGRAD.search(t):
        return "newgrad"
    if _MID_TITLE.search(t):
        return "mid"
    d = (desc or "")[:4000]
    if re.search(r"new grad|recent graduate|early career|entry[- ]level|graduating in 20", d, re.I):
        return "newgrad"
    return "unspecified"


# ── Location ─────────────────────────────────────────────────────────────────

_WA = re.compile(
    r"\bwa\b|(?<!fort )\bwashington\b(?!,?\s*(?:d\.?\s?c\b|district|-?\s*dc\b))|"
    r"\b(?:seattle|bellevue|redmond|kirkland|bellingham|everett|bothell|tacoma|renton|tukwila|"
    r"issaquah|lynnwood|olympia|spokane|richland|vancouver, wa|woodinville|mukilteo|kent, wa|federal way)\b",
    re.I,
)
_REMOTE = re.compile(r"remote|anywhere|distributed|work from home|wfh", re.I)
_NON_US = re.compile(
    r"canada|toronto|vancouver, bc|montreal|ontario|united kingdom|\buk\b|london|"
    r"england|ireland|dublin|germany|berlin|munich|france|paris|netherlands|amsterdam|"
    r"spain|madrid|barcelona|portugal|lisbon|poland|warsaw|india|bangalore|bengaluru|"
    r"hyderabad|pune|mumbai|delhi|gurgaon|chennai|singapore|japan|tokyo|china|"
    r"shanghai|beijing|hong kong|taiwan|taipei|korea|seoul|australia|sydney|"
    r"melbourne|israel|tel aviv|brazil|são paulo|sao paulo|mexico|argentina|"
    r"colombia|philippines|vietnam|switzerland|zurich|sweden|stockholm|denmark|"
    r"norway|finland|italy|milan|romania|czech|prague|hungary|budapest|emea|apac|latam|"
    r"europe|\bemea\b|ukraine|serbia|turkey|istanbul|egypt|nigeria|kenya|south africa|"
    r"new zealand|indonesia|malaysia|thailand|pakistan|uae|dubai|saudi|kuala lumpur|wilayah|"
    r"ottawa|\byow\b|calgary|edmonton|waterloo|quebec|mississauga|winnipeg|halifax|"
    r", (?:on|bc|qc|ab)\b(?!-)|krak[oó]w|wroc[lł]aw|cluj|bucharest|manila|cebu|ho chi minh|"
    r"hanoi|bogot[aá]|medell[ií]n|guadalajara|monterrey|buenos aires|santiago|\blima\b|"
    r"cairo|lagos|nairobi|cape town|johannesburg|riyadh|doha|haifa|herzliya|kyiv|lviv|"
    r"belgrade|sofia|athens|vienna|brussels|copenhagen|oslo|helsinki|tallinn|riga|vilnius|"
    r"edinburgh|manchester|glasgow|belfast|cork|galway|luxembourg|reykjavik|costa rica|"
    r"san jos[eé], costa|uruguay|montevideo|chile|peru|ecuador|guatemala|jamaica",
    re.I,
)
_US = re.compile(
    r"united states|\busa?\b|u\.s\.|\b(?:al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|"
    r"ky|la|me|md|ma|mi|mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|"
    r"tx|ut|vt|va|wa|wv|wi|wy|dc)\b|new york|nyc|san francisco|bay area|los angeles|"
    r"boston|austin|chicago|denver|atlanta|portland|san diego|san jose|palo alto|"
    r"mountain view|sunnyvale|menlo park|washington,? d\.?c|arlington|huntsville",
    re.I,
)


# ── Commutable from home (Kirkland, WA: about a 45 minute drive) ────────────

HOME_LABEL = "Kirkland"
COMMUTE_CITIES = (
    # Eastside
    "kirkland", "bellevue", "redmond", "bothell", "woodinville", "kenmore", "sammamish", "issaquah",
    "newcastle", "mercer island", "medina", "clyde hill", "yarrow point", "hunts point", "duvall",
    "carnation", "fall city", "snoqualmie", "north bend", "totem lake", "canyon park", "eastside",
    # Seattle and north/south King County
    "seattle", "shoreline", "lake forest park", "renton", "tukwila", "seatac", "burien", "kent",
    "des moines", "normandy park", "auburn", "maple valley", "covington", "federal way", "puget sound",
    # Snohomish County
    "lynnwood", "edmonds", "mountlake terrace", "brier", "mill creek", "mukilteo", "everett",
    "paine field", "snohomish", "lake stevens", "marysville", "monroe",
)
# Names that only mean the Seattle area; every other city also needs "WA"/"Washington"
# nearby (Bellevue NE, Redmond OR, Everett MA, Kent OH, Auburn AL, Monroe LA...).
_UNIQUE_CITIES = {"seattle", "bothell", "woodinville", "issaquah", "sammamish", "mukilteo", "lynnwood",
                  "tukwila", "seatac", "mountlake terrace", "lake forest park", "snoqualmie", "totem lake",
                  "puget sound", "paine field"}
_WA_MARK = re.compile(r"\bwa\b|washington(?!,?\s*(?:d\.?\s?c|district))", re.I)
_PARTS = re.compile(r"[;|]|\s/\s|\n|\bor\b", re.I)


def _city_rx(cities):
    return re.compile(r"\b(" + "|".join(re.escape(c) for c in sorted(cities, key=len, reverse=True)) + r")\b", re.I)


_COMMUTE_RX = _city_rx(COMMUTE_CITIES)


def near_home(location, extra_cities=()):
    """True if any of the job's locations is within about 45 minutes of Kirkland, WA."""
    rx = _city_rx(COMMUTE_CITIES + tuple(c.lower() for c in extra_cities)) if extra_cities else _COMMUTE_RX
    for part in _PARTS.split(location or ""):
        for m in rx.finditer(part):
            if m.group(1).lower() in _UNIQUE_CITIES or _WA_MARK.search(part) or _WA_MARK.search(location):
                if re.search(r"washington,?\s*d\.?\s?c", part, re.I):
                    continue
                return True
    return False


def location_class(location, remote=False):
    """One of: wa, remote_us, us, non_us, unknown."""
    loc = location or ""
    if _WA.search(loc) and not re.search(r"washington,?\s*(?:d\.?\s?c\b|district)", loc, re.I):
        return "wa"
    is_remote = remote or bool(_REMOTE.search(loc))
    non_us = bool(_NON_US.search(loc))
    us = bool(_US.search(loc))
    if non_us and not us:
        return "non_us"
    if is_remote:
        return "remote_us"
    if us:
        return "us"
    return "unknown"


# ── Free fit score ───────────────────────────────────────────────────────────

SKILLS = {
    # skill: (regex, weight)
    "C#": (r"c#|\.net\b|asp\.net|dotnet", 4),
    "TypeScript": (r"typescript|\bts\b", 4),
    "React": (r"\breact\b|next\.js|nextjs", 4),
    "Node.js": (r"node\.?js|\bnode\b", 3),
    "JavaScript": (r"javascript|\bjs\b", 3),
    "Python": (r"python", 3),
    "Java": (r"\bjava\b(?!script)", 2),
    "SQL": (r"\bsql\b|postgres|mysql|sqlite|database", 2),
    "AWS": (r"\baws\b|amazon web services|cloudflare|firebase", 2),
    "Docker": (r"docker|container", 1),
    "Go": (r"\bgolang\b|\bgo\b(?= |,)", 1),
    "C/C++": (r"\bc\+\+|\bc\b(?=,| and| or)", 2),
    "ML": (r"pytorch|machine learning|deep learning|numpy", 2),
    "Graphics": (r"webgl|opengl|graphics|rendering|gpu", 2),
    "Linux": (r"linux|bash|unix", 1),
    "CI/CD": (r"ci/cd|github actions|continuous integration|unit test", 1),
    "Security": (r"security|privacy|authentication", 1),
}
_SKILL_RX = {k: (re.compile(rx, re.I), w) for k, (rx, w) in SKILLS.items()}

# Signals for the people track: technical background plus working with people.
PEOPLE_SKILLS = {
    "technical background": (r"computer science|technical background|engineering degree|software development|"
                             r"\bsdlc\b|\bapis?\b|saas|cloud|developer", 4),
    "customers / stakeholders": (r"stakeholder|client|customer|partner|cross-functional", 3),
    "communication": (r"communicat|present|demo|explain|storytell|written and verbal", 3),
    "Agile": (r"agile|scrum|sprint|kanban|jira", 3),
    "teaching / training": (r"teach|train|mentor|workshop|enablement|onboard", 3),
    "requirements / docs": (r"requirement|documentation|specification|user stor", 2),
    "planning": (r"roadmap|timeline|schedule|milestone|prioriti|deliver", 2),
    "research": (r"user research|interview|usability|discovery", 2),
    "code": (r"python|javascript|typescript|\bsql\b|c#|\.net|react", 2),
}
_PEOPLE_SKILL_RX = {k: (re.compile(rx, re.I), w) for k, (rx, w) in PEOPLE_SKILLS.items()}
_PEOPLE_CORE = re.compile(
    r"technical (?:program|project|product)|sales engineer|solutions engineer|associate product|"
    r"\bapm\b|product manag|program manag|project manag|customer engineer|implementation|developer (?:advocate|relations)",
    re.I,
)
_QUOTA = re.compile(r"\bquota\b|cold call|commission|\bote\b|on-target earnings|prospecting", re.I)
_PMP = re.compile(r"\bpmp\b[^.\n]{0,40}(?:required|must)|(?:required|must)[^.\n]{0,40}\bpmp\b", re.I)

_INTEREST = re.compile(
    r"aerospace|spacecraft|space\b|rocket|satellite|launch vehicle|defense|"
    r"national security|energy|fusion|nuclear|power grid|renewable|optics|photonics|"
    r"developer tools|devtools|cybersecurity|usable security|privacy|game|healthcare|"
    r"nonprofit|education|accessibility",
    re.I,
)
_CORE_TITLE = re.compile(r"software|developer|full[- ]?stack|back[- ]?end|front[- ]?end|\bweb\b|\bswe\b|\bsde\b", re.I)
_PAST_SEASON = re.compile(r"\b20(?:1\d|2[0-5])\b|\b(?:summer|spring|fall|winter|autumn) 2026\b", re.I)


def free_fit(job, prefs=None):
    """Return (score 0-100, list of short reasons). Ignores freshness and crowd size."""
    prefs = prefs or {}
    title = job.get("title") or ""
    desc = job.get("description") or ""
    text = f"{title}\n{desc}"
    level = job.get("level") or level_of(title, desc)
    score = 35.0
    why = []

    if level in ("intern", "newgrad"):
        score += 18
        why.append("intern" if level == "intern" else "new grad / entry")
    elif level == "mid":
        score -= 8
    elif level == "senior":
        score -= 40
        why.append("senior")

    yrs = job.get("years_req")
    if yrs is None:
        yrs = years_required(desc)
    if yrs is not None:
        if yrs >= 5:
            score -= 30
            why.append(f"{yrs}+ yrs")
        elif yrs >= 3:
            score -= 15
            why.append(f"{yrs}+ yrs")
        elif yrs <= 1 and level == "unspecified":
            score += 8

    people = job.get("track") == "people"
    if (_PEOPLE_CORE if people else _CORE_TITLE).search(title):
        score += 8
    if people and _QUOTA.search(desc):
        score -= 8
        why.append("quota sales")
    if people and _PMP.search(desc):
        score -= 10
        why.append("PMP required")

    matched = []
    pts = 0
    for name, (rx, w) in (_PEOPLE_SKILL_RX if people else _SKILL_RX).items():
        if rx.search(title):
            pts += w * 2
            matched.append(name)
        elif desc and rx.search(desc):
            pts += w
            matched.append(name)
    score += min(pts, 15)
    if matched:
        why.append(", ".join(matched[:4]))

    loc = job.get("loc_class") or location_class(job.get("location"), job.get("remote"))
    score += {"wa": 10, "remote_us": 7, "us": 2, "non_us": -35, "unknown": 0}[loc]
    if loc == "wa":
        why.append("Washington")
    elif loc == "remote_us":
        why.append("remote")
    elif loc == "non_us":
        why.append("outside US")

    clr = job.get("clearance") if "clearance" in job else clearance(desc)
    if clr == "required":
        score -= 10
        why.append("clearance required")

    if _INTEREST.search(f"{job.get('company', '')} {text[:3000]}"):
        score += 5

    if _PAST_SEASON.search(title) or any(_PAST_SEASON.search(t or "") for t in job.get("terms") or ()):
        score -= 25
        why.append("past season")

    company = (job.get("company") or "").lower()
    if company and company in {c.lower() for c in prefs.get("liked_companies", [])}:
        score += 10
    if company and company in {c.lower() for c in prefs.get("disliked_companies", [])}:
        score -= 15

    return max(0, min(100, round(score))), why


def freshness_bonus(posted_at, first_seen, now=None):
    now = now or time.time()
    t = posted_at or first_seen
    if not t:
        return 0
    days = (now - t) / 86400
    if days < 2:
        return 10
    if days < 7:
        return 6
    if days < 14:
        return 3
    if days > 45:
        return -8
    return 0
