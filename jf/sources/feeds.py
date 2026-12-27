"""Sources that aren't a single company's job board:

- Community GitHub lists (Simplify, vanshb03): broad internship / new-grad
  coverage, mostly big names. Jobs from these are marked "on the big lists"
  since that is where most students look.
- More GitHub lists published as README tables (speedyapply, Zapply).
- Hacker News "Who is hiring?" threads: small startups, rarely on LinkedIn.
  HN job ads (YC companies) are used to find more company boards.
- Remotive, RemoteOK, Himalayas: remote-only boards.
- Amazon's and Microsoft's own job search (big Seattle-area employers with no
  public board feed).

Each fetcher returns a list of job dicts. Links in list and HN posts are also
returned so the caller can start watching those companies' boards directly.
"""

import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .. import classify, net
from ..text import norm, strip_html
from .ats import job_key

GH_RAW = "https://raw.githubusercontent.com"
LISTS = {
    "simplify-intern": f"{GH_RAW}/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
    "simplify-newgrad": f"{GH_RAW}/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "vansh-intern": f"{GH_RAW}/vanshb03/Summer2027-Internships/dev/.github/scripts/listings.json",
    "vansh-newgrad": f"{GH_RAW}/vanshb03/New-Grad-2027/dev/.github/scripts/listings.json",
}
# Lists published only as Markdown tables in a README. Most students see these too,
# so their jobs also count as "on the big lists". They may only show recent rows,
# so a job dropping off one doesn't mean it closed.
TABLE_LISTS = {
    "speedy-intern": f"{GH_RAW}/speedyapply/2027-SWE-College-Jobs/main/README.md",
    "speedy-newgrad": f"{GH_RAW}/speedyapply/2027-SWE-College-Jobs/main/NEW_GRAD_USA.md",
    "speedy-ai-intern": f"{GH_RAW}/speedyapply/2027-AI-College-Jobs/main/README.md",
    "speedy-ai-newgrad": f"{GH_RAW}/speedyapply/2027-AI-College-Jobs/main/NEW_GRAD_USA.md",
    "zapply-intern": f"{GH_RAW}/zapplyjobs/Internships-2027/main/README.md",
    "zapply-newgrad": f"{GH_RAW}/zapplyjobs/New-Grad-Jobs-2027/main/README.md",
    "zapply-swe-newgrad": f"{GH_RAW}/zapplyjobs/New-Grad-Software-Engineering-Jobs-2027/main/README.md",
}
LIST_MAX_AGE_DAYS = 120
_SKIP_CATEGORY = {"hardware", "quant"}


def fallback_key(company, title):
    return f"ct:{norm(company)}|{norm(title)}"


def fetch_list(name):
    data = net.get_json(LISTS[name], timeout=60)
    cutoff = time.time() - LIST_MAX_AGE_DAYS * 86400
    out = []
    for x in data:
        if not x.get("active") or not x.get("is_visible", True):
            continue
        if (x.get("date_posted") or 0) < cutoff:
            continue
        cat = (x.get("category") or "").lower()
        if any(c in cat for c in _SKIP_CATEGORY):
            continue
        title = (x.get("title") or "").strip()
        if not classify.relevant_title(title):
            continue
        url = x.get("url") or ""
        terms = x.get("terms") or ([x["season"]] if x.get("season") else [])
        locs = x.get("locations") or []
        out.append({
            "id": job_key(url) or fallback_key(x.get("company_name"), title),
            "company": x.get("company_name"), "title": title,
            "location": "; ".join(locs), "remote": any("remote" in l.lower() for l in locs),
            "url": url, "description": "", "posted_at": x.get("date_posted"),
            "terms": terms, "list_level": "intern" if "intern" in name else "newgrad",
        })
    return out


_HREF = re.compile(r'href="([^"]+)"|\]\((https?://[^)\s]+)\)')
_TAG = re.compile(r"<[^>]+>")
_AGE = re.compile(r"(\d+)\s*(mo|m|h|d|w|y)\b", re.I)
_AGE_SECS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400, "mo": 30 * 86400, "y": 365 * 86400}


def _cell_text(c):
    c = re.sub(r"<br\s*/?>", "; ", c, flags=re.I)
    c = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", c)
    return re.sub(r"\s+", " ", _TAG.sub("", c).replace("**", "")).strip()


def _age_to_ts(age, now):
    m = _AGE.search(age or "")
    return int(now - int(m.group(1)) * _AGE_SECS[m.group(2).lower()]) if m else None


def parse_table_list(md, now=None):
    """Rows of every Markdown job table in a README: company, title, location, url, posted."""
    now = now or time.time()
    out, cols, section, last_company = [], None, "", None
    for line in md.splitlines():
        if line.startswith("#"):
            section, cols = line.lower(), None
            continue
        if not line.startswith("|"):
            cols = None if not line.strip() else cols
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cols is None:
            cols = [_cell_text(c).lower() for c in cells]
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        if "quant" in section or len(cells) != len(cols):
            continue
        row = dict(zip(cols, cells))
        company = _cell_text(row.get("company", ""))
        if company in ("", "↳"):
            company = last_company
        last_company = company
        title = _cell_text(row.get("position") or row.get("role") or "")
        link_cell = next((row[k] for k in cols if k in ("posting", "apply", "link", "application")), "")
        m = _HREF.search(link_cell)
        if not (company and title and m):
            continue
        out.append({
            "company": company, "title": title, "location": _cell_text(row.get("location", "")),
            "url": (m.group(1) or m.group(2)).replace("&amp;", "&"),
            "posted_at": _age_to_ts(_cell_text(row.get("age") or row.get("posted") or row.get("date posted") or ""), now),
        })
    return out


def fetch_table_list(name):
    md = net.fetch(TABLE_LISTS[name], timeout=60, headers={"Accept": "text/plain"}).decode("utf-8", "replace")
    out = []
    for r in parse_table_list(md):
        if not classify.relevant_title(r["title"]):
            continue
        url = re.sub(r"[?&]s=gh-[\w-]+$", "", r["url"])
        out.append({
            "id": job_key(url) or fallback_key(r["company"], r["title"]),
            "company": r["company"], "title": r["title"], "location": r["location"],
            "remote": "remote" in r["location"].lower(), "url": url, "description": "",
            "posted_at": r["posted_at"], "terms": [],
        })
    return out


# ── Hacker News ─────────────────────────────────────────────────────────────

_EARLY = re.compile(
    r"\bintern(?:ship)?s?\b|new[- ]grad|recent grad|junior|entry[- ]level|early[- ]career|"
    r"university grad|college grad|0[-–]2 years|1\+ years?|students?\b",
    re.I,
)
_LINK = re.compile(r'href="([^"]+)"')


def fetch_hn(threads=2):
    hits = net.get_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10")["hits"]
    stories = [h for h in hits if (h.get("title") or "").startswith("Ask HN: Who is hiring?")][:threads]
    jobs, links = [], []
    for s in stories:
        item = net.get_json(f"https://hn.algolia.com/api/v1/items/{s['objectID']}", timeout=60)
        for c in item.get("children") or []:
            raw = c.get("text") or ""
            if not raw or not _EARLY.search(raw):
                continue
            links += [l.replace("&#x2F;", "/").replace("&amp;", "&") for l in _LINK.findall(raw)]
            text = strip_html(raw, limit=6000)
            header = text.split("\n", 1)[0][:300]
            parts = [p.strip() for p in header.split("|") if p.strip()]
            if len(parts) < 2:
                continue
            company = re.sub(r"\s*\(.*?\)\s*", " ", parts[0]).strip()[:80]
            role = next((p for p in parts[1:] if re.search(
                r"engineer|developer|intern|swe|programmer|software|manager|product|solutions|consultant", p, re.I)), None)
            if role and _EXCLUDE_ONLY_SENIOR.search(role) and not _EARLY.search(role):
                continue
            locs = [p for p in parts[1:] if p is not role and re.search(
                r"remote|onsite|on-site|hybrid|\b[A-Z]{2}\b|usa|sf|nyc|seattle|york|francisco|boston|austin", p, re.I)]
            jobs.append({
                "id": f"hn:{c['id']}", "company": company,
                "title": (role or "Engineering roles (see post)")[:150],
                "location": " / ".join(locs)[:200], "remote": any("remote" in l.lower() for l in locs),
                "url": f"https://news.ycombinator.com/item?id={c['id']}",
                "description": text, "posted_at": c.get("created_at_i"),
            })
    return jobs, links


_EXCLUDE_ONLY_SENIOR = re.compile(r"\bsenior\b|\bstaff\b|principal|\blead\b", re.I)


def fetch_hn_job_ads(limit=80):
    """HN job ads ("X (YC S21) Is Hiring"). Returns (links, company names) for board discovery."""
    ids = net.get_json("https://hacker-news.firebaseio.com/v0/jobstories.json")[:limit]
    links, names = [], []

    def one(i):
        return net.get_json(f"https://hacker-news.firebaseio.com/v0/item/{i}.json", retries=1, timeout=15)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for item in pool.map(lambda i: _quiet(one, i), ids):
            if not item:
                continue
            m = re.match(r"\s*(.+?)\s*\((?:YC|Y Combinator)[^)]*\)", item.get("title") or "")
            name = m.group(1) if m else None
            if item.get("url"):
                links.append((item["url"], name))
            links += [(l.replace("&#x2F;", "/").replace("&amp;", "&"), name) for l in _LINK.findall(item.get("text") or "")]
            if name:
                names.append(name)
    return links, names


def _quiet(fn, *a):
    try:
        return fn(*a)
    except (net.NotFound, net.FetchError, ValueError):
        return None


# ── Remote boards ───────────────────────────────────────────────────────────

_JUNIOR = re.compile(r"intern|junior|entry|new grad|graduate|\bjr\b|associate|early career|coordinator|\bapm\b", re.I)


def fetch_remotive():
    data = net.get_json("https://remotive.com/api/remote-jobs", timeout=60)
    out = []
    for j in data.get("jobs", []):
        title = j.get("title", "")
        if not (_JUNIOR.search(title) or j.get("job_type") == "internship"):
            continue
        if not classify.relevant_title(title):
            continue
        loc = j.get("candidate_required_location") or "Remote"
        out.append({
            "id": f"remotive:{j['id']}", "company": j.get("company_name"), "title": title.strip(),
            "location": f"Remote ({loc})", "remote": True, "url": j.get("url"),
            "description": strip_html(j.get("description", "")),
            "posted_at": _iso_naive(j.get("publication_date")),
        })
    return out


def fetch_remoteok():
    data = net.get_json("https://remoteok.com/api", timeout=40)
    out = []
    for j in data[1:]:  # first element is a legal notice
        title = j.get("position") or ""
        if not _JUNIOR.search(title) or not classify.relevant_title(title):
            continue
        out.append({
            "id": f"remoteok:{j['id']}", "company": j.get("company"), "title": title.strip(),
            "location": f"Remote ({j.get('location') or 'anywhere'})", "remote": True,
            "url": j.get("url"), "description": strip_html(j.get("description", "")),
            "posted_at": j.get("epoch"),
        })
    return out


HIMALAYAS_QUERIES = ("intern", "new grad", "junior software engineer", "entry level software engineer",
                     "associate product manager", "project coordinator", "junior project manager",
                     "solutions engineer", "implementation consultant")


def fetch_himalayas():
    out = {}
    for q in HIMALAYAS_QUERIES:
        for page in (1, 2):
            data = net.get_json("https://himalayas.app/jobs/api/search?country=US&page=%d&q=%s"
                                % (page, urllib.parse.quote(q)), timeout=40)
            jobs = data.get("jobs") or []
            for j in jobs:
                title = j.get("title") or ""
                if not classify.relevant_title(title):
                    continue
                if any(s in ("Senior", "Manager", "Director", "Executive") for s in j.get("seniority") or []) \
                        and not _JUNIOR.search(title):
                    continue
                guid = j.get("guid") or j.get("applicationLink") or ""
                key = "himalayas:" + guid.rstrip("/").split("/companies/")[-1].lower()
                regions = ", ".join(j.get("locationRestrictions") or []) or "anywhere"
                out[key] = {
                    "id": key, "company": j.get("companyName"), "title": title.strip(),
                    "location": f"Remote ({regions})", "remote": True,
                    "url": j.get("applicationLink") or guid, "description": strip_html(j.get("description") or ""),
                    "posted_at": j.get("pubDate"),
                }
            if len(jobs) < 20:
                break
    return list(out.values())


def _iso_naive(s):
    try:
        return int(datetime.fromisoformat(s).timestamp()) if s else None
    except ValueError:
        return None


# ── Amazon ──────────────────────────────────────────────────────────────────

AMAZON_QUERIES = ("software development engineer intern", "software development engineer new grad",
                  "software dev engineer I", "software engineer intern",
                  "program manager intern", "technical program manager", "solutions architect associate",
                  "product manager intern")


def fetch_amazon():
    out = {}
    for q in AMAZON_QUERIES:
        data = net.get_json(
            "https://www.amazon.jobs/en/search.json?result_limit=100&sort=recent&country=USA&base_query="
            + q.replace(" ", "+"), timeout=40)
        for j in data.get("jobs", []):
            title = j.get("title") or ""
            if not classify.relevant_title(title):
                continue
            jid = f"amazon:{j.get('id_icims') or j['id']}"
            desc = "\n\n".join(strip_html(j.get(k) or "") for k in ("description", "basic_qualifications", "preferred_qualifications"))
            try:
                posted = int(datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").timestamp())
            except ValueError:
                posted = None
            out[jid] = {
                "id": jid, "company": "Amazon", "title": title.strip(),
                "location": j.get("normalized_location") or j.get("location") or "",
                "remote": False, "url": "https://www.amazon.jobs" + (j.get("job_path") or ""),
                "description": desc, "posted_at": posted,
            }
    return list(out.values())


# ── Microsoft ───────────────────────────────────────────────────────────────

MICROSOFT_QUERIES = ("intern", "software engineer", "new grad", "university", "program manager",
                     "product manager", "solution engineer", "technical specialist")
MS_API = "https://apply.careers.microsoft.com/api/pcsx"


def fetch_microsoft(have_desc=frozenset(), max_details=30):
    """Microsoft's careers site rate limits quickly, so requests are spaced out and a
    query that gets throttled is skipped (the rest of the run still counts)."""
    found, failures = {}, 0
    for q in MICROSOFT_QUERIES:
        for start in (0, 20):
            time.sleep(2)
            try:
                data = net.get_json(f"{MS_API}/search?domain=microsoft.com&location=United%20States&start={start}"
                                    f"&num=20&query={urllib.parse.quote(q)}", timeout=40, retries=3).get("data") or {}
            except net.FetchError:
                failures += 1
                break
            posts = data.get("positions") or []
            for p in posts:
                if classify.relevant_title(p.get("name")):
                    found[str(p["id"])] = p
            if len(posts) < 20:
                break
    if failures == len(MICROSOFT_QUERIES):
        raise net.FetchError("Microsoft careers search is rate limiting; try again later")
    out, budget = [], max_details
    for pid, p in found.items():
        jid = f"ms:{pid}"
        desc = ""
        if jid not in have_desc and budget > 0:
            budget -= 1
            time.sleep(1)
            d = _quiet(net.get_json, f"{MS_API}/position_details?position_id={pid}&domain=microsoft.com")
            desc = strip_html(((d or {}).get("data") or {}).get("jobDescription") or "")
        out.append({
            "id": jid, "company": "Microsoft", "title": p["name"].strip(),
            "location": "; ".join(p.get("standardizedLocations") or p.get("locations") or []),
            "remote": p.get("workLocationOption") == "remote",
            "url": f"https://apply.careers.microsoft.com/careers/job/{pid}", "description": desc,
            "posted_at": p.get("postedTs") or p.get("creationTs"),
        })
    return out
