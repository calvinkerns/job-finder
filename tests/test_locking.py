"""The website's buttons must be able to save while a search is waiting on slow job sites."""

import os
import sqlite3
import tempfile
import threading
import time
import unittest

from jf import db, net
from jf import fetch
from jf.fetch import fetch_boards
from jf.sources import ats

fetch.RETRY_WAIT = 0


class SearchDoesNotLockTests(unittest.TestCase):
    def check(self, first_result):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.db")
            con = db.connect(path)
            for slug in ("fast", "slow"):
                db.upsert_board(con, "fake", slug, {}, company=slug)
            con.commit()
            boards = con.execute("SELECT ats, slug, extra, company FROM boards ORDER BY slug").fetchall()
            release, saved = threading.Event(), []

            def fetcher(slug, extra, have_desc):
                if slug == "slow":
                    release.wait(10)
                    return "slow", 0, []
                return first_result()

            def click():   # what the Applied button does, while "slow" is still loading
                time.sleep(0.5)
                c = sqlite3.connect(path, timeout=0.5)
                try:
                    c.execute("UPDATE boards SET origin='clicked' WHERE slug='fast'")
                    c.commit()
                    saved.append(True)
                except sqlite3.OperationalError as e:
                    saved.append(str(e))
                finally:
                    c.close()
                    release.set()

            ats.FETCHERS["fake"] = fetcher
            t = threading.Thread(target=click)
            t.start()
            try:
                stats = {"new": 0, "seen": 0, "errors": 0, "boards_ok": 0, "boards_missing": 0}
                fetch_boards(con, boards, int(time.time()), stats, set(), set(), workers=2, log=lambda m: None)
            finally:
                t.join()
                del ats.FETCHERS["fake"]
                con.close()
            self.assertEqual(saved, [True])

    def test_after_a_board_loads(self):
        self.check(lambda: ("fast", 1, [{"id": "x:1", "company": "fast", "title": "Software Engineer Intern",
                                         "url": "https://example.com/1"}]))

    def test_after_a_board_is_missing(self):
        def missing():
            raise net.NotFound("x")
        self.check(missing)

    def test_after_a_board_fails(self):
        def broken():
            raise net.FetchError("x")
        self.check(broken)
