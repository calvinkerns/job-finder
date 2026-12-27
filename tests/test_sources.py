"""The added job systems (ats_more) and job alert emails (job_mail). No network."""
import os
import tempfile
import time
import unittest
from unittest import mock

from jf import db, fetch, net, server
from jf.sources import ats, ats_more, job_mail

U = "bf0a87a4-6760-454e-adad-3c6164cfacc7"
G = "8a380b89-3c6f-4511-8697-2fe5c64de6ac"


class LinkTests(unittest.TestCase):
    def test_board_and_job_from_links(self):
        for url, board, key in [
            ("https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210773869", ("oracle", "jpmc/CX_1001"), "oracle:jpmc:210773869"),
            ("https://specteraerospace.bamboohr.com/careers/122/", ("bamboohr", "specteraerospace"), "bamboo:specteraerospace:122"),
            (f"https://ats.rippling.com/boom-supersonic/jobs/{U}", ("rippling", "boom-supersonic"), f"rippling:{U}"),
            ("https://forge-nano.breezy.hr/p/66630c61f7e4/apply", ("breezy", "forge-nano"), "breezy:66630c61f7e4"),
            (f"https://wolve.pinpointhq.com/en/postings/{U}?ats=pinpointhq", ("pinpoint", "wolve"), f"pinpoint:{U}"),
            ("https://wiser.teamtailor.com/jobs/8708593-product-manager", ("teamtailor", "wiser"), "teamtailor:8708593"),
            (f"https://recruiting.ultipro.com/afl1002/JobBoard/{G}/OpportunityDetail?opportunityId={U}", ("ukg", f"AFL1002/{G}"), f"ukg:{U}"),
            ("https://stellarscience.applytojob.com/apply/my4AC4VXHI/Scientific-Developer", ("jazzhr", "stellarscience"), "jazz:my4AC4VXHI"),
            ("https://jobs.jobvite.com/tylertech/job/oMAPAfwv?nl=1", ("jobvite", "tylertech"), "jobvite:oMAPAfwv"),
            (f"https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={G}&jobId=617731", ("adp", G), f"adp:{G}:617731"),
            (f"https://zapply.jobs/l/d/rippling-boom-supersonic-{U}", ("rippling", "boom-supersonic"), f"rippling:{U}"),
        ]:
            self.assertEqual(ats.board_from_url(url)[:2], board, url)
            self.assertEqual(ats.job_key(url), key, url)
        # Paylocity job links don't name the company board.
        self.assertIsNone(ats.board_from_url("https://recruiting.paylocity.com/Recruiting/Jobs/Details/4476416"))
        self.assertEqual(ats.job_key("https://recruiting.paylocity.com/Recruiting/Jobs/Details/4476416"), "paylocity:4476416")
        self.assertIsNone(ats.board_from_url("https://www.bamboohr.com/careers/"))

    def test_guessed_board_must_be_the_same_company(self):
        with mock.patch.object(ats_more, "_board_name", return_value="Apex Clean Energy"):
            self.assertIsNone(ats_more.probe("bamboohr", "apex", "Apex"))
            self.assertTrue(ats_more.probe("bamboohr", "apexclean", "Apex Clean Energy, Inc."))

    def test_unknown_bamboohr_company_is_not_found(self):
        with mock.patch.object(net, "get_json", side_effect=ValueError):   # it answers with its home page
            self.assertRaises(net.NotFound, ats_more.fetch_bamboohr, "nope", {}, set())


class MailTests(unittest.TestCase):
    def reply(self, jobs, found=1, read=1):
        rows = [dict({"company": "Acme", "location": "Seattle, WA", "url": "", "remote": False}, **j) for j in jobs]
        return lambda *a, **k: ({"emails_found": found, "emails_read": read, "jobs": rows}, 0)

    def test_ids_and_filtering(self):
        jobs, names, found, out = job_mail.fetch_alerts("linkedin", ask=self.reply([
            {"title": "Software Engineer I", "url": "https://www.linkedin.com/comm/jobs/view/4123456789/?trackingId=x"},
            {"title": "Software Engineer I", "url": "https://www.linkedin.com/jobs/view/4123456789"},
            {"title": "Senior Software Engineer"}, {"title": "Game Developer - AI Trainer"},
            {"title": "Software Intern", "company": "Beta", "url": f"https://ats.rippling.com/beta/jobs/{U}"}]))
        self.assertEqual([j["id"] for j in jobs], ["linkedin:4123456789", f"rippling:{U}"])
        self.assertEqual((names, found, len(out)), (["Acme", "Beta"], 1, 2))
        self.assertTrue(job_mail.wanted("IT Specialist (APPSW)", "US Navy"))

    def test_partly_read_mail_is_reported_and_kept(self):
        with self.assertRaises(job_mail.Incomplete) as e:
            job_mail.fetch_alerts("handshake", ask=self.reply([{"title": "Software Intern"}], found=5, read=1))
        self.assertEqual(len(e.exception.result[0]), 1)

    def test_reads_back_to_the_last_complete_read(self):
        now, day = 10**9, 86400
        self.assertEqual(job_mail.days_back(None, now), job_mail.MAX_DAYS)
        self.assertEqual(job_mail.days_back(now - 3600, now), job_mail.MIN_DAYS)
        self.assertGreaterEqual(job_mail.days_back(now - 9 * day, now), 10)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.con = db.connect(os.path.join(self.dir.name, "jobs.db"))

    def tearDown(self):
        self.con.close()
        self.dir.cleanup()

    def test_marks_survive_the_new_ids(self):
        now, url = int(time.time()), f"https://ats.rippling.com/acme/jobs/{U}"
        old = {"id": "ct:acme|softwareintern", "company": "Acme", "title": "Software Intern", "url": url}
        db.upsert_job(self.con, old, "list:simplify-intern", now)
        self.con.execute("UPDATE jobs SET status='applied', status_at=5")
        self.assertEqual(fetch._adopt_new_systems(self.con), (1, 1))
        self.assertEqual(tuple(self.con.execute("SELECT id, status, status_at FROM jobs").fetchone()), (f"rippling:{U}", "applied", 5))
        self.assertEqual(self.con.execute("SELECT job_id FROM sightings").fetchall()[0][0], f"rippling:{U}")
        # A second made-up copy merges into the real one instead of coming back for review.
        db.upsert_job(self.con, old, "list:zapply-intern", now)
        self.assertEqual(fetch._adopt_new_systems(self.con)[0], 1)
        self.assertEqual([tuple(r) for r in self.con.execute("SELECT id, status FROM jobs")], [(f"rippling:{U}", "applied")])

    def test_failed_boards_get_a_second_go(self):
        db.upsert_board(self.con, "lever", "flaky", {}, company="Flaky")
        db.upsert_board(self.con, "lever", "down", {}, company="Down")
        calls = []

        def lever(slug, extra, have_desc):
            calls.append(slug)
            if slug == "down" or calls.count(slug) == 1:
                raise net.BadReply("not JSON")
            return "Flaky", 1, [{"id": "lever:1", "title": "Software Intern", "url": "u"}]

        stats = {"new": 0, "seen": 0, "errors": 0, "boards_ok": 0, "boards_missing": 0, "boards_added": 0}
        rows, ok = self.con.execute("SELECT ats, slug, extra, company FROM boards").fetchall(), set()
        with mock.patch.dict(ats.FETCHERS, lever=lever), mock.patch.object(fetch, "RETRY_WAIT", 0):
            fetch.fetch_boards(self.con, rows, 100, stats, ok, set(), log=lambda m: None)
        self.assertEqual((stats["new"], stats["boards_ok"], stats["errors"], ok), (1, 1, 1, {"lever:flaky"}))
        self.assertEqual(dict(self.con.execute("SELECT slug, status FROM boards").fetchall()), {"flaky": "ok", "down": "error"})

    def test_mail_status(self):
        fetch._mail_done(self.con, "handshake", 100)
        fetch._mail_done(self.con, "linkedin", 100, found=3)
        fetch._mail_done(self.con, "linkedin", 200, error="logged out")
        s = {m["site"]: m for m in server.mail_status(self.con)}
        self.assertEqual((s["handshake"]["checked"], s["handshake"]["last_email"]), (100, None))
        self.assertEqual((s["linkedin"]["checked"], s["linkedin"]["error"]), (100, "logged out"))   # next run reaches back to 100
        self.assertIsNone(s["usajobs"]["checked"])


if __name__ == "__main__":
    unittest.main()
