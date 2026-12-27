"""Score the most promising jobs with Claude, through Claude Code's
non-interactive mode (`claude -p`), so it runs on your Claude subscription.

Jobs go out in batches (default 12 per call). Each job is scored once; the
score is stored and reused.
"""

import json
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import db
from .prefs import load_prefs, load_profile

SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "integer", "minimum": 0, "maximum": 100},
                    "reason": {"type": "string"},
                    "flags": {
                        "type": "array",
                        "items": {"type": "string", "enum": [
                            "clearance_required", "needs_3plus_years", "past_season",
                            "not_software", "outside_us", "great_stack_match",
                            "great_mission_match", "applied_before", "vague_posting",
                            "quota_sales", "needs_certification", "great_people_fit",
                        ]},
                    },
                },
                "required": ["id", "score", "reason", "flags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["scores"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You are helping a job seeker rank job postings. Below is their profile, then a
batch of postings. For EACH posting, give a 0-100 score for how good a match it is:
how much they would want it AND how well their experience fits it.

Scoring guide:
- 85-100: excellent; apply today. Right level, strong stack or mission fit, location works.
- 65-84: good; worth applying.
- 40-64: possible but with real drawbacks.
- 0-39: poor fit (wrong level, needs years of experience they lack, not software, location impossible).

{track_guide}

Judge level carefully. They want internships (2027 seasons) and new-grad / entry-level
full-time roles. Roles that need 3+ years of experience, or clearly senior roles, score low.
Internship seasons that already ended (2026 or earlier) score very low.
A posting with only a title (no description) is fine; judge from title, company, and location.

"reason": one specific sentence, at most 25 words, saying the main thing that makes it a
good or bad match FOR THIS PERSON (name the skill, mission, or problem). No generic praise.
"flags": any that apply from the allowed list, or an empty list.
Return a score for every posting id given, using the exact ids."""


TRACK_GUIDE = {
    "swe": "These postings are software engineering roles; the profile describes their software background and goals.",
    "people": (
        "These postings are people-facing technical roles: project / program / product management "
        "(including associate PM and coordinator roles), sales and solutions engineering, implementation, "
        "technical consulting, and developer relations. The person is a software engineer with a lot of "
        "teaching and client-facing experience who now wants these roles. Score high when a role values a "
        "technical background AND communication, teaching, or stakeholder work. Score low for pure "
        "quota-carrying sales (flag quota_sales), roles that require a PMP or similar certification "
        "(flag needs_certification), roles needing years of prior PM experience, and project management "
        "outside tech (construction, facilities, clinical)."
    ),
}


def _job_payload(r):
    desc = (r["description"] or "").strip()
    if len(desc) > 2500:
        desc = desc[:2500] + " ..."
    return {
        "id": r["id"], "company": r["company"], "title": r["title"],
        "location": r["location"] or "", "level_guess": r["level"],
        "description": desc or "(no description; judge from title/company/location)",
    }


def build_prompt(profile, prefs, feedback, jobs, track="swe"):
    parts = [INSTRUCTIONS.replace("{track_guide}", TRACK_GUIDE[track]), "\n\n# Profile\n", profile.strip()]
    if prefs.get("applied_companies"):
        parts.append("\n\nCompanies they already applied to (flag applied_before): "
                     + ", ".join(prefs["applied_companies"]))
    if feedback["liked"]:
        parts.append("\n\nPostings they marked as LIKED (use as a taste signal):\n- " + "\n- ".join(feedback["liked"]))
    if feedback["disliked"]:
        parts.append("\n\nPostings they marked as NOT INTERESTED:\n- " + "\n- ".join(feedback["disliked"]))
    parts.append("\n\n# Postings\n")
    parts.append(json.dumps([_job_payload(j) for j in jobs], ensure_ascii=False, indent=1))
    return "".join(parts)


def _feedback(con, track):
    def rows(status, n=15):
        return [f"{r[0]} at {r[1]}" for r in con.execute(
            "SELECT title, company FROM jobs WHERE status=? AND track=? ORDER BY status_at DESC LIMIT ?",
            (status, track, n))]
    return {"liked": rows("liked") + rows("applied", 10), "disliked": rows("disliked")}


def call_claude(prompt, model, timeout=600):
    data, cost = claude_json(prompt, model, SCHEMA, timeout)
    return data.get("scores", []), cost


class ClaudeFailed(RuntimeError):
    """`claude` itself failed (not a bad answer): every call after it will likely fail too."""


# Claude Code's own tools, blocked whenever a call is given connector tools to use.
_BUILTIN_TOOLS = "Bash,Read,Edit,Write,Glob,Grep,WebFetch,WebSearch,NotebookEdit,Agent,Task,Skill"


def claude_json(prompt, model, schema, timeout=600, allowed_tools=None):
    """One `claude -p` call that must answer in `schema`. Returns (data, API-equivalent cost).
    No tools unless allowed_tools names some (e.g. read-only Gmail connector tools)."""
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("The `claude` command was not found. Install Claude Code and log in first.")
    cmd = [exe, "-p", "--model", model, "--output-format", "json", "--no-session-persistence",
           "--json-schema", json.dumps(schema)]
    # "--tools" only covers Claude Code's own tools, so connector tools need the allow/deny lists instead.
    cmd += (["--allowedTools", ",".join(allowed_tools), "--disallowedTools", _BUILTIN_TOOLS]
            if allowed_tools else ["--tools", ""])
    # Run from the data folder so no project CLAUDE.md files get pulled in.
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=db.DATA)
    if proc.returncode != 0:
        # The JSON output says why (usage limit, logged out...); show that, not the raw JSON.
        try:
            why = json.loads(proc.stdout).get("result") or ""
        except ValueError:
            why = ""
        raise ClaudeFailed(f"claude exited {proc.returncode}: {(why or proc.stderr or proc.stdout)[:500]}")
    out = json.loads(proc.stdout)
    if out.get("is_error"):
        raise RuntimeError(f"claude error: {str(out.get('result'))[:500]}")
    data = out.get("structured_output")
    if data is None:
        data = json.loads(out.get("result") or "{}")
    return data, out.get("total_cost_usd") or 0


def candidates(con, limit, rescore=False, track="swe", connections_only=False):
    """The top unscored jobs in the order the app ranks them (fit + freshness +
    off-the-radar bonus). Half of each run is reserved for off-the-radar jobs, since
    finding those is the point; the other half goes to the best jobs overall.
    connections_only: just jobs at companies on your Connections list."""
    from .server import list_jobs
    if connections_only:
        ranked = [j for j in list_jobs(con, {"view": "new", "loc": "us", "track": "connections", "limit": "1000000"})["jobs"]
                  if (j["track"] or "swe") == track]
    else:
        ranked = list_jobs(con, {"view": "new", "loc": "us", "track": track, "limit": "1000000"})["jobs"]
    pool = [j for j in ranked if (connections_only or j["level"] != "senior") and (rescore or j["ai_score"] is None)]
    hidden = [j["id"] for j in pool if j["radar"] == "off"][: limit // 2]
    ids = list(hidden)
    taken = set(ids)
    for j in pool:
        if len(ids) >= limit:
            break
        if j["id"] not in taken:
            ids.append(j["id"])
            taken.add(j["id"])
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = {r["id"]: r for r in con.execute(
        f"SELECT id, company, title, location, level, description FROM jobs WHERE id IN ({marks})", ids)}
    return [rows[i] for i in ids if i in rows]


TRACK_NAMES = {"swe": "software engineering", "people": "PM & sales engineering"}


def run_score(con, limit=150, model=None, rescore=False, track="swe", connections_only=False, log=print):
    prefs = load_prefs()
    profile = load_profile(track)
    model = model or prefs["score_model"]
    size = int(prefs["score_batch_size"])
    jobs = candidates(con, limit, rescore, track, connections_only)
    if not jobs:
        log(f"Nothing new to score in {TRACK_NAMES[track]}" + (" at your connections." if connections_only else "."))
        return 0
    batches = [jobs[i:i + size] for i in range(0, len(jobs), size)]
    feedback = _feedback(con, track)
    log(f"Scoring {len(jobs)} {TRACK_NAMES[track]} jobs with Claude ({model}) in {len(batches)} batches...")

    scored, cost, failed = 0, 0.0, 0
    now = int(time.time())
    with ThreadPoolExecutor(max_workers=int(prefs["score_parallel"])) as pool:
        futs = {pool.submit(call_claude, build_prompt(profile, prefs, feedback, b, track), model): b for b in batches}
        for fut in as_completed(futs):
            batch = futs[fut]
            try:
                results, c = fut.result()
            except Exception as e:
                failed += 1
                log(f"  ! batch failed: {e}")
                continue
            cost += c
            ids = {j["id"] for j in batch}
            for s in results:
                if s.get("id") not in ids:
                    continue
                con.execute(
                    "UPDATE jobs SET ai_score=?, ai_reason=?, ai_flags=?, ai_model=?, ai_scored_at=? WHERE id=?",
                    (max(0, min(100, int(s["score"]))), s.get("reason", "")[:300],
                     json.dumps(s.get("flags") or []), model, now, s["id"]))
                scored += 1
            con.commit()
            log(f"  scored {scored}/{len(jobs)}")
    db.log_run(con, "score", now, {"scored": scored, "failed_batches": failed, "model": model,
                                   "api_equivalent_usd": round(cost, 4)})
    con.commit()
    log(f"Done: {scored} jobs scored" + (f", {failed} batches failed" if failed else "")
        + f". (Runs on your subscription; API-equivalent cost would be ${cost:.3f}.)")
    return scored
