import os
import tempfile
import time
import unittest

from jf import db, verify
from jf.fetch import is_complete
from jf.lifetimes import Lifetimes
from jf.sources import feeds
from jf.sources.ats import board_from_url, job_key

DAY = 86400


def job(id, company="Co", title="Software Engineer Intern", posted=None):
    return {"id": id, "company": company, "title": title, "location": "Seattle, WA",
            "url": f"https://example.com/{id}", "description": "", "posted_at": posted}


class ClosingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = db.connect(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def active(self, id):
        return self.con.execute("SELECT active, close_kind FROM jobs WHERE id=?", (id,)).fetchone()

    def test_missing_from_complete_board_closes(self):
        t0 = int(time.time()) - 2 * DAY
        db.upsert_job(self.con, job("gh:1"), "greenhouse:co", t0)
        db.upsert_job(self.con, job("gh:2"), "greenhouse:co", t0)
        t1 = t0 + DAY
        db.upsert_job(self.con, job("gh:2"), "greenhouse:co", t1)   # gh:1 is gone this run
        db.mark_inactive(self.con, t1, {"greenhouse:co"})
        self.assertEqual(tuple(self.active("gh:1")), (0, "gone"))
        self.assertEqual(self.active("gh:2")[0], 1)

    def test_missing_from_search_source_stays_open(self):
        t0 = int(time.time()) - 2 * DAY
        db.upsert_job(self.con, job("wd:co:r1"), "workday:co/site", t0)
        sources = {"workday:co/site"}
        db.mark_inactive(self.con, t0 + DAY, {s for s in sources if is_complete(s)})
        self.assertEqual(self.active("wd:co:r1")[0], 1)

    def test_reappearing_job_reopens(self):
        t0 = int(time.time()) - 3 * DAY
        db.upsert_job(self.con, job("gh:1"), "greenhouse:co", t0)
        db.mark_inactive(self.con, t0 + DAY, {"greenhouse:co"})
        db.upsert_job(self.con, job("gh:1"), "greenhouse:co", t0 + 2 * DAY)
        self.assertEqual(tuple(self.active("gh:1")), (1, None))

    def test_uncheckable_jobs_age_out(self):
        old = int(time.time()) - (verify.AGE_OUT_DAYS + 1) * DAY
        db.upsert_job(self.con, job("hn:1"), "hn", old)
        verify.run_verify(self.con, int(time.time()), log=lambda *_: None)
        self.assertEqual(tuple(self.active("hn:1")), (0, "aged"))

    def test_completeness(self):
        self.assertTrue(is_complete("greenhouse:stripe"))
        self.assertTrue(is_complete("list:simplify-intern"))
        self.assertFalse(is_complete("list:speedy-intern"))
        self.assertFalse(is_complete("workday:nvidia/site"))
        self.assertFalse(is_complete("amazon"))


class LifetimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = db.connect(os.path.join(self.tmp.name, "t.db"))
        now = int(time.time())
        # Three closed BigCo postings that lasted 10, 20 and 30 days.
        for i, days in enumerate((10, 20, 30)):
            start = now - 60 * DAY
            db.upsert_job(self.con, job(f"gh:{i}", "BigCo", posted=start), "greenhouse:bigco", start + days * DAY)
            db.close_job(self.con, f"gh:{i}", start + days * DAY + DAY)
        # One that aged out: not counted.
        db.upsert_job(self.con, job("hn:9", "BigCo", posted=now - 90 * DAY), "hn", now - 80 * DAY)
        db.close_job(self.con, "hn:9", now, "aged")
        self.con.commit()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_company_median(self):
        life = Lifetimes(self.con)
        self.assertEqual(life.samples, 3)
        self.assertEqual(life.typical("BigCo Inc.", "gh:99"), (20, "company", 3))
        self.assertIsNone(life.typical("Unknown Co", "gh:99"))

    def test_annotate(self):
        life = Lifetimes(self.con)
        now = time.time()
        fresh = life.annotate({"id": "gh:50", "company": "BigCo", "active": 1, "posted_at": now - 2 * DAY}, now)
        old = life.annotate({"id": "gh:51", "company": "BigCo", "active": 1, "posted_at": now - 18 * DAY}, now)
        closed = life.annotate({"id": "gh:0", "company": "BigCo", "active": 0, "close_kind": "gone",
                                "posted_at": now - 60 * DAY, "last_seen": now - 50 * DAY}, now)
        self.assertEqual(round(fresh["open_days"]), 2)
        self.assertFalse(fresh["closing_soon"])
        self.assertTrue(old["closing_soon"])
        self.assertEqual(round(closed["lasted_days"]), 10)


class SourceParsingTests(unittest.TestCase):
    def test_readme_tables(self):
        md = """
### FAANG+
| Company | Position | Location | Salary | Posting | Age |
|---|---|---|---|---|---|
| <a href="https://x.com"><strong>Airbnb</strong></a> | Software Engineering Intern | San Francisco, CA | $49/hr | <a href="https://careers.airbnb.com/positions/1?gh_jid=8360478"><img alt="Apply"/></a> | 5d |
### Quant
| Company | Position | Location | Salary | Posting | Age |
|---|---|---|---|---|---|
| **Jane Street** | Software Engineer Intern | New York, NY | $100/hr | <a href="https://js.com/1">Apply</a> | 1d |

## Internships
| Company | Role | Location | Posted | Visa | **Apply** |
|---------|------|----------|--------|------|----------|
| **Philips** | Embedded Software Intern | Bothell, Washington, United States | 2h | | [<img src="a.png">](https://zapply.jobs/l/d/workday-philips-594989?s=gh-internships-2027) |
"""
        now = 1_800_000_000
        rows = feeds.parse_table_list(md, now)
        self.assertEqual([r["company"] for r in rows], ["Airbnb", "Philips"])   # Quant section skipped
        self.assertEqual(job_key(rows[0]["url"]), "gh:8360478")
        self.assertEqual(rows[0]["posted_at"], now - 5 * DAY)
        self.assertEqual(rows[1]["posted_at"], now - 2 * 3600)
        self.assertEqual(rows[1]["location"], "Bothell, Washington, United States")

    def test_new_boards(self):
        self.assertEqual(board_from_url("https://apply.workable.com/huggingface/j/2F83B48969/"), ("workable", "huggingface", {}))
        self.assertEqual(job_key("https://apply.workable.com/huggingface/j/2F83B48969/"), "workable:2F83B48969")
        self.assertEqual(board_from_url("https://bunq.recruitee.com/o/senior-copywriter-1"), ("recruitee", "bunq", {}))
        self.assertEqual(job_key("https://apply.careers.microsoft.com/careers/job/1970393557075136"), "ms:1970393557075136")


if __name__ == "__main__":
    unittest.main()
