"""Watch a company you came across (on Indeed, LinkedIn, a career fair...): find its own job
board, check it right away, and keep checking it in every daily search from then on."""

import time

from . import db
from .sources import ats, ats_more
from .text import company_key

_SITES = ats.READABLE


def watch(con, company="", url=""):
    from .discover import _probe_company, slug_candidates
    from .fetch import fetch_boards, rescore_free

    company, url = (company or "").strip(), (url or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    if any(s in url for s in ("indeed.com", "linkedin.com", "joinhandshake.com")):
        return {"error": "Job Finder can't read Indeed, LinkedIn or Handshake pages. Type the company's name instead "
                         "(and its own careers page link, if you have it)."}
    if not company and not url:
        return {"error": "Type the company's name or paste its careers page link."}

    found = []   # (ats, slug, extra)
    if url:
        b = ats.board_from_url(url) or ats_more.paylocity_board(url)
        if not b:
            return {"error": f"That link isn't a job site Job Finder can read ({_SITES}). "
                             "Leave it blank and it will look for the company by name."}
        found.append(b)
    else:
        key = company_key(company)
        found += [(r["ats"], r["slug"], None) for r in con.execute(
            "SELECT ats, slug, company FROM boards WHERE status != 'missing'") if company_key(r["company"]) == key]
        if not found:
            found += [(a, s, {}) for a, s, _name in _probe_company(company, slug_candidates(company))]
    already = bool(found) and not url
    if not found:
        return {"error": f"Couldn't find {company}'s job site by its name. "
                         f"Paste its careers page link ({_SITES} links work)."}

    for a, s, extra in found:
        if extra is not None:
            db.upsert_board(con, a, s, extra, company=company or None, origin="manual")
    con.commit()
    rows = [con.execute("SELECT ats, slug, extra, company FROM boards WHERE ats=? AND slug=?", (a, s)).fetchone()
            for a, s, _ in found]

    # Check it now so its jobs show up right away.
    now = int(time.time())
    stats = {"new": 0, "seen": 0, "errors": 0, "boards_ok": 0, "boards_missing": 0, "boards_added": 0}
    have_desc = {r[0] for r in con.execute("SELECT id FROM jobs WHERE length(description) > 200")}
    fetch_boards(con, rows, now, stats, set(), have_desc, workers=4, log=lambda m: None)
    rescore_free(con, sources=[f"{r['ats']}:{r['slug']}" for r in rows])
    con.commit()
    names = [r["company"] or r["slug"] for r in con.execute(
        f"SELECT company, slug FROM boards WHERE (ats || ':' || slug) IN ({','.join('?' * len(rows))})",
        [f"{r['ats']}:{r['slug']}" for r in rows])]
    if stats["errors"] and not stats["boards_ok"]:
        return {"error": "Found its job site but couldn't reach it just now. It's saved, so the daily search "
                         "will keep trying."}
    return {"ok": True, "company": names[0] if names else company, "sites": [f"{r['ats']}" for r in rows],
            "seen": stats["seen"], "new": stats["new"], "already": already}
