"""Your profile and preferences, kept in my/ (git-ignored)."""

import json
import os

from .db import ROOT

MY = os.path.join(ROOT, "my")
PROFILE_PATH = os.path.join(MY, "profile.md")
PEOPLE_PROFILE_PATH = os.path.join(MY, "profile_people.md")
PREFS_PATH = os.path.join(MY, "prefs.json")

DEFAULT_PREFS = {
    "score_model": "haiku",
    "score_batch_size": 12,
    "score_parallel": 3,
    "liked_companies": [],
    "disliked_companies": [],
    "applied_companies": [],
    # The "Closing soon & long-open" section: jobs that fit at least this well and are near the end of
    # their usual lifetime, or have been up long_open_days or more.
    "closing_min_fit": 75,
    "long_open_days": 30,
    # Connections tab: senior and staff roles show unless the posting asks for this many
    # years of experience or more.
    "connections_hide_years": 8,
    # Read job alert emails (Handshake, LinkedIn, Indeed, GovernmentJobs, USAJOBS) from Gmail on
    # every fetch, through Claude; see README.
    "job_alert_emails": True,
    # Household names that thousands of people apply to. Their jobs live in the "Big companies"
    # tab, out of the main lists, the near-Kirkland section and the widget.
    "big_companies": [
        "Amazon", "Amazon.com Services", "Amazon Data Services", "Amazon Web Services", "AWS", "Twitch",
        "Microsoft", "LinkedIn", "GitHub", "Google", "Alphabet", "YouTube", "DeepMind", "Meta", "Apple",
        "Netflix", "NVIDIA", "Tesla", "SpaceX", "OpenAI", "Anthropic", "Stripe", "Databricks", "Palantir",
        "TikTok", "ByteDance", "Tencent", "Samsung", "Uber", "Airbnb", "Snap", "Pinterest", "Spotify",
        "Salesforce", "Oracle", "IBM", "Intel", "Adobe", "Cisco", "Qualcomm", "Dell", "HP",
        "Hewlett Packard Enterprise", "ServiceNow", "Workday", "Intuit", "PayPal", "Visa", "Mastercard",
        "Boeing", "Lockheed Martin", "Northrop Grumman", "RTX", "Raytheon", "General Motors", "Ford",
        "JPMorgan Chase", "JPMorganChase", "Goldman Sachs", "Morgan Stanley", "Bank of America", "Citi",
        "Capital One", "Bloomberg", "Jane Street", "Citadel", "Citadel Securities", "Two Sigma",
        "Hudson River Trading", "Walmart", "Target", "Disney", "Expedia", "T-Mobile", "Verizon", "AT&T",
        "Accenture", "Deloitte", "PwC", "EY", "KPMG",
    ],
}


def big_company_keys(prefs=None):
    """Normalized names of the big companies (see big_companies above)."""
    from .text import company_key
    prefs = prefs or load_prefs()
    return {company_key(c) for c in prefs.get("big_companies", [])}


def load_prefs(con=None):
    prefs = dict(DEFAULT_PREFS)
    if os.path.exists(PREFS_PATH):
        with open(PREFS_PATH) as f:
            prefs.update(json.load(f))
    if con is not None:
        # Your thumbs up / down in the app count as company preferences too.
        liked = [r[0] for r in con.execute(
            "SELECT DISTINCT company FROM jobs WHERE status IN ('liked','applied') AND company IS NOT NULL")]
        disliked = [r[0] for r in con.execute(
            "SELECT company FROM jobs WHERE status='disliked' AND company IS NOT NULL "
            "GROUP BY company HAVING COUNT(*) >= 2")]
        prefs["liked_companies"] = list(prefs["liked_companies"]) + liked
        prefs["disliked_companies"] = list(prefs["disliked_companies"]) + disliked
    return prefs


def load_profile(track="swe"):
    """my/profile.md for software roles, my/profile_people.md for PM / sales-engineering roles."""
    path = PEOPLE_PROFILE_PATH if track == "people" else PROFILE_PATH
    if not os.path.exists(path):
        raise SystemExit(f"Missing {path}. Write a short profile there (see README).")
    with open(path) as f:
        return f.read()
