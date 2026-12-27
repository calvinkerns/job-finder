# Job Finder

One place for internship and new-grad jobs, ranked by how well they fit me, with an emphasis on
jobs most students never see. Two tracks, each with its own tab:

- **Software engineering**
- **PM & sales engineering**: project / program / product management (incl. APM and coordinator
  roles), sales and solutions engineering, implementation, technical consulting, developer relations.

Runs when you tell it to, or once a day from the desktop widget. No API key needed: Claude scoring
goes through Claude Code (`claude -p`) on your existing subscription. Plain Python 3, no packages to install.

## Desktop widget

`widget/install.sh` builds a small widget that sits on the desktop (under your windows) and starts
at login. It shows jobs found today, great ones found today (Claude score 80+), days since you last
applied, applications today against a daily goal of 5, and today's top 5 jobs. Click a job to open
it; ✓ marks it applied, ✕ hides it. The ⌄ button collapses it to one line (website on/off, jobs near Kirkland, applied today); click that line to expand. Right-click for more. Drag it anywhere.

Once a day, after 7 AM (or when the Mac wakes up after that), it runs `jobfinder.py daily`: fetch,
score both tracks, and post a notification. Settings in `my/prefs.json`: `daily_goal`, `daily_hour`,
`great_score`. Remove it with `widget/uninstall.sh`.

## Connections

The **🤝 Connections** tab is for companies where you know someone. Add a company (and who you
know there) on that tab; **Search their job sites** checks only those companies, which takes a minute
or two instead of a full fetch, then Claude scores what it found. Every job at one of these
companies, in any tab, gets a "🤝 You know ..." chip so you remember to ask for a referral. Big
companies show here too.

The search finds each company's job site on its own when it can: boards the full search already
watches, then a guess at its Greenhouse / Lever / Ashby / Workable / Recruitee address. If it can't,
paste the company's careers page link (Workday, Taleo and the rest) when adding it. The full daily
search checks these sites too.

## Commands

```bash
python3 jobfinder.py fetch       # pull new jobs from every source (first run is slow; later runs are faster)
python3 jobfinder.py score       # Claude scores the top 150 unscored software jobs
python3 jobfinder.py score --track people   # ...or PM & sales engineering jobs
python3 jobfinder.py run         # fetch, then score both tracks
python3 jobfinder.py daily       # run + notification (what the widget does each morning)
python3 jobfinder.py lifetimes   # how long postings stay up, by job board and company
python3 jobfinder.py serve       # web app at http://127.0.0.1:8765
python3 jobfinder.py connections # search only the job sites of companies where you know someone
python3 jobfinder.py discover    # one-off: find more company job boards (YC startups + seeds.json)
python3 jobfinder.py top         # top 20 in the terminal (add --track people)
python3 jobfinder.py stats
python3 jobfinder.py rerank      # recompute the free scores after editing my/prefs.json
python3 -m unittest              # tests
```

The web app also has **Fetch new jobs** and **Score with Claude** buttons.

## Where jobs come from

| Source | What it adds |
|---|---|
| **Company job boards** (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, Recruitee, Taleo, Oracle Cloud, BambooHR, Rippling, Breezy, Pinpoint, Teamtailor, UKG, JazzHR, Jobvite, Paylocity, ADP) | Each company's own public job feed. New postings show up here first, often before aggregators, and roles not labelled "intern"/"new grad" (e.g. "Software Engineer I") that the lists skip. |
| **Board discovery** | Every company that appears in any list or HN post gets its job board watched directly from then on. `discover` checks every hiring YC startup and the companies in `seeds.json` (Washington employers, aerospace, energy, dev tools, security). |
| **GitHub lists**: Simplify, vanshb03, SpeedyApply (SWE + AI), Zapply | Broad internship / new-grad coverage. Jobs here are marked "on the big lists", since this is where most students look. |
| **Hacker News** | "Who is hiring?" threads (small startups that mention interns, new grads, or juniors) and HN job ads (YC companies, used to find more boards). |
| **Amazon and Microsoft job search** | No public board feed, but each has a JSON search. |
| **Remotive, RemoteOK, Himalayas** | Remote-only junior roles. |
| **Job alert emails** (Handshake, LinkedIn, Indeed, GovernmentJobs, USAJOBS) | Set up job alerts on those sites, sent to your Gmail. Each fetch has Claude read them through your Gmail connector (search and open only) and adds the jobs. It reads back to the last time everything was read (3 to 21 days), so days off don't lose any. Every company named also gets its own job board looked up and watched. The 📬 line at the top of the page shows which sites' alerts are arriving. Turn off with `"job_alert_emails": false` in `my/prefs.json`. |
| **Watch a company** (button on the page) | Saw a job on Indeed or LinkedIn? Type the company's name (or paste its own careers link) and Job Finder finds its job board, checks it right away, and keeps checking it daily. |

Not read directly: Handshake, LinkedIn, Indeed, GovernmentJobs and Craigslist don't allow scripts, so Job
Finder never visits them. The two rows above cover them. Company sites on iCIMS, Dayforce and Eightfold
can't be read either (iCIMS was offline when the other systems were added; the last two refuse scripts), so
their jobs only show up through the GitHub lists and alert emails.

Job sites that don't answer are tried a second time at the end of each fetch.

## How long postings last

Every fetch notes which jobs are gone. Company boards (Greenhouse, Lever, Ashby, Workable, Recruitee)
and the Simplify/vanshb03 lists show every open job, so a job missing from them has closed. Search-based
sources (Workday, SmartRecruiters, Amazon, Microsoft) only show a few pages, so jobs that drop off are
checked one by one (a 404 means closed). Sources with no way to check retire a job after 30 days unseen;
those don't count toward lifetimes.

Cards show "Up 12 days (usually ~20)" and "closing soon" once a company (3+ closed postings) or job board
(10+) has enough history. `jobfinder.py lifetimes` prints the numbers.

## How ranking works

1. **Free fit score** (`jf/classify.py`): level (intern / new grad / senior), years of experience asked
   for, stack overlap with the resume, location (Washington > remote > rest of US > abroad), clearance,
   interests, past internship seasons.
2. **Claude score** (`jf/score.py`): the top unscored jobs go to Claude in batches of 12 with
   `my/profile.md`, and come back with a 0-100 score, a one-sentence reason, and flags.
   👍 / 👎 / Applied clicks are passed in as taste signals on the next scoring run.
3. **Overall** = fit + freshness bonus (posted in the last few days) + "off the radar" bonus (not on
   the big lists, so fewer applicants).

## Personal files

`my/profile.md` (software track), `my/profile_people.md` (PM & sales engineering track), and
`my/prefs.json` (model, companies already applied to) are git-ignored. So is `data/` (the SQLite database).

`prefs.json` keys: `score_model` (`haiku`, `sonnet`, or `opus`), `score_batch_size`, `score_parallel`,
`liked_companies`, `disliked_companies`, `applied_companies`, and for the widget `daily_goal` (5),
`daily_hour` (7), `great_score` (80).
`big_companies` lists household names (Amazon, Microsoft, Google...). Their jobs only show in the
**🏢 Big companies** tab: they're left out of the other tabs, the near-Kirkland section, the widget's
numbers and top 5. Jobs you've liked or applied to still show everywhere.
Setting the key replaces the whole default list (see `jf/prefs.py`).
The **⏰ Closing soon & long-open** tab collects good fits (`closing_min_fit`, 75) that are about to come
down (up 80-150% of how long that company's postings usually last) or have been up a long time
(`long_open_days`, 30, or well past the usual lifetime). Closing-soon ones are listed first.
