"""How long job postings stay up.

A posting's life runs from when it was posted (or first seen, if the source has no
date) to the last time we saw it open. Only postings confirmed taken down count
(close_kind = 'gone'), not ones that just aged out of a source we can't check.
Fetches run about daily, so numbers are accurate to about a day. When there was a
longer gap between the last sighting and noticing it was gone, the midpoint of that
gap is used as the closing time.
"""

import statistics
import time

from .text import company_key

DAY = 86400
MIN_COMPANY = 3   # closed postings needed before trusting a company's typical lifetime
MIN_ATS = 10

_ATS_NAMES = {"ct": "Lists only", "gh": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "wd": "Workday", "sr": "SmartRecruiters",
              "workable": "Workable", "recruitee": "Recruitee", "amazon": "Amazon", "ms": "Microsoft"}


def ats_of(job_id):
    return (job_id or "").split(":", 1)[0]


def closed_estimate(last_seen, closed_at):
    """Best guess at when a posting came down: between the last time it was seen and when we noticed."""
    if not closed_at or not last_seen or closed_at - last_seen <= 1.5 * DAY:
        return last_seen
    return (last_seen + closed_at) // 2


def lifetime_days(start, end):
    if not start or not end or end < start:
        return None
    return round((end - start) / DAY, 1)


class Lifetimes:
    """Typical lifetime per company and per job board type, from closed postings."""

    def __init__(self, con):
        rows = con.execute(
            """SELECT id, company, COALESCE(posted_at, first_seen) AS start, last_seen, closed_at FROM jobs
               WHERE close_kind = 'gone' AND COALESCE(posted_at, first_seen) IS NOT NULL""").fetchall()
        by_company, by_ats, every = {}, {}, []
        for r in rows:
            d = lifetime_days(r["start"], closed_estimate(r["last_seen"], r["closed_at"]))
            if d is None:
                continue
            every.append(d)
            by_company.setdefault(company_key(r["company"]), []).append(d)
            by_ats.setdefault(ats_of(r["id"]), []).append(d)
        self.samples = len(every)
        self.overall = statistics.median(every) if every else None
        self.company = {k: (statistics.median(v), len(v)) for k, v in by_company.items()}
        self.ats = {k: (statistics.median(v), len(v)) for k, v in by_ats.items()}

    def typical(self, company, job_id):
        """(median days, based on, sample size) or None if there isn't enough data yet."""
        med, n = self.company.get(company_key(company), (None, 0))
        if n >= MIN_COMPANY:
            return round(med), "company", n
        med, n = self.ats.get(ats_of(job_id), (None, 0))
        if n >= MIN_ATS:
            return round(med), "board", n
        return None

    def annotate(self, job, now=None):
        """Add open_days / lasted_days / typical_days / closing_soon / outlasted to a job dict.

        Closing soon: up 80-150% of the usual lifetime, the window where most postings come down.
        Past that it has outlasted the usual lifetime (often an evergreen or forgotten posting)."""
        now = now or time.time()
        start = job.get("posted_at") or job.get("first_seen")
        if job.get("active"):
            job["open_days"] = lifetime_days(start, now)
            job["lasted_days"] = None
        else:
            job["open_days"] = None
            job["lasted_days"] = (lifetime_days(start, closed_estimate(job.get("last_seen"), job.get("closed_at")))
                                  if job.get("close_kind") == "gone" else None)
        t = self.typical(job.get("company"), job.get("id"))
        job["typical_days"] = t[0] if t else None
        job["typical_basis"] = t[1] if t else None
        up = job["open_days"]
        job["closing_soon"] = bool(t and up is not None and t[0] >= 3 and 0.8 * t[0] <= up <= 1.5 * t[0])
        job["outlasted"] = bool(t and up is not None and t[0] >= 3 and up > 1.5 * t[0])
        return job

    def report(self, con, top=15):
        """Rows for the `lifetimes` command."""
        names = {}
        for r in con.execute("SELECT company FROM jobs WHERE close_kind='gone'"):
            names.setdefault(company_key(r[0]), r[0])
        companies = sorted(((names.get(k, k), m, n) for k, (m, n) in self.company.items() if n >= MIN_COMPANY),
                           key=lambda x: -x[2])[:top]
        boards = sorted(((_ATS_NAMES.get(k, k), m, n) for k, (m, n) in self.ats.items()), key=lambda x: -x[2])
        return {"overall": self.overall, "samples": self.samples, "companies": companies, "boards": boards}
