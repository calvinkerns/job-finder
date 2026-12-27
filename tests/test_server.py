import os
import tempfile
import time
import unittest

from jf import db
from jf.fetch import rescore_free
from jf.server import list_jobs


def job(id, company, title, location="Seattle, WA", url=None, desc=""):
    return {"id": id, "company": company, "title": title, "location": location,
            "url": url or f"https://example.com/{id}", "description": desc, "posted_at": int(time.time())}


class ListJobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = db.connect(os.path.join(self.tmp.name, "t.db"))
        now = int(time.time())
        rows = [
            (job("gh:1", "BigCo", "Software Engineer Intern"), "list:simplify-intern"),
            (job("gh:2", "BigCo", "Software Engineer I"), "greenhouse:bigco"),
            (job("gh:3", "TinyCo", "Software Engineer, New Grad"), "ashby:tinyco"),
            (job("gh:4", "TinyCo", "Software Engineer, New Grad", location="Remote"), "hn"),
            (job("gh:5", "FarCo", "Software Engineer Intern", location="London, UK"), "lever:farco"),
            (job("gh:6", "OldCo", "Software Engineer", desc="Requires 6+ years of experience."), "lever:oldco"),
        ]
        for j, src in rows:
            db.upsert_job(self.con, j, src, now)
        self.con.commit()
        rescore_free(self.con)

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def ids(self, **q):
        return [j["id"] for j in list_jobs(self.con, {k: str(v) for k, v in q.items()})["jobs"]]

    def test_radar_tiers(self):
        jobs = {j["id"]: j for j in list_jobs(self.con, {"loc": "any"})["jobs"]}
        self.assertEqual(jobs["gh:1"]["radar"], "listed")
        self.assertEqual(jobs["gh:2"]["radar"], "known")   # company is on the lists, role isn't
        self.assertIn(jobs.get("gh:3", jobs.get("gh:4"))["radar"], ("off",))

    def test_duplicates_collapse(self):
        ids = self.ids(loc="any")
        self.assertEqual(sum(i in ("gh:3", "gh:4") for i in ids), 1)

    def test_filters(self):
        self.assertNotIn("gh:5", self.ids())               # outside US hidden by default
        self.assertIn("gh:5", self.ids(loc="any"))
        self.assertEqual(set(self.ids(level="intern")), {"gh:1"})
        self.assertNotIn("gh:1", self.ids(offradar=1))

    def test_experienced_role_ranks_last(self):
        ids = self.ids()   # US only; a nearby experienced role still beats a job abroad
        self.assertEqual(ids[-1], "gh:6")

    def test_near_home_section(self):
        from jf.fetch import rescore_free
        db.upsert_job(self.con, job("gh:7", "FarCo", "Software Engineer Intern", location="Austin, TX"), "lever:farco",
                      int(time.time()))
        rescore_free(self.con)
        near = self.ids(track="near")
        self.assertIn("gh:1", near)           # Seattle
        self.assertNotIn("gh:5", near)        # London
        self.assertNotIn("gh:7", near)        # Austin
        jobs = {j["id"]: j for j in list_jobs(self.con, {"loc": "any"})["jobs"]}
        self.assertTrue(jobs["gh:1"]["near_home"])
        self.assertFalse(jobs["gh:7"]["near_home"])

    def test_status_views(self):
        self.con.execute("UPDATE jobs SET status='applied' WHERE id='gh:1'")
        self.con.commit()
        self.assertNotIn("gh:1", self.ids())
        self.assertEqual(self.ids(view="applied"), ["gh:1"])

    def test_saved_views_ignore_browse_filters(self):
        old = int(time.time()) - 10 * 86400
        self.con.execute("UPDATE jobs SET status='liked', posted_at=?, first_seen=? WHERE id='gh:5'", (old, old))
        self.con.commit()
        # London, 10 days old, not scored, on no list: every browse filter would hide it.
        self.assertEqual(self.ids(view="liked", fresh=3, offradar=1, scored=1, level="newgrad", loc="wa"), ["gh:5"])
        self.assertEqual(self.ids(view="liked", q="farco"), ["gh:5"])
        self.assertEqual(self.ids(view="liked", q="nomatch"), [])


class QuitTests(unittest.TestCase):
    def test_quit_stops_server(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from jf.server import Handler

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        port = httpd.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
        t.join(timeout=5)
        httpd.server_close()
        self.assertFalse(t.is_alive())

    def test_quit_rejects_other_sites(self):
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        from jf.server import Handler

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            port = httpd.server_address[1]
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST",
                                         headers={"Origin": "https://evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(e.exception.code, 403)
            self.assertTrue(t.is_alive())
        finally:
            httpd.shutdown()
            httpd.server_close()


class SummaryTests(unittest.TestCase):
    def test_widget_json_types(self):
        """The desktop widget decodes strictly: flags must be real booleans, counts real ints."""
        import json
        from jf.fetch import rescore_free
        from jf.summary import build_summary
        tmp = tempfile.TemporaryDirectory()
        con = db.connect(os.path.join(tmp.name, "t.db"))
        db.upsert_job(con, job("gh:1", "BigCo", "Software Engineer Intern"), "greenhouse:bigco", int(time.time()))
        rescore_free(con)
        s = json.loads(json.dumps(build_summary(con)))
        self.assertTrue(s["top"])
        for j in s["top"]:
            self.assertIsInstance(j["near_home"], bool)
            self.assertIsInstance(j["closing_soon"], bool)
        for k in ("new_today", "great_today", "applied_today", "goal", "near_to_review", "near_new_today"):
            self.assertIsInstance(s[k], int, k)
        con.close()
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
