"""SQLite storage for jobs, watched job boards, and per-source sightings."""

import json
import os
import sqlite3
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA, "jobs.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    company       TEXT,
    title         TEXT,
    location      TEXT,
    remote        INTEGER DEFAULT 0,
    url           TEXT,
    description   TEXT DEFAULT '',
    terms         TEXT DEFAULT '[]',
    posted_at     INTEGER,
    first_seen    INTEGER,
    last_seen     INTEGER,
    active        INTEGER DEFAULT 1,
    on_lists      INTEGER DEFAULT 0,
    level         TEXT,
    loc_class     TEXT,
    years_req     INTEGER,
    clearance     TEXT,
    free_score    INTEGER,
    free_reasons  TEXT DEFAULT '[]',
    ai_score      INTEGER,
    ai_reason     TEXT,
    ai_flags      TEXT DEFAULT '[]',
    ai_model      TEXT,
    ai_scored_at  INTEGER,
    status        TEXT DEFAULT 'new',
    status_at     INTEGER
);
CREATE INDEX IF NOT EXISTS jobs_active ON jobs(active, status);

CREATE TABLE IF NOT EXISTS sightings (
    job_id     TEXT,
    source     TEXT,
    last_seen  INTEGER,
    PRIMARY KEY (job_id, source)
);

CREATE TABLE IF NOT EXISTS boards (
    ats           TEXT,
    slug          TEXT,
    extra         TEXT DEFAULT '{}',
    company       TEXT,
    origin        TEXT,
    status        TEXT DEFAULT 'unchecked',
    last_checked  INTEGER,
    total_jobs    INTEGER,
    relevant_jobs INTEGER,
    error         TEXT,
    PRIMARY KEY (ats, slug)
);

CREATE TABLE IF NOT EXISTS probes (
    name     TEXT PRIMARY KEY,
    checked  INTEGER
);

-- Companies where you know someone (the Connections tab). Their job sites get their own quick search.
CREATE TABLE IF NOT EXISTS connections (
    company       TEXT PRIMARY KEY,
    note          TEXT DEFAULT '',    -- who you know there
    url           TEXT DEFAULT '',    -- careers page, if the search can't find it on its own
    added_at      INTEGER,
    last_searched INTEGER,
    last_result   TEXT DEFAULT ''     -- what the last search found, in words
);

-- How reading each site's job alert emails is going (sources/job_mail.py).
CREATE TABLE IF NOT EXISTS mail_sites (
    site        TEXT PRIMARY KEY,
    last_ok     INTEGER,    -- last time every alert email was read
    last_email  INTEGER,    -- last run that found any
    error       TEXT,       -- why the last read failed, if it did
    error_at    INTEGER
);

CREATE TABLE IF NOT EXISTS runs (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT,
    started   INTEGER,
    finished  INTEGER,
    stats     TEXT
);
"""


def connect(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")   # safe with WAL, and makes small, frequent commits cheap
    con.executescript(SCHEMA)
    # Columns added after the first version: upgrade older databases in place.
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    if "track" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN track TEXT DEFAULT 'swe'")
    # closed_at: when we noticed the posting was gone. close_kind: 'gone' (confirmed taken down)
    # or 'aged' (a source with no way to check stopped mentioning it; not used for lifetimes).
    if "closed_at" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN closed_at INTEGER")
    if "close_kind" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN close_kind TEXT")
    # near_home: commutable from home (Kirkland). Set by rescore_free.
    if "near_home" not in cols:
        con.execute("ALTER TABLE jobs ADD COLUMN near_home INTEGER DEFAULT 0")
    con.commit()
    return con


def upsert_job(con, job, source, now):
    """Insert or merge a job seen from `source`. Returns True if it is new."""
    row = con.execute(
        "SELECT description, posted_at, on_lists, location, terms FROM jobs WHERE id=?",
        (job["id"],),
    ).fetchone()
    on_list = 1 if source.startswith("list:") else 0
    terms = json.dumps(job.get("terms") or [])
    if row is None:
        con.execute(
            """INSERT INTO jobs (id, company, title, location, remote, url, description,
                   terms, posted_at, first_seen, last_seen, active, on_lists)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?)""",
            (
                job["id"], job.get("company"), job.get("title"), job.get("location"),
                1 if job.get("remote") else 0, job.get("url"), job.get("description") or "",
                terms, job.get("posted_at"), now, now, on_list,
            ),
        )
        new = True
    else:
        desc = job.get("description") or ""
        keep_desc = desc if len(desc) > len(row["description"] or "") else row["description"]
        posted = min(x for x in (job.get("posted_at"), row["posted_at"]) if x) if (
            job.get("posted_at") or row["posted_at"]) else None
        # Prefer the job board's own data over list data for title/url/location.
        direct = not source.startswith("list:")
        con.execute(
            """UPDATE jobs SET last_seen=?, active=1, closed_at=NULL, close_kind=NULL, description=?, posted_at=?,
                   on_lists=MAX(on_lists, ?),
                   company=COALESCE(CASE WHEN ? THEN ? END, company),
                   title=COALESCE(CASE WHEN ? THEN ? END, title),
                   url=COALESCE(CASE WHEN ? THEN ? END, url),
                   location=COALESCE(CASE WHEN ? AND ? <> '' THEN ? END, location),
                   remote=MAX(remote, ?),
                   terms=CASE WHEN terms='[]' THEN ? ELSE terms END
               WHERE id=?""",
            (
                now, keep_desc, posted, on_list,
                direct, job.get("company"), direct, job.get("title"), direct, job.get("url"),
                direct, job.get("location") or "", job.get("location"),
                1 if job.get("remote") else 0, terms, job["id"],
            ),
        )
        new = False
    con.execute(
        "INSERT OR REPLACE INTO sightings (job_id, source, last_seen) VALUES (?,?,?)",
        (job["id"], source, now),
    )
    return new


def upsert_board(con, ats, slug, extra=None, company=None, origin=None):
    con.execute(
        """INSERT INTO boards (ats, slug, extra, company, origin) VALUES (?,?,?,?,?)
           ON CONFLICT(ats, slug) DO UPDATE SET
               company=CASE WHEN boards.origin = 'seed' OR excluded.company IS NULL
                            THEN COALESCE(boards.company, excluded.company)
                            ELSE excluded.company END""",
        (ats, slug, json.dumps(extra or {}), company, origin),
    )


def mark_inactive(con, run_start, complete_ok):
    """Close jobs that a complete source (one listing every open job, e.g. a Greenhouse board)
    used to show, was checked OK this run, and no longer shows."""
    if not complete_ok:
        return 0
    con.execute("CREATE TEMP TABLE IF NOT EXISTS ok_src (s TEXT PRIMARY KEY)")
    con.execute("DELETE FROM ok_src")
    con.executemany("INSERT OR IGNORE INTO ok_src VALUES (?)", [(s,) for s in complete_ok])
    cur = con.execute(
        """UPDATE jobs SET active=0, closed_at=?, close_kind='gone'
           WHERE active=1 AND last_seen < ?
             AND EXISTS (
               SELECT 1 FROM sightings s
               WHERE s.job_id = jobs.id AND s.source IN (SELECT s FROM ok_src))""",
        (run_start, run_start),
    )
    return cur.rowcount


def close_job(con, job_id, now, kind="gone"):
    con.execute("UPDATE jobs SET active=0, closed_at=?, close_kind=? WHERE id=? AND active=1", (now, kind, job_id))


def log_run(con, kind, started, stats):
    con.execute(
        "INSERT INTO runs (kind, started, finished, stats) VALUES (?,?,?,?)",
        (kind, started, int(time.time()), json.dumps(stats)),
    )
