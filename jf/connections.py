"""Companies where you know someone, and a quick search of just their job sites.

The full search checks thousands of job boards and takes a while. This one checks only
the companies on your Connections list (a minute or two), then has Claude score what it
found, so a referral-worthy opening shows up the same day.

Finding a company's job site, in order:
1. Boards the full search already watches under that company's name.
2. The careers link you gave for it (any system in ats.READABLE).
3. A guess at its address on the systems that use the company's name.
"""

import time

from . import db
from .sources import ats
from .text import company_key


def keys(con):
    """{company_key: (display name, who you know)} for every connection."""
    return {company_key(r["company"]): (r["company"], r["note"] or "")
            for r in con.execute("SELECT company, note FROM connections")}


def match(key, conn_keys):
    """The connection a company belongs to, or None. "Costco Wholesale" and "Costco Travel" count
    as Costco; short names (like "GE") must match exactly so they don't swallow other companies."""
    if not key:
        return None
    if key in conn_keys:
        return key
    for k in conn_keys:
        if len(k) >= 5 and key.startswith(k):
            return k
    return None


def company_names(con, conn_keys=None):
    """Every company name in the database that belongs to a connection (for SQL IN lists)."""
    conn_keys = keys(con) if conn_keys is None else conn_keys
    if not conn_keys:
        return []
    return [c for (c,) in con.execute("SELECT DISTINCT company FROM jobs WHERE company IS NOT NULL")
            if match(company_key(c), conn_keys)]


def add(con, company, note="", url=""):
    company = (company or "").strip()
    if not company:
        return {"error": "Type the company's name"}
    url = (url or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    if url and not ats.board_from_url(url):
        return {"error": f"That link isn't a job site the search can read ({ats.READABLE}). "
                         "Leave it blank to let the search look."}
    con.execute(
        """INSERT INTO connections (company, note, url, added_at) VALUES (?,?,?,?)
           ON CONFLICT(company) DO UPDATE SET note=excluded.note, url=excluded.url""",
        (company, (note or "").strip(), url, int(time.time())))
    con.commit()
    return {"ok": True}


def remove(con, company):
    con.execute("DELETE FROM connections WHERE company=?", (company,))
    con.commit()
    return {"ok": True}


def boards_for(con, company, url=""):
    """The job boards to search for one connection (see the module docstring)."""
    key = company_key(company)
    rows = [r for r in con.execute("SELECT ats, slug, extra, company FROM boards WHERE status != 'missing'")
            if match(company_key(r["company"]), {key: None})]
    if url:
        b = ats.board_from_url(url)
        if b:
            db.upsert_board(con, b[0], b[1], b[2], company=company, origin="connection")
            rows.append(con.execute("SELECT ats, slug, extra, company FROM boards WHERE ats=? AND slug=?",
                                    (b[0], b[1])).fetchone())
    if not rows:
        from .discover import _probe_company, slug_candidates
        for a, s, _name in _probe_company(company, slug_candidates(company)):
            db.upsert_board(con, a, s, {}, company=company, origin="connection")
            rows.append(con.execute("SELECT ats, slug, extra, company FROM boards WHERE ats=? AND slug=?",
                                    (a, s)).fetchone())
    con.commit()
    # Workday site names differ only in capitals sometimes (Vernova_ExternalSite / vernova_externalsite).
    seen, out = set(), []
    for r in rows:
        k = (r["ats"], r["slug"].lower())
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def run_search(con, score_limit=60, log=print):
    """Search every connection's job site, then score what's new with Claude."""
    from .fetch import fetch_boards, is_complete, rescore_free
    from .score import run_score

    conns = con.execute("SELECT company, url FROM connections ORDER BY company").fetchall()
    if not conns:
        log("No connections yet. Add a company on the Connections tab first.")
        return
    now = int(time.time())
    stats = {"new": 0, "seen": 0, "errors": 0, "boards_ok": 0, "boards_missing": 0, "boards_added": 0}
    have_desc = {r[0] for r in con.execute("SELECT id FROM jobs WHERE length(description) > 200")}
    log(f"Finding job sites for {len(conns)} companies...")
    plan = {}
    for c in conns:
        plan[c["company"]] = boards_for(con, c["company"], c["url"])
        if not plan[c["company"]]:
            log(f"  {c['company']}: couldn't find its job site. Add its careers page link.")

    boards = [b for bs in plan.values() for b in bs]
    ok_sources = set()
    if boards:
        log(f"Searching {len(boards)} job site{'s' if len(boards) != 1 else ''}...")
        fetch_boards(con, boards, now, stats, ok_sources, have_desc, workers=8, log=log)
        db.mark_inactive(con, now, {s for s in ok_sources if is_complete(s)})
        con.commit()
    rescore_free(con, sources=[f"{b['ats']}:{b['slug']}" for b in boards])

    # What each company has now, in words, for the Connections tab.
    for company, bs in plan.items():
        srcs = [f"{b['ats']}:{b['slug']}" for b in bs]
        okay = [s for s in srcs if s in ok_sources]
        if not bs:
            result = "Job site not found. Add its careers page link."
        elif not okay:
            err = con.execute(f"SELECT error FROM boards WHERE (ats || ':' || slug) IN ({','.join('?' * len(srcs))})"
                              " AND error IS NOT NULL", srcs).fetchone()
            result = "Couldn't reach its job site" + (f" ({err[0][:80]})" if err else "") + ". Try again later."
        else:
            n = con.execute(f"""SELECT COUNT(DISTINCT job_id) FROM sightings
                                WHERE last_seen >= ? AND source IN ({','.join('?' * len(okay))})""",
                            (now, *okay)).fetchone()[0]
            result = f"{n} opening{'s' if n != 1 else ''} that could fit you on its job site"
        con.execute("UPDATE connections SET last_searched=?, last_result=? WHERE company=?", (now, result, company))
        log(f"  {company}: {result}")
    con.commit()
    log(f"Found {stats['new']} new jobs.")

    for track in ("swe", "people"):
        try:
            run_score(con, limit=score_limit, track=track, connections_only=True, log=log)
        except Exception as e:  # keep what was found even if Claude isn't answering
            log(f"Scoring failed: {e}")
    log("Done.")


def overview(con):
    """The Connections list for the page: each company, who you know, and what's open."""
    from .server import list_jobs
    jobs = list_jobs(con, {"track": "connections", "view": "new", "loc": "us", "limit": "1000000"})["jobs"]
    conn_keys, open_by = keys(con), {}
    for j in jobs:
        k = match(company_key(j["company"]), conn_keys)
        open_by[k] = open_by.get(k, 0) + 1
    out = []
    for r in con.execute("SELECT * FROM connections ORDER BY company COLLATE NOCASE"):
        key = company_key(r["company"])
        sites = sorted({f"{b['ats'].capitalize()}" for b in con.execute("SELECT ats, company FROM boards WHERE status != 'missing'")
                        if match(company_key(b["company"]), {key: None})})
        out.append({**dict(r), "to_review": open_by.get(key, 0), "sites": sites})
    return out
