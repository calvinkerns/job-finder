#!/usr/bin/env python3
"""Job Finder: pulls internship and new-grad software jobs from many sources,
ranks them against your profile, and shows them in a local web app.

  python3 jobfinder.py fetch       pull new jobs from every source
  python3 jobfinder.py score       score the top unscored jobs with Claude (your subscription)
                                   add --track people for PM / sales-engineering roles
  python3 jobfinder.py run         fetch, then score both tracks
  python3 jobfinder.py daily       run + desktop notification (what the widget runs each morning)
  python3 jobfinder.py discover    find more company job boards (YC startups + seeds.json)
  python3 jobfinder.py serve       open the web app at http://127.0.0.1:8765
  python3 jobfinder.py stats       quick summary
  python3 jobfinder.py top         print the current top 20 in the terminal
  python3 jobfinder.py lifetimes   how long postings stay up, by company and job board
  python3 jobfinder.py summary     today's numbers and top 5 as JSON (used by the widget)
  python3 jobfinder.py mark ID applied|liked|hidden|new
"""

import argparse
import json
import sys
import time

from jf import db
from jf.lock import Busy, run_lock


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--feeds-only", action="store_true", help="skip company job boards (fast)")
    s = sub.add_parser("score")
    s.add_argument("--limit", type=int, default=150, help="max jobs to score this run")
    s.add_argument("--model", help="Claude model alias (default from my/prefs.json, usually haiku)")
    s.add_argument("--rescore", action="store_true", help="re-score jobs that already have a score")
    s.add_argument("--track", choices=["swe", "people"], default="swe",
                   help="swe = software engineering, people = PM / sales engineering")
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=150, help="max jobs to score per track")
    d = sub.add_parser("discover")
    d.add_argument("--no-yc", action="store_true")
    sv = sub.add_parser("serve")
    sv.add_argument("--port", type=int, default=8765)
    sub.add_parser("connections", help="search only the job sites of companies where you know someone")
    sub.add_parser("stats")
    t = sub.add_parser("top")
    t.add_argument("--track", choices=["swe", "people"], default="swe")
    sub.add_parser("rerank", help="recompute the free scores (after editing prefs)")
    dl = sub.add_parser("daily", help="fetch + score both tracks + notification")
    dl.add_argument("--limit", type=int, default=150)
    sub.add_parser("summary", help="today's numbers and top 5, as JSON")
    sub.add_parser("lifetimes", help="how long postings stay up")
    m = sub.add_parser("mark", help="set a job's status")
    m.add_argument("id")
    m.add_argument("status", choices=["applied", "liked", "hidden", "disliked", "new"])
    a = p.parse_args()

    con = db.connect()
    if a.cmd in ("fetch", "score", "run", "daily", "discover", "connections"):
        try:
            with run_lock():
                return run_task(con, a)
        except Busy as e:
            print(f"Not started: {e}.", flush=True)
            return 1
    if a.cmd == "summary":
        from jf.summary import build_summary
        print(json.dumps(build_summary(con)))
    elif a.cmd == "mark":
        cur = con.execute("UPDATE jobs SET status=?, status_at=? WHERE id=?", (a.status, int(time.time()), a.id))
        con.commit()
        if not cur.rowcount:
            print(f"No job with id {a.id}", file=sys.stderr)
            return 1
    elif a.cmd == "lifetimes":
        from jf.lifetimes import Lifetimes
        r = Lifetimes(con).report(con)
        if not r["samples"]:
            print("No closed postings measured yet. This fills in as daily fetches notice jobs being taken down.")
            return 0
        print(f"Median posting stays up {r['overall']:.0f} days ({r['samples']} closed postings measured).\n")
        print("By job board:")
        for name, med, n in r["boards"]:
            print(f"  {name:18} {med:5.0f} days   ({n} postings)")
        if r["companies"]:
            print("\nBy company (3+ closed postings):")
            for name, med, n in r["companies"]:
                print(f"  {(name or '?')[:28]:28} {med:5.0f} days   ({n} postings)")
    else:
        return run_task(con, a)
    return 0


def run_task(con, a):
    if a.cmd == "fetch":
        from jf.fetch import run_fetch
        run_fetch(con, skip_boards=a.feeds_only)
    elif a.cmd == "score":
        from jf.score import run_score
        run_score(con, limit=a.limit, model=a.model, rescore=a.rescore, track=a.track)
    elif a.cmd == "run":
        from jf.fetch import run_fetch
        from jf.score import run_score
        run_fetch(con)
        run_score(con, limit=a.limit, track="swe")
        run_score(con, limit=a.limit // 2, track="people")
    elif a.cmd == "daily":
        from jf.fetch import run_fetch
        from jf.score import run_score
        from jf.summary import build_summary, notify
        print(time.strftime("Daily run started %Y-%m-%d %H:%M"), flush=True)
        run_fetch(con)
        for track, limit in (("swe", a.limit), ("people", a.limit // 2)):
            try:
                run_score(con, limit=limit, track=track)
            except Exception as e:  # e.g. Claude not signed in: keep the fetched jobs, skip scoring
                print(f"Scoring {track} failed: {e}", flush=True)
        notify(build_summary(con))
    elif a.cmd == "connections":
        from jf.connections import run_search
        run_search(con, log=lambda m: print(m, flush=True))
    elif a.cmd == "discover":
        from jf.discover import run_discover
        run_discover(con, yc=not a.no_yc)
    elif a.cmd == "serve":
        from jf.server import serve
        serve(a.port)
    elif a.cmd == "rerank":
        from jf.fetch import rescore_free
        print(f"Re-ranked {rescore_free(con)} jobs.")
    elif a.cmd == "stats":
        from jf.server import stats
        st = stats(con)
        st.pop("runs")
        for k, v in st.items():
            print(f"  {k:10} {v}")
    elif a.cmd == "top":
        from jf.server import list_jobs
        for j in list_jobs(con, {"limit": "20", "track": a.track})["jobs"]:
            tag = "AI" if j["ai_score"] is not None else "  "
            radar = {"off": "*", "known": "~", "listed": " "}[j["radar"]]
            print(f"{j['overall']:4} {tag}{radar} {j['company'][:22]:22} {j['title'][:55]:55} {(j['location'] or '')[:28]}")
        print("\n* = off the radar (company not on the big lists)   ~ = role not listed   AI = scored by Claude")
    return 0


if __name__ == "__main__":
    sys.exit(main())
