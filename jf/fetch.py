"""One fetch run: pull every source, merge into the database, re-rank.

Commit before waiting on the network: an open write locks the database, and the website's
buttons (Applied, Not for me...) can't save until it is released."""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import classify, db, net, verify
from .prefs import load_prefs
from .sources import ats, ats_more, feeds, job_mail


def log(msg):
    print(msg, flush=True)


def _store(con, jobs, source, now, stats):
    for j in jobs:
        if db.upsert_job(con, j, source, now):
            stats["new"] += 1
    stats["seen"] += len(jobs)


def _discover_from_links(con, links, origin):
    """links: (url, company name or None) pairs. Returns how many boards are new."""
    count = lambda: con.execute("SELECT COUNT(*) FROM boards").fetchone()[0]
    before = count()
    for url, company in links:
        b = ats.board_from_url(url)
        if b:
            db.upsert_board(con, b[0], b[1], b[2], company=company, origin=origin)
    return count() - before


def _adopt_new_systems(con):
    """Jobs found on lists before their job system could be read were stored under a made-up id
    (company + title). Give them the system's own id, so the list's copy and the board's copy stay
    one job and anything you marked stays marked, and start watching those boards."""
    like = " OR ".join("url LIKE ?" for _ in ats_more.URL_HINTS)
    rows = con.execute(f"SELECT id, url, company, status, status_at FROM jobs WHERE {like}",
                       [f"%{h}%" for h in ats_more.URL_HINTS]).fetchall()
    moved = 0
    for r in rows:
        new = ats.job_key(r["url"]) if r["id"].startswith("ct:") else None
        if not new:
            continue
        there = con.execute("SELECT status FROM jobs WHERE id=?", (new,)).fetchone()
        if there is None:
            con.execute("UPDATE jobs SET id=? WHERE id=?", (new, r["id"]))
        else:
            if there["status"] == "new" and r["status"] != "new":
                con.execute("UPDATE jobs SET status=?, status_at=? WHERE id=?", (r["status"], r["status_at"], new))
            con.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
        con.execute("UPDATE OR IGNORE sightings SET job_id=? WHERE job_id=?", (new, r["id"]))
        con.execute("DELETE FROM sightings WHERE job_id=?", (r["id"],))
        moved += 1
    con.commit()
    added = _discover_from_links(con, [(r["url"], r["company"]) for r in rows], origin="list")
    con.commit()
    return moved, added


def _paylocity_boards(con, limit=60):
    """Paylocity links only name the job, so its page is opened once to learn the company's board."""
    tried = {r[0] for r in con.execute("SELECT name FROM probes WHERE name LIKE 'paylocity:%'")}
    todo = [r for r in con.execute("SELECT id, url, company FROM jobs WHERE active=1 AND id LIKE 'paylocity:%' ORDER BY first_seen DESC")
            if r["id"] not in tried][:limit]
    added = 0
    for r in todo:
        try:
            b = ats_more.paylocity_board(r["url"])
        except net.NotFound:
            b = None
        except net.FetchError:
            continue
        if b and not con.execute("SELECT 1 FROM boards WHERE ats=? AND slug=?", b[:2]).fetchone():
            db.upsert_board(con, b[0], b[1], b[2], company=r["company"], origin="list")
            added += 1
        con.execute("INSERT OR REPLACE INTO probes (name, checked) VALUES (?,?)", (r["id"], int(time.time())))
        con.commit()   # don't hold the database while waiting on the next page
    return added


def _mail_done(con, site, now, found=None, error=None):
    """Remember how reading a site's alert emails went, for the next run and the page."""
    con.execute("INSERT OR IGNORE INTO mail_sites (site) VALUES (?)", (site,))
    if error:
        con.execute("UPDATE mail_sites SET error=?, error_at=? WHERE site=?", (error[:300], now, site))
    else:
        con.execute("UPDATE mail_sites SET last_ok=?, error=NULL, error_at=NULL WHERE site=?", (now, site))
    if found:
        con.execute("UPDATE mail_sites SET last_email=? WHERE site=?", (now, site))
    con.commit()


def is_complete(source):
    """True if this source lists every open job, so a job missing from it has closed."""
    kind, _, rest = source.partition(":")
    return kind in ats.COMPLETE_ATS or (kind == "list" and rest in feeds.LISTS)


def _probe_names(con, names, origin, prefix="hnad"):
    """Look for job boards for companies named in HN job ads or job alert emails (cached, so cheap after
    the first time)."""
    from .discover import _probe_company, slug_candidates
    tried = {r[0] for r in con.execute("SELECT name FROM probes")}
    added = 0
    for name in names:
        key = f"{prefix}:{name.lower()}"
        if key in tried:
            continue
        try:
            for a, s, company in _probe_company(name, slug_candidates(name)):
                db.upsert_board(con, a, s, {}, company=company, origin=origin)
                added += 1
        except Exception:
            continue
        con.execute("INSERT OR REPLACE INTO probes (name, checked) VALUES (?,?)", (key, int(time.time())))
        con.commit()
    return added


def run_fetch(con, workers=16, only_boards=None, skip_boards=False):
    now = int(time.time())
    stats = {"new": 0, "seen": 0, "errors": 0, "boards_ok": 0, "boards_missing": 0, "boards_added": 0}
    ok_sources = set()
    moved, added = _adopt_new_systems(con)
    if moved or added:
        log(f"Matched {moved} listed jobs to their company job boards, {added} new boards to watch.")
    have_desc = {r[0] for r in con.execute("SELECT id FROM jobs WHERE length(description) > 200")}

    # 1. Feeds (lists, HN, remote boards, Amazon, Microsoft) run in parallel.
    feed_jobs = {f"list:{name}": (feeds.fetch_list, (name,)) for name in feeds.LISTS}
    feed_jobs.update({f"list:{name}": (feeds.fetch_table_list, (name,)) for name in feeds.TABLE_LISTS})
    feed_jobs.update({
        "hn": (feeds.fetch_hn, ()),
        "hn-ads": (feeds.fetch_hn_job_ads, ()),
        "remotive": (feeds.fetch_remotive, ()),
        "remoteok": (feeds.fetch_remoteok, ()),
        "himalayas": (feeds.fetch_himalayas, ()),
        "amazon": (feeds.fetch_amazon, ()),
        "microsoft": (feeds.fetch_microsoft, (have_desc,)),
    })
    # Job alert emails (Handshake, LinkedIn, Indeed...), read from Gmail through Claude (see sources/job_mail.py).
    if load_prefs().get("job_alert_emails", True):
        last = {r["site"]: r["last_ok"] for r in con.execute("SELECT site, last_ok FROM mail_sites")}
        for site in job_mail.SITES:
            feed_jobs[f"mail:{site}"] = (job_mail.fetch_alerts, (site, job_mail.days_back(last.get(site), now)))
    log(f"Fetching {len(feed_jobs)} feeds (GitHub job lists, Hacker News, remote boards, Amazon, Microsoft"
        + (", job alert emails" if "mail:handshake" in feed_jobs else "") + ")...")
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(fn, *args): src for src, (fn, args) in feed_jobs.items()}
        for fut in as_completed(futs):
            src = futs[fut]
            try:
                res = fut.result()
                if src.startswith("mail:"):
                    _mail_done(con, src[5:], now, found=res[2])
            except job_mail.Incomplete as e:   # keep what was read; the next run reaches back for the rest
                stats["errors"] += 1
                log(f"  ! {src}: {e}")
                res = e.result
                _mail_done(con, src[5:], now, found=res[2], error=str(e))
            except Exception as e:  # one bad feed shouldn't stop the run
                stats["errors"] += 1
                log(f"  ! {src}: {e}")
                if src.startswith("mail:"):
                    _mail_done(con, src[5:], now, error=str(e))
                continue
            links = []
            if src == "hn":
                res, urls = res
                links = [(u, None) for u in urls]
            elif src == "hn-ads":
                links, names = res
                res = []
                stats["boards_added"] += _probe_names(con, names, origin=src)
            elif src.startswith("mail:"):
                res, names, _found, left_out = res
                links = [(j["url"], j["company"]) for j in res]
                stats["boards_added"] += _probe_names(con, names, origin=src, prefix="mail")
                if left_out:   # so nothing disappears without a trace
                    log(f"  {src}: left out {len(left_out)} that aren't software / PM or are senior: " + "; ".join(left_out[:15]))
            elif src.startswith("list:"):
                links = [(j["url"], j["company"]) for j in res]
            _store(con, res, src, now, stats)
            added = _discover_from_links(con, links, origin=src)
            stats["boards_added"] += added
            con.commit()
            ok_sources.add(src)
            log(f"  {src}: " + (f"{len(links)} links" if src == "hn-ads" else f"{len(res)} relevant jobs")
                + (f", {added} new company boards found" if added else ""))
    con.commit()

    # 2. Company job boards.
    if not skip_boards:
        stats["boards_added"] += _paylocity_boards(con)
        # Boards that were gone get another look now and then: a wrong "not found" shouldn't be forever.
        q = "SELECT ats, slug, extra, company FROM boards WHERE status != 'missing' OR COALESCE(last_checked, 0) < ?"
        boards = [r for r in con.execute(q, (now - RECHECK_GONE,))]
        if only_boards:
            boards = [b for b in boards if b["ats"] in only_boards]
        log(f"Checking {len(boards)} company job boards directly...")
        fetch_boards(con, boards, now, stats, ok_sources, have_desc, workers)
        con.commit()

    gone = db.mark_inactive(con, now, {s for s in ok_sources if is_complete(s)})
    con.commit()
    if not skip_boards:
        try:
            gone += verify.run_verify(con, now, log=log)["closed"]
        except Exception as e:  # checking is a bonus; never fail the run over it
            log(f"  ! checking dropped-off jobs failed: {e}")
    rescore_free(con)
    db.log_run(con, "fetch", now, stats)
    con.commit()
    log(f"Done: {stats['new']} new jobs, {stats['seen']} relevant postings seen, {gone} closed, "
        f"{stats['boards_ok']} boards OK, {stats['boards_missing']} gone, {stats['errors']} errors.")
    return stats


# Postings whose full text is read per connection board each run (other boards: ats.MAX_DETAILS).
CONNECTION_DETAILS = 150
RETRY_WAIT = 20   # seconds before trying failed boards again
RECHECK_GONE = 7 * 86400


def fetch_boards(con, boards, now, stats, ok_sources, have_desc, workers=16, log=log):
    """Pull each company job board (rows with ats, slug, extra, company) and store what's relevant."""
    from . import connections
    from .text import company_key
    conn_keys = connections.keys(con)

    def work(b):
        extra = json.loads(b["extra"] or "{}")
        # Companies where you know someone: keep senior and staff roles too (they're hidden only
        # when they ask for too many years) and read more of their postings.
        if b["company"] and connections.match(company_key(b["company"]), conn_keys):
            extra.update(any_level=True, details=CONNECTION_DETAILS)
        return ats.FETCHERS[b["ats"]](b["slug"], extra, have_desc)

    def run(batch, workers, last):
        """One pass over `batch`. Returns the boards that couldn't be reached."""
        failed, done = [], 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(work, b): b for b in batch}
            for fut in as_completed(futs):
                b = futs[fut]
                src = f"{b['ats']}:{b['slug']}"
                done += 1
                try:
                    company, total, jobs = fut.result()
                except net.NotFound:
                    con.execute("UPDATE boards SET status='missing', last_checked=? WHERE ats=? AND slug=?", (now, b["ats"], b["slug"]))
                    con.commit()
                    stats["boards_missing"] += 1
                    continue
                except Exception as e:
                    failed.append(b)
                    if last:
                        stats["errors"] += 1
                        con.execute("UPDATE boards SET status='error', error=?, last_checked=? WHERE ats=? AND slug=?",
                                    (str(e)[:200], now, b["ats"], b["slug"]))
                        con.commit()
                    continue
                name = b["company"] or company or _pretty(b["slug"])
                for j in jobs:
                    if not j.get("company") or j["company"] == b["slug"]:
                        j["company"] = name
                _store(con, jobs, src, now, stats)
                con.execute(
                    "UPDATE boards SET status='ok', error=NULL, last_checked=?, total_jobs=?, relevant_jobs=?, company=? WHERE ats=? AND slug=?",
                    (now, total, len(jobs), name, b["ats"], b["slug"]))
                con.commit()
                ok_sources.add(src)
                stats["boards_ok"] += 1
                if done % 100 == 0:
                    log(f"  ...{done}/{len(batch)} boards, {stats['new']} new jobs so far")
        return failed

    # Job sites have short bad spells (Workday has skipped 200 companies in one morning), so the
    # boards that failed get another go, slower, once the rest are done.
    failed = run(boards, workers, last=False)
    if failed:
        log(f"  Trying {len(failed)} job sites that didn't answer again...")
        time.sleep(RETRY_WAIT)
        failed = run(failed, min(workers, 6), last=True)
        log(f"  {len(failed)} still didn't answer; they're tried again next time." if failed else "  All of them answered this time.")
    con.commit()


def _pretty(slug):
    s = slug.split("/")[0]
    return s.replace("-", " ").replace("_", " ").title()


def rescore_free(con, sources=None):
    """Recompute level, location, flags, and the free fit score for active jobs
    (only those seen on `sources`, e.g. {"lever:palantir"}, when given)."""
    prefs = load_prefs(con)
    q = "SELECT id, company, title, location, remote, description, terms, on_lists FROM jobs WHERE active=1"
    args = ()
    if sources is not None:
        sources = list(sources)
        if not sources:
            return 0
        q += f" AND id IN (SELECT job_id FROM sightings WHERE source IN ({','.join('?' * len(sources))}))"
        args = tuple(sources)
    rows = con.execute(q, args).fetchall()
    list_levels = {r[0]: r[1] for r in con.execute(
        "SELECT job_id, CASE WHEN source LIKE '%intern%' THEN 'intern' ELSE 'newgrad' END FROM sightings WHERE source LIKE 'list:%'")}
    updates = []
    for r in rows:
        terms = json.loads(r["terms"] or "[]")
        desc = r["description"] or ""
        level = classify.level_of(r["title"], desc, terms)
        if level in ("unspecified", "mid") and r["id"] in list_levels:
            level = list_levels[r["id"]]
        job = {
            "company": r["company"], "title": r["title"], "description": desc, "terms": terms,
            "level": level, "loc_class": classify.location_class(r["location"], r["remote"]),
            "years_req": classify.years_required(desc), "clearance": classify.clearance(desc),
            "track": classify.track_of(r["title"], any_level=True) or "swe",
        }
        score, why = classify.free_fit(job, prefs)
        near = classify.near_home(r["location"], prefs.get("commute_cities") or ())
        updates.append((level, job["loc_class"], job["years_req"], job["clearance"], job["track"],
                        score, json.dumps(why), 1 if near else 0, r["id"]))
    for i in range(0, len(updates), 2000):
        con.executemany(
            """UPDATE jobs SET level=?, loc_class=?, years_req=?, clearance=?, track=?, free_score=?, free_reasons=?,
                   near_home=? WHERE id=?""",
            updates[i:i + 2000])
        con.commit()
    return len(updates)


if __name__ == "__main__":
    run_fetch(db.connect())
    sys.exit(0)
