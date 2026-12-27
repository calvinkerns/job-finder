import unittest

from jf import classify as c
from jf.sources.ats import board_from_url, job_key


class TitleTests(unittest.TestCase):
    def test_relevant(self):
        for t in ["Software Engineer Intern", "Software Development Engineer I", "Full Stack Developer",
                  "New Grad Software Engineer (2027)", "Backend Engineer", "Engineering Intern",
                  "Intern, Software", "Machine Learning Engineer, New Grad", "Software Engineer, iOS"]:
            self.assertTrue(c.relevant_title(t), t)

    def test_not_relevant(self):
        for t in ["Senior Software Engineer", "Staff Backend Engineer", "Engineering Manager",
                  "Mechanical Engineer", "Account Executive", "Sales Engineer", "Software Engineer III",
                  "Principal Developer", "Tech Lead, Platform", "Recruiter, Software"]:
            self.assertNotEqual(c.track_of(t), "swe", t)


class TrackTests(unittest.TestCase):
    def test_people_roles(self):
        for t in ["Associate Product Manager", "Technical Program Manager Intern", "Project Coordinator",
                  "Sales Engineer", "Solutions Engineer, New Grad", "Associate Solutions Architect",
                  "Implementation Consultant", "Technical Account Manager", "Program Manager Intern",
                  "Customer Success Engineer", "Developer Advocate", "Software Sales Engineer",
                  "Developer Relations Engineer"]:
            self.assertEqual(c.track_of(t), "people", t)

    def test_software_roles_stay_software(self):
        for t in ["Software Engineer Intern", "Full Stack Developer", "Backend Developer"]:
            self.assertEqual(c.track_of(t), "swe", t)

    def test_neither(self):
        for t in ["Senior Product Manager", "Construction Project Manager", "Account Executive",
                  "Sales Development Representative", "Director of Program Management",
                  "Mechanical Engineer", "Electrical Project Manager", "Engineering Manager"]:
            self.assertIsNone(c.track_of(t), t)

    def test_people_levels(self):
        self.assertEqual(c.level_of("Associate Product Manager"), "newgrad")
        self.assertEqual(c.level_of("Project Coordinator"), "newgrad")
        self.assertEqual(c.level_of("Program Manager Intern"), "intern")
        self.assertEqual(c.level_of("Technical Program Manager"), "unspecified")
        self.assertEqual(c.level_of("Technical Program Manager II"), "mid")
        self.assertEqual(c.level_of("Senior Program Manager"), "senior")

    def test_people_scoring(self):
        good, _ = c.free_fit({"track": "people", "title": "Associate Product Manager", "location": "Seattle, WA",
                              "description": "Work with customers and engineering stakeholders; computer science degree; Agile."})
        quota, why = c.free_fit({"track": "people", "title": "Sales Engineer", "location": "Austin, TX",
                                 "description": "Carry a quota and do cold calls. PMP certification required."})
        self.assertGreater(good, quota + 20)
        self.assertIn("quota sales", why)
        self.assertIn("PMP required", why)


class LevelTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(c.level_of("Software Engineer Intern"), "intern")
        self.assertEqual(c.level_of("Software Engineer Co-op (Summer 2027)"), "intern")
        self.assertEqual(c.level_of("Software Engineer I"), "newgrad")
        self.assertEqual(c.level_of("Software Engineer, New Grad"), "newgrad")
        self.assertEqual(c.level_of("Associate Software Developer"), "newgrad")
        self.assertEqual(c.level_of("Software Engineer II"), "mid")
        self.assertEqual(c.level_of("Software Engineer, iOS"), "unspecified")
        self.assertEqual(c.level_of("Senior Software Engineer"), "senior")
        self.assertEqual(c.level_of("Software Engineer", "Open to new grads and early career engineers"), "newgrad")

    def test_years(self):
        self.assertEqual(c.years_required("You have 3+ years of professional experience."), 3)
        self.assertEqual(c.years_required("1-3 years of experience with React"), 1)
        self.assertEqual(c.years_required("5+ years experience; 2+ years working in Go"), 2)
        self.assertIsNone(c.years_required("We were founded 10 years ago."))
        self.assertIsNone(c.years_required(""))

    def test_clearance(self):
        self.assertEqual(c.clearance("Must have an active Secret clearance."), "required")
        self.assertEqual(c.clearance("Active TS/SCI clearance required"), "required")
        self.assertEqual(c.clearance("Ability to obtain a security clearance."), "obtainable")
        self.assertIsNone(c.clearance("No travel."))


class LocationTests(unittest.TestCase):
    def test_locations(self):
        self.assertEqual(c.location_class("Seattle, WA"), "wa")
        self.assertEqual(c.location_class("Bellingham, Washington"), "wa")
        self.assertEqual(c.location_class("Washington, DC"), "us")
        self.assertEqual(c.location_class("Remote - US"), "remote_us")
        self.assertEqual(c.location_class("Austin, TX"), "us")
        self.assertEqual(c.location_class("London, UK"), "non_us")
        self.assertEqual(c.location_class("Toronto, Canada"), "non_us")
        self.assertEqual(c.location_class("New York, NY; London, UK"), "us")
        self.assertEqual(c.location_class("2 Locations"), "unknown")
        self.assertEqual(c.location_class("Washington, District of Columbia, United States"), "us")
        self.assertEqual(c.location_class("Fort Washington, PA"), "us")
        self.assertNotEqual(c.location_class("Trenton, NJ"), "wa")

    def test_near_kirkland(self):
        for loc in ["Seattle, WA", "Kirkland, Washington, United States", "US-WA-Redmond", "Everett, WA",
                    "New York, NY; Seattle, WA", "Bothell", "Issaquah, Washington", "Federal Way, WA"]:
            self.assertTrue(c.near_home(loc), loc)
        for loc in ["Redmond, OR", "Bellevue, NE", "Everett, MA", "Kent, OH", "Bellingham, WA", "Tacoma, WA",
                    "Spokane, WA", "Washington, DC", "Remote (United States)", "Washington - Pullman"]:
            self.assertFalse(c.near_home(loc), loc)


class ScoreTests(unittest.TestCase):
    def test_intern_beats_senior_like(self):
        good, _ = c.free_fit({"title": "Software Engineer Intern", "location": "Seattle, WA",
                              "description": "React, TypeScript, C# and .NET"})
        bad, _ = c.free_fit({"title": "Software Engineer", "location": "London, UK",
                             "description": "6+ years of professional experience in Scala"})
        self.assertGreater(good, 80)
        self.assertLess(bad, 20)

    def test_past_season_penalized(self):
        now, _ = c.free_fit({"title": "Software Engineer Intern, Summer 2027", "location": "Remote"})
        old, why = c.free_fit({"title": "Software Engineer Intern, Summer 2026", "location": "Remote"})
        self.assertGreater(now, old)
        self.assertIn("past season", why)


class UrlTests(unittest.TestCase):
    def test_boards(self):
        self.assertEqual(board_from_url("https://job-boards.greenhouse.io/stripe/jobs/123"), ("greenhouse", "stripe", {}))
        self.assertEqual(board_from_url("https://boards.greenhouse.io/embed/job_app?for=figma&token=55"), ("greenhouse", "figma", {}))
        self.assertEqual(board_from_url("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd")[:2], ("lever", "palantir"))
        self.assertEqual(board_from_url("https://jobs.ashbyhq.com/ramp/34413f8d-26bf-4bbc-8ade-eb309a0e2245")[:2], ("ashby", "ramp"))
        ats, slug, extra = board_from_url(
            "https://globalhr.wd5.myworkdayjobs.com/en-US/rec_rtx_ext_gateway/job/US-AZ/Engineer_01790413")
        self.assertEqual((ats, slug), ("workday", "globalhr/rec_rtx_ext_gateway"))
        self.assertEqual(extra["host"], "globalhr.wd5.myworkdayjobs.com")
        self.assertIsNone(board_from_url("https://www.tesla.com/careers/search/job/289241"))

    def test_job_keys_match_across_sources(self):
        self.assertEqual(job_key("https://stripe.com/jobs/search?gh_jid=8172510"), "gh:8172510")
        self.assertEqual(job_key("https://job-boards.greenhouse.io/stripe/jobs/8172510"), "gh:8172510")
        a = job_key("https://globalhr.wd5.myworkdayjobs.com/rec_rtx_ext_gateway/job/US-AZ-TUCSON/Software-Eng_01790413")
        b = job_key("https://globalhr.wd5.myworkdayjobs.com/en-US/rec_rtx_ext_gateway/job/US-AZ-TUCSON/Software-Eng_01790413")
        self.assertEqual(a, b)
        self.assertEqual(job_key("https://www.amazon.jobs/en/jobs/10587999/sde-intern"), "amazon:10587999")


class ConnectionLevelTests(unittest.TestCase):
    """At companies where you know someone, senior and staff roles are kept."""

    def test_senior_titles_kept_only_for_connections(self):
        for t in ("Staff Software Engineer", "Senior Software Engineer", "Lead Developer",
                  "Software Architect", "Software Engineer III"):
            self.assertIsNone(c.track_of(t), t)
            self.assertEqual(c.track_of(t, any_level=True), "swe", t)
        self.assertEqual(c.track_of("Senior Product Manager", any_level=True), "people")

    def test_management_still_dropped_for_connections(self):
        for t in ("Engineering Manager", "Director of Software", "VP of Engineering"):
            self.assertIsNone(c.track_of(t, any_level=True), t)

    def test_years_written_out(self):
        self.assertEqual(c.years_required("Eight (8) years of experience in software applications development"), 8)
        self.assertEqual(c.years_required("(5) years of professional experience"), 5)
        self.assertEqual(c.years_required("three years of experience with Python"), 3)
        self.assertEqual(c.years_required("3+ years of experience"), 3)
        self.assertIsNone(c.years_required("We have been in business for ten years."))


if __name__ == "__main__":
    unittest.main()
