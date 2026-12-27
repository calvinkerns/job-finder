"""Find more company job boards to watch.

Boards are also discovered automatically during every fetch (from links in the
job lists and Hacker News posts). This adds two slower, one-off sweeps:

- Every YC startup currently hiring in the US or remotely: guess its board name
  on Greenhouse, Lever, Ashby, Workable, Recruitee, BambooHR, Rippling, Breezy, Pinpoint and
  JazzHR and keep the ones that exist.
- seeds.json: hand-picked companies (Washington employers, aerospace, energy,
  dev tools) plus explicit Workday boards.

Probe results are cached, so re-running only checks companies not tried before.
"""

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import db, net
from .sources import ats, ats_more
from .text import company_key

SEEDS_PATH = os.path.join(db.ROOT, "seeds.json")
YC_URL = "https://yc-oss.github.io/api/companies/hiring.json"
_US_REGIONS = {"United States of America", "America / Canada", "Remote", "Fully Remote", "Partly Remote"}


def slug_candidates(name, slug=None):
    base = re.sub(r"\(.*?\)", "", name or "").strip().lower()
    base = re.sub(r"[,.]?\s+(inc|llc|ltd|corp|co|technologies|labs|ai|hq)\.?$", "", base)
    cands = []
    for s in (slug, re.sub(r"[^a-z0-9]", "", base), re.sub(r"[^a-z0-9]+", "-", base).strip("-")):
        if s and s not in cands:
            cands.append(s.lower())
    return cands


def _probe_company(name, slugs, first=True):
    """Boards for a company by guessing its address. first=False skips the systems that
    were already tried for it before the ats_more ones were added."""
    found = []
    for a in ("greenhouse", "lever", "ashby", "workable", "recruitee") if first else ():
        for s in slugs:
            company = ats.probe(a, s)
            if company:
                found.append((a, s, company if a == "greenhouse" else name))
                break
    if not found:   # companies almost always use one system
        for a in ats_more.PROBES:
            for s in slugs:
                if ats_more.probe(a, s, name):
                    found.append((a, s, name))
                    break
    return found


def run_discover(con, yc=True, seeds=True, workers=24, log=print):
    now = int(time.time())
    tried = {r[0] for r in con.execute("SELECT name FROM probes")}
    todo = []  # (key, name, slugs, origin, first)
    have = {company_key(r[0]) for r in con.execute("SELECT company FROM boards WHERE status != 'missing'")}

    def add(key, name, slugs, origin):
        if key not in tried:
            todo.append((key, name, slugs, origin, True))
        elif f"more:{key}" not in tried and company_key(name) not in have:
            todo.append((key, name, slugs, origin, False))

    if seeds and os.path.exists(SEEDS_PATH):
        with open(SEEDS_PATH) as f:
            s = json.load(f)
        for b in s.get("workday", []):
            host = b["host"]
            tenant = host.split(".")[0]
            db.upsert_board(con, "workday", f"{tenant}/{b['site']}",
                            {"host": host, "tenant": tenant, "site": b["site"]}, company=b["company"], origin="seed")
        for b in s.get("boards", []):
            db.upsert_board(con, b["ats"], b["slug"], {}, company=b.get("company"), origin="seed")
        for name in s.get("companies", []):
            add(f"seed:{name.lower()}", name, slug_candidates(name), "seed")
        con.commit()

    if yc:
        log("Downloading the YC directory of companies that are hiring...")
        companies = net.get_json(YC_URL, timeout=60)
        for c in companies:
            if not _US_REGIONS.intersection(c.get("regions") or []):
                continue
            add(f"yc:{c.get('slug')}", c.get("name"), slug_candidates(c.get("name"), c.get("slug")), "yc")

    log(f"Checking {len(todo)} companies for public job boards (cached after this)...")
    found_total = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_probe_company, name, slugs, first): (key, name, origin) for key, name, slugs, origin, first in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            key, name, origin = futs[fut]
            try:
                found = fut.result()
            except Exception:
                continue  # transient failure: leave un-cached so it is retried next time
            for a, s, company in found:
                db.upsert_board(con, a, s, {}, company=company, origin=origin)
                found_total += 1
            con.executemany("INSERT OR REPLACE INTO probes (name, checked) VALUES (?,?)", [(key, now), (f"more:{key}", now)])
            con.commit()   # don't hold the database while waiting on the next company
            if i % 200 == 0:
                log(f"  ...{i}/{len(todo)} checked, {found_total} boards found")
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM boards WHERE status != 'missing'").fetchone()[0]
    log(f"Found {found_total} new boards. Now watching {total} company job boards.")
    return found_total
