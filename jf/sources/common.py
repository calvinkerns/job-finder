"""Small helpers shared by the job-board readers (ats.py, ats_more.py)."""

from datetime import datetime

# Most boards list jobs without descriptions, so each description is one more
# request. Cap how many we download per board per run so one huge board can't
# stall a run; the rest are picked up on the next run.
MAX_DETAILS = 25


class Budget:
    def __init__(self, extra=None):
        self.left = (extra or {}).get("details", MAX_DETAILS)

    def take(self):
        self.left -= 1
        return self.left >= 0


def iso(s):
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def place(*parts):
    return ", ".join(p for p in parts if p)
