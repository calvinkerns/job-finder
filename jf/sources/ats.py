"""Applicant-tracking-system job boards: Greenhouse, Lever, Ashby, Workday,
SmartRecruiters, Workable, Recruitee, and Taleo Business Edition. Most are free public
JSON feeds; Taleo is plain web pages (used by Costco, among others). Eleven more systems
(Oracle Cloud, BambooHR, Rippling, JazzHR...) are in ats_more.py.

Also: turning any job URL into (a) the board it belongs to, so we can watch
that company directly, and (b) a stable job id, so the same job found through
two sources is stored once.
"""

import html
import http.cookiejar
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import classify, net
from ..text import strip_html
from . import ats_more
from .common import MAX_DETAILS, Budget as _Budget, iso as _iso, place as _place  # noqa: F401 (MAX_DETAILS: used by callers)

# ── URL parsing ─────────────────────────────────────────────────────────────

_GH_BOARD = re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)", re.I)
_GH_FOR = re.compile(r"greenhouse\.io/[^\s\"']*[?&]for=([A-Za-z0-9_-]+)", re.I)
_GH_JOB = re.compile(r"greenhouse\.io/[A-Za-z0-9_-]+/jobs/(\d+)|[?&](?:gh_jid|token)=(\d+)", re.I)
_LEVER = re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)(?:/([0-9a-f-]{36}))?", re.I)
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)(?:/([0-9a-f-]{36}))?", re.I)
_WORKDAY = re.compile(
    r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)(/job/[^?#\s\"']+)?",
    re.I,
)
_SMARTR = re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)(?:/(\d+))?", re.I)
_AMAZON = re.compile(r"amazon\.jobs/(?:[a-z]{2}/)?jobs/(\d+)", re.I)
_WORKABLE = re.compile(r"(?:apply\.workable\.com/(?!api/|j/)([A-Za-z0-9_-]+)|//(?!apply\.)([A-Za-z0-9_-]+)\.workable\.com)(?:/j/([A-Z0-9]{6,12}))?", re.I)
_RECRUITEE = re.compile(r"//([A-Za-z0-9_-]+)\.recruitee\.com(?:/o/([A-Za-z0-9_-]+))?", re.I)
# Taleo Business Edition, e.g. phf.tbe.taleo.net/phf02/ats/careers/v2/viewRequisition?org=COSTCO&cws=41&rid=11001
_TALEO = re.compile(r"//([a-z0-9]+)\.tbe\.taleo\.net/([a-z0-9]+)/ats/careers/[^\s\"']*?[?&]org=([A-Za-z0-9_-]+)", re.I)

_BAD_SLUGS = {"embed", "jobs", "job", "api", "v1", "careers", "search", "wday", "login", "en-us", "apply", "www"}


def board_from_url(url):
    """(ats, slug, extra) for the company board a job URL lives on, or None."""
    if not url:
        return None
    m = _GH_FOR.search(url) or _GH_BOARD.search(url)
    if m and m.group(1).lower() not in _BAD_SLUGS:
        return ("greenhouse", m.group(1).lower(), {})
    m = _LEVER.search(url)
    if m and m.group(1).lower() not in _BAD_SLUGS:
        return ("lever", m.group(1), {})
    m = _ASHBY.search(url)
    if m and m.group(1).lower() not in _BAD_SLUGS:
        return ("ashby", urllib.parse.unquote(m.group(1)), {})
    m = _WORKDAY.search(url)
    if m and m.group(3).lower() not in _BAD_SLUGS:
        tenant, wd, site = m.group(1).lower(), m.group(2).lower(), m.group(3)
        return ("workday", f"{tenant}/{site}", {"host": f"{tenant}.{wd}.myworkdayjobs.com", "tenant": tenant, "site": site})
    m = _SMARTR.search(url)
    if m and m.group(1).lower() not in _BAD_SLUGS:
        return ("smartrecruiters", m.group(1), {})
    m = _WORKABLE.search(url)
    if m and (m.group(1) or m.group(2) or "").lower() not in _BAD_SLUGS:
        return ("workable", (m.group(1) or m.group(2)).lower(), {})
    m = _RECRUITEE.search(url)
    if m and m.group(1).lower() not in _BAD_SLUGS:
        return ("recruitee", m.group(1).lower(), {})
    m = _TALEO.search(url)
    if m:
        cws = re.search(r"[?&]cws=(\d+)", url)
        org, cws = m.group(3).upper(), cws.group(1) if cws else "1"
        return ("taleo", f"{org}/{cws}", {"host": f"{m.group(1).lower()}.tbe.taleo.net", "path": m.group(2).lower(),
                                         "org": org, "cws": cws})
    return ats_more.board_from_url(url)


def job_key(url):
    """Stable id for a job from its URL, independent of where we found it."""
    if not url:
        return None
    m = _GH_JOB.search(url)
    if m and ("greenhouse" in url or "gh_jid" in url):
        return f"gh:{m.group(1) or m.group(2)}"
    m = _LEVER.search(url)
    if m and m.group(2):
        return f"lever:{m.group(2).lower()}"
    m = _ASHBY.search(url)
    if m and m.group(2):
        return f"ashby:{m.group(2).lower()}"
    m = _WORKDAY.search(url)
    if m and m.group(4):
        return f"wd:{m.group(1).lower()}:{m.group(4).rstrip('/').rsplit('/', 1)[-1].lower()}"
    m = _SMARTR.search(url)
    if m and m.group(2):
        return f"sr:{m.group(2)}"
    m = _AMAZON.search(url)
    if m:
        return f"amazon:{m.group(1)}"
    m = _WORKABLE.search(url)
    if m and m.group(3):
        return f"workable:{m.group(3).upper()}"
    m = _RECRUITEE.search(url)
    if m and m.group(2):
        return f"recruitee:{m.group(1).lower()}:{m.group(2).lower()}"
    m = _TALEO.search(url)
    rid = re.search(r"[?&]rid=(\d+)", url)
    if m and rid:
        return f"taleo:{m.group(3).lower()}:{rid.group(1)}"
    if "apply.careers.microsoft.com" in url or "jobs.careers.microsoft.com" in url:
        m = re.search(r"/job/(\d+)", url)
        if m:
            return f"ms:{m.group(1)}"
    return ats_more.job_key(url)


# ── Fetchers ────────────────────────────────────────────────────────────────

# Each returns (company_name_or_None, total_jobs, [job dicts]) and only keeps
# jobs whose title looks relevant. `have_desc` is a set of job ids that already
# have a description stored, so we skip re-downloading their details.


def fetch_greenhouse(slug, extra, have_desc):
    data = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    jobs = data.get("jobs", [])
    out, company, budget = [], None, _Budget(extra)
    for j in jobs:
        company = company or j.get("company_name")
        if not classify.relevant_title(j.get("title"), extra.get("any_level")):
            continue
        jid = f"gh:{j['id']}"
        desc = ""
        if jid not in have_desc and budget.take():
            try:
                d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{j['id']}", retries=1)
                desc = strip_html(d.get("content", ""))
            except (net.NotFound, net.FetchError):
                pass
        loc = (j.get("location") or {}).get("name", "")
        out.append({
            "id": jid, "company": j.get("company_name") or slug, "title": j["title"].strip(),
            "location": loc, "remote": "remote" in loc.lower(), "url": j.get("absolute_url"),
            "description": desc, "posted_at": _iso(j.get("first_published") or j.get("updated_at")),
        })
    return company, len(jobs), out


def fetch_lever(slug, extra, have_desc):
    jobs = net.get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=40)
    out = []
    for j in jobs:
        title = j.get("text", "")
        if not classify.relevant_title(title, extra.get("any_level")):
            continue
        cats = j.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or [])
        parts = [j.get("descriptionPlain") or ""]
        for lst in j.get("lists") or []:
            parts.append(lst.get("text", "") + "\n" + strip_html(lst.get("content", "")))
        parts.append(j.get("additionalPlain") or "")
        out.append({
            "id": f"lever:{j['id'].lower()}", "company": slug, "title": title.strip(), "location": loc,
            "remote": j.get("workplaceType") == "remote" or "remote" in loc.lower(),
            "url": j.get("hostedUrl"), "description": strip_html("\n\n".join(parts)),
            "posted_at": int(j["createdAt"] / 1000) if j.get("createdAt") else None,
        })
    return None, len(jobs), out


def fetch_ashby(slug, extra, have_desc):
    data = net.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(slug)}", timeout=40)
    jobs = [j for j in data.get("jobs", []) if j.get("isListed", True)]
    out = []
    for j in jobs:
        title = j.get("title", "")
        if not classify.relevant_title(title, extra.get("any_level")):
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        loc = "; ".join(x for x in locs if x)
        out.append({
            "id": f"ashby:{j['id'].lower()}", "company": slug, "title": title.strip(), "location": loc,
            "remote": bool(j.get("isRemote")), "url": j.get("jobUrl"),
            "description": strip_html(j.get("descriptionPlain") or j.get("descriptionHtml") or ""),
            "posted_at": _iso(j.get("publishedAt")),
        })
    return None, len(jobs), out


_WD_POSTED = re.compile(r"(\d+)\+? days? ago", re.I)


def _workday_posted(s, now):
    s = (s or "").lower()
    if "today" in s:
        return int(now)
    if "yesterday" in s:
        return int(now - 86400)
    m = _WD_POSTED.search(s)
    if m:
        return int(now - int(m.group(1)) * 86400)
    return None


WORKDAY_QUERIES = ("intern", "software engineer", "new grad")
# People-track searches: first page only, to keep runs fast.
WORKDAY_PEOPLE_QUERIES = ("project manager", "program manager", "product manager", "solutions engineer")
# Many companies share a few Workday server clusters (wd1, wd5, ...), which rate
# limit hard. Only a few Workday boards are fetched at a time.
_WORKDAY_SLOTS = threading.Semaphore(4)


def fetch_workday(slug, extra, have_desc):
    with _WORKDAY_SLOTS:
        return _fetch_workday(slug, extra, have_desc)


def _fetch_workday(slug, extra, have_desc):
    host, tenant, site = extra["host"], extra["tenant"], extra["site"]
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    now = time.time()
    seen, total = {}, 0
    for q in WORKDAY_QUERIES + WORKDAY_PEOPLE_QUERIES:
        # Connection companies get a deeper look (up to 100 results per search instead of 40).
        pages = 5 if extra.get("any_level") else 2
        for offset in (range(0, pages * 20, 20) if q in WORKDAY_QUERIES else (0,)):
            data = net.get_json(f"{api}/jobs", data={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": q}, retries=1)
            posts = data.get("jobPostings") or []
            total = max(total, data.get("total") or 0)
            for p in posts:
                if p.get("externalPath") and classify.relevant_title(p.get("title"), extra.get("any_level")):
                    seen[p["externalPath"]] = p
            if len(posts) < 20:
                break
    out, budget = [], _Budget(extra)
    for path, p in seen.items():
        jid = f"wd:{tenant}:{path.rstrip('/').rsplit('/', 1)[-1].lower()}"
        desc, url = "", f"https://{host}/{site}{path}"
        if jid not in have_desc and budget.take():
            try:
                info = net.get_json(f"{api}{path}", retries=1).get("jobPostingInfo", {})
                desc = strip_html(info.get("jobDescription", ""))
                url = info.get("externalUrl") or url
            except (net.NotFound, net.FetchError):
                pass
        loc = p.get("locationsText", "")
        out.append({
            "id": jid, "company": None, "title": p["title"].strip(), "location": loc,
            "remote": "remote" in (p.get("remoteType") or "").lower() or "remote" in loc.lower(),
            "url": url, "description": desc, "posted_at": _workday_posted(p.get("postedOn"), now),
        })
    return None, total, out


def fetch_smartrecruiters(slug, extra, have_desc):
    out, total, company, budget = [], 0, None, _Budget(extra)
    for q in ("intern", "software", "developer", "project manager", "sales engineer"):
        data = net.get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&q={urllib.parse.quote(q)}")
        total = max(total, data.get("totalFound") or 0)
        for p in data.get("content", []):
            jid = f"sr:{p['id']}"
            if any(o["id"] == jid for o in out) or not classify.relevant_title(p.get("name"), extra.get("any_level")):
                continue
            company = company or (p.get("company") or {}).get("name")
            loc_d = p.get("location") or {}
            loc = ", ".join(x for x in (loc_d.get("city"), loc_d.get("region"), loc_d.get("country")) if x)
            desc = ""
            if jid not in have_desc and p.get("ref") and budget.take():
                try:
                    secs = (net.get_json(p["ref"], retries=1).get("jobAd") or {}).get("sections") or {}
                    desc = strip_html("\n\n".join((secs.get(k) or {}).get("text", "") for k in ("jobDescription", "qualifications", "additionalInformation")))
                except (net.NotFound, net.FetchError):
                    pass
            out.append({
                "id": jid, "company": company or slug, "title": p["name"].strip(), "location": loc,
                "remote": bool(loc_d.get("remote")), "url": f"https://jobs.smartrecruiters.com/{slug}/{p['id']}",
                "description": desc, "posted_at": _iso(p.get("releasedDate")),
            })
    return company, total, out


# Workable's widget feed (made for companies' own sites) has every job with its description in one
# request. Its other API needs a request per 10 jobs plus one per description, and blocks us for hours.
_WORKABLE_SLOTS = threading.Semaphore(2)


def _workable(slug, **kw):
    with _WORKABLE_SLOTS:
        return net.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", **kw)


def fetch_workable(slug, extra, have_desc):
    d = _workable(slug)
    rows = {}
    for j in d.get("jobs") or []:   # one row per location
        rows.setdefault(j["shortcode"].upper(), (j, []))[1].append(_workable_place(j))
    out = []
    for code, (j, locs) in rows.items():
        title = j.get("title") or ""
        if not classify.relevant_title(title, extra.get("any_level")):
            continue
        out.append({
            "id": f"workable:{code}", "company": None, "title": title.strip(),
            "location": "; ".join(dict.fromkeys(l for l in locs if l)), "remote": bool(j.get("telecommuting")),
            "url": f"https://apply.workable.com/{slug}/j/{code}/", "description": strip_html(j.get("description")),
            "posted_at": _iso(j.get("published_on") or j.get("created_at")),
        })
    return d.get("name"), len(rows), out


def _workable_place(j):
    return _place(j.get("city"), j.get("state"), j.get("country"))


def fetch_recruitee(slug, extra, have_desc):
    offers = net.get_json(f"https://{slug}.recruitee.com/api/offers/").get("offers") or []
    out, company = [], None
    for o in offers:
        company = company or o.get("company_name")
        title = o.get("title") or ""
        if o.get("status", "published") != "published" or not classify.relevant_title(title, extra.get("any_level")):
            continue
        posted = o.get("published_at") or o.get("created_at") or ""
        out.append({
            "id": f"recruitee:{slug}:{(o.get('slug') or str(o.get('id'))).lower()}", "company": o.get("company_name"),
            "title": title.strip(), "location": o.get("location") or _place(o.get("city"), o.get("country")),
            "remote": bool(o.get("remote")), "url": o.get("careers_url"),
            "description": strip_html((o.get("description") or "") + "\n\n" + (o.get("requirements") or "")),
            "posted_at": _iso(posted.replace(" UTC", "+00:00").replace(" ", "T", 1)),
        })
    return company, len(offers), out


# Taleo Business Edition has no JSON feed: the job list is web pages of 10, and the
# next page is remembered by a session cookie. Each posting page carries its details
# as structured data (JSON-LD).
_TALEO_ROW = re.compile(
    r'<a href="([^"]*viewRequisition[^"]*)" class="viewJobLink">([^<]*)</a></h4>\s*'
    r'(?:<div tabindex="0" >([^<]*)</div>\s*)?(?:<div tabindex="0" >([^<]*)</div>)?', re.S)
_TALEO_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
TALEO_MAX_PAGES = 40


def fetch_taleo(slug, extra, have_desc):
    base = f"https://{extra['host']}/{extra['path']}/ats/careers/v2"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
                                         urllib.request.HTTPSHandler(context=net._ssl_context()))
    hdrs = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

    def get(url):
        try:
            with opener.open(urllib.request.Request(url, headers=hdrs), timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                raise net.NotFound(url) from None
            raise net.FetchError(f"HTTP {e.code} for {url}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise net.FetchError(f"{type(e).__name__} for {url}: {e}") from None

    rows, page = {}, get(f"{base}/searchResults?org={extra['org']}&cws={extra['cws']}")
    if "viewJobLink" not in page and "oracletaleocwsv2" not in page:
        raise net.NotFound(base)
    for n in range(1, TALEO_MAX_PAGES + 1):
        found = _TALEO_ROW.findall(page)
        for url, title, _dept, loc in found:
            url = html.unescape(url)
            rows.setdefault(url, (html.unescape(title).strip(), html.unescape(loc or "").strip()))
        if len(found) < 10:
            break
        page = get(f"{base}/searchResults?next&rowFrom={n * 10}&act=null&sortColumn=null&sortOrder=null")

    out, company, budget = [], None, _Budget(extra)
    for url, (title, loc) in rows.items():
        if not classify.relevant_title(title, extra.get("any_level")):
            continue
        jid = job_key(url)
        desc, posted = "", None
        if jid not in have_desc and budget.take():
            try:
                m = _TALEO_LD.search(get(url))
                d = json.loads(m.group(1)) if m else {}
                desc = strip_html(d.get("description") or "")
                posted = _iso((d.get("datePosted") or "")[:10] or None)
                company = company or (d.get("hiringOrganization") or {}).get("name")
            except (net.NotFound, net.FetchError, ValueError):
                pass
        out.append({"id": jid, "company": None, "title": title, "location": loc,
                    "remote": "remote" in loc.lower(), "url": url, "description": desc, "posted_at": posted})
    return company, len(rows), out


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workday": fetch_workday,
    "smartrecruiters": fetch_smartrecruiters,
    "workable": fetch_workable,
    "recruitee": fetch_recruitee,
    "taleo": fetch_taleo,
    **ats_more.FETCHERS,
}

READABLE = ("Workday, Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, Taleo, Oracle Cloud, BambooHR, "
            "Rippling, Breezy, Pinpoint, Teamtailor, UKG, JazzHR, Jobvite, Paylocity or ADP")

# Boards that return every open job in one listing. A job missing from one of these
# has really been taken down. Workday and SmartRecruiters are searched (a few pages
# per query), so a missing job may just have dropped off the results.
COMPLETE_ATS = {"greenhouse", "lever", "ashby", "workable", "recruitee", "taleo"} | ats_more.COMPLETE


# ── Probing (does company X have a board on ATS Y?) ─────────────────────────


def probe(ats, slug):
    """Return company name (or slug) if the board exists and has jobs, else None."""
    try:
        if ats == "greenhouse":
            d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}", retries=0, timeout=15)
            return d.get("name") or slug
        if ats == "lever":
            d = net.get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1", retries=0, timeout=15)
            return slug if d else None
        if ats == "ashby":
            d = net.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", retries=0, timeout=20)
            return slug if d.get("jobs") else None
        if ats == "workable":
            d = _workable(slug, retries=0, timeout=15)   # companies that left keep an empty page
            return (d.get("name") or slug) if d.get("jobs") else None
        if ats == "recruitee":
            d = net.get_json(f"https://{slug}.recruitee.com/api/offers/", retries=0, timeout=15)
            offers = d.get("offers") or []
            return (offers[0].get("company_name") or slug) if offers else None
    except (net.NotFound, net.FetchError, ValueError):
        return None
    return None
