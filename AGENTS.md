# AGENTS.md — Daily Reader (Reddit & News Aggregator)

> **The single source of truth for anyone (human or AI) touching this repo.** Read it fully
> before changing code or deploying. `README.md` is the short GitHub landing page; when the two
> disagree, this file wins, and whoever notices fixes the other one. Last full accuracy pass
> against the code: 26 Sep 2026.

Live site: **https://reddit-scraper-lyart.vercel.app** · Health: **`/api/status`** ·
Repo: `github.com/jalalchowdhury1/reddit-scraper` (public) · Python + vanilla JS.

---

## 1. What this is

A **zero-cost personal reading page**. It pulls the top posts from 11 subreddits, Bangladesh
news, two newsletters and GitHub's trending top 10 into one page, and syncs "read" / "favorite" across devices with
Firebase.

**In 30 seconds:** robots save lists as CSV files into `data/` and push them to GitHub →
the running site reads `data/` from GitHub's newest commit (no redeploy, see §4 Deploy) →
`server.py` turns the CSVs into one JSON answer → the page
(`templates/index.html`) shows it. Nothing is stored on the server; your read/favorite state
lives in the browser and in Firebase.

**The robots (who writes what):**

| Robot | When | Writes |
|---|---|---|
| **Mac mini** launchd `com.jalal.reddit-browser` → `mac/reddit-browser.sh` → `core/scrape_reddit_browser.py` | 07:35 + 19:35 local | `data/r_<sub>[_yearly]/posts.csv` with **real upvotes**, `data/reddit_browser.json` |
| GitHub `.github/workflows/reddit_backup.yml` | **retired 17 Nov 2026** (Reddit ended RSS; workflow disabled) | nothing. A dead Mac = the site keeps the last lists + a stale notice + fleet red |
| GitHub `.github/workflows/daily_scrape.yml` | 03:00 UTC, retry 09:00 UTC | News, AM Reads, SatPost (no Reddit since 26 Sep 2026) |
| GitHub `.github/workflows/am_reads.yml` | AWS One Clock 07:00 / 08:30 / 10:00 ET (the only kick since 27 Dec 2026); GH backstop 15:30 UTC only (2 Oct) | AM Reads + SatPost again (Ritholtz posts ~6:30 AM ET) |
| GitHub `.github/workflows/github_trending.yml` | every 6 h (`:41`, really fires 1-2×/day) + AWS One Clock 07:00 / 08:30 / 10:00 ET + Mac kick 19:00 / 01:00 ET (`mac/morning-kick.sh`; no gap over 12 h, tab limit 18 h) | `data/github_trending/repos.csv` (github.com/trending, today) |

### Data flow

```
Mac mini, 07:35 + 19:35 (real headless browser; Reddit blocks GitHub's IPs)
   └─ core/scrape_reddit_browser.py → data/r_<sub>[_yearly]/posts.csv + data/reddit_browser.json
   └─ git add -f … && commit && push           (its own clone, 3-try rebase loop)
GitHub Actions reddit_backup.yml: RETIRED 17 Nov 2026 (Reddit ended RSS; disabled, writes nothing)
GitHub Actions, 03:00 UTC (+ 09:00 retry)
   └─ core/scrape_ritholtz.py   → data/ritholtz/articles.csv   (only today's list, no repeats)
   └─ core/scrape_googlenews.py → data/googlenews/articles.csv (append + dedup)
   └─ core/scrape_trung.py      → data/trung/articles.csv      (overwrite)
   └─ git add -f data/ && commit && push
GitHub Actions, every 6 h (github_trending.yml)
   └─ core/scrape_github_trending.py → data/github_trending/repos.csv (overwrite, only if list_problem() passes)
                                  │
                                  ▼  site fetches main's tarball ≤ every 5 min (core/live_data.py)
Browser ─▶ server.py (FastAPI on Vercel) ─▶ GET /api/data
              ▼
   { monthly, yearly, monthly_reserve, yearly_reserve, news, ritholtz, github, totals, reddit_subs, updated }
              ▼
index.html: 6 tabs (Monthly / Yearly / News / AM Reads / GitHub / ★ Favorites)
   read + favorite state ↔ localStorage ↔ Firebase Firestore (cross-device)
```

Ritholtz **and** SatPost (Trung) items both go into the **`ritholtz`** key and show together on
the **AM Reads** tab (`AM READS` / `WEEKEND READS` vs `SATPOST` in each item's meta).

---

## 2. The scrapers (`core/`)

| Script | Runs on | Source | Output | Write mode |
|---|---|---|---|---|
| `core/scrape_reddit_browser.py` | **Mac mini** (launchd) | headless Chromium: top page → top.json → RSS | `data/r_<sub>/posts.csv`, `data/r_<sub>_yearly/posts.csv`, `data/reddit_browser.json` | **overwrite** per list, only when a method passed every check |
| `core/scrape_top.py` | nobody: retired 17 Nov 2026 (was GitHub, every 3 h) | Reddit RSS → JSON | same Reddit files, `data/reddit_github.json` | **overwrite**, only lists the Mac left stale for 36 h |
| `core/scrape_ritholtz.py` | GitHub (daily + am_reads) | ritholtz.com AM Reads / Weekend Reads | `data/ritholtz/articles.csv` (+ `seen.json`) | **overwrite**, only when the post changed |
| `core/scrape_googlenews.py` | GitHub (daily) | Google News RSS (Bangladesh) | `data/googlenews/articles.csv` | **append + dedup** on `(article_id, category)` |
| `core/scrape_trung.py` | GitHub (daily + am_reads) | readtrung.com Substack RSS (SatPost) | `data/trung/articles.csv` | **overwrite** |
| `core/scrape_github_trending.py` | GitHub (every 6 h) | github.com/trending HTML (today, all languages) | `data/github_trending/repos.csv` | **overwrite**, only when `list_problem()` passes |

`core/reddit_common.py` (stdlib only) holds what the Reddit scrapers share: **`SUBREDDITS`
(the authoritative list, 12 entries)**, `SUBREDDIT_TIERS`, `tier_score()`, and the Mac/GitHub
freshness handshake (`data/reddit_browser.json`, `FRESH_HOURS = 36`).
Nothing in `diagnostics/` or `scraper/` runs anywhere (see §6).

### 2a. `core/scrape_reddit_browser.py` — the real Reddit source (Mac mini, since 26 Sep 2026)

**Why a browser:** Reddit blocks every plain request now. GitHub's IPs get 403/429, and even the
owner's home IP gets a JavaScript bot check on the JSON and HTML endpoints. A real headless
Chromium (Playwright) passes that check by itself on the first subreddit page it opens (the URL
gets `js_challenge=1`; the home-page warm-up alone does not trigger it). The new Reddit page
carries each post as a `<shreddit-post>` with attributes `id`, `score`, `comment-count`,
`post-title`, `post-type`, `permalink`, `created-timestamp`, `subreddit-name`; self-post text
sits in `[slot="text-body"]` (ads are a separate `shreddit-ad-post`). So: real upvotes, real
text, no login, no key, no AI. **The official OAuth API was tried and never worked for the
owner. Don't suggest it again.**

**The backup ladder** (each rung checked live on 26 Sep 2026). Per list, first one that passes wins:

| # | Method | Where | Gives | Covers |
|---|---|---|---|---|
| 1 | `page`: the new-Reddit top page (`via_page`) | Mac | real upvotes + text | normal days |
| 2 | `json`: `top.json?raw_json=1` through the same browser (`via_json`) | Mac | real upvotes + text | a page layout change (no `shreddit-post`, no `score`) |
| 3 | `rss`: `top/.rss` through the same browser (`via_rss`) | Mac | text, **no upvotes** (site shows the rank) | JSON gone too |
| 4 | a fresh throwaway profile | Mac | retries 1-3 | a profile that won't open, or one Reddit blocks (4 page misses in a row) |
| 5 | GitHub RSS (`reddit_backup.yml`), OFF since 17 Nov 2026 | GitHub | text, no upvotes | the Mac down, or its IP blocked, for 36 h+ |

**17 Nov 2026: Reddit ended RSS** (every `.rss` url 404s: this Mac, a fresh profile AND GitHub). Jalal OK'd dropping it: rungs 3 and 5 are OFF (`METHODS = ("page", "json")`; `reddit_backup.yml` disabled, its fleet row retired), so the ladder is page → json → fresh profile. `--probe` / `--method rss` still try rss, to see if it ever comes back. Top comments read each post's page (`top_comments.read_post_page`), not RSS. Never point anything at a `.rss` url again without a probe showing it answers.

Rungs 1-3 share the Mac's IP: they fix page/layout trouble, not an IP block (a burst of test runs
on 26 Sep got JSON 403 and RSS 429 for a while). Rung 5 is on another IP for that case.
`old.reddit.com` is no longer a rung: it sends logged-out visitors to a login page (and 403s
GitHub). JSON needs the cookies from Reddit's bot check; on a 403 `via_json` loads the list page
once and asks again (proven: home page = 2 cookies + 403, after one list page = 14 cookies + 200).
Every `fetch()` url also carries a fresh `_=<ms>` cache-buster (13 Oct 2026): Reddit's
"blocked by network security" 403 is keyed on this profile's cookies + the EXACT url (one sub's
monthly `top.json` 403'd for two runs while the same url with any extra parameter answered 200).
The cache-buster did NOT end it (13 Oct 19:35, 14 Oct 07:35 still 403), and on 14 Oct a brand-new
profile ALSO got json 403 on both LifeProTips lists, so it is not this profile's cookies: profile kept.

**What every method's result must pass** (`list_problem()`, else it isn't saved): still on
`/r/<sub>/top` with `t=<month|year>` after redirects (catches a login wall or a bounce to the
sub's front page); at most 1 in 5 posts from another sub; at most 1 in 5 older than 40 days
(month) / 400 days (year) (catches an all-time list); at least half the posts show upvotes on
`page`/`json` (catches a layout change that drops them); at least `MIN_POSTS = 5` posts, unless
the method proves the list is complete (JSON `after: null`; or RSS returning fewer than the 50
asked for, trusted only when the page or JSON also saw that list short, because a broken feed
looks the same). That last rule is how r/lifehacks (6-8 posts in Sep 2026) now gets saved.
Since JSON 403s and RSS is gone, the page proves it itself (10 Dec 2026): two separate page loads
(warm-up between) showing the SAME short list of ids = complete. r/lifehacks' month had 4 posts
and was kept old for 2 days before this. Never drop that second load or loosen `MIN_POSTS`
instead (`test_a_short_list_seen_twice_on_the_page_is_saved`).

What one run does (~5–6 min):
- Warm-up load of reddit.com, then for each of the 11 subs × `month`/`year`: open
  `/r/<sub>/top/?t=<month|year>`, scroll like a person until 50 posts (max 10 scrolls, stops after
  3 scrolls with nothing new), read the attributes. Videos are skipped (it's a reading list).
- The page gets one retry after a fresh warm-up (not when it was merely short, and not once it
  has missed 2 lists in a row: the retry would only eat the backups' time), then `json`,
  then `rss` (the ladder above). A backup that saves prints `↪ <list>: page: <why>` first and
  `✅ … via json|rss`. All fail → `⚠️ <list>: old file kept. page: …; json: …; rss: …`.
- **4 page misses in a row** (no real list at all) → one switch to a fresh throwaway profile,
  which retries the lists that failed or only got RSS. **4 lists in a row failing every method**
  after that = stop (hammering makes a block worse). If the page misses 4 more lists in a row on
  the fresh profile, the rest of the run skips it (`⏭️ … json, rss only`): a layout change costs
  ~50 s a list in page timeouts, which would push the last lists past the deadline. No new list
  starts after 12 min (`RUN_DEADLINE_S`; one slow list can take ~6 min and the wrapper kills the
  run at 20). Each JSON/RSS request times out at 20 s.
- Human pace: 3–7 s between pages. JSON/RSS answer a 429 by waiting (Retry-After, max 20 s) once.
- `data/reddit_browser.json` gets three maps per list, written **right away** (a run killed
  midway keeps what it did): `lists` = last **saved** (GitHub's backup keys off this),
  `checked` = last time Reddit served the list's real list, saved or not (a challenge page has no
  posts), and `via` = which method saved it (`page`/`json`/`rss`). `/api/status` shows `via`,
  or `github rss` when GitHub's backup refilled the list after the Mac's last save.
  fleet-health grades `checked`.
- Profile trouble: if `~/.local/share/reddit-browser/profile` won't open, it deletes Chromium's
  `Singleton*` lock links (left by a killed run) and tries again, then falls back to a fresh
  throwaway profile (`🆕 using a fresh throwaway profile`), deleted at the end.
- If Playwright was upgraded and its browser is missing ("Executable doesn't exist"), it runs
  `python3 -m playwright install chromium` once and carries on.
- **Ends with the backup check:** fetches the first sub's monthly list via `json` and `rss`
  (nothing written) and prints `METHOD CHECK: page ok · json ok · rss ok  (page saved N of M
  lists)`, or names what failed (`page FAILING` = the page saved under half the lists). fleet-health
  greps `METHOD CHECK: page ok · json (?:ok|FAILED) · rss ok`, so a dead backup shows up before the
  day it's needed. **json is not graded since 14 Oct 2026** (Reddit 403s every `.json` url from
  this Mac): the line still prints `json FAILED` honestly; only page + rss turn the row red.
- Prints `BROWSER SAVED: N of M lists` (+ which kept their old file). Exit 1 if it saved none.
- Stdlib + Playwright only: the Mac's `/opt/homebrew/bin/python3` has Playwright but no pandas.
- Manual runs (write into `./data/` of the current folder, so run them from a scratch folder
  unless you mean it): `python3 core/scrape_reddit_browser.py [--only sub1,sub2] [--visible]
  [--profile DIR | --fresh-profile] [--method page|json|rss]`.
  **`--probe`** tries every method on each `--only` list (default LifeProTips), prints what each
  got, writes nothing, exit 1 if any failed: the first thing to run when Reddit looks broken.

**CSV columns:** `id,title,selftext,permalink,score,upvotes,comments,score_real`.
- **`upvotes` = Reddit's real number (what the site shows).**
- **`score` = the tier ordering number** (`reddit_common.tier_score`, same math as the RSS
  backup). Why not order by real upvotes: they differ ~20x between subs, and doing so made
  Monthly 46 of 50 r/todayilearned and Yearly 50 of 50.
- `score_real=False` on Mac rows, because their `score` IS made up. A reader that doesn't know
  about `upvotes` then shows the rank, never the tier number.
- `comments` is shown on cards ("· 451 comments"). Row order = Reddit's own top order (the site's `rank`).

**Top comments (10 Oct 2026, `core/top_comments.py`).** After the lists AND the `METHOD CHECK`
(so it can never cost a list), the same browser asks for each post's top comment:
`https://www.reddit.com/comments/<id>/.rss?sort=top&limit=10&depth=1` through `fetch()` (browser
cookies, `_=<ms>` buster, one 429 wait). **RSS since 14 Oct 2026**: from 12 Oct Reddit 403s every
`.json` url from this Mac (fresh profile and buster too), while the comments RSS answers 200
(`pick_top_rss`; real reply saved as `tests/fixtures/comments_1x41kxe.rss`; old JSON `pick_top`
kept only as the skip-rule reference). Feed entry 0 is the post (`t3_`), then comments (`t1_`)
in top order, a sticky first. RSS has no stickied/distinguished flags or upvotes, so: skip
AutoModerator and `*bot` authors, and mod/bot notices by their text (`NOTICE`: links into
`/r/<sub>/wiki/` or modmail, "I am a bot", "performed automatically"; r/dataisbeautiful's
rule-3 sticky comes from a mod's own account), plus `[deleted]`/`[removed]`/`[ Removed by Reddit ]`;
`ups` is stored as `null`. A reply that is not a feed (a challenge page) counts as pushback, never cached; spoilers become "[spoiler]", GIFs/images "[GIF]"/"[image]", markdown flattened to one plain line (served as-is: never html-unescaped again), cut at
400 chars. Cached in **`data/reddit_comments.json`** (`posts: {id: {body, ups, at}}`; `body ""` =
none yet, asked again after 2 days), so each post costs ONE request ever. Per run: at most 40
uncached posts (`MAX_PER_RUN`), best tier score first (= what the site shows), inside 4 min
(`BUDGET_S`) and before 17 min from the start (`COMMENTS_END_S`; the wrapper kills at 20),
3–7 s apart, stop after 3 failures in a row (404s = a gone post, not counted; a 404/odd page is cached and retried in 2 days, but 403/429/timeouts are NEVER cached, or a 429 burst would hide the top posts' comments for days). Reddit 429s after ~100 requests in a burst (first fill, 10 Oct), hence 40. Skipped when the run ended "blocked". Posts that left
every list are pruned (checked against ALL saved lists, so an `--only` run keeps the other subs'). `ups` is stored but NOT served: it's a one-time snapshot (and Reddit says 1 while a score is hidden), so showing it would break rule 8. One log line: `TOP COMMENTS: 41 new, 3 none yet, 0 failed (210 cached,
12 left)` (+ ` STOPPED: …`). `--no-comments` skips it; `--comments-only N` does only it (the
first fill, or a test; it opens one list page first so the requests get the bot-check cookies).

### 2b. `mac/reddit-browser.sh` — the launchd wrapper

launchd `com.jalal.reddit-browser` (`mac/com.jalal.reddit-browser.plist`,
`StartCalendarInterval` 07:35 + 19:35, never `StartInterval`) runs this script **from the job's
own clone** at `~/.local/share/reddit-browser/reddit-scraper`, never the PyCharm working copy.
The work lives inside `main()`, so bash has read all of it before `git reset --hard` can replace
the file mid-run. Each run:

1. Writes `== YYYY-MM-DD HH:MM:SS start` to the log (fleet-health parses this line).
2. **Takes a lock** (`~/.local/share/reddit-browser/run.lock`, a directory). Another run holding
   it → prints `ANOTHER RUN IS ACTIVE: skipping this one` and exits 0. A lock older than 40 min
   belongs to a killed run and is taken over (`old lock from a killed run`).
3. Gets its clone to exactly `origin/main` (self-update): clones if missing, clears what a run
   killed mid-git leaves behind (`.git/index.lock`, a half-done rebase), then `git fetch` +
   `git reset --hard origin/main`. If that still fails, the clone is broken: it deletes it and
   clones once more (`clone looks broken: cloning it again`; the clone is ~6 MB). Network git
   calls have timeouts (fetch/clone/pull 300 s, push 120 s), so a hung GitHub can't hold the lock.
4. Checks `python3` can `import playwright`. A brew Python upgrade (3.14 → 3.15) leaves it behind,
   so it runs `pip install --break-system-packages playwright` once (`🔧 playwright missing for
   Python X: installing it` → `🔧 playwright installed` / `INSTALL FAILED`).
5. Runs the scraper under `timeout 1200` with `python3 -u` (unbuffered: a killed run still leaves
   its lines in the log), profile `~/.local/share/reddit-browser/profile` (a throwaway profile
   just for this job; it keeps Reddit's cookie).
6. `git add -f data/r_*/posts.csv` (+ `reddit_browser.json` and `reddit_comments.json` if present). Nothing changed →
   `NO REDDIT CHANGES (scraper exit N)` and exits with the scraper's code.
7. Commits, then pushes with a 3-try loop (`git pull --rebase -X theirs` between tries, because
   GitHub's jobs push to the same branch). Success line:
   `REDDIT PUSHED: N files in <sha> (scraper exit N)`, then `== … done`.

Failure lines: `LOCK FAILED`, `CLONE FAILED`, `GIT SYNC FAILED`, `COMMIT FAILED`,
`PUSH FAILED after 3 tries`.
Log: `~/Library/Logs/reddit-browser.log`. The wrapper trims it in place (past ~500 KB, keeps the
last 3000 lines). `REDDIT_BROWSER_*` env vars exist only so the tests can point it at a local
git repo and a fake python.

**Install / reinstall** (after the code is on `origin/main`; also in the plist's top comment):
```bash
git clone https://github.com/jalalchowdhury1/reddit-scraper.git ~/.local/share/reddit-browser/reddit-scraper
cp mac/com.jalal.reddit-browser.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jalal.reddit-browser.plist
launchctl kickstart gui/$(id -u)/com.jalal.reddit-browser     # run now, under launchd itself
tail -f ~/Library/Logs/reddit-browser.log
```

**Known, accepted race:** if GitHub's backup run overlaps a Mac push, the rebase (`-X theirs`)
can keep GitHub's RSS copy of a list under the Mac's fresh stamp. It lasts until the next Mac run
(≤12 h), and RSS rows are honest (rank, no fake upvotes).

### 2c. `core/scrape_top.py` — GitHub's Reddit backup (`reddit_backup.yml`), RETIRED 17 Nov 2026 (workflow disabled; kept for reference)

What reaches Reddit from GitHub's IPs (tested from a runner on 26 Sep 2026): **RSS only**, and
only until rate-limited (first call 200, later ones 429). JSON is 403 (plain or via a browser),
a real browser gets "You've been blocked by network security", old.reddit is 403. So:
- `main()` reads the Mac's `data/reddit_browser.json` and its own `data/reddit_github.json`
  (a broken json = "nothing is fresh", never a crash). A list needs a refresh when the Mac hasn't
  saved it in 36 h **and** this backup hasn't refreshed it in 12 h (`GITHUB_REFRESH_HOURS`).
  `stale_lists()` sorts them stalest first (never saved = first). `--max-lists 6` per run: small
  batches stay under the rate limit, and 8 runs a day still cover all 26 lists within a day.
  Its own stamps are what make the batches move on instead of redoing the same six.
- Per list: **RSS** `www.reddit.com/r/{sub}/top/.rss?t={filter}&limit=50` (no scores; self-post
  text from `<div class="md">`; a 429 gets one retry, Retry-After max 60 s, within a 480 s
  budget), then **JSON** `old.reddit.com/r/{sub}/top.json` as a second try in case Reddit ever
  lets GitHub back in (real scores, `score_real=True`). Both answers must pass the Mac's
  `list_problem()` (imported from `scrape_reddit_browser.py`, stdlib only) with no short-list
  proof, so under 5 posts is never saved here. `parse_rss()` is pure (tested). The old.reddit
  HTML tier was removed on 26 Sep 2026 (login wall).
- Prints `REDDIT BACKUP: refreshed N of M lists that needed it (tried K)`. With nothing to do it
  reads one list's RSS (the sub rotates every 3 h), writes nothing, and prints
  `GITHUB REDDIT CHECK: rss ok (r/<sub>: 50 posts)` / `rss FAILED`. fleet-health greps these.
- Hard stop at 12 min (`RUN_DEADLINE_S`; the job's timeout is 20). The workflow commits
  `data/r_*/posts.csv` + `data/reddit_github.json` with the same 3-try rebase loop and prints
  `REDDIT BACKUP PUSHED: N files` (or `NO REDDIT BACKUP CHANGES`).

When there's no real score it **synthesizes one for ORDERING ONLY** ("Tiered Priority
Exponential Decay"), so high-signal subs float up:
- Base = `random.randint(*SUBREDDIT_TIERS[sub])` (fallback `"default"`):
  - **Tier 1** `(75k–100k)`: `bestof`, `explainlikeimfive`, `todayilearned`
  - **Tier 2** `(40k–70k)`: `dataisbeautiful`, `PersonalFinance`
  - **default** `(15k–35k)`: everything else
- Post at index `i`: `score = int(base * (0.88 ** i)) + random.randint(100, 999)`.
- **Do NOT change this math without the owner's permission.**
- **Never display it.** Every row carries `score_real`; the site shows the post's rank in its
  sub's top list ("#3 this month") instead. Why: on 26 Sep 2026 all 26 JSON fetches got 403, so
  every "82.4k upvotes" on the site was invented.
- Between subreddits: `time.sleep(random.uniform(6.5, 12.5))` (human jitter, see §5).

**The 12 tracked subs** (`core/reddit_common.py:SUBREDDITS`, NOT `config.py`):
`dataisbeautiful, todayilearned, bestof, getmotivated, UnethicalLifeProTips, LifeProTips,
UpliftingNews, lifehacks, Productivity, PersonalFinance, explainlikeimfive, coolguides`
**r/coolguides (added 18 Oct 2026, the owner: "strict rules so it's not way too much content"):**
tier 2 base so its best posts make the top 50, then `SUB_CAPS` (max **2 per tab**) and
`SUB_FLOORS` (**1,000+ real upvotes**; an RSS row with no number never qualifies), both applied in
`server.py` before the 50 cut, so the reserve/quiet refill can't add more. On the day it was added
the month's best guide had 128 upvotes, so Monthly shows none until one takes off; Yearly shows 2
(~6k). Chip name "Guides". Tests: `test_capped_sub_*` in `tests/test_robustness.py`.
(r/AskHistorians + r/TrueReddit removed 4 Oct 2026 — he never read them). To add/remove one, edit `SUBREDDITS` (and `SUBREDDIT_TIERS` for a non-default
base). **Removing a sub? Also `git rm -r data/r_<sub> data/r_<sub>_yearly`.** `server.py` now
ignores untracked subs anyway, but the dead files would sit in every deploy.

### 2d. `core/scrape_googlenews.py` — Bangladesh news, strictly filtered
- Sweeps 3 Google News RSS queries (`Bangladesh Economy`, `Bangladesh India`,
  `Bangladesh business`).
- Drops any item whose source is in `BLOCKED_SOURCES` (a long blocklist of Indian outlets).
- Exit code (27 Sep 2026): `main()` exits **1** when nothing was saved (every query failed, or
  nothing passed the filters) or the save raised; its last line is
  `GOOGLE NEWS: saved N articles (T total rows, F/3 queries failed)` or
  `GOOGLE NEWS FAILED: …`. Before this, a run where all 3 queries died exited 0 (26 Sep).
- `fetch_with_retry()` tries each query 3 times (waits 5 s, 20 s) on 5xx/429/network errors;
  other 4xx fail at once. Added 26 Sep 2026 after all 3 queries 503'd and News sat a day old.
- Keeps an item **only if** its `title + description` matches one of `STRICT_FILTERS`'s phrase
  lists via **`\b` word-boundary regex** (so `fdi` won't match inside `offdir`). First matching
  category wins and is stored in `category`: `India–Bangladesh Relations`,
  `Bangladesh Economy`, `Good News`. (`config.py:NEWS_CATEGORIES` is a separate copy used only by
  the legacy `scrape_dailystar.py`.)
- Each row also stores `source_url` (25 Oct 2026) = the `<source url=…>` of the item: the
  outlet's own site. `<link>` is always a news.google.com redirect, so this is the only place
  the real publisher's domain exists. Rows from before have it empty.
- `save_articles` dedups the appended CSV on `(article_id, category)` with `keep="last"`;
  `server.py` dedups the same key with `keep="first"`. Effectively identical; don't assume they
  match if you change one.

### 2e. `core/scrape_ritholtz.py` — AM Reads (hard rules, do not regress)
Two steps: fetch `https://ritholtz.com/category/links/` → find the newest reading-list
post URL (`READS_URL_RE`: weekday, weekend, Sunday AND holiday lists, e.g. `10-sunday-reads-259`,
`christmas-eve-reads`; until 23 Dec 2026 Sundays and holidays were silently skipped) → fetch that
post and extract articles.
- **WordPress API fallback (4 Nov 2026):** Cloudflare walls the HTML pages for GitHub runner IPs
  (403 "Just a moment"). Any page failure → `api_reads_post()` reads the same post from
  `/wp-json/wp/v2/posts` and feeds the same parser; the run logs `::warning::AM Reads via WordPress API
  fallback`. Both dead → exit 1 naming both. Keep this path; tests in `tests/test_scraper_exits.py`.
- **The Mac is PRIMARY since 4 Nov 2026** (Jalal's yes): GitHub's runners are walled on the whole
  domain. `mac/am-reads-mac.sh` (installed `~/.local/bin/am-reads-mac.sh`, own clone + venv in
  `~/.local/share/am-reads`) scrapes + pushes, run by the morning kick at 07:00 / 08:30 / 10:00 (AWS starts am_reads.yml then too).
  GitHub runs set `AM_READS_BACKUP=1`: a failure there exits 0 (`AM READS BACKUP NOT NEEDED`) only
  while source.json `checked_at` < `MAC_FRESH_H` = 22 h (Mac's longest gap 10:00 → 07:00 = 21 h);
  older = red. Never set AM_READS_BACKUP on the Mac, never widen 22 h without a new Mac schedule.
- Only the **first `<a>` in each `<li>`** (ignores "see also" links); skip any href containing
  `ritholtz.com`; strip leading bullets/whitespace and zero-width characters from titles;
  **hard cap of 12 items**; falls back to a link-based pass if the `<li>` pass finds nothing.
- `article_id = md5(f"{url}_{title}")[:12]`.
- **Only today's list, only once (26 Sep 2026):**
  - `pub_date` = the post's real `article:published_time` in US/Eastern (it used to be the scrape
    time, so a Friday list scraped after midnight UTC read as Saturday).
  - In-post dedup by normalized URL **or** normalized title (`dedupe_articles`).
  - Promo lines dropped (`JUNK_TITLE_RE` / `JUNK_URL_RE`: "Video of the day", Masters in
    Business plugs, "Previous Post", "To learn how these reads are assembled"…).
  - Cross-day repeats: `data/ritholtz/seen.json` remembers every article key shown (45 days,
    seeded from git history). An article already shown by an EARLIER post is skipped; re-running
    the same post keeps it.
  - Unchanged post → the CSV is not rewritten (no empty commits from the morning job).
  - **Timing:** Ritholtz posts ~6:30 AM ET but the nightly job runs 11 PM ET, so it always caught
    the *previous* morning's list. `am_reads.yml` re-scrapes at 07:00 / 08:30 / 10:00 ET (AWS One Clock; GH backstop 15:30 UTC) and
    commits only on change.
  - The page shows only items dated today (US/Eastern); Sunday also shows Saturday's Weekend
    Reads; otherwise an empty state with an opt-in "Show <day>'s list" button.
- SatPost (`scrape_trung.py`) keeps ~20 back issues in its CSV; `server.py` serves only the last
  7 days of them. An issue whose pubDate doesn't parse is skipped (never dated "now").
- **Exit codes (25 Oct 2026):** a real failure (fetch error, 403, Cloudflare "Just a moment",
  no AM/Weekend Reads post, no content, no articles, **a post with no publish time**) raises
  `ScrapeFailed`; `main()` prints one last line `AM READS FAILED: <why>` and exits 1, keeping
  the old CSV. SatPost: `SATPOST FAILED: <why>`, exit 1. A day with no NEW post (Sunday,
  before 6:30 ET) is not a failure: the newest post is the one already served, exit 0. Never
  bring back the `datetime.now()` fallback for `pub_date`: Saturday's Weekend Reads re-read on
  Monday would show as Monday's list. Tests: `tests/test_scraper_exits.py`.

### 2f. `core/scrape_github_trending.py` — GitHub tab (added 27 Sep 2026)
- No official trending API, so it parses `https://github.com/trending` (one
  `<article class="Box-row">` per repo). Saves **every** repo on the page (usually 15-25) in
  GitHub's own order: `rank, repo, url, description, language, stars, forks, stars_today,
  scraped_at`. The site shows the top 10 (`server.py:GITHUB_TOP`).
- `list_problem()` refuses a list with fewer than 10 repos, a repeated repo, or star counts
  missing on most rows (= the layout changed). Refused or failed fetch → exit 1, the old file
  stays, the workflow run goes red. Same rule as Reddit: a wrong list is worse than an old one.
- `fetch()` retries 5xx/429/network errors 3 times (waits 5 s, 20 s); other 4xx fail at once.
- Log lines: `GITHUB TRENDING OK: N repos (top: …)` / `GITHUB TRENDING FAILED: <why>`; the
  workflow prints `GITHUB TRENDING PUSHED: <sha>` or `NO CHANGE`.
- Runs on GitHub Actions: GitHub doesn't block its own runners. `save()` rewrites the file only
  when the repo list or its order changed, or the saved copy is `REFRESH_H` (6 h) old, so star
  counts alone no longer make a data commit every run (27 Dec 2026: 264 commits in 30 days, 40
  were a changed list). 6 h + the longest kick gap (9 h) stays under `GITHUB_MAX_AGE_H` (18 h).
  No deploy since 10 Oct 2026: the site reads data live.
- GitHub's order is **not** "most stars today" (e.g. #3 can have fewer than #4). The tab keeps
  GitHub's order on purpose: "top 10" means what github.com/trending shows.

---

## 3. Backend (`server.py`)

**Endpoints**
- `GET /` → `templates/index.html` (Jinja, keyword-arg `TemplateResponse`).
- `GET /manifest.json`, `/sw.js`, `/icon.png` (`server_assets/icon.png`) — the PWA files.
  `vercel.json` routes everything to FastAPI, so these need their own routes (all three 404'd
  before 26 Sep 2026).
- `GET /api/data` → `{monthly, yearly, monthly_reserve, yearly_reserve, news, ritholtz, github, totals, reddit_subs, updated}`:
  - **Reddit** = every `data/r_*/posts.csv` whose sub is in `SUBREDDITS` (imported from
    `core/reddit_common.py`; `vercel.json` bundles `core/**` for this). Folder `_yearly` → Yearly,
    else Monthly. CSVs without `id`/`title` are skipped. Dedup on `(id, time_filter)`, sorted by
    `score` (the tier mix), stable. Each post gets its `rank` in its own sub's list.
    `shown_upvotes()` = the real `upvotes` when numeric, else `score` only if `score_real` (old
    JSON rows), else `""` (the card shows "#3 this month").
  - **Monthly** drops r/AskHistorians (it lives in Yearly) *before* the cap, then takes the top
    50. **Yearly** skips posts already in Monthly, then takes the top 50 (backfilling from further
    down). `totals.monthly` / `totals.yearly` = how many they were picked from (the page says
    "top 50 of 534").
  - **News** = every story from the last `NEWS_DAYS = 7` days, **no count cap** (the tab's number
    is the real volume). One card per headline (`title_key`: lowercase alphanumerics, 70 chars),
    keeping the EARLIEST copy so a story already marked read can't come back as new. Newest
    first; full `ts` so the page can say "3h ago". `totals.news_days = 7`. `domain` = the
    outlet's site from `source_url` (25 Oct 2026), never `news.google.com` (that becomes `""`);
    an `author` Google gives as a URL is shown as its domain.
  - **ritholtz** = `data/ritholtz/articles.csv` (`rth_` ids) + the last 7 days of
    `data/trung/articles.csv` (`trg_` ids), sorted by date, newest first, capped at 50.
  - **github** = `data/github_trending/repos.csv` sorted by `rank`, rows that aren't `owner/name`
    or have no numeric rank dropped, deduped by repo, top `GITHUB_TOP = 10`. Card: `title` =
    `owner/name`, `id` = `gh_owner_name` lowercased (**no `/`**: read state is one Firestore doc
    per id and a slash would split the path), `rank`, `stars` ("87.5k"), `stars_today`
    ("2,608"), `language`; numbers blank when the page didn't give them. `totals.github` = repos
    on the page ("top 10 of 15").
  - **`monthly_reserve` / `yearly_reserve`** (9 Oct 2026) = the next `RESERVE = 50` posts after
    each top 50, same tier-mix order. Only the page's "quiet subs" uses them: it refills the 50
    slots a quieted sub gives up, so the tab never shrinks. Reddit cards also carry
    `comments` ("451", "" when the list came from RSS), shown as "· 451 comments", and, when
    `data/reddit_comments.json` has one, `top_comment` (plain text, ≤ ~400 chars; its upvotes
    are deliberately not served, see §2a). A missing/broken comments file costs only the
    comments (`load_top_comments`/`add_top_comments`).
  - **`reddit_subs`** = the tracked subs (sorted). The page forgets kept unread posts whose sub
    isn't in it, so removing a sub also clears it from every device's kept list.
  - **`updated`** = `{news, ritholtz, reddit, github, reddit_oldest, ritholtz_checked}` (UTC ISO):
    the newest `scraped_at` in each news/GitHub CSV, and the newest Mac save in
    `data/reddit_browser.json` (tracked subs only). `reddit_oldest` (25 Oct 2026) = the OLDEST
    save (Mac or GitHub) over the lists Monthly/Yearly actually serve (`served_list_stamps`, the
    same rule as `/api/freshness`); `ritholtz_checked` = `data/ritholtz/source.json`
    `checked_at`. Both `'YYYY-MM-DDTHH:MM:SSZ'`, `""` when unknown; the page tolerates them
    missing.
  - Items carry structured fields (`upvotes`, `rank`, `when`, `mins`, `ts`, `date`, `kind`,
    `category`, `source`, `domain`); `meta` is a legacy display string the page doesn't parse.
- `GET /api/status` → the health page for fleet-health and humans:
  `reddit_lists` (each `{list, saved, checked, via}`, **oldest `checked` first**; `""` = no stamp
  yet), `reddit_oldest` (oldest save), `reddit_missing` (tracked lists the Mac has never saved:
  an oldest-stamp check can't see those),
  `tracked_subs` (12; `null` means the `core` import failed on Vercel), `updated`, `counts`.

- `GET /api/freshness` → **Freshness endpoint** (contract v1, 2 Oct 2026; no auth,
  `Cache-Control: no-store`, ages in hours + names only, 500 `{"error"}` if building fails).
  Built from `get_data()`, i.e. exactly what the page renders, one item per tab:
  `reddit-monthly` / `reddit-yearly` (age of the OLDEST list the tab shows: its newest save
  in `reddit_browser.json` `lists` or `reddit_github.json`, both shipped in the same commit as
  the CSV; **never `checked`**, which the Mac writes even when it kept the old file; cap 52 h),
  `news` (newest `scraped_at`, cap 38 h), `am-reads` (3 Oct 2026: graded against the SOURCE,
  not his calendar: `inputAgeH` = newest post on ritholtz.com as the producer last saw it,
  `servedAgeH` = newest served `pub_date`, `graceH` 4 (06:30 post -> 07:00/08:30/10:00 ET runs),
  no cap, so a holiday/vacation day he skips stays green), `am-reads-check` (age of the
  producer's last successful source read, cap 26 h, so a dead producer is red; both come from
  `data/ritholtz/source.json` = `{source_newest_ts, checked_at}`, which `core/scrape_ritholtz.py`
  rewrites on EVERY run that reads the newest post, even when the list is unchanged, so every
  AM Reads run now commits; the endpoint never fetches ritholtz.com itself), `satpost` (shown, no cap: issues are irregular and only 7 days are served, so a cap would go red a week after every issue; a dead SatPost scraper fails its run instead), `github-trending`
  (`scraped_at`, cap 18 h). Items carry `pub_ts` on AM Reads/SatPost cards for this (not `ts`,
  which the card would render as "3h ago"). fleet-health's `freshness` probe judges it; the
  app never grades itself. Tests: `tests/test_freshness.py` (producer-written fixtures).

**Failure behavior (robustness, 26 Sep 2026):** every CSV goes through `read_csv_safe()` and
every tab is built inside its own `try`. A missing, empty or broken file costs only its own tab,
never the others; one odd Reddit row (e.g. an `inf` number) costs only that row
(`reddit_item()` runs per row). All of it is logged (logger `daily-reader`, visible in Vercel's runtime logs) instead
of vanishing in a bare `except: pass`. If `core.reddit_common` can't be imported, the server logs
it and shows every `data/r_*` list rather than going down.

Helpers: `format_score` (`82450 → 82.4k`), `calculate_reading_time` (~200 wpm), `clean_text`
(`html.unescape`, NaN-safe, fixes scraped spacing), `short_text` (500 chars at a word boundary),
`domain_of`, `title_key`, `newest_scrape`.

**No pandas on the site (10 Oct 2026).** pandas + numpy were ~85% of the Vercel function
(~60 MB per deployment, and Vercel keeps every retained deployment's function: this site alone
filled ~7 of the account's 10 GB "Functions Storage", which blocks deploys when full).
`server.py` reads the CSVs through `core/frames.py` (stdlib), which reproduces pandas 2.1.4's
rules down to what a card can show: NA strings, column types, `concat` casts, and numpy's
(unstable) quicksort tie order for the News sorts (a stable sort changed 69 of 918 historical
answers). Proof when it landed: the old and new `get_data()` / `/api/status` / `/api/freshness`
were byte-identical on all 459 historical `data/` commits (two clock times each), with pandas
blocked from importing. `tests/test_frames.py` pins the rules and fuzzes against pandas 2.x.
Don't add pandas/numpy back to `requirements.txt`; the scrapers keep them.

**CPU budget (24 Oct 2026).** The free Vercel team has 4 h Active CPU / 30 days for ALL sites; over it, every site pauses. `build_data()` costs ~90 ms CPU, so on Vercel `get_data()` (behind `/api/data`, `/api/status`, `/api/freshness`) reuses one answer per live-data folder for `DATA_CACHE_S` = 300 s. Never call `build_data()` per request on Vercel. Tripwire: `tests/test_live_data.py::test_get_data_builds_once_per_folder_on_vercel`.

---

## 4. Run / test / deploy

### Local
```bash
python3.10 -m venv .venv && .venv/bin/pip install -r requirements-scraper.txt pytest httpx
# 3.10 = CI. pandas==2.1.4 has no wheels past Python 3.12; the owner's .venv is 3.14 with
# pandas 3 installed by hand, and the code works on both (CI proves the pinned one).
.venv/bin/uvicorn server:app --reload            # http://localhost:8000
.venv/bin/python core/scrape_top.py              # scrapers write into ./data/
.venv/bin/python core/scrape_ritholtz.py
.venv/bin/python core/scrape_googlenews.py
.venv/bin/python core/scrape_trung.py
.venv/bin/python core/scrape_github_trending.py
python3 core/scrape_reddit_browser.py --only LifeProTips --visible   # needs Playwright
```

### Tests
- **`.venv/bin/python -m pytest tests -q`** — 197 tests (2 skip), under a minute, no network (`tests/test_frames.py`: the pandas stand-in, §3; its 2 pandas-parity fuzz tests skip unless pandas 2.x is installed, e.g. the owner's pandas-3 venv; CI runs them; `tests/test_top_comments.py`: the comment picker, spoilers, hidden scores, cache/prune/backoff rules, the server attaching them):
  - `tests/test_am_reads.py`: AM Reads cleanup/dedup helpers.
  - `tests/test_feeds.py`: RSS parsing + honest scores, the News retry (503/404), the live API's
    honesty/no-repeats rules on the committed data, the Mac scraper's rows and CSV round trip,
    tier ordering, the 36 h skip and broken stamps.
  - `tests/test_robustness.py`: the server against a throwaway `data/` (a broken News CSV
    doesn't touch Reddit, a dropped sub is hidden, one junk number costs one row, a Reddit crash
    still serves News, `/api/status` shape, `checked` and `via`, `reddit_subs`), the short-list
    rule, `update_meta`, and **the Mac wrapper against a local bare git repo with a fake
    scraper**: first run, no-change vs failed scrape, the lock (live and dead), a push race with
    another job, a clone left mid-rebase, a stale `index.lock`, a broken clone, the log trim, and
    the Playwright reinstall after a Python upgrade (fake `python3`). It also pins the exact log
    patterns fleet-health greps for.
  - `tests/test_github_trending.py`: the parser on a saved copy of the real page
    (`tests/fixtures/github_trending.html`, 12 rows), `list_problem()` (layout change, moved
    star counts, short or repeated list), `main()` keeps the old file on a bad page, the fetch
    retry (503/429 retried, 404 not), the `__main__` guard, and the server's tab (top 10 in
    order, real numbers, slash-free ids, one bad row costs one row, a broken file costs only
    this tab, `/api/status` counts).
  - `tests/test_reddit_backups.py`: the backup ladder with canned replies. `list_problem()`
    (redirect/login wall, other subs, an older list, lost upvotes, the short-list proof), the
    JSON and RSS parsers, every ladder path (page ok; blocked → json; layout change → rss; short
    → json without a retry; all fail; all videos; `--method`; a short RSS list trusted only after
    the page saw it short; no page retry once it keeps failing), a whole `run()` with the browser
    stubbed (layout change → page skipped, no double count after the fresh-profile retry, the
    deadline and block messages once), the stuck-profile fallback, the
    `METHOD CHECK` line, and GitHub's side (stalest first, own stamps, the RSS check line, only
    a real top list saved, and that `python core/scrape_top.py` really runs `main()`).
- **`python3 tests/e2e_signin.py [base_url]`**: the Google sign-in button with a FAKE Firebase
  (nothing reaches the database): anonymous until he signs in, popup, reload signed in, one line;
  the main key (`sync_config/main`): never read when anonymous, missing/invalid/same = nothing,
  differs = old data copied (400-write batches, nothing overwritten or deleted), ONE reload, no loop
  (also when the key can't be saved), Link hidden only when signed in. `SHOTS=<dir>/` = where its
  390 px and 1440 px footer screenshots go.
- **`python3 tests/e2e_site.py [base_url]`** — 230+ real-browser checks (`read_less()`: 300 ticks, docs counted: copy = window + count, Undo elsewhere = one full read, count fails / other key = whole list; `devices()`: footer sync line, labels, hourly check-in, 30-day drop, one line at 390/1440; `opened_shared()`: three devices, Opened tag + one-time prompt + newer wins + 21-day prune; `zones()`: Dhaka + New York browsers on one key: Dhaka day, tick `day`, no re-score, no re-send, streak flying east and west; `kept_pile()`: 25 kept posts fold to the 20 most upvoted + "Show 5 more", chips/search/eye/Mark 25 read reach the rest; last 9 = `shared()`: two browsers per throwaway ZZE2E key, kept posts + Stop changed on both while offline and both kept, a tick costs no shared write, quiet levels taken by a new device; the 25 Oct batch's are in `robustness()`, `one_line()`, `qol()`; ~200 s; then 11 = quiet subs + Skip, 27 = top comment, Later/snooze incl. a real Firestore round trip on a throwaway sync key, Podcast this + the paywalled paste box, last 23 = paywall flag (+ Backup chip) + From your Favorites, real Firestore round trips on another throwaway key): every tab shows
  all the API's posts with the right label, the GitHub tab (API's top 10 in GitHub's order,
  "top 10 of N", GitHub's star counts, read + Undo, keys 5/6, its 24 h stale notice), real upvotes on cards, opening ≠ reading, the
  "Done with X?" prompt, undo, keys, stale notices (News 36 h, Reddit 48 h), footer stamps,
  kept unread posts (the API response is edited to drop two: both stay under their label and
  in the counts; reading one removes it; the eye button shows it again; Undo still works after
  a data reload; "Mark these read" clears them; one that left 30+ days ago expires; a post the
  server moves between tabs shows once; no duplicates once back; a removed sub's posts go),
  phone layout (all 6 tabs in the bottom bar, on screen and tappable; header tucks and returns;
  a real CDP touch pull refreshes, a short one doesn't, offline says so; the today line counts
  a tick and Undo; streak math; Most upvotes sorts both tabs high to low with the same posts,
  is remembered, and Mixed restores the server's order; a sub chip shows only that sub with
  the chip's count and "X only", Mark all read stays inside it, tapping it again = All; the
  cleared list opens with the item just ticked on top, unticking drops it, a tab tap closes it), desktop shows chips not the bar, no JS errors. Against the
  local dev server some steps are slow (uvicorn answers one `/api/data` at a time, ~0.7 s
  each, so parallel pages queue); the checks wait for data instead of fixed sleeps. Needs Playwright (use `/opt/homebrew/bin/python3` on the Mac; the
  venv doesn't have it). Always a fresh throwaway headless browser. Run it against a local
  server before shipping UI changes, and against the live URL after.
- **CI:** `.github/workflows/tests.yml` runs pytest on every push to `main` that touches code
  (`paths-ignore: data/**`), and on PRs. Public repo, so the minutes are free.

### Deploy (Vercel)
- **Data never deploys (10 Oct 2026).** Vercel's free plan allows 100 deploys/day for ALL
  of Jalal's projects together; the robots' data commits alone cost ~25/day here and the cap
  was hit. On Vercel, `core/live_data.py` downloads main's tarball from codeload.github.com
  (public repo, no token) at most every 5 min per warm instance and `server.data_dir()` reads
  `data/` from that copy; any failure keeps the last good copy, else the `data/` bundled with
  the deploy. Off locally/in tests and with env `LIVE_DATA=0`. `/api/status` →
  `data_source` = `{live, serving: github|bundle, commit, fetchedAgeS, error}`.
- **Code deploys via `.github/workflows/deploy.yml`, not Vercel's git integration.**
  `vercel.json` has `"git": {"deploymentEnabled": false}` (never remove it; a skipped
  Ignored Build Step would still count against the cap). The workflow fires on pushes to
  main that change anything outside `data/**`, `**.md`, `tests/**`, `.github/**`, waits 90 s
  (a newer push cancels it, so a burst = one deploy) and POSTs the Vercel deploy hook
  (secret `VERCEL_DEPLOY_HOOK`). Deploy by hand: Actions → Deploy site → Run workflow.
- `vercel.json`: legacy `builds` API, `@vercel/python` on `server.py`, `config.includeFiles` =
  `templates/**, data/**, server_assets/**, core/**, manifest.json, sw.js`.
- Vercel installs only `requirements.txt`.
- After a deploy, check: `curl -s https://reddit-scraper-lyart.vercel.app/api/status` shows
  `"tracked_subs": 12`, then run `tests/e2e_site.py` against the live URL.

### CI: the scrape workflows
- `reddit_backup.yml`: **retired 17 Nov 2026** (Reddit ended RSS; workflow disabled); was every 3 h at :17, §2c. Python 3.10, `concurrency: reddit-backup`,
  timeout 20 min. Public repo, so the minutes are free.
- `daily_scrape.yml`: Python 3.10, `pip install -r requirements-scraper.txt`, runs the three
  GitHub-side feed scrapers (Reddit moved to `reddit_backup.yml` on 26 Sep 2026, so News never
  waits on Reddit), `git add -f data/`, commits "Automated daily data update", pushes with a
  3-try rebase loop, then prints `DATA PUSHED: N data files` (fleet-health greps it). Nothing new
  → `NO DATA CHANGES`. `workflow_dispatch` always runs.
  **Scraper failures (27 Sep 2026):** the scrape step runs all three with `set +e`, prints
  `scraper exits: ritholtz=R googlenews=G trung=T`, the commit step still pushes what the
  others wrote, and a LAST step (`Fail the run if a scraper failed`) prints
  `SCRAPERS FAILED: googlenews=1` and exits 1 — so a dead feed turns the run red (and, for
  News, the 09:00 retry re-runs because `data/googlenews/` wasn't committed).
- **Two crons + dedupe guard (don't "simplify" away):** `0 3 * * *` is the real run; `0 9 * * *`
  is a retry added after 2026-07-09, when GitHub never assigned a runner to the 03:00 job. A guard
  skips *scheduled* runs when **`data/googlenews/`** was already committed today (UTC). It checked
  all of `data/` until 26 Sep 2026, but `am_reads.yml` commits every morning and the Mac commits
  twice a day, so the retry never ran when News failed. Checkout uses `fetch-depth: 50` (the guard
  needs history); `concurrency: daily-scrape` (no cancel) serializes a late 03:00 against 09:00.
- `am_reads.yml`: ritholtz + trung only, commits only on change. Since 25 Oct 2026 it runs
  both with `set +e`, prints `scraper exits: ritholtz=R trung=T`, commits what the other wrote,
  then `Fail the run if a scraper failed` prints `SCRAPERS FAILED: …` and exits 1 (same shape
  as `daily_scrape.yml`, which also goes red now when ritholtz/trung exit 1).
- `github_trending.yml` (every 6 h at :41): §2f. Python 3.10, `concurrency: github-trending`,
  timeout 10 min, commits `data/github_trending/` only on change, same 3-try rebase loop.

### Dependency split (keep it, see §5)
- `requirements.txt` — Vercel minimal: `fastapi, uvicorn, Jinja2, pydantic` (no pandas since
  10 Oct 2026, §3).
- `requirements-scraper.txt` — `-r requirements.txt` + `pandas==2.1.4, numpy==1.26.4, requests,
  beautifulsoup4, lxml` (every workflow and CI install this one).
- `requirements-dev.txt` — `-r requirements-scraper.txt` + `streamlit` (legacy dashboard only).
- The Mac scraper needs only Python 3 + Playwright (`/opt/homebrew/bin/python3` has it).

### Secrets / env vars (named only — never commit values)
- None are needed by anything live. `REDDIT_CLIENT_ID/SECRET/USER_AGENT` (read by `config.py`)
  are only for the legacy PRAW path in `diagnostics/`. `SCRAPESERV_URL`, `DISCORD_WEBHOOK_URL`,
  `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DATABASE_URL` belong to legacy code.
  `.env.example` documents the Reddit/ScrapeServ vars; `.env` is gitignored.
- **The Firebase web config is committed in `templates/index.html`** (project `dailyreadersync`).
  A Firebase web API key is a public client identifier, not a secret; security is Firestore
  rules. Not a leak, but never add server-side secrets there.
- **Locked to his Google sign-in (27 Dec 2026, his choice after the sync keys sat in this public
  repo since Oct):** `firestore.rules` (pasted into the Firebase console by hand, never deployed
  from here) lets in only his Google account's uid and the Mac's own email login
  (`~/.config/podcast-requests/mac_login.json`, read by podcast-factory `pull_requests.py
  id_token()`, which love.py shares), plus any signed-in browser on `ZZE2E…` test keys. A sync key
  is just a folder name now; data stays where it was. The page restores his Google user, else
  signs in anonymously as before (that keeps the page working until the rules are published), and
  the footer shows "Sign in with Google" / "Signed in with Google" (`#btn-signin`, popup). The
  health-hub Now page's Paste article box writes here too (its own Google sign-in). Rollout order:
  client + Mac first, rules LAST; rollback = paste the previous rules back.
- **One key per account + shared list state (27 Dec 2026, his "i don't have to worry about
  syncing"):** signed in with Google (not anonymous), the page reads `sync_config/main` `{key}`
  (written from the Mac, never by the page; never put the real key in this repo). A valid key
  (`^[A-Z0-9]{6}$`) that differs from this browser's: copy this browser's `favorites`, `read_posts`,
  `snoozed` into it (only ids the main key lacks, batches of 400, nothing deleted from the old key),
  save it, drop `dr_prev_key`, reload ONCE (after the reload the keys match; a browser that can't
  save the key doesn't reload). Missing, unreadable, invalid or anonymous = nothing, as before.
  Signed in, "Link another device" (`#link-wrap`) is hidden; the key text stays.
  What decides WHICH posts show is shared too: `sync_groups/{key}/sync_state/` `kept0`..`kept7`
  (`{monthly|yearly: {id: {item, gone, t}}}`, only posts that LEFT the list, by id bucket so a doc
  stays far under 1 MiB: ~1.4 KB a post), `qlog` (`{q: {id: {s, d, e}}}`), `quiet` (`score` = JSON
  of the day's levels + `t`, `off: {sub: {u, t}}`, `u: ''` = turned back on), `opened` (`{o: {id: ms}}`, 27 Dec 2026), `devices` (`{d: {id: {n, at}}}`). Merged entry by entry,
  never as a whole: kept = union, the newer `t` wins; qlog = union, the earlier `d`/`e` wins; score =
  the newest day/time wins (scoring waits for the first merge, so one device scores a day and the
  others take it); Stop = per sub, the newer `t` wins; opened = the newer ms wins, past 21 days it goes everywhere. Only server snapshots are merged; the first
  one uploads what this device has and the cloud lacks. Changes go up in one batch 2 s later (or on
  leaving the page), and only after that first merge. Prunes delete the cloud entry too.
  localStorage keys:

  | Key | Kind | Why |
  |---|---|---|
  | `dailyReaderSyncKey` | the key itself | per browser; signed in = the account's main key |
  | `dr_prev_key` | per device | one Undo after a typed switch |
  | `dr_snoozed`, `dr_read_cache` | cached copy of synced data | `snoozed`, `read_posts` (per key: `{key, at: {id: readAt}, day: {id: day}, skip: [ids], synced: ms}`; `synced` = when the server last confirmed it) |
  | `favorites`, `reddit_dash_read` | pre-Firebase leftovers | moved to the cloud, then removed |
  | `dr_kept` | **shared** (`kept*`) | "Still unread from earlier lists" |
  | `dr_qlog` | **shared** (`qlog`) | the quiet learner's shown/engaged log |
  | `dr_quiet` | **shared** (`quiet`) | quiet levels + Stop |
  | `dr_opened` | shared (`sync_state/opened`, field `o`) | "Opened" tag + "Done with X?" (engaged day goes in `qlog`); the newer open wins, 21 days |
  | `dr_device` | per device | random id this browser checks in with to `sync_state/devices` (footer "Synced 5:00 PM · 3 devices") |
  | `dr_asked_open` | per device | ms of the newest other-device open already asked about (asked once) |
  | `dr_first_seen` | shared (`sync_state/seen`, field `f`) | the "New" tag: first seen today on ANY device; the earlier day wins, a brand-new device takes the shared days |
  | `dr_tab`, `dr_scroll`, `dr_sort_top`, `reddit_dash_show_read`, `dr_size`, `dr_theme` | per device | preferences |
  | `dr_last` | per device | the last `/api/data` copy for instant open |

  **Read ticks, cold open (27 Dec 2026, `listenNewRead`):** ticks are never deleted, so `read_posts`
  only grows (2,541 docs on his key that day, 3 devices; free plan 50K reads a day) and a cold full
  listener re-reads all of them. With a `dr_read_cache` copy for this key that has `synced`, the page
  listens only to ticks with `readAt >= synced - 10 min` (added/modified apply; one that leaves the
  window is checked with one server get, so a read post never shows unread), then asks the server's
  COUNT (REST `runAggregationQuery`, the ID token; ~1 read per 1,000 ticks). Count = the copy's: done.
  Count differs (an Undo of an older tick elsewhere): ONE full `get` replaces the copy. No copy,
  another key, the count call fails or the window listener errors: the whole list as before
  (`listenAllRead`). Measured (`read_less()`, 300 ticks on a ZZE2E key, docs counted in the page):
  300 docs before, 0 docs + 1 count call after; an Undo of an old tick elsewhere = 299 + 1 once,
  then 0 again. Other readers of `read_posts` (`~/concierge/reader/love.py`: doc names only) are
  unaffected; ticks now also carry `day`.
  Cost: a cold load before = reads of every doc in `favorites` + `snoozed` + `podcast_requests` +
  `read_posts`, 0 writes. After = the same + at most 10 (`sync_state`) + 1 (`sync_config/main`,
  signed in only); writes 0 on an unchanged list (+1 `devices` check-in at most once an hour per browser), else one batch (`qlog` + the `kept*` docs a
  leaving post lands in, + `quiet` once a day). A tick: 1 write before and after (checked:
  `shared()` in `tests/e2e_site.py`). An open/favorite/Later of a post not yet engaged: +1 (`qlog`).
  Each `sync_state` doc another device changes = 1 read on every open device.
  **Footer sync line** (27 Dec 2026): "Synced 5:00 PM · 3 devices" = this device's last server snapshot
  (read ticks or `sync_state`) and the browsers on the key; tap = one line each (label · last check-in ·
  "this one"). Labels come from the browser (`deviceLabel`: iPhone, iPhone app icon, iPad, "Mac 4096×1152",
  else the platform); a browser checks in (`mergeShared`) when its entry is over an hour old or its label
  changed, and any device drops one unseen for 30 days. "(offline)" still shows beside the key.

---

## 5. Gotchas / hard rules (highest-value section)

1. **Keep `requirements.txt` minimal** (Vercel's 250 MB function limit, and every retained
   deployment's function counts toward the account's 10 GB Functions Storage). No `pandas`,
   `numpy`, `streamlit`, `lxml`, `beautifulsoup4`, `playwright` there. Scraper deps →
   `requirements-scraper.txt`.
2. **`vercel.json` must use the legacy `builds` API.** No top-level `functions` (schema
   conflict). Extra bundled files go in `config.includeFiles` **inside the `builds` entry**. A new
   folder `server.py` imports from (like `core/`) must be added there or it's missing on Vercel.
3. **Absolute paths only in `server.py`.** Derive from `BASE_DIR = Path(__file__).resolve().parent`.
4. **`TemplateResponse` takes keyword args:** `templates.TemplateResponse(request=request,
   name="index.html")`. Newer Starlette crashes on positional args.
5. **`index.html` is a Jinja template:** never write `{{`, `{%` or `{#` in its JS or CSS.
6. **Reddit from GitHub: never fixed sleeps.** Keep `random.uniform(6.5, 12.5)` between subs in
   `scrape_top.py`; if 429s grow, *widen* it or lower `--max-lists`, never raise it.
7. **The scoring math is load-bearing — don't touch it** (§2c). Change only with permission.
8. **Never show an invented number.** Displayed upvotes come only from Reddit (`upvotes`, or
   `score` when `score_real`). Otherwise show the rank.
9. **`data/` needs `git add -f`, always.** `.gitignore` has `data/` followed by
   `!data/**/*.csv` / `!data/**/*.json`, but git never looks inside an ignored directory, so the
   `!` lines do nothing for new files. Every robot force-adds. A new file under `data/` that isn't
   force-added silently never ships.
10. **Write modes differ per scraper** (§2 table). Don't "fix" googlenews to overwrite: it keeps a
    rolling history on purpose.
11. **The `ritholtz` key carries two sources** (Ritholtz + SatPost).
12. **"Show read" hides read items from every tab except Favorites and search results.** Muting
    r/AskHistorians on Monthly is done server-side (§3); the old frontend `mutedKeywords` is gone.
13. **Keep the permalink double-prefix guard** (`https://www.reddit.comhttps://…`) in
    `server.py`: tiers build permalinks differently.
14. **The Mac job runs from its own clone**, updated by `git reset --hard origin/main` each run.
    Editing `mac/reddit-browser.sh` in PyCharm changes nothing until it's pushed. The plist is
    the exception: after changing it, `cp` it to `~/Library/LaunchAgents/`, then `launchctl
    bootout` + `bootstrap`.
15. **Don't change the wrapper's log lines, `METHOD CHECK`, `REDDIT BACKUP` or `GITHUB REDDIT
    CHECK` without updating fleet-health** (§8) and the tests that pin them
    (`tests/test_robustness.py`, `tests/test_reddit_backups.py`).
16. **Every Reddit method must pass `list_problem()`** before anything is written. A new method
    goes into the ladder behind the same checks, never around them: a fetch that "works" but
    returns the wrong list is worse than keeping yesterday's file.

---

## 6. Known issues / legacy code (verified 26 Sep 2026)

- **`config.py:SUBREDDITS` is a different, stale list** (has `sobooksoc` and `Fitness`, lacks
  `bestof`/`AskHistorians`). Only the legacy `dashboard.py` reads it. The live list is
  `core/reddit_common.py:SUBREDDITS`.
- **`server_assets/style.css` is unused.** Nothing links to it (the page's CSS is inline in
  `index.html`); it still gets bundled.
- **Daily Star is inactive:** `config.py:DAILYSTAR_FEEDS` + `scrape_dailystar.py` aren't in any
  workflow and `server.py` doesn't read them. Google News replaced it.
- **`dashboard.py` (Streamlit) is a legacy local viewer**, not the deployed UI. It reads the same
  CSVs plus `data/read_posts.json`.
- **`scraper/async_scraper.py` has a broken import** (`from config import USER_AGENT, MIRRORS, …`,
  but those live in `scraper_config.py`). Unused experimental code.
- **`database.py` (SQLAlchemy) is unused.** It still runs `init_db()` on import and would create
  `data/reddit_daily.db`.
- **`diagnostics/` is a drawer of one-off tools, run by nothing:** `reddit_scraper.py` (PRAW,
  needs the API keys), `scraper_main.py`, `scheduler.py` (superseded by the workflows),
  `final_stress_test.py` / `verify_hierarchy.py` (import `scrape_top` as top-level, so only work
  from inside `core/`), `test_html.py` / `test_rss.py` (manual probes). `run.sh` calls
  `diagnostics/scraper_main.py`.
- **`.scrapeserv_clone/` is empty;** `docker-compose.yml` defines an optional ScrapeServ
  screenshot service and the Streamlit dashboard. Neither is needed.
- **`daily_morning.sh` / `run.sh` hardcode the owner's old local paths** (`~/PycharmProjects/Reddit
  Scraping`, a `venv`). Personal convenience scripts.

---

## 7. File / module map

**Live production path:**
- `server.py` — FastAPI: `/`, `/api/data`, `/api/status`, `/api/freshness`, PWA files (§3).
- `templates/index.html` — the whole page (plain CSS tokens + Phosphor icons + Firebase; no
  Tailwind, no build step). 6 tabs with unread counts: header chips on wide screens, a
  glass **bottom tab bar** (`#tabbar`, icon + label + badge) on phones (<=700 px) where the chips
  are hidden; both navs render the same `data-tab` buttons (tests must click
  `[data-tab="x"]:visible`, the first match is the hidden one). Phones only: the header
  **tucks away while scrolling down** (`header.tucked`) and returns on scroll up, near the top,
  or a tab switch (`showHeader`); `body::before` keeps a strip behind the iPhone clock.
  **Pull down at the top to refresh** (touch handlers on `document`; only when scrollY <= 0 and
  the drag is down + mostly vertical, so card swipes are untouched): `loadData(false)` returns
  `'fresh' | 'offline' | 'failed'` (20 s cap); the toast says "Refreshed · N new", "nothing
  new", "You're offline. Showing the last saved copy." (sw.js tags its cached `/api/data` with
  `X-Offline-Copy: 1`) or "Couldn't refresh". **Today line** under the date: "N cleared today ·
  K-day streak" / "Clear one to keep your K-day streak" (K >= 2), from the synced read ticks'
  day (`countReadDays`, run per read-list change and in `setRead`, not per
  render: thousands of ticks). **His day = the device's own clock** (27 Dec 2026, `myDate`; he flies
  Istanbul, Dhaka, Bangkok, Singapore 5 Jan-7 Feb 2027): cleared today, streak, New, quiet score day,
  kept `gone`, first-seen, Favorites resurfacing. `etDate` (Eastern) is only for dates the server
  wrote (AM Reads, the "Earlier list" day). Each tick stores `day` = the day he lived it on the
  ticking device (`readDay`; older ticks have none and are Eastern on every device: all were made at home), so flying
  east or west never moves a tick to another day and a daily reader keeps the streak (`zones()`
  checks both). Two zones on one key: the quiet score's later day wins (`scoreQuiet` skips while
  `quiet.day >= today`), first-seen's earlier day wins, and a first merge never re-sends kept or
  shown-log entries within 2 days of expiring (a device behind would put back what one ahead dropped). **Order switch** atop Monthly/Yearly: "Mixed" (default, the
  server's tier order) | "Most upvotes" (the SAME 50 re-sorted high to low by the parsed
  "23.3k" strings, `upvoteNum`; no upvotes = last; stable, so ties keep the mix order); one
  setting for both tabs, per device (`dr_sort_top`). It must never change WHICH posts are
  picked: by upvotes alone TIL would take 46/50 (§5). **Sub chips** under it: "All N" + one
  chip per sub in the tab (live + kept), unread counts, most first, short names (TIL, ELI5,
  LPT, ULPT). A chip narrows the list, the kept section, the progress label ("· ELI5 only")
  and Mark all read (`tabItems()` = `itemsFor()` + the filter); tab badges stay whole-tab.
  Per tab, this session only (`subFilter`, a reload shows All), and a sub that leaves the list
  switches itself off. When a filtered sub is all read, "All caught up" keeps the chips so
  there's a way back. **Cleared today list**: the "N cleared today" part of the today line is
  a button → every item ticked read today (his day, any device) newest first, found via
  `findItem` (all 5 lists + kept + favorites; "+ N more that are no longer in any list" for the
  rest). Its tick = mark unread (Undo works). Closed by Done, Escape, any tab, or search;
  its scroll never overwrites the tab's saved scroll. Progress row ("50 of 50 left · top 50 of
  534", "27 of 27 left · last 7 days") + Mark all read (with Undo); swipe left = read, right =
  favorite; search across tabs; text size + light/dark/auto; keys j/k/o/r/f/u(z), n = next tab with unread, 1-6 = tabs; remembers tab
  and scroll; re-fetches when resumed after 20 min. **Opening a link must NOT mark it read** (the
  owner peeks without reading; only the tick / left swipe / `r` / Mark all read / the prompt's
  "Mark read" count). Opened-but-unread cards get a hollow dot + "Opened" tag (localStorage
  `dr_opened`, 21 days, shared since 27 Dec 2026); coming back after 10+ s shows "Done with X? [Mark read]",
  and another device shows it ONCE for the newest post opened elsewhere in the last 12 h if still unread
  (`askOpenedElsewhere`, waits for the server's read list); tap a blurb to
  expand; "New" tag = first seen today on any of his devices (`dr_first_seen`, shared since 27 Dec 2026; Monthly, Yearly and
  GitHub). **GitHub tab:** GitHub's top 10 under "Trending today on GitHub", meta
  "#1 · +2,608 stars today · 87.5k stars"; no kept-unread logic (a repo that leaves trending
  just goes). **Unread posts are kept
  until read** (the owner's call, 26 Sep 2026): the random part of the tier score reshuffles the
  top 50 on every scrape (measured: ~8 Monthly and ~3 Yearly posts swap out per run), so the page
  remembers every Monthly/Yearly post it has shown (localStorage `dr_kept`, per device). One that
  drops out while unread stays at the bottom of its tab under "Still unread from earlier lists ·
  N" with a "Mark N read" button (every kept post in view, folded ones too), and counts in the badge and label ("top 47 of 534 + 3
  kept"). Past 20 (`KEPT_FOLD`; 27 Dec 2026: 108 of his 133 unread were kept) only the 20 with the most
  upvotes show, in the list's order, and the rest wait behind one "Show N more" row (`keptAll`, this
  load only); counts, chips, search and the eye button still reach them, j/k skip folded cards. It leaves the list when read (read state syncs, so reading it on the phone clears it
  everywhere) and behaves like any read post: the eye button shows it, the tick or Undo brings it
  back. Storage rules (`trackKept`): an entry records `gone` = the first day it was missing;
  deleted 30 days after that (`KEEP_DAYS`, counted from leaving, not from first seen, because
  Yearly posts often sit in the list for a month), or 2 days after it was read
  (`READ_GRACE_DAYS`, so a reload right after marking read can't lose it before Undo), or at once
  when it's live in the OTHER tab (the server moves posts between Monthly and Yearly) or its sub
  is no longer in `/api/data`'s `reddit_subs`. Kept posts only appear once the cloud read list
  has loaded (or sync failed), so read posts never flash up as unread. **Quiet subs** (9 Oct 2026,
  the owner's ask: "slow down the subs I let linger"). `dr_qlog` (per device) logs every
  Monthly/Yearly post the page SHOWS: sub + first-shown day (`e` = day opened or favorited). 3 days
  later (`QUIET_MATURE`) a post counts as *engaged* (opened or favorited in those 3 days),
  *lingered* (**Skipped**, still unread, or cleared by a sweep = 4+ ticks in the same second,
  i.e. Mark all read), or *neutral* = left out (ticked read in those 3 days, never opened: the
  owner ticks mostly to get rid of posts, 9 Oct 2026). **Skip** = the thumbs-down on Reddit
  cards (key `x`): marks read like the tick, but the Firestore read doc gets `skip: true`
  (`cloudSkip`), so it syncs and counts against the sub on every device. Once a day (his day, when
  the read list is in: `scoreQuiet`, so the list never reshuffles mid-read) each sub with 8+
  matured posts in the last 30 days gets a level: **2** if it lingers ≥95%, or ≥80% and 15+ pts
  over the all-subs rate; **1** if ≥85%, or ≥60% and 10+ pts over; a quieted sub stays at 1 until
  under 50% (no flip-flop). The bar is relative to the FEED, not the sub's whole list (the tier mix
  already shows only each sub's top ~11 of 50, all above the sub's own median, so a sub-wide
  median would hide nothing): level 1 = the median upvotes of that sub's posts in today's top 50
  (keeps the top half of its slots), level 2 = the 75th percentile (top quarter); always at least
  1 post; by rank when the list has no upvotes (RSS). `applyQuiet` builds `allData` from
  `rawData`: drops posts under the bar, refills to the server's count from the reserve (Yearly
  skips posts now in Monthly). Shown, never silent: the progress row says "· 8 quieted", the chip
  gets a speaker icon, and a "Quieted for you · 8" section at the bottom says why per sub
  ("needs 24k+ upvotes … 23 of your last 23 sat unread 3+ days"), with Show/Hide and "Stop for 14
  days" (`dr_quiet.off`). Kept posts below a bar stay hidden too; posts that were only fill-ins
  (`fill` in `dr_kept`) are dropped, not kept, when a quiet ends. It corrects itself: fewer,
  bigger posts get read, the rate falls, the level goes. **Tab title / app badge:** "(7) Daily
  Reader" = today's unread AM Reads + unread posts marked New today (`setBadge`; the home-screen
  icon badge only where the browser allows `setAppBadge`). **Warning cards:** News
  when `updated.news` is 36 h+ old; Monthly/Yearly when the OLDEST served list
  (`updated.reddit_oldest`, falling back to `updated.reddit`) is 48 h+ old ("Some Reddit lists
  last refreshed …", or "The Mac mini last refreshed …" when even the newest is); GitHub when `updated.github` is 24 h+ old (4
  missed runs). Footer: when AM Reads, News, Reddit and GitHub last landed (phones: one "Updated <newest> ⌄", tap for each; see the 25 Oct batch section). Sync write failures show a toast + "(offline)". Firebase layout:
  `sync_groups/{key}/favorites` + `read_posts` + `snoozed` + `podcast_requests` + `sync_state` (kept + quiet, see §4), `sync_config/main` (the account's key).
  **Top comment** (10 Oct 2026): Reddit cards show `top_comment` under the blurb, ONE faint line
  (minimal pass, 17 Oct 2026: the owner found 2 lines too wordy), tap for all (`expanded` key `c:<id>`).
  **Card footer** (same pass): meta + Later/Podcast/Paywall share one `.foot` row as quiet text
  links (`.extras` is `display: contents`; only `.on` states keep a pill); no reddit favicon on
  Reddit cards; hairline between cards. **Later = snooze** (10 Oct 2026): a small "Later" button
  under the meta line (key `l`) opens In 3 hours / Tonight 7 PM (before 3 PM) / Tomorrow 7 AM /
  Saturday 9 AM (next Saturday on a Saturday after 6 AM; before 4 AM also "This morning 7 AM"; device time). Firestore `snoozed/{item id}` = `{until, tab, item, at}`: the
  item's own copy is stored, so an AM Read snoozed till tomorrow comes back even though that tab
  only lists today's. Pending = gone from every tab and count (`itemsFor`); due = back FIRST in
  its tab under "Back from snooze" (the live card if it still exists), unread, every device; a
  re-render is timed for the next due one (`scheduleWake`) and on return to the app. Each device keeps a copy (`dr_snoozed`, per sync key) so snoozed cards never flash on load; "Later" counts as engaged for the quiet learner; "Wake now" sets `until` to now (never deletes: the stored copy is the only way back for an old AM Read). Never
  silent: "Snoozed · N" at the bottom of each tab (Show → cards with "Back … · Wake now").
  Woken + read = forgotten 2 days later (`pruneSnoozed`; Undo/eye still work before that). Not
  offered on Favorites or read cards. **Podcast this** (10 Oct 2026, AM Reads cards only):
  writes `podcast_requests/{getSafeId}` `{id, title, url, source, domain, date, requestedAt}`;
  tap again = take it back. The Mac mini's `com.jalal.podcast-requests` (every 5 min since 10 Oct eve,
  `~/PycharmProjects/podcast-factory/favorites-queue/pull_requests.py`, log
  `~/Library/Logs/podcast-requests.log`, every run ends with `PODCAST RUN: docs= writing= uploaded= stalled=`, the fleet row's success line) appends new urls to that
  folder's `queue.json` and gets the article with `fetch_article.py` (real Chrome off-screen, JS off then on, then the Wayback Machine; headless is bot-walled everywhere) → `todo`; a paywall it can't pass → `needs-paste` and doc `state: needs-paste`: the card shows removepaywall.com's **Option 3** link (`https://archive.is/oldest/<url>`; archive.today shows this Mac a reCAPTCHA even in the Kaiser profile, never automated) + a **Paste article** box (≥150 words) that writes `{text, pastedAt, state: 'pasted'}`; the next run writes `texts/<slug>.txt`, row → `todo`, `state: ready`, `text` cleared. It reads requests only from sync keys listed in `~/.config/podcast-requests/allowed_keys` on the Mac (his main key + his phone's own key; the values live only in that file and in `MAIN_KEY` of `pull_requests.py`, never in this public repo; 10 Oct red team: any browser can write a request); an unknown key is skipped and pinged ONCE without its title (add the key to that file if it's his). Test keys starting `ZZ` are always ignored (e2e_site.py gives every test browser a `ZZE2E…` key). Slugs never reuse an `episodes/` folder; every request is re-checked each run and a row another writer dropped is put back; no button without an http link. It stamps `pulled` (the
  button then reads "In the podcast queue", disabled) and pings the alerts thread. Scripts are
  made when the owner taps 🎙 on that ping (`podcast-make-watch`). Then (10 Oct eve,
  `favorites-queue/ship_queue.py` + `elevenreader.py`) the same 5-min job uploads each done
  script to ElevenReader itself (Kaiser profile copy, duplicate-guarded), pings with the hours
  left (warns under 2 h), pings ⏰ once if a tap is 2 h+ old and not uploaded, and mirrors doc
  `state` for the card: `ready` "In the podcast queue" → `writing` "Writing the script…" →
  `uploaded` (+`minutes`) = a link "In ElevenReader ✓ · N min" (library search, same query as `elevenreader.py search_query()`) | `failed` "Problem: see Telegram".
  Docs that ended (uploaded/failed) are deleted 3 days later so each run reads only live ones.
  **Paywall flag** (11 Oct 2026, every card, matters on AM Reads): `isPaywalled(url)` checks the
  host against `PAYWALLED` (built from 529 AM Reads links Aug–Oct: wsj, nytimes, washingtonpost,
  theatlantic, ft, bloomberg, barrons, wired, newyorker, …; subdomains count, `notwsj.com` doesn't).
  Hit = chip "🔒 Option 3" (`ARCHIVE(url)`, same link as the paste box; a tap =
  opened, never read) + a "Backup" chip (`data-act="option3b"`, `ARCHIVE(url, 'archive.ph')`:
  the same archive at another address, for when archive.is won't load; the paste box has it
  too as "try the backup"). Backups tested 11 Oct on 9 paywalled sites in real phone-size
  renders: archive.ph/oldest and archive.is/newest 9/9; Wayback 2/9; 13ft/Ladder recipe 2/9;
  Jina Reader 0/9; 12ft.io and smry.ai are gone. Don't swap in a git-repo proxy. Gift links (NYT `unlocked_article_code`, WSJ `st`, …) get the same
  chip: the owner found they don't open free (11 Oct; a separate "Gift link" chip was removed). No
  chip while the podcast paste box shows (it has its own Option 3 link). Client-side list
  only: the Mac's real paywall check runs after "Podcast this", not before. If the owner
  subscribes to a site, drop it from `PAYWALLED`.
  **From your Favorites** (11 Oct 2026): once a day (his day) one favorite saved 7+ days ago
  (`RESURFACE_MIN_DAYS`) sits at the top of every tab (not search / cleared list): "You saved
  this N days ago. Still good?" + Keep / Let go (+ the paywall chip). It's a `<section
  class="resurface" data-fav>`, NOT a feed card: no swipe, tick, j/k, counts or badge; the click
  handler takes it first. Pick = never-resurfaced first, then oldest `savedAt`; it's stamped on
  the favorite doc (`resurfacedOn: YYYY-MM-DD`), so every device shows the same one. Keep =
  `answeredOn` + `keptAt` (Undo deletes `answeredOn`); it comes round again only when
  `resurfacedOn` is 60+ days old (`RESURFACE_GAP_DAYS`), and so does one he ignored. Let go =
  doc deleted, Undo writes the old doc back as it was. New stars write `savedAt`; un-star +
  Undo (`favItem`) also restores the old doc, so the saved date survives. Stars from before
  11 Oct had no `savedAt`: `fillSavedAt()` copies Firestore's own `createTime` once (REST list
  with the signed-in user's ID token, `mask.fieldPaths=id`, µs cut to ms for Safari). If that fails
  (`savedAtFill = 'failed'`) such stars can still come up, labelled "From your Favorites".
  **Love order** (30 Oct 2026, the owner's "the ones I'd love the most right on top"): the
  Favorites tab sorts by the doc's `love` (0-100), high first; a star with no `love` yet sits on
  top, ties newest `savedAt` (before this the order was reverse doc id, i.e. by URL). `love` is
  written by the Mac, not this repo: `~/concierge/reader/love.py` (private, launchd
  `com.jalal.reader-love` at :00/:30) has Claude Sonnet score every unread favorite against
  `~/concierge/reader/taste.md` + his kept / "Podcast this" stars whenever a new star appears.
  `love.py --all` rescores everything after a taste edit. Main sync key only (`MAIN_KEY`, imported from `pull_requests.py` on the Mac; never write a sync key here: this repo is public).
- `manifest.json` + `sw.js` — PWA; network-first service worker (cache `daily-reader-v2`, only
  the fallback; a saved `/api/data` copy carries `X-Offline-Copy: 1`). Since 25 Oct 2026 the
  saved copy also answers a 5xx and an 8 s stall, and the pinned Firebase + Phosphor files are
  cache-first in `daily-reader-assets-v1` (see the 25 Oct batch section).
- `server_assets/icon.png` — app icon.
- `core/reddit_common.py` — `SUBREDDITS`, tiers, freshness handshake (shared, stdlib only).
- `core/live_data.py` — on Vercel, serves `data/` from GitHub's newest commit (stdlib only; §4 Deploy).
- `core/frames.py` — the site's pandas stand-in: CSV reading, concat, sorting, dates (stdlib only; §3).
- `.github/workflows/deploy.yml` — the ONLY auto-deploy: code pushes → Vercel deploy hook (§4 Deploy).
- `core/scrape_reddit_browser.py` — the real Reddit source (Mac mini).
- `mac/reddit-browser.sh` + `mac/com.jalal.reddit-browser.plist` — its launchd job.
- `core/scrape_top.py` — GitHub's Reddit backup (RSS → JSON), retired 17 Nov 2026 (workflow disabled).
- `core/scrape_ritholtz.py`, `core/scrape_googlenews.py`, `core/scrape_trung.py` — the other feeds.
- `core/scrape_github_trending.py` — the GitHub tab (§2f).
- `vercel.json` — deploy config.
- `.github/workflows/reddit_backup.yml`, `daily_scrape.yml`, `am_reads.yml`,
  `github_trending.yml` — scrape + commit;
  `tests.yml` — pytest.
- `tests/` — §4.
- `data/**` — committed scrape output (the "database").

**Config:** `config.py` (paths, legacy `SUBREDDITS`, Daily Star feeds, timing constants);
`scraper_config.py` (legacy async/diagnostics settings).

**Legacy / inactive:** `dashboard.py`, `database.py`, `scrape_dailystar.py`, `scraper/`,
`scraper_client.py` (ScrapeServ client), `diagnostics/`, `daily_morning.sh`, `run.sh`,
`docker-compose.yml`, `.scrapeserv_clone/`, `server_assets/style.css` (§6).

---

## 8. Health checks and runbook

**Who watches it:** fleet-health (`~/PycharmProjects/github-notion-sync/fleet_health.py`, runs on
the Mac at 05:00 + 06:30) has four live rows for this repo (the fifth retired 17 Nov 2026):

| Row | Probe | Red when |
|---|---|---|
| `reddit-scraper (daily data)` | GitHub run of `daily_scrape.yml` | no run in 36 h, or no `DATA PUSHED` / guard line |
| `reddit-browser (Mac 07:35/19:35 Reddit lists)` | last block of `~/Library/Logs/reddit-browser.log` | last `== … start` over 26 h old, or that block lacks `REDDIT PUSHED: N files` / `NO REDDIT CHANGES (scraper exit 0)` |
| `reddit-browser (live site: every Reddit list fresh)` | live `/api/status` | the OLDEST `reddit_lists[].checked` is over 36 h old (the third missed run in a row). Fleet converts these UTC `…Z` stamps to local time since 2026-09-26; before that they read 4–5 h too young |
| `reddit-browser (backup methods: page, json, rss all work)` | last block of the same log | the block lacks `METHOD CHECK: page ok · json (?:ok\|FAILED)` (json not graded since 14 Oct; rss no longer checked since 17 Nov; name kept: Watch keys on it): the Mac is running on a backup, or a backup stopped working. The rows above stay green in both cases |
| `reddit-backup (GitHub RSS every 3 h)` | RETIRED 17 Nov 2026 with the workflow | (row removed from fleet-health) |

**Is it healthy right now?** (3 commands)
```bash
curl -s https://reddit-scraper-lyart.vercel.app/api/status | python3 -m json.tool | head -30
grep -E '^== |BROWSER SAVED|METHOD CHECK|REDDIT PUSHED|NO REDDIT|FAILED|ACTIVE' ~/Library/Logs/reddit-browser.log | tail -8
launchctl print gui/$(id -u)/com.jalal.reddit-browser | grep -E 'state|last exit'
```

**When something's wrong:**
- **Mac job didn't run** (no new `== … start`): the Mac was asleep/off at 07:35 or 19:35, or the
  job isn't loaded. `launchctl print …` (above); reload per §2b. Run it now with
  `launchctl kickstart gui/$(id -u)/com.jalal.reddit-browser`.
- **First step for anything Reddit:** from a scratch folder,
  `python3 ~/.local/share/reddit-browser/reddit-scraper/core/scrape_reddit_browser.py --probe --fresh-profile`
  shows which methods work right now (writes nothing). Don't run it in a loop: a burst of runs
  gets the Mac's IP rate-limited for a while (JSON 403, RSS 429), which looks like a block.
- **`METHOD CHECK: page FAILING`** with lists saved `via json`: the page layout changed. The site
  still has real upvotes; fix `READ_POSTS_JS` / `via_page` (compare with `--probe`).
  **`json FAILED`**: expected since 12 Oct (403 from this Mac), not graded. rss is no longer checked (Reddit ended RSS, 17 Nov 2026).
- **`the page failed 4 lists in a row` / `failed every method`**: Reddit is blocking this Mac
  (after the fresh profile too). Wait for the next run. There is no backup since 17 Nov 2026 (RSS
  ended): the site keeps the last lists, shows the stale notice after 48 h, and fleet goes red. To look yourself add `--visible` to the probe. Never point it at
  a personal Chrome profile.
- **`profile won't open` / `fresh throwaway profile`** every run: the job's profile is damaged.
  `mv ~/.local/share/reddit-browser/profile ~/.local/share/reddit-browser/profile.bad`; the next
  run makes a new one (it only holds Reddit's cookie).
- **`playwright INSTALL FAILED`**: `/opt/homebrew/bin/python3 -m pip install --break-system-packages playwright`
  by hand and read its error.
- **`GITHUB REDDIT CHECK`**: gone with `reddit_backup.yml` (retired 17 Nov 2026). The only cover
  for a dead Mac is the stale warning on the site.
- **`browser missing`**: handled automatically (it installs Chromium). If the install fails:
  `/opt/homebrew/bin/python3 -m playwright install chromium`.
- **`ANOTHER RUN IS ACTIVE`** on every run: a lock from a crashed run is taken over after 40 min
  automatically. If it persists: `ls -la ~/.local/share/reddit-browser/run.lock`.
- **`PUSH FAILED after 3 tries`**: GitHub was down or rejected the push. The next run redoes the
  whole list from a fresh reset; nothing to clean up.
- **Site shows "#3 this month" instead of upvotes on some cards**: those lists came from an RSS
  rung, which no run uses since 17 Nov 2026: an old CSV still served (`/api/status` → `via`,
  `reddit_missing` and the oldest `saved` stamps say which). `checked` newer than `saved` = the
  Mac reaches the list but it is all videos, or short with no method proving it complete:
  nothing is broken.
- **`GIT SYNC FAILED` / `CLONE FAILED`**: GitHub unreachable (the next run retries; a deleted
  clone is re-cloned automatically).
- **A tab is suddenly empty**: check Vercel's runtime logs for `daily-reader` warnings (a broken
  CSV is logged there and costs only its own tab).

## Morning kick from the Mac mini (28 Sep 2026)
GitHub's cron started am_reads.yml 2-4 h late (the 11:45 UTC slot ran at 15:48).
launchd `com.jalal.daily-reader-kick` (mac/com.jalal.daily-reader-kick.plist,
script mac/morning-kick.sh installed as ~/.local/bin/daily-reader-kick.sh) runs
`gh workflow run` for github_trending.yml at 19:00 and 01:00 ET. At 07:00, 08:30, 10:00 ET
it no longer starts any workflow (27 Dec 2026, his choice: AWS One Clock starts am_reads.yml +
github_trending.yml then; each used to start twice). At those times, since 4 Nov 2026, it runs `~/.local/bin/am-reads-mac.sh` under `lockf` (AM Reads from the
Mac; log lines `AM READS MAC PUSHED|NO CHANGE|FAILED: <why>`). Reinstall both scripts after editing.
Log: ~/Library/Logs/daily-reader-kick.log ("KICK OK <workflow>"). The GHA cron
lines stay as backup. GitHub Trending's daily page can list <10 repos (8 on
28 Sep); the scraper tops up from ?since=weekly with blank stars_today.

## QoL + robustness batch — 2026-10-25
Branch `qol-2026-10-25`. Everything below is in `templates/index.html` unless named. Phone
first: every new label, chip, notice and button is ONE line at 390 px (ellipsis, never wrap).

**Robustness (the app must open and be honest when something is down)**
- **Firebase loads in the background** (`fbReady`): the 3 gstatic scripts are no longer
  blocking `<head>` tags. Until they arrive `col()` / `batch()` hand back stand-ins
  (`laterDoc`) whose writes wait on `fbReady`, or fail into `syncFailed`. Never call
  `db.`/`auth.` directly at top level again: a slow gstatic = blank app.
- **Offline ticks survive an app kill:** `db.enablePersistence({synchronizeTabs: true})`, right
  after `firestore()` and before any read/write (moved later it silently does nothing: the catch swallows it).
- **CDN copies** (`sw.js` `ASSETS`, cache `daily-reader-assets-v1`, cache-first): Firebase 10.8.0
  + Phosphor 2.1.1 files. The URLs pin a version; bumping one means changing `FB`/`PH` in sw.js
  AND the tags in index.html, and renaming the cache. The `<link>`s and scripts carry
  `crossorigin` so the SW gets a readable (cacheable) answer. `daily-reader-v2` (his saved
  feed) must survive every deploy: `activate` keeps both names.
- **Saved feed on 5xx / stall** (`sw.js` fetch): a 503 `DEPLOYMENT_PAUSED`, 500 or 504 for `/`
  or `/api/data` gives the saved copy (still `X-Offline-Copy: 1`); after `SLOW_MS` = 8 s with
  no answer the saved copy shows and the late answer still refreshes the cache. No saved copy
  = the real error passes through.
- **Say so** (`dataNote`, set in `loadData`): a saved copy -> amber one-line notice "Saved copy
  · Sun 7:39 AM" + Try again atop every feed tab, and the sticky progress label starts "Saved
  copy · "; a failed refresh with an older list up -> "Couldn't refresh · …". AM Reads' empty
  state then says "Can't check today's list" (never blames Ritholtz while offline). A 200
  that isn't a feed (no `monthly`/`news` arrays) counts as a failed load; an empty tab whose
  `updated` stamp is `""` says "This list couldn't be loaded" + Try again.
- **Instant open** (`bootFromCopy`): paints `dr_last` (last good `/api/data`, written on every
  fresh load) with `dr_read_cache` (`cacheRead`) at once; progress label starts "Updating… · ".
  Trap: nothing is tracked from the copy (`snapshotOn`: no New, kept, quiet or shown log;
  `lastLoad` stays 0).
- **Quiet subs score only from the SERVER's read list** (`readServer`; the `read_posts`
  snapshot listens with `includeMetadataChanges`): the persisted device copy misses ticks
  made elsewhere and would quiet a sub for the day. The cached copy may paint ticks; `carried()`
  accepts `readCached` so kept posts don't wait.
- **Sync key:** "Link another device" accepts only `^[A-Z0-9]{6}$` ("Keys are 6 letters or
  numbers"), stores `dr_prev_key`, and after the reload shows "Switched from ABC123 · Undo" for
  10 s (`toastKind = 'switched'`; `syncFailed` must not replace that toast). Storage blocked
  -> footer "(this browser can't save your key)" (phone: "(can't save key)"); sync down ->
  "(offline: ticks may not save)" (phone: "(offline)").
- **Scrapers fail loudly:** §2e (`AM READS FAILED` / `SATPOST FAILED`, exit 1, `am_reads.yml`
  fails at the end after committing).

**QoL**
- **Freshness dot** (`#btn-fresh`, `freshness(src)`, `FRESH_H` = reddit 48 / news 36 / amreads
  26 / github 24 h): green, amber past half, red past the limit, grey with no stamp. Tap ->
  `#fresh-sheet` (`openFresh`), one row per source, a row opens its tab; closes on outside tap,
  scroll, Esc, tab switch. Desktop label adds "· updated 2h ago". AM Reads is graded on
  `updated.ritholtz_checked` (the checker), never his calendar; its empty state adds "Last
  checked ritholtz.com 8:30 AM".
- **Reddit stale notice uses the oldest served list** (`redditOldestAt` = min of
  `reddit_oldest`, `reddit`). Fallback to `reddit` must stay: lane A tolerates the field absent.
- **"New N" chip** on Monthly/Yearly (`NEW_SUB`, `inSub`): only posts first seen today on this
  device; Mark all read and the label ("· New only") stay inside it. Hidden when none unread.
- **Finish state:** "All caught up" offers "Next: Monthly · 50 left" (`nextTab()`: tab-bar order,
  never Favorites; marks nothing read); when `todayLeft()` (= the badge number) is 0 the head
  reads "Done for today · 4-day streak". Key `n` = next tab.
- **News publisher:** cards say "The Daily Star", no news.google.com suffix/icon (`cardHTML`
  drops that domain even if an old server sends it; server side in §3).
- **One-line fixes (phone):** toasts (`white-space: nowrap`, ellipsis); progress label ellipsis
  with Mark all read `flex-shrink: 0` (a long label once pushed the row to 397 px and slid the
  page sideways); today line short form "12 cleared today › · 🔥 14-day" / "Keep your 14-day
  streak" (`streakHTML`, `matchMedia`); footer "Updated Sun 5:12 PM ⌄", tap lists each feed
  (`updOpen`, `[data-upd]`); card footer row `flex-wrap: nowrap` on phones unless it holds the
  snooze menu or paste box; paywalled cards read "Later · Podcast · 🔒 Option 3 · Backup"
  ("Podcast this" button is now "Podcast").
- **"Done with X?" prompt** (`toastKind = 'done'`) hides on a tab switch; Undo toasts stay, so
  `u` still works.

**Test:** `.venv/bin/python -m pytest tests -q` (new: `tests/test_scraper_exits.py`, the
`reddit_oldest` / `ritholtz_checked` / news-publisher tests in `test_robustness.py`,
`test_feeds.py`, `test_freshness.py`). Then `/opt/homebrew/bin/python3 tests/e2e_site.py
http://127.0.0.1:PORT` against `.venv/bin/uvicorn server:app --port PORT`: the batch's checks
(Firebase/CDNs blocked, offline tick reload, 503 + stalled feed, Saved copy / Couldn't
refresh, Link typo + Undo, cached vs server read list, every one-line check at 390 px, fresh
dot + sheet, Next / Done for today / `n`, instant open) all must pass, plus a look at 390 px
and 1440 px for any wrapped text.
