"""The daily numbers shown on the desktop widget."""

import subprocess
import time
from datetime import datetime

from . import lock
from .prefs import big_company_keys, load_prefs
from .server import list_jobs, near_counts
from .text import company_key


def _midnight(ts=None):
    d = datetime.fromtimestamp(ts or time.time())
    return int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def build_summary(con, top_n=5):
    prefs = load_prefs(con)
    goal = int(prefs.get("daily_goal", 5))
    great = int(prefs.get("great_score", 80))
    today = _midnight()

    # Big companies have their own tab and don't count toward today's numbers.
    big = big_company_keys(prefs)
    new = [r for r in con.execute(
        """SELECT company, track, ai_score, near_home FROM jobs WHERE first_seen >= ? AND active = 1
           AND COALESCE(level, '') != 'senior' AND COALESCE(loc_class, '') != 'non_us'""", (today,))
           if company_key(r["company"]) not in big]
    last_applied = con.execute("SELECT MAX(status_at) FROM jobs WHERE status = 'applied'").fetchone()[0]
    applied_today = con.execute(
        "SELECT COUNT(*) FROM jobs WHERE status = 'applied' AND status_at >= ?", (today,)).fetchone()[0]
    last_fetch = con.execute("SELECT MAX(finished) FROM runs WHERE kind = 'fetch'").fetchone()[0]

    top = []
    for track in ("swe", "people"):
        top += list_jobs(con, {"track": track, "limit": str(top_n * 2)})["jobs"]
    top.sort(key=lambda j: (j["overall"], j["fit"]), reverse=True)
    keep = ("id", "company", "title", "location", "url", "fit", "overall", "track", "level", "radar", "near_home",
            "open_days", "typical_days", "closing_soon", "ai_score")
    # Plain JSON types: the widget decodes these strictly (near_home is stored as 0/1).
    top = [dict({k: j.get(k) for k in keep}, near_home=bool(j.get("near_home")), closing_soon=bool(j.get("closing_soon")),
                reason=j.get("ai_reason") or "; ".join(j.get("free_reasons") or []))
           for j in top[:top_n]]

    return {
        "new_today": len(new),
        "new_today_swe": sum(1 for r in new if r["track"] != "people"),
        "new_today_people": sum(1 for r in new if r["track"] == "people"),
        "great_today": sum(1 for r in new if (r["ai_score"] or 0) >= great),
        "great_score": great,
        "days_since_applied": (today - _midnight(last_applied)) // 86400 if last_applied else None,
        "applied_today": applied_today,
        "goal": goal,
        "daily_hour": int(prefs.get("daily_hour", 7)),
        "last_fetch": last_fetch,
        "running": lock.is_running(),
        "top": top,
        "near_new_today": sum(1 for r in new if r["near_home"]),
        **near_counts(con),
    }


def notify(s):
    """A macOS notification after the daily run."""
    msg = f"{s['new_today']} new jobs today, {s['great_today']} great ones."
    if s.get("near_new_today"):
        msg = f"{s['near_new_today']} new near Kirkland! " + msg
    if s["top"]:
        t = s["top"][0]
        msg += f" Top: {t['title']} at {t['company']}."
    try:
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        'display notification (item 1 of argv) with title "Job Finder"', "-e", "end run", msg],
                       timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass
