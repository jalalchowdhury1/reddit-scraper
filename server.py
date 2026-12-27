import html
import re
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, FileResponse, Response
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from fastapi.templating import Jinja2Templates
import glob
import logging
import math
import time

# pandas' rules in plain Python (core/frames.py): pandas + numpy were ~85% of this
# function's size on Vercel (10 Oct 2026). The scrapers still use pandas.
from core import frames

BASE_DIR = Path(__file__).resolve().parent
# Warnings reach Vercel's runtime logs. A broken file used to vanish in a bare
# `except: pass`, leaving a tab silently empty with no trace anywhere.
log = logging.getLogger("daily-reader")

# Only subs the scrapers still track are shown. A dropped sub's old CSV stays in
# data/ and used to keep feeding the tabs (r/Fitness: March posts shown as "this
# month" until 26 Sep 2026). vercel.json bundles core/** for this import; if it
# ever fails, show everything rather than take the site down.
try:
    from core.reddit_common import SUBREDDITS as TRACKED_SUBS
    from core.reddit_common import SUB_CAPS, SUB_FLOORS
except Exception as e:  # pragma: no cover - only on a broken deploy
    log.warning("core.reddit_common not importable (%s); showing every data/r_* list", e)
    TRACKED_SUBS = None
    SUB_CAPS = {"coolguides": 2}   # same as core/reddit_common.py: the rules hold even if core fails
    SUB_FLOORS = {"coolguides": 1000}
# data/ comes from the newest commit on GitHub when running on Vercel (core/live_data.py,
# 10 Oct 2026): robots' data commits no longer redeploy the site (Vercel's 100 deploys/day
# account cap). Locally, in tests, or if GitHub fails: this checkout / the deployed copy.
try:
    from core import live_data
except Exception as e:  # pragma: no cover - only on a broken deploy
    log.warning("core.live_data not importable (%s); serving the deployed data/", e)
    live_data = None
_BUNDLE_DIR = BASE_DIR


def data_dir() -> Path:
    """The folder whose data/ to read. Tests that point BASE_DIR elsewhere always win."""
    if BASE_DIR != _BUNDLE_DIR or live_data is None:
        return BASE_DIR
    return live_data.root(BASE_DIR)


# Tests pin these; None = the file inside data_dir().
BROWSER_META = None   # data/reddit_browser.json (Mac browser job)
TOP_COMMENTS = None   # data/reddit_comments.json (core/top_comments.py, Mac browser job)
GITHUB_META = None    # data/reddit_github.json (GitHub's RSS backup, core/scrape_top.py)


def browser_meta() -> Path:
    return BROWSER_META or data_dir() / "data/reddit_browser.json"


def top_comments_file() -> Path:
    return TOP_COMMENTS or data_dir() / "data/reddit_comments.json"


def github_meta() -> Path:
    return GITHUB_META or data_dir() / "data/reddit_github.json"

app = FastAPI()
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

def clean_text(text) -> str:
    if frames.is_missing(text) or not text: return ""
    # Ritholtz blurbs end with an empty "( )" where the source link was.
    t = re.sub(r"\s*\(\s*\)", "", html.unescape(str(text)))
    # Scraped text nodes get joined with spaces: "eudaemonia , which means “ good spirit .”"
    t = re.sub(r"\s+([,.;:!?”)])", r"\1", t)
    t = re.sub(r"([“(])\s+", r"\1", t)
    return t.strip()

def format_score(score: int) -> str:
    """Format large scores with 'k' suffix (e.g., 82450 -> 82.4k)"""
    if score >= 1000:
        return f"{score / 1000:.1f}k"
    return str(score)

def domain_of(url: str) -> str:
    """'https://www.wsj.com/x' -> 'wsj.com' (used for favicons + source label)."""
    try:
        host = urlparse(str(url)).netloc.lower()
    except Exception:
        return ""
    for pre in ("www.", "m.", "amp."):
        if host.startswith(pre):
            host = host[len(pre):]
    return host

def short_text(text, limit: int = 500) -> str:
    """Trim to ~limit chars at a word boundary (the card can expand to show it all)."""
    t = clean_text(text)
    if len(t) <= limit:
        return t
    return t[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"

def title_key(title) -> str:
    """Same headline from two outlets -> same key ("PM's" == "PMs")."""
    return re.sub(r"[^a-z0-9]", "", clean_text(title).lower())[:70]

def newest_scrape(table, rows=None) -> str:
    """Latest scraped_at in a CSV (UTC on the GitHub runner), as ISO with Z.
    `rows` = the table's rows left after a filter (default: all of them)."""
    if "scraped_at" not in table.columns:
        return ""
    vals = [v for v in (frames.to_text(r["scraped_at"]) for r in (table.rows if rows is None else rows))
            if v[:2] == "20"]
    return (max(vals)[:19] + "Z") if vals else ""

def calculate_reading_time(text: str) -> int:
    """Calculate estimated reading time in minutes based on word count."""
    if not text:
        return 0
    word_count = len(text.strip().split())
    reading_time = max(1, round(word_count / 200))  # ~200 words per minute
    return reading_time

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")

# PWA files. vercel.json routes EVERYTHING to this app, so without these the
# manifest / service worker / icon all 404'd and "Add to Home Screen" was broken.
@app.get("/manifest.json")
def manifest():
    return FileResponse(BASE_DIR / "manifest.json", media_type="application/manifest+json")

@app.get("/sw.js")
def service_worker():
    return FileResponse(BASE_DIR / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

@app.get("/icon.png")
def icon():
    return FileResponse(BASE_DIR / "server_assets" / "icon.png", media_type="image/png",
                        headers={"Cache-Control": "public, max-age=604800"})

NEWS_DAYS = 7
GITHUB_TOP = 10   # the GitHub tab = GitHub's own top 10 of today's trending page


def github_id(repo: str) -> str:
    """'NVIDIA/Model-Optimizer' -> 'gh_nvidia_model-optimizer'. Read state is a
    Firestore doc per id and '/' would split the path; owners never contain '_',
    so the first '_' after 'gh_' is unambiguous."""
    return "gh_" + repo.strip().lower().replace("/", "_")


def github_item(row) -> dict:
    """One data/github_trending/repos.csv row -> a card. Numbers only when the
    page gave them (never invented)."""
    repo = str(row["repo"]).strip()
    lang = str(row.get("language", "")).strip()
    num = lambda k: frames.to_number(row.get(k, ""))
    stars, today, rank = num("stars"), num("stars_today"), int(row["rank"])
    return {
        "id": github_id(repo),
        "title": repo,
        "desc": short_text(row.get("description", "")),
        "url": f"https://github.com/{repo}",
        "meta": f"GITHUB • #{rank} • {lang}",
        "source": f"GitHub · {lang}" if lang else "GitHub",
        "domain": "github.com",
        "rank": rank,
        "stars": format_score(int(stars)) if not frames.is_missing(stars) and math.isfinite(stars) else "",
        "stars_today": f"{int(today):,}" if not frames.is_missing(today) and math.isfinite(today) else "",
        "language": lang,
    }


def is_tracked(sub: str) -> bool:
    return TRACKED_SUBS is None or sub.lower() in {t.lower() for t in TRACKED_SUBS}


def read_csv_safe(path):
    """A CSV as a frames.Table, or None (logged) when it is missing, empty or broken."""
    try:
        table = frames.read_csv(path)
    except Exception as e:
        log.warning("skipping %s: %s", path, e)
        return None
    return None if len(table) == 0 else table


def reddit_list_stamps(field: str = "lists", path: Path = None) -> dict:
    """{list folder: value} from data/reddit_browser.json, tracked subs only.
    The Mac mini's real-browser scrape writes, per list, when it last SAVED it
    ("lists"), when it last REACHED its real page, saved or not ("checked"), and
    which method read it ("via": page, json or rss)."""
    try:
        lists = json.loads((path or browser_meta()).read_text()).get(field, {})
    except Exception:
        return {}
    if not isinstance(lists, dict):
        return {}
    return {k: str(v) for k, v in lists.items()
            if isinstance(k, str) and k.startswith("r_") and is_tracked(k[2:].removesuffix("_yearly"))}


def load_reddit_frames() -> list:
    """One table per tracked data/r_<sub>[_yearly]/posts.csv, tagged with its
    sub, tab and rank (the post's place in that sub's own top list)."""
    dfs = []
    for f in sorted(glob.glob(str(data_dir() / "data/r_*/posts.csv"))):
        folder = Path(f).parent.name
        yearly = folder.endswith("_yearly")
        sub = folder[2:].removesuffix("_yearly")
        if not is_tracked(sub):
            continue
        df = read_csv_safe(f)
        if df is None or not {"id", "title"}.issubset(df.columns):
            continue
        for rank, row in enumerate(df.rows, 1):
            row['subreddit'] = sub
            row['time_filter'] = 'yearly' if yearly else 'monthly'
            row['rank'] = rank
        for col, kind in (('subreddit', 'O'), ('time_filter', 'O'), ('rank', 'i')):
            if col not in df.columns:
                df.columns.append(col)
            df.kinds[col] = kind
        dfs.append(df)
    return dfs


def shown_upvotes(row) -> str:
    """Reddit's own number, or "" (the card then shows the rank instead).
    `upvotes` column = real (Mac browser); else `score`, only if `score_real`
    (old JSON rows). Never the made-up tier number that orders the list."""
    up = frames.to_number(row.get('upvotes', ''))
    if not frames.is_missing(up) and math.isfinite(up):
        return format_score(int(up))
    return format_score(int(row['score'])) if row['score_real'] else ""


def real_upvotes(row):
    """Reddit's own upvote number as an int, or None (RSS rows, junk)."""
    up = frames.to_number(row.get('upvotes', ''))
    if not frames.is_missing(up) and math.isfinite(up):
        return int(up)
    return int(row['score']) if row.get('score_real') else None


def shown_comments(row) -> str:
    """Reddit's comment count ("1.2k"), or "" when the list came without one (RSS)."""
    c = frames.to_number(row.get('comments', ''))
    return format_score(int(c)) if not frames.is_missing(c) and math.isfinite(c) and c >= 0 else ""


def reddit_item(row):
    """One Reddit CSV row -> a card, or None when it has no id/title or it's
    r/AskHistorians on Monthly (that sub lives in Yearly; dropped here, before
    the 50 cap, so Monthly still gets 50 posts)."""
    pid = str(row['id']).strip()
    if not pid or not str(row['title']).strip():
        return None
    if row['time_filter'] == 'monthly' and row['subreddit'].lower() == 'askhistorians':
        return None
    link = str(row.get('permalink', ''))
    url = link if link.startswith('http') else f"https://www.reddit.com{link}"
    url = url.replace("https://www.reddit.comhttps://", "https://")  # double-prefix guard
    selftext = str(row.get('selftext', ''))
    return {
        "id": pid,
        "title": clean_text(row['title']),
        "desc": short_text(selftext),
        "url": url,
        "meta": f"r/{row['subreddit']} • {row['time_filter'].upper()}",
        "source": f"r/{row['subreddit']}",
        "domain": "reddit.com",
        "mins": calculate_reading_time(selftext) if selftext.strip() else 0,
        "rank": int(row['rank']) if str(row['rank']).isdigit() else 0,
        "when": "month" if row['time_filter'] == 'monthly' else "year",
        # Shown only when it came from Reddit, never an invented number.
        "upvotes": shown_upvotes(row),
        "comments": shown_comments(row),
    }


RESERVE = 50   # posts past each top 50 the page may refill from (quieted subs)


def load_top_comments(path: Path = None) -> dict:
    """{post id: {"body", "ups"}} from data/reddit_comments.json, or {} (missing/broken
    file = cards just show no comment). Only entries with a body."""
    try:
        posts = json.loads((path or top_comments_file()).read_text(encoding="utf-8")).get("posts", {})
    except Exception:
        return {}
    if not isinstance(posts, dict):
        return {}
    return {str(k): v for k, v in posts.items() if isinstance(v, dict) and isinstance(v.get("body"), str) and v["body"].strip()}


def add_top_comments(items: list, comments: dict):
    """Reddit cards get `top_comment` (plain text, <= ~400 chars); cards without one don't.
    The comment's upvotes are NOT served: they're a snapshot from the one time it was
    fetched (could be 100x stale), and a stale number is an invented number (§5 rule 8)."""
    for item in items:
        c = comments.get(str(item.get("id")))
        if c:
            item["top_comment"] = c["body"].strip()   # already plain text (raw_json=1): no unescape, or "&copy=2" in a link turns into "©=2"


def build_data():
    data = {"monthly": [], "yearly": [], "news": [], "ritholtz": [], "github": []}
    updated = {"news": "", "ritholtz": "", "reddit": "", "github": ""}
    github_pool = 0
    
    # Load Reddit
    try:
        dfs = load_reddit_frames()
        if dfs:
            combined = frames.concat(dfs)
            # score_real = "is `score` a number Reddit gave?" Only the old JSON path's
            # were. The RSS/HTML fallbacks and the Mac browser put a made-up tier
            # number there for ORDERING (the Mac's real number is in `upvotes`).
            # CSVs without the flag count as not real.
            for row in combined.rows:
                row['score_real'] = frames.to_text(row.get('score_real')).lower() in ('true', '1')
            rows = combined.fillna("").rows
            for row in rows:
                row['id'] = str(row['id'])
            rows = frames.drop_duplicates(rows, ["id", "time_filter"])
            for row in rows:
                score = frames.to_number(row['score'])
                row['score'] = int(score) if abs(score) < 1e12 else 0  # junk/inf/NaN -> 0
            # Order by `score` (the tier mix). The Mac browser's CSVs carry the real
            # number separately in `upvotes`; old JSON rows have it in `score`.
            rows = frames.sort_rows(rows, "score", ascending=False, stable=True)
        
            bad_rows = 0
            per_tab = {}   # (tab, sub) -> posts taken, for SUB_CAPS
            for row in rows:
                try:  # one odd row costs that row, not both tabs
                    item = reddit_item(row)
                except Exception as e:
                    bad_rows += 1
                    if bad_rows == 1:
                        log.warning("skipping bad Reddit row %r: %s", row.get('id'), e)
                    continue
                if item:
                    key = (row['time_filter'], str(row['subreddit']).lower())
                    cap, floor = SUB_CAPS.get(key[1]), SUB_FLOORS.get(key[1])
                    if floor is not None and (real_upvotes(row) or 0) < floor:
                        continue   # too small (or no real number) for a strict sub
                    if cap is not None and per_tab.get(key, 0) >= cap:
                        continue   # its best `cap` posts only (rows are in tier order)
                    per_tab[key] = per_tab.get(key, 0) + 1
                    data[row['time_filter']].append(item)
            if bad_rows:
                log.warning("skipped %d bad Reddit rows", bad_rows)
            try:  # a broken comments file costs only the comments
                tops = load_top_comments()
                add_top_comments(data["monthly"] + data["yearly"], tops)
            except Exception:
                log.exception("top comments failed")
    except Exception:
        log.exception("Reddit tabs failed to build")
        data["monthly"], data["yearly"] = [], []

    # Load Google News
    news_df = read_csv_safe(data_dir() / "data/googlenews/articles.csv")
    if news_df is not None:
        try:
            news_df.fillna("")
            if {"article_id", "title", "pub_date"}.issubset(news_df.columns):
                rows = frames.drop_duplicates(news_df.rows, ["article_id", "category"])
                updated["news"] = newest_scrape(news_df, rows)
                # Google News often lists one story from 2-3 outlets, days apart.
                # Keep the EARLIEST copy: its id never changes, so a story already
                # marked read can't come back as "new" when a later copy lands.
                # (Same-minute copies: whichever pandas' quicksort put first, see frames.)
                for row in rows:
                    row["_key"] = title_key(row["title"])
                rows = frames.drop_duplicates(frames.sort_rows(rows, "pub_date"), ["_key"])
                # News = every story from the last NEWS_DAYS days, no count cap, so
                # the tab's number is the real volume (it was a flat 50 until 26 Sep 2026).
                cutoff = datetime.now(timezone.utc) - timedelta(days=NEWS_DAYS)
                when = frames.to_datetime([row["pub_date"] for row in rows])
                rows = [row for row, w in zip(rows, when) if w is not None and w >= cutoff]
                rows = frames.sort_rows(rows, "pub_date", ascending=False)
                for row in rows:
                    pid = f"gn_{row['article_id']}"
                    publisher = str(row.get('author', 'NEWS')).upper()
                    description = str(row.get('description', ''))
                    read_time = calculate_reading_time(description)
                    # `url` is a news.google.com redirect: name the outlet by its own site
                    # (source_url, saved since 25 Oct 2026), never by Google's.
                    author, site = str(row.get('author', '')), str(row.get('source_url', ''))
                    if author.startswith(("http://", "https://")):   # Google sometimes names it by URL
                        site = site or author
                        author = domain_of(author)
                    domain = domain_of(site) or domain_of(row.get('url', ''))
                    if domain == "news.google.com":
                        domain = ""
                    
                    data["news"].append({
                        "id": pid, 
                        "title": clean_text(row['title']),
                        "desc": clean_text(description[:300]),
                        "url": str(row.get('url', '')).replace("http://", "https://"),
                        "meta": f"{publisher} • {row.get('category', '').upper()} • {str(row.get('pub_date', ''))[:10]} • ⏱️ {read_time} min",
                        "source": author or domain,
                        "category": str(row.get('category', '')),
                        "domain": domain,
                        "date": str(row.get('pub_date', ''))[:10],
                        "ts": str(row.get('pub_date', '')),
                        "mins": read_time,
                    })
        except Exception:
            log.exception("News tab failed to build")
            data["news"] = []

    # Load Ritholtz
    rith_df = read_csv_safe(data_dir() / "data/ritholtz/articles.csv")
    if rith_df is not None:
        try:
            rith_df.fillna("")
            if {"article_id", "title", "url"}.issubset(rith_df.columns):
                updated["ritholtz"] = newest_scrape(rith_df)
                for row in frames.drop_duplicates(rith_df.rows, ["article_id"]):
                    pid = f"rth_{row['article_id']}"
                    post_date = str(row.get('pub_date', ''))[:10]
                    label = "WEEKEND READS" if "weekend-reads" in str(row.get('source_post', '')) else "AM READS"
                    description = str(row.get('description', ''))
                    read_time = calculate_reading_time(description)
                    
                    data["ritholtz"].append({
                        "id": pid, 
                        "title": clean_text(row['title']), 
                        "desc": clean_text(description[:300]),
                        "url": row['url'], 
                        "meta": f"{label} • {post_date} • ⏱️ {read_time} min",
                        "source": str(row.get('author', '')) or domain_of(row['url']),
                        "domain": domain_of(row['url']),
                        # date = the day Ritholtz PUBLISHED the list (US/Eastern). The
                        # frontend shows only today's list; older ones stay hidden.
                        "date": post_date,
                        "pub_ts": str(row.get('pub_date', '')),  # full publish time, for /api/freshness (not "ts": the card would show "3h ago")
                        "kind": label,
                        "mins": read_time,
                    })
        except Exception:
            log.exception("AM Reads (Ritholtz) failed to build")
            data["ritholtz"] = []

    # Load Read Trung (SatPost)
    trung_df = read_csv_safe(data_dir() / "data/trung/articles.csv")
    if trung_df is not None:
        try:
            trung_df.fillna("")
            if {"article_id", "title", "url", "pub_date"}.issubset(trung_df.columns):
                rows = frames.drop_duplicates(trung_df.rows, ["article_id"])
                # The RSS feed holds ~20 back issues (January onward). Only the last
                # week's issue belongs next to today's AM Reads.
                cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
                for row in [r for r in rows if frames.to_text(r["pub_date"])[:10] >= cutoff]:
                    pid = f"trg_{row['article_id']}"
                    description = str(row.get('description', ''))
                    read_time = calculate_reading_time(description)
                    
                    data["ritholtz"].append({
                        "id": pid, 
                        "title": clean_text(row['title']), 
                        "desc": clean_text(description[:300]),
                        "url": row['url'], 
                        "meta": f"SATPOST • {str(row.get('pub_date', ''))[:10]} • ⏱️ {read_time} min",
                        "source": "SatPost",
                        "domain": domain_of(row['url']),
                        "date": str(row.get('pub_date', ''))[:10],
                        "pub_ts": str(row.get('pub_date', '')),
                        "kind": "SATPOST",
                        "mins": read_time,
                    })
        except Exception:
            log.exception("SatPost failed to build")
            data["ritholtz"] = [i for i in data["ritholtz"] if i.get("kind") != "SATPOST"]

    # Load GitHub Trending (core/scrape_github_trending.py): today's page, in
    # GitHub's own order. The tab shows the top GITHUB_TOP.
    gh_df = read_csv_safe(data_dir() / "data/github_trending/repos.csv")
    if gh_df is not None:
        try:
            gh_df.fillna("")
            if {"repo", "rank"}.issubset(gh_df.columns):
                updated["github"] = newest_scrape(gh_df)
                rows = [r for r in gh_df.rows if frames.to_text(r["repo"]).count("/") == 1]
                for row in rows:
                    row["rank"] = frames.to_number(row["rank"])
                rows = [r for r in rows if not frames.is_missing(r["rank"])]
                rows = frames.drop_duplicates(frames.sort_rows(rows, "rank", stable=True), ["repo"])
                github_pool = len(rows)
                for row in rows:
                    try:  # one odd row costs that row
                        data["github"].append(github_item(row))
                    except Exception as e:
                        log.warning("skipping bad GitHub row %r: %s", row.get("repo"), e)
                data["github"] = data["github"][:GITHUB_TOP]
        except Exception:
            log.exception("GitHub Trending failed to build")
            data["github"] = []

    # Chronological sort for the merged AM Reads tab
    def extract_date_from_meta(item):
        match = re.search(r'\d{4}-\d{2}-\d{2}', item.get('meta', ''))
        return match.group(0) if match else "1970-01-01"
        
    if "ritholtz" in data and data["ritholtz"]:
        data["ritholtz"].sort(key=extract_date_from_meta, reverse=True)

    yearly_pool = list(data["yearly"])  # before the cap, so Yearly can backfill
    monthly_pool = len(data["monthly"])
    # The next RESERVE posts after each top 50: when the page quiets a sub, it
    # refills the 50 from here (in the same tier-mix order) instead of shrinking.
    monthly_reserve = data["monthly"][50:50 + RESERVE]
    for k in ("monthly", "ritholtz"):   # News is capped by date instead (NEWS_DAYS)
        data[k] = data[k][:50]

    # One of each across tabs: a post already in Monthly's list isn't repeated
    # in Yearly (Yearly backfills from further down instead).
    monthly_ids = {i["id"] for i in data["monthly"]}
    yearly_all = [i for i in yearly_pool if i["id"] not in monthly_ids]
    data["yearly"] = yearly_all[:50]
    data["monthly_reserve"] = monthly_reserve
    data["yearly_reserve"] = yearly_all[50:50 + RESERVE]
    # How many posts the top 50 were picked from (the site says "top 50 of 582").
    data["totals"] = {"monthly": monthly_pool, "yearly": len(yearly_all), "news_days": NEWS_DAYS,
                      "github": github_pool}
    # The page keeps unread posts that drop out of the top 50 (index.html
    # trackKept). This list lets it forget posts from a sub that was removed.
    data["reddit_subs"] = sorted(TRACKED_SUBS) if TRACKED_SUBS else []

    stamps = reddit_list_stamps()
    updated["reddit"] = max(stamps.values()) if stamps else ""  # last Mac-browser save
    # The STALEST list the two tabs show (Mac or GitHub save), for the page's stale notice:
    # a Mac run that saved 3 lists and stopped keeps `reddit` fresh while 23 lists age.
    github = reddit_list_stamps("lists", github_meta())
    served = [frames.parse_stamp(st) for st in served_list_stamps(data["monthly"], "", stamps, github)
              + served_list_stamps(data["yearly"], "_yearly", stamps, github)]
    served = [w for w in served if w is not None]
    updated["reddit_oldest"] = min(served).strftime("%Y-%m-%dT%H:%M:%SZ") if served else ""
    # When the AM Reads checker last read ritholtz.com (source.json, what am-reads-check grades):
    # the AM Reads empty state can say the check is alive even on a day with no new post.
    checked = frames.parse_stamp(str(am_reads_source_meta().get("checked_at") or ""))
    updated["ritholtz_checked"] = checked.strftime("%Y-%m-%dT%H:%M:%SZ") if checked else ""
    data["updated"] = updated  # when each feed last landed (UTC ISO)
    return data


# Vercel Active CPU (24 Oct 2026): build_data() parses every CSV (~90 ms CPU) and /api/data,
# /api/status and /api/freshness each need it. On Vercel a data folder never changes once
# written (live_data names it by commit), so a warm instance reuses the answer for the same
# folder for DATA_CACHE_S (news' 7-day window moves by minutes at most). Tests and local runs
# (live data off, or BASE_DIR pointed elsewhere) always rebuild.
DATA_CACHE_S = 300
_data_cache = {"key": None, "at": 0.0, "data": None}


@app.get("/api/data")
def get_data():
    if live_data is None or not live_data.enabled() or BASE_DIR != _BUNDLE_DIR:
        return build_data()
    key = (data_dir(), BROWSER_META, TOP_COMMENTS, GITHUB_META)
    c = _data_cache
    if c["key"] != key or time.time() - c["at"] >= DATA_CACHE_S:
        c.update(key=key, at=time.time(), data=build_data())
    return c["data"]


@app.get("/api/status")
def status():
    """Health page for fleet-health and humans: when each Reddit list was last
    saved by the Mac mini (oldest first), and when each feed last landed."""
    saved, checked = reddit_list_stamps("lists"), reddit_list_stamps("checked")
    via = reddit_list_stamps("via")  # page, json or rss: which of the Mac's methods saved it
    # GitHub's RSS backup refilled a list after the Mac last saved it: that's what's live.
    for k, stamp in reddit_list_stamps("lists", github_meta()).items():
        if stamp > saved.get(k, ""):
            via[k] = "github rss"
    # checked = the Mac reached the list's real page (saved or, if too short, not);
    # fleet-health grades the oldest `checked`, so a quiet sub doesn't page.
    lists = sorted(({"list": k, "saved": saved.get(k, ""), "checked": checked.get(k, ""),
                     "via": via.get(k, "")}
                    for k in saved.keys() | checked.keys()),
                   key=lambda r: r["checked"] or r["saved"])
    # Lists the Mac has never saved (GitHub's RSS backup is all they get). Named
    # here because a row without a stamp is invisible to an oldest-stamp check.
    expected = [f"r_{s}{y}" for s in (TRACKED_SUBS or []) for y in ("", "_yearly")]
    d = get_data()
    return {
        "reddit_lists": lists,
        "reddit_oldest": min(saved.values()) if saved else "",
        "reddit_missing": [k for k in expected if k not in saved],
        "tracked_subs": len(TRACKED_SUBS) if TRACKED_SUBS else None,
        "updated": d["updated"],
        "counts": {k: len(d[k]) for k in ("monthly", "yearly", "news", "ritholtz", "github")},
        # where data/ came from: GitHub's newest commit (live) or the deployed copy
        "data_source": live_data.status() if live_data else {"live": False, "serving": "bundle"},
    }


# ---------- /api/freshness: what the SCREEN serves, contract v1 (2 Oct 2026) ----------
# fleet-health judges it (probe "freshness"). Built from get_data(), the exact answer
# the page renders, never from a writer's own "I ran" stamp. Ages in hours only.
REDDIT_MAX_AGE_H = 52   # Mac every 12 h; no backup since RSS ended (17 Nov 2026): a dead Mac goes red here
NEWS_MAX_AGE_H = 38     # 03:00 UTC + 09:00 retry; worst seen 32.5 h (25-26 Sep), + GHA lag
GITHUB_MAX_AGE_H = 18   # every 6 h + morning kicks; worst seen 8.9 h
# AM Reads (3 Oct 2026): graded against the SOURCE, not Ritholtz's calendar. The producer
# (core/scrape_ritholtz.py) writes data/ritholtz/source.json on every run: the newest
# post it saw on ritholtz.com (`source_newest_ts`) and when (`checked_at`). A day he
# doesn't post leaves source newest == served = green; the old Mon-Sat 06:30 cap
# called that red.
AM_READS_GRACE_H = 4      # post ~06:30 ET -> runs 07:00 / 08:30 / 10:00 ET (+ push/deploy)
AM_READS_CHECK_MAX_H = 26  # runs 07:00/08:30/10:00/11:30 ET + 23:00 ET nightly; worst gap 11.5 h
SOURCE_META = "data/ritholtz/source.json"


def _age_h(stamp, now):
    """Hours since an ISO stamp (naive = UTC, like the GitHub runners write), or None."""
    when = frames.parse_stamp(str(stamp or ""))
    if when is None:
        return None
    return round((now - when).total_seconds() / 3600, 1)


def am_reads_source_meta() -> dict:
    """data/ritholtz/source.json as the producer wrote it ({} if missing/broken)."""
    try:
        with open(data_dir() / SOURCE_META) as f:
            meta = json.load(f)
        return meta if isinstance(meta, dict) else {}
    except Exception:
        log.warning("AM Reads source meta unreadable: %s", SOURCE_META)
        return {}


def served_list_stamps(items, suffix, saved, github) -> list:
    """Each list the tab is showing, its newest save: by the Mac (data/reddit_browser.json
    lists) or GitHub's RSS backup (reddit_github.json), both shipped in the same commit as
    the CSV. `checked` is NOT used: the Mac writes it even when it kept the old file."""
    stamps = []
    for sub in {i["source"][2:] for i in items if str(i.get("source", "")).startswith("r/")}:
        key = f"r_{sub}{suffix}"
        stamp = max(saved.get(key, ""), github.get(key, ""))
        if stamp:
            stamps.append(stamp)
    return stamps


def served_reddit_age(items, suffix, saved, github, now):
    """Age of the OLDEST list the tab is showing (served_list_stamps)."""
    ages = [_age_h(stamp, now) for stamp in served_list_stamps(items, suffix, saved, github)]
    ages = [a for a in ages if a is not None]
    return max(ages) if ages else None


def freshness_items(now: datetime = None) -> list:
    now = now or datetime.now(timezone.utc)
    d = get_data()
    saved, github = reddit_list_stamps("lists"), reddit_list_stamps("lists", github_meta())
    rith = [i for i in d["ritholtz"] if i.get("kind") != "SATPOST"]
    satpost = [i for i in d["ritholtz"] if i.get("kind") == "SATPOST"]
    src = am_reads_source_meta()

    def newest(items):
        ages = [a for a in (_age_h(i.get("pub_ts"), now) for i in items) if a is not None]
        return min(ages) if ages else None
    return [
        {"name": "reddit-monthly", "inputAgeH": None,
         "servedAgeH": served_reddit_age(d["monthly"], "", saved, github, now),
         "graceH": 0, "maxAgeH": REDDIT_MAX_AGE_H},
        {"name": "reddit-yearly", "inputAgeH": None,
         "servedAgeH": served_reddit_age(d["yearly"], "_yearly", saved, github, now),
         "graceH": 0, "maxAgeH": REDDIT_MAX_AGE_H},
        {"name": "news", "inputAgeH": None, "servedAgeH": _age_h(d["updated"]["news"], now),
         "graceH": 0, "maxAgeH": NEWS_MAX_AGE_H},
        # input = newest post ON ritholtz.com (as the producer last saw it); served = newest
        # post the page shows. No cap on the post age: a skipped day is not stale.
        {"name": "am-reads", "inputAgeH": _age_h(src.get("source_newest_ts"), now),
         "servedAgeH": newest(rith), "graceH": AM_READS_GRACE_H},
        # The producer itself: age of its last successful source check, capped, so a
        # dead producer (no runs = no new input seen) still goes red.
        {"name": "am-reads-check", "inputAgeH": None,
         "servedAgeH": _age_h(src.get("checked_at"), now), "graceH": 0,
         "maxAgeH": AM_READS_CHECK_MAX_H},
        # SatPost issues are irregular (none 26 Jun -> 19 Oct 2026) and only the last 7 days
        # are served, so any cap would go red a week after every issue: shown, not graded.
        # A dead SatPost scraper fails its workflow run instead (SATPOST FAILED, exit 1).
        {"name": "satpost", "inputAgeH": None, "servedAgeH": newest(satpost), "graceH": 0},
        {"name": "github-trending", "inputAgeH": None, "servedAgeH": _age_h(d["updated"]["github"], now),
         "graceH": 0, "maxAgeH": GITHUB_MAX_AGE_H},
    ]


@app.get("/api/freshness")
def freshness():
    try:
        body, code = {"app": "reddit-scraper", "v": 1, "items": freshness_items()}, 200
    except Exception as e:
        log.exception("freshness failed")
        body, code = {"error": type(e).__name__}, 500
    return Response(json.dumps(body), status_code=code, media_type="application/json",
                    headers={"Cache-Control": "no-store"})
