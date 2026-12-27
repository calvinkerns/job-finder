"""Local web app: serves web/index.html and a small JSON API. Binds to 127.0.0.1 only."""

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import classify, db, lock
from . import connections as conn
from .lifetimes import Lifetimes
from .prefs import big_company_keys, load_prefs
from .sources import job_mail
from .text import company_key, norm

WEB = os.path.join(db.ROOT, "web")
STATUSES = {"new", "liked", "disliked", "applied", "hidden"}
TRACKS = {"swe", "people"}
# "near" and "big" are sections, not tracks: every job (either track) commutable from home, and every
# job at a big company (those are left out of everything else; see big_companies in prefs).
# "closing" collects jobs (either track) that are about to come down or have been up a long time.
# "connections" holds jobs (either track, big companies included) at companies where you know someone.
VIEWS_BY_TRACK = TRACKS | {"near", "big", "closing", "connections"}
NEAR_BONUS = 12   # commutable jobs are top priority
LOG_PATH = os.path.join(db.DATA, "last_run.log")
STATUS_CHANGED = os.path.join(db.DATA, "status_changed")   # touched when you mark a job on the site

_run = {"proc": None, "task": None, "started": None}
_run_lock = threading.Lock()
# The counts take a second or two to work out. One request computes them at a time, and the
# answer is reused for a short while, so a burst of requests can't pile up and jam the site.
STATS_TTL = 20
_stats_lock = threading.Lock()
_stats_cache = {}   # track -> (time, stats)


def _source_label(src):
    if src.startswith("list:"):
        return {"simplify": "Simplify list", "speedy": "SpeedyApply list", "zapply": "Zapply list"}.get(
            src[5:].split("-")[0], "GitHub list")
    if src.startswith("mail:"):
        return job_mail.SITES[src[5:]][0] + " email" if src[5:] in job_mail.SITES else "Alert email"
    return {"hn": "Hacker News", "remotive": "Remotive", "remoteok": "RemoteOK", "amazon": "Amazon",
            "microsoft": "Microsoft", "himalayas": "Himalayas"}.get(
        src, src.split(":", 1)[0].title() + " board")


# "listed": this job is on the big GitHub lists most students use.
# "known":  the job isn't, but the company is (students know to look there).
# "off":    the company never shows up on those lists. Fewest applicants.
RADAR_BONUS = {"listed": 0, "known": 3, "off": 8}


def known_companies(con):
    return {company_key(r[0]) for r in con.execute(
        "SELECT DISTINCT company FROM jobs WHERE on_lists=1 AND company IS NOT NULL")}


def radar_tier(r, listed_companies):
    if r["on_lists"]:
        return "listed"
    return "known" if company_key(r["company"]) in listed_companies else "off"


def list_jobs(con, q):
    view = q.get("view", "new")
    status_clause = {
        "new": "j.status = 'new'",
        "liked": "j.status = 'liked'",
        "applied": "j.status = 'applied'",
        "hidden": "j.status IN ('hidden','disliked')",
        "all": "1=1",
    }.get(view, "j.status = 'new'")
    active_clause = "j.active = 1" if view in ("new", "all") else "1=1"
    track = q.get("track") if q.get("track") in VIEWS_BY_TRACK else "swe"
    conn_keys = conn.keys(con)
    track_clause = {"near": "j.near_home = 1", "big": "1=1", "closing": "1=1"}.get(track, "COALESCE(j.track, 'swe') = ?")
    track_args = () if track in ("near", "big", "closing") else (track,)
    if track == "connections":
        names = conn.company_names(con, conn_keys)
        track_clause = f"j.company IN ({','.join('?' * len(names))})" if names else "0"
        track_args = tuple(names)
    rows = con.execute(f"""
        SELECT j.id, j.company, j.title, j.location, j.url, j.posted_at, j.first_seen, j.level,
               j.loc_class, j.years_req, j.clearance, j.free_score, j.free_reasons, j.ai_score,
               j.ai_reason, j.ai_flags, j.status, j.on_lists, j.active, j.track,
               j.last_seen, j.closed_at, j.close_kind, j.near_home,
               length(j.description) AS desc_len,
               (SELECT group_concat(source, '|') FROM sightings s WHERE s.job_id = j.id) AS sources
        FROM jobs j
        WHERE {status_clause} AND {active_clause} AND {track_clause}
    """, track_args).fetchall()

    prefs = load_prefs()
    applied = {c.lower() for c in prefs.get("applied_companies", [])}
    listed_companies = known_companies(con)
    big = big_company_keys(prefs)
    long_days = float(prefs.get("long_open_days", 30))
    closing_fit = float(prefs.get("closing_min_fit", 75))
    hide_years = int(prefs.get("connections_hide_years", 8))
    search = (q.get("q") or "").lower().strip()
    # Browse filters only narrow what's left to review. Liked / Applied / Not for me always show
    # everything saved there (otherwise "Fresh: last 3 days" makes older saves look lost).
    browsing = view in ("new", "all")
    level = q.get("level", "any") if browsing else "any"
    loc = q.get("loc", "us") if browsing and track != "near" else "any"
    fresh = float(q.get("fresh") or 0) if browsing else 0
    offradar = browsing and q.get("offradar") == "1"
    scored_only = browsing and q.get("scored") == "1"
    hide_clear = browsing and q.get("noclearance") == "1"
    now = time.time()
    life = Lifetimes(con)

    # A role already applied to or hidden through one source shouldn't come back for review from another.
    handled = set()
    if view == "new":
        handled = {company_key(c) + "|" + norm(t) for c, t in con.execute(
            "SELECT company, title FROM jobs WHERE status IN ('applied','hidden','disliked')")}

    best = {}
    for r in rows:
        if handled and company_key(r["company"]) + "|" + norm(r["title"]) in handled:
            continue
        is_big = company_key(r["company"]) in big
        if track == "big" and not is_big:
            continue
        # Big companies only show in their own tab and Connections (your saved ones still show everywhere).
        if track not in ("big", "connections") and browsing and is_big:
            continue
        if level == "intern" and r["level"] != "intern":
            continue
        if level == "newgrad" and r["level"] not in ("newgrad", "unspecified"):
            continue
        if view == "new":
            if track == "connections":
                if (r["years_req"] or 0) >= hide_years:
                    continue
            elif r["level"] == "senior":
                continue
        lc = r["loc_class"]
        if loc == "wa" and lc != "wa":
            continue
        if loc == "remote" and lc != "remote_us":
            continue
        if loc in ("wa_remote",) and lc not in ("wa", "remote_us"):
            continue
        if loc == "us" and lc == "non_us":
            continue
        t = r["posted_at"] or r["first_seen"]
        if fresh and (not t or now - t > fresh * 86400):
            continue
        radar = radar_tier(r, listed_companies)
        if offradar and radar != "off":
            continue
        if scored_only and r["ai_score"] is None:
            continue
        if hide_clear and r["clearance"] == "required":
            continue
        if search and search not in f"{r['company']} {r['title']} {r['location']}".lower():
            continue
        fit = r["ai_score"] if r["ai_score"] is not None else r["free_score"] or 0
        overall = (fit + classify.freshness_bonus(r["posted_at"], r["first_seen"], now) + RADAR_BONUS[radar]
                   + (NEAR_BONUS if r["near_home"] else 0))
        sources = sorted({_source_label(s) for s in (r["sources"] or "").split("|") if s})
        job = {k: r[k] for k in r.keys() if k not in ("sources",)}
        job.update({
            "fit": fit, "overall": overall, "sources": sources, "radar": radar,
            "free_reasons": json.loads(r["free_reasons"] or "[]"),
            "ai_flags": json.loads(r["ai_flags"] or "[]"),
            "applied_before": (r["company"] or "").lower() in applied,
        })
        ck = conn.match(company_key(r["company"]), conn_keys)
        job["connection"] = conn_keys[ck][1] if ck else None
        life.annotate(job, now)
        job["long_open"] = not job["closing_soon"] and ((job["open_days"] or 0) >= long_days or job["outlasted"])
        if track == "closing" and (fit < closing_fit or not (job["closing_soon"] or job["long_open"])):
            continue
        # Collapse duplicates of the same role (same company + title from different sources/locations).
        key = company_key(r["company"]) + "|" + norm(r["title"])
        prev = best.get(key)
        if prev is None or (job["fit"], job["desc_len"] or 0) > (prev["fit"], prev["desc_len"] or 0):
            if prev is not None:
                job["sources"] = sorted(set(job["sources"]) | set(prev["sources"]))
                job["on_lists"] = job["on_lists"] or prev["on_lists"]
                if prev["radar"] == "listed":
                    job["radar"] = "listed"
                job["dupes"] = prev.get("dupes", 0) + 1
            best[key] = job
        else:
            prev["sources"] = sorted(set(prev["sources"]) | set(job["sources"]))
            prev["dupes"] = prev.get("dupes", 0) + 1

    jobs = list(best.values())
    sort = q.get("sort", "overall")
    if sort == "fit":
        jobs.sort(key=lambda j: (j["fit"], j["overall"]), reverse=True)
    elif sort == "newest":
        jobs.sort(key=lambda j: j["posted_at"] or j["first_seen"] or 0, reverse=True)
    elif track == "closing":
        # About to come down first, then long-open ones; best fit first within each.
        jobs.sort(key=lambda j: (j["closing_soon"], j["overall"], j["fit"]), reverse=True)
    else:
        jobs.sort(key=lambda j: (j["overall"], j["fit"]), reverse=True)
    limit = min(int(q.get("limit") or 150), 1000)
    offset = int(q.get("offset") or 0)
    return {"total": len(jobs), "jobs": jobs[offset:offset + limit]}


def near_counts(con):
    """Commutable jobs (not at big companies) still to review, how many showed up in the last day,
    and the same two numbers for the big companies tab."""
    day = int(time.time()) - 86400
    big = big_company_keys()
    out = {"near_to_review": 0, "near_new_24h": 0, "big_to_review": 0, "big_new_24h": 0}
    for company, near, first_seen in con.execute(
            """SELECT company, near_home, first_seen FROM jobs WHERE active=1 AND status='new'
               AND COALESCE(level, '') != 'senior' AND COALESCE(loc_class, '') != 'non_us'"""):
        kind = "big" if company_key(company) in big else "near" if near else None
        if kind:
            out[f"{kind}_to_review"] += 1
            out[f"{kind}_new_24h"] += (first_seen or 0) > day
    return out


def closing_count(con):
    """Jobs in the closing soon / long-open section (default filters)."""
    return list_jobs(con, {"track": "closing", "limit": "0"})["total"]


def stats(con, track="swe"):
    with _stats_lock:
        hit = _stats_cache.get(track)
        if hit and time.time() - hit[0] < STATS_TTL:
            return hit[1]
        s = _stats(con, track)
        _stats_cache[track] = (time.time(), s)
        return s


def mail_status(con):
    """How each site's job alert emails are going, for the line at the top of the page."""
    rows = {r["site"]: r for r in con.execute("SELECT * FROM mail_sites")}
    jobs = dict(con.execute("SELECT source, COUNT(*) FROM sightings WHERE source LIKE 'mail:%' GROUP BY source").fetchall())
    out = []
    for site, (name, *_rest) in job_mail.SITES.items():
        r = rows.get(site)
        out.append({"site": site, "name": name, "jobs": jobs.get(f"mail:{site}", 0),
                    "checked": r["last_ok"] if r else None, "last_email": r["last_email"] if r else None,
                    "error": r["error"] if r else None})
    return out


def _stats(con, track):
    if track in ("near", "big", "closing"):
        s = _track_stats(con, "swe")
        people = _track_stats(con, "people")
        for k in ("active", "new_24h", "scored", "off_radar", "applied", "liked"):
            s[k] += people[k]
    else:
        s = _track_stats(con, track)
    s["mail"] = mail_status(con) if load_prefs().get("job_alert_emails", True) else []
    s["closing_to_review"] = closing_count(con)
    s["connections_to_review"] = list_jobs(con, {"track": "connections", "limit": "0"})["total"]
    return s


def _track_stats(con, track):
    track = track if track in TRACKS else "swe"
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    day = int(time.time()) - 86400
    runs = [dict(r) for r in con.execute("SELECT kind, started, finished, stats FROM runs ORDER BY id DESC LIMIT 5")]
    known = known_companies(con)
    early = con.execute(
        """SELECT company, on_lists FROM jobs WHERE active=1 AND status='new' AND track=?
           AND (level IN ('intern','newgrad') OR (level='unspecified' AND COALESCE(years_req, 0) <= 2))""", (track,))
    life = Lifetimes(con)
    return {
        "median_days": round(life.overall) if life.overall is not None and life.samples >= 20 else None,
        "active": one("SELECT COUNT(*) FROM jobs WHERE active=1 AND track=?", track),
        "new_24h": one("SELECT COUNT(*) FROM jobs WHERE active=1 AND track=? AND first_seen > ?", track, day),
        "scored": one("SELECT COUNT(*) FROM jobs WHERE active=1 AND track=? AND ai_score IS NOT NULL", track),
        "off_radar": sum(1 for r in early if radar_tier(r, known) == "off"),
        "boards": one("SELECT COUNT(*) FROM boards WHERE status='ok'"),
        "applied": one("SELECT COUNT(*) FROM jobs WHERE status='applied' AND track=?", track),
        "liked": one("SELECT COUNT(*) FROM jobs WHERE status='liked' AND track=?", track),
        "runs": runs,
        **near_counts(con),
    }


def run_state():
    with _run_lock:
        p = _run["proc"]
        running = (p is not None and p.poll() is None) or lock.is_running()
        tail = ""
        if os.path.exists(LOG_PATH):
            with open(LOG_PATH, errors="replace") as f:
                tail = "".join(f.readlines()[-12:])
        return {"running": running, "task": _run["task"], "started": _run["started"], "log": tail}


def start_run(task, track=None):
    if task not in ("fetch", "score", "run", "discover", "connections"):
        return {"error": "unknown task"}
    args = [sys.executable, "-u", os.path.join(db.ROOT, "jobfinder.py"), task]
    if task == "score" and track in TRACKS:
        args += ["--track", track]
    with _run_lock:
        if (_run["proc"] is not None and _run["proc"].poll() is None) or lock.is_running():
            return {"error": "a fetch or score is already running (maybe started by the desktop widget)"}
        log = open(LOG_PATH, "w")
        _run["proc"] = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, cwd=db.ROOT)
        _run["task"], _run["started"] = task, int(time.time())
    return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        # Reject requests addressed to any other hostname (DNS-rebinding protection).
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in ("/", "/index.html"):
            with open(os.path.join(WEB, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/ping":   # the desktop widget's "is the website on?" check
            return self._send(200, {"ok": True})
        con = db.connect()
        try:
            if u.path == "/api/jobs":
                return self._send(200, list_jobs(con, q))
            if u.path == "/api/job":
                r = con.execute("SELECT description FROM jobs WHERE id=?", (q.get("id"),)).fetchone()
                return self._send(200, {"description": r[0] if r else ""})
            if u.path == "/api/stats":
                return self._send(200, stats(con, q.get("track", "swe")))
            if u.path == "/api/run":
                return self._send(200, run_state())
            if u.path == "/api/connections":
                return self._send(200, conn.overview(con))
            return self._send(404, {"error": "not found"})
        finally:
            con.close()

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        _stats_cache.clear()   # marking jobs changes the counts
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        # Only accept requests from our own page (blocks other sites posting to localhost).
        origin = self.headers.get("Origin")
        if origin and not origin.startswith(("http://127.0.0.1", "http://localhost")):
            return self._send(403, {"error": "forbidden"})
        if u.path == "/api/status":
            status = body.get("status")
            if status not in STATUSES:
                return self._send(400, {"error": "bad status"})
            con = db.connect()
            try:
                con.execute("UPDATE jobs SET status=?, status_at=? WHERE id=?", (status, int(time.time()), body.get("id")))
                con.commit()
            except sqlite3.OperationalError as e:   # locked by a search for longer than the timeout
                return self._send(503, {"error": str(e)})
            finally:
                con.close()
            _stats_cache.clear()   # again: counts may have been worked out while this waited to save
            # Tells the desktop widget to reload its numbers (applied today, top jobs).
            with open(STATUS_CHANGED, "w") as f:
                f.write(str(int(time.time())))
            return self._send(200, {"ok": True})
        if u.path == "/api/run":
            return self._send(200, start_run(body.get("task"), body.get("track")))
        if u.path == "/api/connections":
            con = db.connect()
            try:
                if body.get("action") == "remove":
                    return self._send(200, conn.remove(con, body.get("company")))
                return self._send(200, conn.add(con, body.get("company"), body.get("note"), body.get("url")))
            finally:
                con.close()
        if u.path == "/api/watch":
            from .watch import watch
            con = db.connect()
            try:
                return self._send(200, watch(con, body.get("company"), body.get("url")))
            except Exception as e:
                return self._send(200, {"error": f"Something went wrong: {e}"})
            finally:
                con.close()
        if u.path == "/api/quit":
            self._send(200, {"ok": True})
            # shutdown() blocks until serve_forever exits, so it can't run on this request's thread.
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        return self._send(404, {"error": "not found"})


def serve(port=8765):
    db.connect().close()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Job Finder running at http://127.0.0.1:{port}  (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    httpd.server_close()
    print("Job Finder stopped.", flush=True)
