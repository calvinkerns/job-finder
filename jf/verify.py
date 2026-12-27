"""Is this job still open? Needed to know how long postings last.

Complete sources (Greenhouse/Lever/Ashby/Workable/Recruitee boards, the Simplify and
vanshb03 lists) list every open job, so a job missing from one has closed; that is
handled in db.mark_inactive. Search-style sources (Workday, SmartRecruiters, Amazon,
Microsoft, Himalayas, README lists, HN) only show a few pages, so a job that drops
off them might still be open. For those, ask the posting itself:

- Workday, SmartRecruiters, Amazon, Microsoft: fetch the job; a 404 means it closed.
- Anything else: there is no reliable check, so after AGE_OUT_DAYS without being
  seen it is closed as 'aged' (not counted when measuring how long postings last).
"""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import db, net
from .sources import ats_more
from .sources.ats import _WORKDAY

AGE_OUT_DAYS = 30        # no way to check: give up after this long unseen
CHECKABLE_GIVE_UP = 60   # checks keep failing (errors, not 404s): give up after this long
WORKDAY_PER_RUN = 120    # Workday blocks (403/429) after a burst, especially right after a fetch
_WORKDAY_SLOTS = threading.Semaphore(1)


class _Breaker:
    """Stop asking a site for the rest of the run once it starts refusing us."""

    def __init__(self, limit=5):
        self.limit, self.failures, self.lock = limit, 0, threading.Lock()

    def check(self):
        if self.failures >= self.limit:
            raise net.FetchError("skipped: site is rate limiting this run")

    def failed(self):
        with self.lock:
            self.failures += 1


_workday_breaker = _Breaker()


def _check_workday(url):
    m = _WORKDAY.search(url or "")
    if not m or not m.group(4):
        return None
    tenant, wd, site, path = m.group(1).lower(), m.group(2).lower(), m.group(3), m.group(4)
    with _WORKDAY_SLOTS:
        _workday_breaker.check()
        time.sleep(1)
        try:
            info = net.get_json(f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{path}",
                                retries=0, timeout=20).get("jobPostingInfo") or {}
        except net.FetchError:
            _workday_breaker.failed()
            raise
    return info.get("canApply", True) is not False


def _check_smartrecruiters(url, job_id):
    m = re.search(r"smartrecruiters\.com/([^/]+)/", url or "")
    if not m:
        return None
    d = net.get_json(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{job_id[3:]}",
                     retries=1, timeout=20)
    return d.get("active", True) is not False


def _check_amazon(job_id):
    net.fetch(f"https://www.amazon.jobs/en/jobs/{job_id.split(':', 1)[1]}", retries=1, timeout=20,
              headers={"Accept": "text/html"})
    return True


def _check_microsoft(job_id):
    time.sleep(1)
    net.get_json(f"https://apply.careers.microsoft.com/api/pcsx/position_details"
                 f"?position_id={job_id.split(':', 1)[1]}&domain=microsoft.com", retries=1, timeout=20)
    return True


def _check_oracle(url):
    m = ats_more._ORACLE.search(url or "")
    if not m or not m.group(3):
        return None
    return ats_more.oracle_detail(m.group(1), m.group(2), m.group(3)) is not None


def checker(job_id, url):
    """A function returning True (open) / False (closed), or None if this job can't be checked."""
    if job_id.startswith("wd:"):
        return lambda: _check_workday(url)
    if job_id.startswith("sr:"):
        return lambda: _check_smartrecruiters(url, job_id)
    if job_id.startswith("amazon:"):
        return lambda: _check_amazon(job_id)
    if job_id.startswith("ms:"):
        return lambda: _check_microsoft(job_id)
    if job_id.startswith("oracle:"):
        return lambda: _check_oracle(url)
    return None


def run_verify(con, run_start, budget=300, workers=8, log=print):
    """Check jobs that weren't seen this run. Best-ranked and saved jobs go first, then
    the ones checked longest ago, so every job gets looked at every so often."""
    now = int(time.time())
    base = "SELECT id, url, last_seen FROM jobs WHERE active=1 AND last_seen < ?"
    rows = con.execute(base + """ ORDER BY (status IN ('liked','applied')) DESC,
                                  COALESCE(ai_score, free_score, 0) DESC""", (run_start,)).fetchall()
    global _workday_breaker
    _workday_breaker = _Breaker()
    todo, aged, seen, workday = [], [], set(), 0
    for r in rows:
        fn = checker(r["id"], r["url"])
        if fn is None:
            if r["last_seen"] < now - AGE_OUT_DAYS * 86400:
                aged.append(r["id"])
        elif r["last_seen"] < now - CHECKABLE_GIVE_UP * 86400:
            aged.append(r["id"])
        elif r["id"].startswith("wd:"):
            workday += 1
            if workday <= WORKDAY_PER_RUN:
                todo.append((r, fn))
        else:
            todo.append((r, fn))
    # Half the budget for the best jobs, half for the longest unchecked.
    top = todo[: budget // 2]
    rest = sorted(todo[budget // 2:], key=lambda t: t[0]["last_seen"])[: budget - len(top)]
    batch = [t for t in top + rest if not (t[0]["id"] in seen or seen.add(t[0]["id"]))]

    closed = still_open = errors = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(fn): r["id"] for r, fn in batch}
        for fut in as_completed(futs):
            jid = futs[fut]
            try:
                ok = fut.result()
            except net.NotFound:
                ok = False
            except (net.FetchError, ValueError):
                errors += 1
                continue
            if ok is None:
                continue
            if ok:
                con.execute("UPDATE jobs SET last_seen=? WHERE id=?", (now, jid))
                still_open += 1
            else:
                db.close_job(con, jid, now, "gone")
                closed += 1
            con.commit()   # don't hold the database while waiting on the next check
    for jid in aged:
        db.close_job(con, jid, now, "aged")
    con.commit()
    if batch or aged:
        log(f"Checked {len(batch)} jobs that dropped out of search results: {still_open} still open, "
            f"{closed} closed, {errors} couldn't be checked" + (f"; {len(aged)} stale jobs retired" if aged else "") + ".")
    return {"checked": len(batch), "closed": closed, "open": still_open, "aged": len(aged)}
