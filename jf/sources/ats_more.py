"""More job-board readers, mostly systems used by mid-size and local companies:
Oracle Cloud, BambooHR, Rippling, Breezy, Pinpoint, Teamtailor, UKG (UltiPro), JazzHR,
Jobvite, Paylocity and ADP.

Same contract as ats.py: fetch(slug, extra, have_desc) returns (company or None, total
jobs, [job dicts]) and keeps only relevant titles.

Not here on purpose: Dayforce and Eightfold refuse scripts, and iCIMS was offline
(no public address) when this was written.
"""

import html
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

from .. import classify, net
from ..text import company_key, strip_html
from .common import Budget, iso, place

_HTML = {"Accept": "text/html"}
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# ── URLs ────────────────────────────────────────────────────────────────────

_ORACLE = re.compile(r"//([a-z0-9.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z-]+/sites/([A-Za-z0-9_-]+)"
                     r"(?:/(?:requisitions/preview|jobs/preview|job)/(\d+))?", re.I)
_BAMBOO = re.compile(r"//([a-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)(?:/(?:view\.php\?id=)?(\d+))?", re.I)
_RIPPLING = re.compile(r"//ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)/jobs(?:/(" + _UUID + r"))?")
_BREEZY = re.compile(r"//([a-z0-9-]+)\.breezy\.hr(?:/p/([0-9a-f]{12}))?", re.I)
_PINPOINT = re.compile(r"//([a-z0-9-]+)\.pinpointhq\.com(?:/(?:[a-z-]+/)?postings/(" + _UUID + r"))?", re.I)
_TEAMTAILOR = re.compile(r"//([a-z0-9-]+)\.teamtailor\.com(?:/jobs/(\d+))?", re.I)
_UKG = re.compile(r"//(recruiting\d*\.ultipro\.(?:com|ca))/([A-Za-z0-9]+)/JobBoard/(" + _UUID + r")"
                  r"(?:[^\s\"']*opportunityId=(" + _UUID + r"))?", re.I)
_JAZZ = re.compile(r"//([a-z0-9-]+)\.applytojob\.com(?:/apply/(?:jobs/details/)?([A-Za-z0-9]{8,12})(?=[/?#]|$))?", re.I)
_JOBVITE = re.compile(r"//jobs\.jobvite\.com/(?:careers/)?([A-Za-z0-9_-]+)(?:/job/([A-Za-z0-9]+))?", re.I)
_PAYLOCITY = re.compile(r"//recruiting\.paylocity\.com/recruiting/jobs/(?:All/(" + _UUID + r")|(?:Details|Apply)/(\d+))", re.I)
_ADP = re.compile(r"//workforcenow\.adp\.com/[^\s\"']*[?&]cid=(" + _UUID + r")", re.I)
# Zapply's redirect links name the real system, company and job, e.g. /l/d/rippling-boom-supersonic-<uuid>.
_ZAPPLY = re.compile(r"//zapply\.jobs/l/d/(greenhouse|lever|ashby|rippling|bamboohr|pinpoint)-([a-z0-9-]+?)-("
                     + _UUID + r"|\d+)(?=[/?#]|$)", re.I)
_ZAPPLY_KEYS = {"greenhouse": "gh:{id}", "lever": "lever:{id}", "ashby": "ashby:{id}", "rippling": "rippling:{id}",
                "bamboohr": "bamboo:{slug}:{id}", "pinpoint": "pinpoint:{id}"}

_BAD = {"www", "app", "api", "help", "support", "careers", "jobs", "info", "blog", "get", "go", "marketing"}

# Parts of links these patterns can match, to pick rows out of the database cheaply.
URL_HINTS = ("oraclecloud.com", "bamboohr.com", "rippling.com", "breezy.hr", "pinpointhq.com", "teamtailor.com",
             "ultipro.", "applytojob.com", "jobvite.com", "paylocity.com", "workforcenow.adp.com", "zapply.jobs")


def board_from_url(url):
    m = _ORACLE.search(url)
    if m:
        host, site = m.group(1).lower(), m.group(2)
        return ("oracle", f"{host.split('.')[0]}/{site}", {"host": host, "site": site})
    m = _UKG.search(url)
    if m:
        return ("ukg", f"{m.group(2).upper()}/{m.group(3).lower()}", {"host": m.group(1).lower()})
    m = _PAYLOCITY.search(url)
    if m:
        return ("paylocity", m.group(1).lower(), {}) if m.group(1) else None
    m = _ADP.search(url)
    if m:
        cc = re.search(r"[?&]ccId=([A-Za-z0-9_]+)", url)
        return ("adp", m.group(1).lower(), {"ccId": cc.group(1)} if cc else {})
    m = _ZAPPLY.search(url)
    if m:
        return (m.group(1).lower(), m.group(2).lower(), {})
    for ats, rx in (("bamboohr", _BAMBOO), ("rippling", _RIPPLING), ("breezy", _BREEZY), ("pinpoint", _PINPOINT),
                    ("teamtailor", _TEAMTAILOR), ("jazzhr", _JAZZ), ("jobvite", _JOBVITE)):
        m = rx.search(url)
        if m and m.group(1).lower() not in _BAD:
            return (ats, m.group(1) if ats == "rippling" else m.group(1).lower(), {})
    return None


def job_key(url):
    m = _ORACLE.search(url)
    if m and m.group(3):
        return f"oracle:{m.group(1).lower().split('.')[0]}:{m.group(3)}"
    m = _BAMBOO.search(url)
    if m and m.group(2):
        return f"bamboo:{m.group(1).lower()}:{m.group(2)}"
    m = _TEAMTAILOR.search(url)
    if m and m.group(2):
        return f"teamtailor:{m.group(2)}"
    m = _UKG.search(url)
    if m and m.group(4):
        return f"ukg:{m.group(4).lower()}"
    m = _PAYLOCITY.search(url)
    if m and m.group(2):
        return f"paylocity:{m.group(2)}"
    m = _ADP.search(url)
    if m:
        jid = re.search(r"[?&]jobId=([0-9_]+)", url)
        return f"adp:{m.group(1).lower()}:{jid.group(1)}" if jid else None
    m = _ZAPPLY.search(url)
    if m:
        return _ZAPPLY_KEYS[m.group(1).lower()].format(slug=m.group(2).lower(), id=m.group(3).lower())
    # Job codes on JazzHR and Jobvite are case-sensitive.
    for name, rx in (("rippling", _RIPPLING), ("breezy", _BREEZY), ("pinpoint", _PINPOINT), ("jazz", _JAZZ), ("jobvite", _JOBVITE)):
        m = rx.search(url)
        if m and m.group(2):
            return f"{name}:{m.group(2)}"
    return None


def paylocity_board(url):
    """Paylocity job links don't say which company board they're on; the job page does."""
    m = _PAYLOCITY.search(url or "")
    if not m or not m.group(2):
        return None
    page = _page(f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{m.group(2)}")
    b = re.search(r"recruiting/jobs/All/(" + _UUID + ")", page, re.I)
    return ("paylocity", b.group(1).lower(), {}) if b else None


# ── Readers ─────────────────────────────────────────────────────────────────


def _page(url, **kw):
    return net.fetch(url, headers=_HTML, **kw).decode("utf-8", "replace")


def _wanted(title, extra):
    return classify.relevant_title(title, extra.get("any_level"))


def _describe(jid, have_desc, budget, get):
    """get()'s result if this job still needs a description and the budget allows, else None."""
    if jid in have_desc or not budget.take():
        return None
    try:
        return get()
    except (net.NotFound, net.FetchError, ValueError, KeyError, AttributeError, TypeError):
        return None


def _ld_job(page):
    """The JobPosting structured data on a posting page, or {}."""
    for raw in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page, re.S):
        try:
            d = json.loads(raw, strict=False)
        except ValueError:
            continue
        for item in d if isinstance(d, list) else [d]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


ORACLE_QUERIES = ("software", "intern", "developer", "new grad", "product manager", "project manager")


def fetch_oracle(slug, extra, have_desc):
    host, site = extra["host"], extra["site"]
    api = f"https://{host}/hcmRestApi/resources/latest"
    seen, total = {}, 0
    for q in ORACLE_QUERIES:
        for offset in range(0, 100 if extra.get("any_level") else 50, 25):
            finder = f"findReqs;siteNumber={site},limit=25,offset={offset},keyword={urllib.parse.quote(q)},sortBy=RELEVANCY"
            d = net.get_json(f"{api}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
                             f"&finder={finder}", retries=1)
            res = (d.get("items") or [{}])[0]
            total = max(total, res.get("TotalJobsCount") or 0)
            reqs = res.get("requisitionList") or []
            for r in reqs:
                if _wanted(r.get("Title"), extra):
                    seen[str(r["Id"])] = r
            if len(reqs) < 25:
                break
    out, budget = [], Budget(extra)
    for rid, r in seen.items():
        jid = f"oracle:{host.split('.')[0]}:{rid}"
        d = _describe(jid, have_desc, budget, lambda: oracle_detail(host, site, rid)) or {}
        locs = [r.get("PrimaryLocation")] + [x.get("Name") for x in r.get("secondaryLocations") or []]
        loc = "; ".join(l for l in locs if l)
        out.append({
            "id": jid, "company": None, "title": r["Title"].strip(), "location": loc,
            "remote": r.get("WorkplaceTypeCode") == "ORA_REMOTE" or "remote" in loc.lower(),
            "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}",
            "description": strip_html("\n\n".join(d.get(k) or "" for k in (
                "ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"))),
            "posted_at": iso(r.get("PostedDate")),
        })
    return None, total, out


def oracle_detail(host, site, rid):
    """One posting's details, or None once it has been taken down."""
    d = net.get_json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
                     f"&finder=ById;Id=%22{rid}%22,siteNumber={site}", retries=1)
    return (d.get("items") or [None])[0]


def _bamboo_json(slug, path, **kw):
    """BambooHR sends unknown companies to its home page instead of saying 404."""
    try:
        return net.get_json(f"https://{slug}.bamboohr.com/careers/{path}", **kw)["result"]
    except (ValueError, KeyError, TypeError):
        raise net.NotFound(slug) from None


def fetch_bamboohr(slug, extra, have_desc):
    jobs = _bamboo_json(slug, "list") or []
    out, budget = [], Budget(extra)
    for j in jobs:
        title = j.get("jobOpeningName") or ""
        if not _wanted(title, extra):
            continue
        jid = f"bamboo:{slug}:{j['id']}"
        d = _describe(jid, have_desc, budget, lambda: _bamboo_json(slug, f"{j['id']}/detail", retries=1)["jobOpening"]) or {}
        a, b = d.get("location") or j.get("location") or {}, j.get("atsLocation") or {}
        remote = bool(j.get("isRemote")) or str(j.get("locationType")) == "1"
        loc = place(a.get("city") or b.get("city"), a.get("state") or b.get("state") or b.get("province"),
                    a.get("addressCountry") or b.get("country"))
        out.append({
            "id": jid, "company": None, "title": title.strip(), "location": loc or ("Remote" if remote else ""),
            "remote": remote, "url": f"https://{slug}.bamboohr.com/careers/{j['id']}",
            "description": strip_html(d.get("description")), "posted_at": iso(d.get("datePosted")),
        })
    return None, len(jobs), out


def fetch_rippling(slug, extra, have_desc):
    api = f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs"
    rows = {}
    for j in net.get_json(api):   # one row per location
        rows.setdefault(j["uuid"], (j, []))[1].append((j.get("workLocation") or {}).get("label") or "")
    out, company, budget = [], None, Budget(extra)
    for uid, (j, locs) in rows.items():
        if not _wanted(j.get("name"), extra):
            continue
        jid = f"rippling:{uid}"
        d = _describe(jid, have_desc, budget, lambda: net.get_json(f"{api}/{uid}", retries=1)) or {}
        company = company or d.get("companyName")
        desc = d.get("description") or {}
        loc = "; ".join(dict.fromkeys(l for l in locs if l))
        out.append({
            "id": jid, "company": None, "title": j["name"].strip(), "location": loc, "remote": "remote" in loc.lower(),
            "url": j.get("url") or f"https://ats.rippling.com/{slug}/jobs/{uid}",
            "description": strip_html("\n\n".join(desc.get(k) or "" for k in ("role", "company")) if isinstance(desc, dict) else desc),
            "posted_at": iso(d.get("createdOn")),
        })
    return company, len(rows), out


def fetch_breezy(slug, extra, have_desc):
    jobs = net.get_json(f"https://{slug}.breezy.hr/json")
    out, company, budget = [], None, Budget(extra)
    for j in jobs:
        company = company or (j.get("company") or {}).get("name")
        if not _wanted(j.get("name"), extra):
            continue
        jid, url = f"breezy:{j['id']}", j.get("url") or f"https://{slug}.breezy.hr/p/{j['id']}"
        d = _describe(jid, have_desc, budget, lambda: _ld_job(_page(url, retries=1))) or {}
        locs = j.get("locations") or [j.get("location") or {}]
        out.append({
            "id": jid, "company": None, "title": j["name"].strip(),
            "location": "; ".join(place(l.get("city"), (l.get("state") or {}).get("id"), (l.get("country") or {}).get("name")) for l in locs),
            "remote": any(l.get("is_remote") for l in locs), "url": url,
            "description": strip_html(d.get("description")), "posted_at": iso(j.get("published_date")),
        })
    return company, len(jobs), out


def fetch_pinpoint(slug, extra, have_desc):
    jobs = net.get_json(f"https://{slug}.pinpointhq.com/postings.json").get("data") or []
    out = []
    for j in jobs:
        if not _wanted(j.get("title"), extra):
            continue
        l = j.get("location") or {}
        out.append({
            # Some companies use their own domain, so take the id from the path.
            "id": "pinpoint:" + re.search(r"/postings/([0-9a-f-]+)", j["url"]).group(1), "company": None, "title": j["title"].strip(),
            "location": l.get("name") or place(l.get("city"), l.get("province")),
            "remote": j.get("workplace_type") == "remote", "url": j["url"],
            "description": strip_html("\n\n".join(j.get(k) or "" for k in ("description", "key_responsibilities", "skills_knowledge_expertise"))),
            "posted_at": None,
        })
    return None, len(jobs), out


_TT = "{https://teamtailor.com/locations}"


def fetch_teamtailor(slug, extra, have_desc):
    try:
        channel = ET.fromstring(net.fetch(f"https://{slug}.teamtailor.com/jobs.rss")).find("channel")
    except ET.ParseError:
        raise net.FetchError(f"unreadable feed for {slug}") from None
    items, out = channel.findall("item"), []
    for i in items:
        title, url = i.findtext("title") or "", i.findtext("link") or ""
        num = re.search(r"/jobs/(\d+)", url)   # some companies' feeds link to their own domain
        jid = num and f"teamtailor:{num.group(1)}"
        if not jid or not _wanted(title, extra):
            continue
        try:
            posted = int(parsedate_to_datetime(i.findtext("pubDate")).astimezone(timezone.utc).timestamp())
        except (TypeError, ValueError):
            posted = None
        out.append({
            "id": jid, "company": None, "title": title.strip(),
            "location": "; ".join(place(l.findtext(f"{_TT}city"), l.findtext(f"{_TT}country")) for l in i.iter(f"{_TT}location")),
            "remote": i.findtext("remoteStatus") == "fully", "url": url,
            "description": strip_html(i.findtext("description")), "posted_at": posted,
        })
    return channel.findtext("title"), len(items), out


def fetch_ukg(slug, extra, have_desc):
    base = f"https://{extra['host']}/{slug.split('/')[0]}/JobBoard/{slug.split('/')[1]}"
    jobs, total = {}, 1
    while len(jobs) < min(total, 2000):
        d = net.get_json(f"{base}/JobBoardView/LoadSearchResults", data={"opportunitySearch": {
            "Top": 50, "Skip": len(jobs), "QueryString": "", "OrderBy": [], "Filters": []}})
        page, total = d.get("opportunities") or [], d.get("totalCount") or 0
        before = len(jobs)
        jobs.update({j["Id"]: j for j in page})
        if len(jobs) == before:
            break

    def detail(oid):
        page = _page(f"{base}/OpportunityDetail?opportunityId={oid}", retries=1)
        return json.JSONDecoder().raw_decode(page, page.index("CandidateOpportunityDetail(") + 27)[0]

    out, budget = [], Budget(extra)
    for oid, j in jobs.items():
        if not _wanted(j.get("Title"), extra):
            continue
        jid = f"ukg:{oid.lower()}"
        d = _describe(jid, have_desc, budget, lambda: detail(oid)) or {}
        addrs = [l.get("Address") or {} for l in j.get("Locations") or []]
        loc = "; ".join(dict.fromkeys(filter(None, (
            place(a.get("City"), (a.get("State") or {}).get("Code"), (a.get("Country") or {}).get("Name")) for a in addrs))))
        out.append({
            "id": jid, "company": None, "title": j["Title"].strip(), "location": loc,
            "remote": "remote" in j["Title"].lower() or "remote" in " ".join(l.get("LocalizedName") or "" for l in j.get("Locations") or []).lower(),
            "url": f"{base}/OpportunityDetail?opportunityId={oid}",
            "description": strip_html(d.get("Description") or ""), "posted_at": iso(j.get("PostedDate")),
        })
    return None, len(jobs), out


_JAZZ_ROW = re.compile(r"list-group-item-heading.{0,200}?<a href=\"([^\"]+)\"[^>]*>(.*?)</a>(.*?)</li>\s*(?:</ul>)?", re.S)


def _jazz_page(slug):
    """JazzHR sends unknown companies to its own site, which has no links back to the board."""
    page = _page(f"https://{slug}.applytojob.com/apply")
    if f"{slug}.applytojob.com" not in page.lower():
        raise net.NotFound(slug)
    return page


def fetch_jazzhr(slug, extra, have_desc):
    page = _jazz_page(slug)
    m = re.search(r"<title>\s*(.*?)\s*-\s*Career Page", page, re.S)
    company, rows = html.unescape(m.group(1)) if m else None, {}
    for url, title, rest in _JAZZ_ROW.findall(page):
        key = job_key(html.unescape(url))
        if key:
            loc = re.search(r"fa-map-marker['\"]?></i>([^<]*)", rest)
            rows[key] = (html.unescape(url), strip_html(title), html.unescape(loc.group(1)).strip() if loc else "")
    out, budget = [], Budget(extra)
    for jid, (url, title, loc) in rows.items():
        if not _wanted(title, extra):
            continue
        d = _describe(jid, have_desc, budget, lambda: _ld_job(_page(url, retries=1))) or {}
        out.append({"id": jid, "company": None, "title": title, "location": loc, "remote": "remote" in loc.lower(),
                    "url": url, "description": strip_html(d.get("description")), "posted_at": iso(d.get("datePosted"))})
    return company, len(rows), out


_JV_ROW = re.compile(r"jv-job-list-name\">\s*<a href=\"([^\"]+)\"[^>]*>(.*?)</a>\s*</td>\s*<td class=\"jv-job-list-location\">(.*?)</td>", re.S)
_JV_DESC = re.compile(r"jv-job-detail-description\"[^>]*>(.*?)<div class=\"jv-job-detail-bottom-actions", re.S)


def fetch_jobvite(slug, extra, have_desc):
    rows, company = {}, None
    for n in range(20):   # 50 jobs a page
        page = _page(f"https://jobs.jobvite.com/{slug}/search?q=&p={n}")
        if "jv-" not in page:
            raise net.NotFound(slug)   # unknown companies land on Jobvite's help page
        m = re.search(r"<title>\s*(.*?)\s+Careers\b", page, re.S)
        company = company or (html.unescape(m.group(1)) if m else None)
        found = _JV_ROW.findall(page)
        for path, title, loc in found:
            rows[path] = (strip_html(title), re.sub(r"\s+", " ", strip_html(loc)).strip())
        if len(found) < 50:
            break
    out, budget = [], Budget(extra)
    for path, (title, loc) in rows.items():
        url = urllib.parse.urljoin("https://jobs.jobvite.com/", path)
        jid = job_key(url)
        if not jid or not _wanted(title, extra):
            continue
        desc = _describe(jid, have_desc, budget, lambda: _JV_DESC.search(_page(url, retries=1)).group(1))
        out.append({"id": jid, "company": None, "title": title, "location": loc, "remote": "remote" in loc.lower(),
                    "url": url, "description": strip_html(desc), "posted_at": None})
    return company, len(rows), out


def fetch_paylocity(slug, extra, have_desc):
    page = _page(f"https://recruiting.paylocity.com/Recruiting/Jobs/All/{slug}")
    i = page.find("window.pageData")
    if i < 0:
        raise net.NotFound(slug)
    jobs = json.JSONDecoder().raw_decode(page, page.index("{", i))[0].get("Jobs") or []
    out, company, budget = [], None, Budget(extra)
    for j in jobs:
        title = j.get("JobTitle") or ""
        if j.get("IsInternal") or not _wanted(title, extra):
            continue
        jid, url = f"paylocity:{j['JobId']}", f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j['JobId']}"
        d = _describe(jid, have_desc, budget, lambda: _ld_job(_page(url, retries=1))) or {}
        company = company or (d.get("hiringOrganization") or {}).get("name")
        l = j.get("JobLocation") or {}
        out.append({"id": jid, "company": None, "title": title.strip(),
                    "location": place(l.get("City"), l.get("State"), l.get("Country")) or j.get("LocationName") or "",
                    "remote": bool(j.get("IsRemote")), "url": url, "description": strip_html(d.get("description")),
                    "posted_at": iso(j.get("PublishedDate"))})
    return company, len(jobs), out


def fetch_adp(slug, extra, have_desc):
    api = "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions"
    q = f"cid={slug}&lang=en_US" + (f"&ccId={extra['ccId']}" if extra.get("ccId") else "")
    jobs, total, start = {}, 1, 1   # jobs are numbered from 1
    while start <= min(total, 1000):
        d = net.get_json(f"{api}?{q}&$top=20&$skip={start}")
        page, total = d.get("jobRequisitions") or [], (d.get("meta") or {}).get("totalNumber") or 0
        jobs.update({j["itemID"]: j for j in page})
        if not page:
            break
        start += len(page)
    out, budget = [], Budget(extra)
    for iid, j in jobs.items():
        title = j.get("requisitionTitle") or ""
        if not _wanted(title, extra):
            continue
        public = next((f.get("stringValue") for f in (j.get("customFieldGroup") or {}).get("stringFields") or []
                       if (f.get("nameCode") or {}).get("codeValue") == "ExternalJobID"), None) or iid
        jid = f"adp:{slug}:{public}"
        d = _describe(jid, have_desc, budget, lambda: net.get_json(f"{api}/{iid}?{q}", retries=1)) or {}
        locs = []
        for l in j.get("requisitionLocations") or []:
            a = l.get("address") or {}
            locs.append(place(a.get("cityName"), (a.get("countrySubdivisionLevel1") or {}).get("codeValue"))
                        or (l.get("nameCode") or {}).get("shortName") or "")
        loc = "; ".join(x.strip(" ,") for x in locs if x.strip(" ,"))
        out.append({"id": jid, "company": None, "title": title.strip(), "location": loc, "remote": "remote" in f"{loc} {title}".lower(),
                    "url": f"https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={slug}"
                           + (f"&ccId={extra['ccId']}" if extra.get("ccId") else "") + f"&jobId={public}",
                    "description": strip_html(d.get("requisitionDescription")), "posted_at": iso(j.get("postDate"))})
    return None, len(jobs), out


FETCHERS = {
    "oracle": fetch_oracle, "bamboohr": fetch_bamboohr, "rippling": fetch_rippling, "breezy": fetch_breezy,
    "pinpoint": fetch_pinpoint, "teamtailor": fetch_teamtailor, "ukg": fetch_ukg, "jazzhr": fetch_jazzhr,
    "jobvite": fetch_jobvite, "paylocity": fetch_paylocity, "adp": fetch_adp,
}
# Oracle is searched, and Teamtailor's feed may leave older jobs out, so a job missing there may still be open.
COMPLETE = {"bamboohr", "rippling", "breezy", "pinpoint", "ukg", "jazzhr", "jobvite", "paylocity", "adp"}

# ── Guessing a company's board by name ──────────────────────────────────────

PROBES = ("bamboohr", "rippling", "breezy", "pinpoint", "jazzhr")


def _board_name(ats, slug):
    kw = {"retries": 0, "timeout": 15}
    if ats == "bamboohr":
        return _bamboo_json(slug, "company-info", **kw).get("name")
    if ats == "rippling":
        jobs = net.get_json(f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs", **kw)
        return net.get_json(f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs/{jobs[0]['uuid']}", **kw).get("companyName") if jobs else None
    if ats == "breezy":
        jobs = net.get_json(f"https://{slug}.breezy.hr/json", **kw)
        return (jobs[0].get("company") or {}).get("name") if jobs else None
    if ats == "jazzhr":
        m = re.search(r"<title>\s*(.*?)\s*-\s*Career Page", _jazz_page(slug), re.S)
        return html.unescape(m.group(1)) if m else None
    if ats == "pinpoint":
        m = re.search(r"<title>(.*?)</title>", _page(f"https://{slug}.pinpointhq.com/", **kw), re.S)
        return html.unescape(m.group(1)) if m else None
    return None


def probe(ats, slug, name):
    """The company name on this board, if it exists and really is `name` (short names are often
    another company's address)."""
    try:
        found = _board_name(ats, slug)
    except (net.NotFound, net.FetchError, ValueError, KeyError, TypeError, AttributeError):
        return None
    a, b = company_key(found), company_key(name)
    ok = a and b and (a == b or (min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a))))
    return found if ok else None
