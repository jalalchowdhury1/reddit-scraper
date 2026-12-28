"""End-to-end checks of the real page in a headless browser (~80 s).

usage: python3 tests/e2e_site.py [base_url]     (default http://localhost:8791)
  local: .venv/bin/uvicorn server:app --port 8791, then run this
  live:  python3 tests/e2e_site.py https://reddit-scraper-lyart.vercel.app

Needs Playwright (the Mac's /opt/homebrew/bin/python3 has it; the .venv does not).
Every run is a fresh throwaway headless browser: it never touches a real Chrome
profile, and marks read/unread only in that throwaway browser's storage.
Not collected by pytest (the name doesn't start with test_). Exit 1 = a check failed.
"""
import sys, asyncio, json, os
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8791"
results = []

def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

PHONE = dict(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)

async def robustness(b):
    """The app always opens, and says so when what it shows isn't fresh (25 Oct 2026)."""
    # Firebase's scripts (gstatic) blocked: the feed still renders; ticks say they may not save.
    ctx = await b.new_context(service_workers="block", **PHONE)
    await ctx.route("**/firebasejs/**", lambda r: r.abort())
    pg = await ctx.new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    await pg.goto(BASE)
    try: await pg.wait_for_selector("#feed .item", timeout=20000)
    except Exception: pass
    check("Firebase blocked: the feed and tab bar still render",
          await pg.locator("#feed .item").count() > 0 and "Monthly" in await pg.inner_text("#tabbar"))
    try: await pg.wait_for_function("document.getElementById('sync-state').textContent.includes('offline')", timeout=10000)
    except Exception: pass
    check("Firebase blocked: the footer says ticks may not save", "offline" in await pg.inner_text("#sync-state"))
    check("Firebase blocked: the footer's sync key line stays on one line", await pg.evaluate(ONE_LINE, "footer > span:first-child"),
          await pg.inner_text("footer > span:first-child"))
    before = await pg.inner_text("#progress-label")
    if await pg.locator("#feed .item [data-act=read]").count(): await pg.locator("#feed .item [data-act=read]").first.click()
    await pg.wait_for_timeout(300)
    check("Firebase blocked: a tick still works on the page", await pg.inner_text("#progress-label") != before, before)
    await pg.evaluate("toast(\"Sync isn't working. Read ticks may not save.\")")
    h = await pg.evaluate("document.getElementById('toast-msg').getBoundingClientRect().height")
    check("Toasts stay on one line at phone width", h < 26, str(h))
    check("Firebase blocked: no JS errors", not errs, "; ".join(errs)[:200])
    await ctx.close()

    # A tick made offline survives a reload while still offline (Firestore keeps it on the device).
    ctx = await b.new_context(**PHONE)
    pg = await ctx.new_page()
    await pg.goto(BASE)
    await pg.wait_for_function("allData && readLoaded && navigator.serviceWorker.controller", timeout=30000)
    await ctx.set_offline(True)
    pid = await pg.evaluate("visibleItems.find((i) => !isRead(i)).id")
    await pg.click(f"#feed .item[data-id='{pid}'] [data-act=read]"); await pg.wait_for_timeout(500)
    await pg.reload()
    try: await pg.wait_for_function("allData && readLoaded", timeout=20000)
    except Exception: pass
    check("Offline tick survives an offline reload", await pg.evaluate(f"cloudReadPosts.has({json.dumps(str(pid))})"), str(pid))
    await ctx.set_offline(False)
    # The CDN files (icons, Firebase) come from the service worker's own cache, so a cold
    # start with the CDNs down (or no HTTP cache, as iOS drops it) still has icons + sync.
    await ctx.route(lambda u: "cdn.jsdelivr.net" in u or "gstatic.com/firebasejs" in u, lambda r: r.abort())
    await pg.reload()
    try: await pg.wait_for_function("allData && readLoaded", timeout=20000)
    except Exception: pass
    await pg.wait_for_timeout(500)
    check("CDNs down: sync still loads (Firebase saved by the service worker)", await pg.evaluate("readLoaded"))
    w = await pg.evaluate("Math.min(...[...document.querySelectorAll('.tools .icon-btn i')].map((i) => i.getBoundingClientRect().width))")
    check("CDNs down: header icons still show (saved by the service worker)", w > 0, str(w))
    await ctx.unroute_all()
    # The site answers 5xx (a Vercel pause is 503 DEPLOYMENT_PAUSED): the saved page and feed.
    await ctx.route("**/*", lambda r: r.fulfill(status=503, body="The deployment is currently paused. DEPLOYMENT_PAUSED")
                    if r.request.url.split("?")[0] in (BASE + "/", BASE + "/api/data") else r.continue_())
    await pg.reload()
    try: await pg.wait_for_selector("#feed .item", timeout=15000)
    except Exception: pass
    check("Site paused (503): the saved feed still shows", await pg.locator("#feed .item").count() > 0)
    await ctx.unroute_all()
    # Weak signal: /api/data stalls. The saved copy shows within ~8 s, not a 20 s spinner.
    async def stall(r):
        await asyncio.sleep(25)
        try: await r.abort()
        except Exception: pass
    await ctx.route("**/api/data", stall)
    t0 = asyncio.get_event_loop().time()
    await pg.reload()
    try: await pg.wait_for_selector("#feed .item", timeout=14000)
    except Exception: pass
    took = asyncio.get_event_loop().time() - t0
    check("Stalled /api/data: the saved feed shows within 14 s", await pg.locator("#feed .item").count() > 0, f"{took:.1f} s")
    await ctx.unroute_all(behavior="ignoreErrors")
    await ctx.close()

    # A saved copy (or a failed refresh) says so on the page, on one line, with Try again.
    ctx = await b.new_context(service_workers="block", **PHONE)
    async def offline_copy(r):
        res = await r.fetch()
        await r.fulfill(response=res, headers={**res.headers, "x-offline-copy": "1"})
    await ctx.route("**/api/data", offline_copy)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
    note = "#feed .data-note"
    txt = await pg.inner_text(note) if await pg.locator(note).count() else ""
    check("Saved copy: the feed says so ('Saved copy · <day time>')", txt.startswith("Saved copy"), txt)
    h = await pg.evaluate(f"document.querySelector('{note} span') && document.querySelector('{note} span').getBoundingClientRect().height")
    check("Saved copy: the notice is one line", bool(h) and h < 26, str(h))
    # Mid-list the in-feed notice is off screen, so the sticky progress row says it too.
    lbl = await pg.inner_text("#progress-label")
    check("Saved copy: the sticky progress row starts 'Saved copy · ', on one line", lbl.startswith("Saved copy · ") and await pg.evaluate(ONE_LINE, "#progress-label"), lbl)
    await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(300)
    if not await pg.evaluate("allData.ritholtz.some((i) => amIsCurrent(i) && i.kind !== 'SATPOST')"):
        st = await pg.inner_text("#feed")
        check("Saved copy: AM Reads doesn't blame Ritholtz", "aren't out yet" not in st and "Can't check" in st, st[:80])
    await pg.click('[data-tab="monthly"]:visible')
    await ctx.unroute_all(behavior="ignoreErrors")
    await ctx.route("**/api/data", lambda r: r.fulfill(status=500, body="boom"))
    await pg.evaluate("lastLoad = 0; refreshIfStale(false)")
    try: await pg.wait_for_function(f"(document.querySelector('{note}') || {{}}).textContent?.includes(\"Couldn't refresh\")", timeout=10000)
    except Exception: pass
    txt = await pg.inner_text(note) if await pg.locator(note).count() else ""
    check("Failed refresh: the old list stays and says 'Couldn't refresh'", "Couldn't refresh" in txt and await pg.locator("#feed .item").count() > 0, txt)
    lbl = await pg.inner_text("#progress-label")
    check("Failed refresh: the sticky progress row starts 'Couldn't refresh · ', on one line", lbl.startswith("Couldn't refresh · ") and await pg.evaluate(ONE_LINE, "#progress-label"), lbl)
    await ctx.unroute_all(behavior="ignoreErrors")
    if await pg.locator(note).count(): await pg.click(note + " [data-act=reload]")
    try: await pg.wait_for_function(f"!document.querySelector('{note}')", timeout=10000)
    except Exception: pass
    check("Try again with the site back: the notice goes", bool(txt) and await pg.locator(note).count() == 0
          and "refresh" not in await pg.inner_text("#progress-label"), await pg.inner_text("#progress-label"))
    await ctx.close()

    # A 200 that isn't a feed is an error, not "Nothing here today"; so is a tab whose file broke.
    ctx = await b.new_context(service_workers="block", **PHONE)
    await ctx.route("**/api/data", lambda r: r.fulfill(status=200, content_type="application/json", body='{"error": "build failed"}'))
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_timeout(1500)
    st = await pg.inner_text("#feed")
    check("200 with an error body: 'Couldn't load the feed', not 'Nothing here'", "Couldn't load the feed" in st, st[:60])
    await ctx.unroute_all(behavior="ignoreErrors")
    async def no_news(r):
        res = await r.fetch(); d = await res.json()
        d["news"] = []; d["updated"]["news"] = ""
        await r.fulfill(response=res, body=json.dumps(d))
    await ctx.route("**/api/data", no_news)
    await pg.reload(); await pg.wait_for_selector("#feed .item", timeout=20000)
    await pg.click('[data-tab="news"]:visible'); await pg.wait_for_timeout(300)
    st = await pg.inner_text("#feed")
    check("A tab whose file broke says so, with Try again", "couldn't be loaded" in st and await pg.locator("#feed [data-act=reload]").count() == 1, st[:60])
    await ctx.close()

    # Storage blocked (private window): a new key each load, so say this browser can't keep it.
    ctx = await b.new_context(service_workers="block", **PHONE)
    await ctx.add_init_script("Object.defineProperty(window, 'localStorage', { get() { throw new Error('blocked'); } })")
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
    st = await pg.inner_text("#sync-state")
    check("Storage blocked: the footer says the key can't be saved", "can't save" in st, st)
    check("Storage blocked: the footer's sync key line stays on one line", await pg.evaluate(ONE_LINE, "footer > span:first-child"),
          await pg.inner_text("footer > span:first-child"))
    await ctx.close()

    # Link another device: a typo is refused; a real switch can be undone.
    ctx = await b.new_context(service_workers="block", **PHONE)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
    old = await pg.inner_text("#sync-key")
    answer = ["ab12"]
    pg.on("dialog", lambda d: asyncio.ensure_future(d.accept(answer[0])))
    await pg.click("#btn-link"); await pg.wait_for_timeout(500)
    check("Link: a typo is refused, key unchanged", "6 letters" in await pg.inner_text("#toast-msg") and await pg.inner_text("#sync-key") == old,
          await pg.inner_text("#toast-msg"))
    answer[0] = "zz9e2q"
    async with pg.expect_navigation(): await pg.click("#btn-link")
    await pg.wait_for_selector("#feed .item", timeout=20000); await pg.wait_for_timeout(300)
    msg = await pg.inner_text("#toast-msg")
    check("Link: the switch says where it came from, with Undo", await pg.inner_text("#sync-key") == "ZZ9E2Q" and f"Switched from {old}" in msg, msg)
    if await pg.is_visible("#toast-undo"):
        async with pg.expect_navigation(): await pg.click("#toast-undo")
        await pg.wait_for_selector("#feed .item", timeout=20000)
    check("Link: Undo goes back to the old key", await pg.inner_text("#sync-key") == old)
    await ctx.close()
    # Sync failing right after a switch must not wipe the switch's Undo (the footer says offline).
    ctx = await b.new_context(service_workers="block", **PHONE)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
    pg.on("dialog", lambda d: asyncio.ensure_future(d.accept("qq77zz")))
    await ctx.route("**/firebasejs/**", lambda r: r.abort())
    async with pg.expect_navigation(): await pg.click("#btn-link")
    try: await pg.wait_for_function("syncBroken", timeout=15000)
    except Exception: pass
    await pg.wait_for_timeout(300)
    msg = await pg.inner_text("#toast-msg")
    check("Link + sync fails: 'Switched from' and its Undo stay", "Switched from" in msg and await pg.is_visible("#toast-undo")
          and await pg.evaluate("syncBroken"), msg)
    await ctx.close()

    # Quiet subs are scored from the server's read list, never Firestore's on-device copy
    # (persistence): that copy misses ticks made on other devices since the last visit.
    ctx = await b.new_context(service_workers="block", **PHONE)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_function("allData && readLoaded", timeout=30000); await pg.wait_for_timeout(1500)
    await pg.evaluate("localStorage.setItem('dr_quiet', JSON.stringify({ day: '2020-01-01', levels: {}, stats: {}, base: 0, off: {} }))")
    await ctx.route(lambda u: "firestore.googleapis.com" in u, lambda r: r.abort())
    await pg.reload()
    try: await pg.wait_for_function("allData && readLoaded", timeout=20000)
    except Exception: pass
    await pg.wait_for_timeout(1500)
    st = await pg.evaluate("[readLoaded, quiet.day]")
    check("Cached read list: ticks show, quiet subs wait for the server's list", st == [True, "2020-01-01"], str(st))
    await ctx.unroute_all(behavior="ignoreErrors")
    await pg.reload()
    try: await pg.wait_for_function("quiet.day === etDate()", timeout=20000)
    except Exception: pass
    check("Server read list: quiet subs scored", await pg.evaluate("quiet.day === etDate()"), await pg.evaluate("quiet.day"))
    await ctx.close()

ONE_LINE = "(s) => { const e = document.querySelector(s); if (!e) return false; return e.getBoundingClientRect().height <= 1.6 * parseFloat(getComputedStyle(e).fontSize) + 1; }"

async def one_line(b):
    """Phone 390: the long-text states stay on one line, no sideways scroll (25 Oct 2026)."""
    ctx = await b.new_context(service_workers="block", **PHONE)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000); await pg.wait_for_timeout(800)
    no_sideways = "document.scrollingElement.scrollWidth <= 390 && innerWidth === 390"
    # Kept + quieted: the longest progress label.
    await pg.evaluate("document.getElementById('progress-label').textContent = '48 of 53 left · top 50 of 479 + 3 kept · 8 quieted'")
    check("One line: kept + quieted label, no sideways scroll, Mark all read on screen",
          await pg.evaluate(no_sideways) and await pg.evaluate("document.getElementById('btn-markall').getBoundingClientRect().right <= 390")
          and await pg.evaluate(ONE_LINE, "#progress-label"),
          str(await pg.evaluate("[document.scrollingElement.scrollWidth, innerWidth]")))
    # 12 cleared today + a 14-day streak; then no ticks today (the "keep your streak" form).
    for n in (12, 0):
        txt = await pg.evaluate(f"""(() => {{ readByDay = {{}}; let d = etDate();
            for (let k = 0; k < {15 if n == 0 else 14}; k++) {{ readByDay[d] = k ? 3 : {n}; d = prevDay(d); }}
            render(); return document.getElementById('streak').innerText; }})()""")
        check(f"One line: today line with {n} cleared + 14-day streak", await pg.evaluate(ONE_LINE, "#streak") and "14-day" in txt, txt)
    # Footer stamps: one short line; a tap lists each feed, a stamp opens its tab.
    check("One line: footer 'Updated' stamp", await pg.evaluate(ONE_LINE, "#updated") and "Updated " in await pg.inner_text("#updated"),
          await pg.inner_text("#updated"))
    await pg.click("#updated [data-upd=open]")
    rows = await pg.locator("#updated [data-upd]:visible").all_inner_texts()
    tall = await pg.evaluate("[...document.querySelectorAll('#updated [data-upd]')].filter((e) => e.offsetHeight && e.getBoundingClientRect().height > 1.6 * parseFloat(getComputedStyle(e).fontSize) + 1).length")
    check("Footer: tap lists every feed's stamp, each on one line", len(rows) == 4 and not tall and any(r.startswith("News ") for r in rows), str(rows))
    await pg.click("#updated [data-upd=news]"); await pg.wait_for_timeout(300)
    check("Footer: a stamp opens its tab", await pg.evaluate("currentTab") == "news")
    await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(300)
    # The longest Done prompt: one line, and a tab switch puts it away (Undo toasts stay).
    await pg.evaluate("""(() => { const i = allData.monthly[0]; i.title = 'The Half-Life of Extraordinary Wealth and Why It Ends';
        pendingOpened = [String(i.id)]; awayAt = Date.now() - 15000; backOnPage(); })()""")
    check("One line: the 'Done with …?' prompt", await pg.evaluate(ONE_LINE, "#toast-msg") and await pg.evaluate("document.getElementById('toast-undo').getBoundingClientRect().height <= 40")
          and await pg.evaluate("document.getElementById('toast').getBoundingClientRect().width <= 358"), await pg.inner_text("#toast-msg"))
    await pg.click('[data-tab="news"]:visible'); await pg.wait_for_timeout(300)
    check("Done prompt goes away on a tab switch", not await pg.evaluate("document.getElementById('toast').classList.contains('show')"))
    await pg.click("#btn-markall"); await pg.wait_for_timeout(300)
    await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(300)
    check("Mark all read's Undo toast survives a tab switch", await pg.evaluate("document.getElementById('toast').classList.contains('show')")
          and "read" in await pg.inner_text("#toast-msg"), await pg.inner_text("#toast-msg"))
    await pg.click("#toast-undo"); await pg.wait_for_timeout(500)
    await pg.click('[data-tab="news"]:visible'); await pg.wait_for_timeout(300)
    check("Undo after a tab switch brings the tab back", "All " not in await pg.inner_text("#progress-label"), await pg.inner_text("#progress-label"))
    # Paywalled AM Reads cards: Later · Podcast · Option 3 · Backup on one row.
    for size in ("m", "l"):
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(300)
        foot = await pg.evaluate(f"""(() => {{ document.documentElement.dataset.size = '{size}';
            const urls = ['https://www.nytimes.com/2026/10/04/magazine/gambling.html', 'https://www.wired.com/story/x/', 'https://www.newyorker.com/x'];
            (allData.ritholtz || []).slice(0, 3).forEach((i, k) => {{ i.url = urls[k]; }}); amShowOlder = true; render();
            const f = [...document.querySelectorAll('#feed .item .foot')];
            return {{ n: f.filter((e) => e.querySelector('.wall')).length, tall: f.filter((e) => e.offsetHeight > 30 || e.scrollWidth > e.clientWidth).length,
                     text: (f.find((e) => e.querySelector('.wall')) || {{ innerText: '' }}).innerText.replace(/\\s+/g, ' ') }}; }})()""")
        check(f"One line: paywalled AM Reads card footers (text size {size})", foot["n"] > 0 and foot["tall"] == 0 and await pg.evaluate(no_sideways), str(foot))
    await ctx.close()

# For fixed-height pills, where ONE_LINE can't tell: all text sits on one line (line tops within 8 px).
TEXT_ONE_LINE = """(s) => { const e = document.querySelector(s); if (!e) return false; const t = [], w = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) { if (!w.currentNode.textContent.trim()) continue; const r = document.createRange(); r.selectNodeContents(w.currentNode);
        [...r.getClientRects()].filter((x) => x.width).forEach((x) => t.push(x.top)); }
    return t.length > 0 && Math.max(...t) - Math.min(...t) < 8; }"""

async def patch_api(ctx, fn, delay_ms=0):
    """Serve /api/data with fn(data) applied (and an optional delay)."""
    async def h(route):
        r = await route.fetch(); d = await r.json(); fn(d)
        if delay_ms: await asyncio.sleep(delay_ms / 1000)
        await route.fulfill(response=r, json=d)
    await ctx.route("**/api/data", h)

async def qol(b):
    """The daily QoL picks (25 Oct 2026). Firebase is blocked here (none of it needs the cloud):
    every e2e context signs in anonymously, and too many sign-ins get the test IP blocked."""
    _nc = b.new_context
    async def new_context(**kw):
        ctx = await _nc(**kw); await ctx.route("**/firebasejs/**", lambda r: r.abort()); return ctx
    # News cards: the real publisher, never "· news.google.com" or its favicon (even if the server sends it).
    def news_patch(d):
        d["news"][0]["source"] = "https://businessinbangladesh.com.bd/"
        for i in d["news"]: i["domain"] = "news.google.com"
    for vp in (PHONE, dict(viewport={"width": 1440, "height": 900})):
        ctx = await new_context(service_workers="block", **vp)
        await patch_api(ctx, news_patch)
        pg = await ctx.new_page()
        await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
        await pg.click('[data-tab="news"]:visible'); await pg.wait_for_timeout(400)
        names = await pg.locator("#feed .item .src .name").all_inner_texts()
        icons = await pg.locator("#feed .item .src img[src*='news.google.com']").count()
        tall = await pg.evaluate("[...document.querySelectorAll('#feed .item .src')].filter((e) => e.offsetHeight > 1.6 * parseFloat(getComputedStyle(e).fontSize) + 1).length")
        w = vp["viewport"]["width"]
        check(f"News ({w}): source lines show the publisher, no news.google.com, no raw URL, no Google icon",
              names and not any("news.google.com" in n or n.startswith("http") for n in names) and not icons and not tall
              and names[0] == "businessinbangladesh.com.bd", str(names[:3]))
        before = await pg.inner_text("#progress-label")
        async with ctx.expect_page() as pop: await pg.locator("#feed .item .item-title").first.click()
        await (await pop.value).close(); await pg.wait_for_timeout(400)
        check(f"News ({w}): opening a card still leaves it unread", await pg.inner_text("#progress-label") == before)
        await ctx.close()

    # Reddit's 48 h notice goes by the OLDEST list the tab serves (updated.reddit_oldest), not the newest save.
    now = datetime.now(timezone.utc)
    iso = lambda h: (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for name, upd, want in (("one list 60 h old, newest fresh", {"reddit": iso(2), "reddit_oldest": iso(60)}, "Some Reddit lists"),
                            ("no reddit_oldest (old server), newest fresh", {"reddit": iso(2)}, None),
                            ("every list 60 h old", {"reddit": iso(60), "reddit_oldest": iso(61)}, "The Mac mini last refreshed Reddit")):
        ctx = await new_context(service_workers="block", **PHONE)
        await patch_api(ctx, lambda d, u=upd: (d["updated"].pop("reddit_oldest", None), d["updated"].update(u)))
        pg = await ctx.new_page()
        await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
        notes = await pg.locator("#feed .notice:not(.data-note)").all_inner_texts()
        check(f"Reddit notice: {name}", (not notes) if want is None else any(want in n for n in notes), str(notes)[:160])
        await ctx.close()

    # 'New N' chip on Monthly: only the posts first seen today; Mark all read stays inside it.
    for vp in (PHONE, dict(viewport={"width": 1440, "height": 900})):
        w = vp["viewport"]["width"]
        ctx = await new_context(service_workers="block", **vp)
        pg = await ctx.new_page()
        await pg.goto(BASE); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000)
        new3 = await pg.evaluate("""(() => { const m = {}, y = prevDay(etDate()), ids = allData.monthly.map((i) => String(i.id));
            Object.keys(store.get('dr_first_seen', {})).forEach((id) => { m[id] = y; });
            [ids[4], ids[9], ids[20]].forEach((id) => { m[id] = etDate(); }); store.set('dr_first_seen', m);
            if (!db) return [ids[4], ids[9], ids[20]];   // Firebase blocked here: nothing shared to match
            flushShare();   // first-seen days are shared (27 Dec 2026): the shared copy says the same
            return col('sync_state').doc('seen').set({ f: m }).then(() => [ids[4], ids[9], ids[20]]); })()""")
        await pg.reload(); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000); await pg.wait_for_timeout(500)
        chip = pg.locator("#feed .sub-chips [data-sub='__new']")
        txt = (await chip.inner_text()).replace("\n", " ") if await chip.count() else ""
        check(f"New chip ({w}): 'New 3' on one line", txt == "New 3" and await pg.evaluate(TEXT_ONE_LINE, "#feed .sub-chips [data-sub='__new']"), txt)
        order_all = [i for i in await pg.evaluate("[...document.querySelectorAll('#feed .item')].map((e) => e.dataset.id)") if i in new3]
        before = await pg.evaluate("itemsFor('monthly').filter((i) => !isRead(i)).length")
        if await chip.count(): await chip.click(); await pg.wait_for_timeout(300)
        cards = await pg.evaluate("[...document.querySelectorAll('#feed .item')].map((e) => [e.dataset.id, e.querySelector('.meta').innerText.includes('New')])")
        label = await pg.inner_text("#progress-label")
        check(f"New chip ({w}): shows exactly the 3 New posts, same order, label says New only",
              [c[0] for c in cards] == order_all and len(cards) == 3 and all(c[1] for c in cards) and "· New only" in label, f"{cards} | {label}")
        await pg.click("#btn-markall"); await pg.wait_for_timeout(300)
        after = await pg.evaluate("itemsFor('monthly').filter((i) => !isRead(i)).length")
        check(f"New chip ({w}): Mark all read marks only those 3", before - after == 3, f"{before} -> {after}")
        await pg.click("#toast-undo"); await pg.wait_for_timeout(300)
        check(f"New chip ({w}): Undo brings them back", await pg.evaluate("itemsFor('monthly').filter((i) => !isRead(i)).length") == before)
        await pg.click("#feed .sub-chips [data-sub='__new']"); await pg.wait_for_timeout(300)
        check(f"New chip ({w}): tap again = All", await pg.locator("#feed .item").count() >= 50)
        await ctx.close()

    # 'All caught up' offers 'Next: <tab> · N left'; n jumps there on the Mac; all clear = 'Done for today'.
    ctx = await new_context(service_workers="block", **PHONE)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000)
    await pg.click('[data-tab="github"]:visible'); await pg.wait_for_timeout(300)
    await pg.click("#btn-markall"); await pg.wait_for_timeout(300)
    nb = pg.locator("#feed .state [data-act=nexttab]")
    txt = await nb.inner_text() if await nb.count() else ""
    want = await pg.evaluate("(() => { const t = nextTab(); return t && [t.key, `Next: ${t.label} · ${itemsFor(t.key).filter((i) => !isRead(i)).length} left`]; })()")
    h = await pg.evaluate("(document.querySelector('#feed .state [data-act=nexttab]') || {}).offsetHeight || 0")
    check("Caught up (390): 'Next: <tab> · N left' button, one line, 44 px or less",
          bool(want) and txt.strip() == want[1] and 0 < h <= 44 and await pg.evaluate(TEXT_ONE_LINE, "#feed .state [data-act=nexttab]"), f"{txt!r} vs {want} h={h}")
    if await nb.count():
        n_before = await pg.evaluate(f"itemsFor('{want[0]}').filter((i) => !isRead(i)).length")
        await nb.click(); await pg.wait_for_timeout(300)
        check("Caught up: Next opens that tab, nothing marked read", await pg.evaluate("currentTab") == want[0]
              and await pg.evaluate(f"itemsFor('{want[0]}').filter((i) => !isRead(i)).length") == n_before)
    await pg.evaluate("(() => { TABS.forEach((t) => itemsFor(t.key).forEach((i) => cloudReadPosts.add(String(i.id)))); for (let k = 0, d = etDate(); k < 4; k++, d = prevDay(d)) readByDay[d] = 2; render(); })()")
    h2 = await pg.inner_text("#feed .state h2") if await pg.locator("#feed .state h2").count() else ""
    check("Everything read: 'Done for today · 4-day streak', on one line", h2 == "Done for today · 4-day streak"
          and await pg.evaluate("document.querySelector('#feed .state h2').scrollWidth <= document.querySelector('#feed .state h2').clientWidth")
          and await pg.evaluate(ONE_LINE, "#feed .state h2") and await pg.locator("#feed .state [data-act=nexttab]").count() == 0, h2)
    await ctx.close()
    ctx = await new_context(service_workers="block", viewport={"width": 1440, "height": 900})
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000)
    await pg.click('[data-tab="github"]:visible'); await pg.wait_for_timeout(300)
    want = await pg.evaluate("(nextTab() || {}).key")
    await pg.keyboard.press("n"); await pg.wait_for_timeout(300)
    check("n (1440): jumps to the next tab with unread", want is not None and await pg.evaluate("currentTab") == want, str(want))
    check("Footer Keys line lists n", "n next tab" in (await pg.inner_text("#footer")).replace("\n", " "))
    await ctx.close()

    # Freshness dot at the start of the progress row; a tap lists every source's stamp.
    def fresh_patch(d):
        d["updated"].update({"reddit": iso(2), "reddit_oldest": iso(30), "news": iso(3), "github": iso(1), "ritholtz_checked": iso(1.5)})
    ctx = await new_context(service_workers="block", **PHONE)
    await patch_api(ctx, fresh_patch)
    pg = await ctx.new_page()
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000); await pg.wait_for_timeout(300)
    row = await pg.evaluate("""(() => { const r = document.getElementById('progress'), d = document.getElementById('btn-fresh'), h = r.offsetHeight;
        d.style.display = 'none'; const h0 = r.offsetHeight; d.style.display = ''; return [h, h0, d.offsetWidth > 0, d.dataset.grade, document.getElementById('progress-label').innerText]; })()""")
    check("Fresh dot (390): visible, row height unchanged, amber for a 30 h old list, no text on the phone",
          row[2] and row[0] == row[1] and row[3] == "amber" and "updated" not in row[4], str(row))
    await pg.click("#btn-fresh"); await pg.wait_for_timeout(200)
    rows = await pg.locator("#fresh-sheet [data-fresh]:visible").all_inner_texts()
    tall = await pg.evaluate("[...document.querySelectorAll('#fresh-sheet [data-fresh]')].filter((e) => e.offsetHeight > 44).length")
    one = [await pg.evaluate(TEXT_ONE_LINE, f"#fresh-sheet [data-fresh]:nth-child({k + 1})") for k in range(len(rows))]
    bar_ok = await pg.evaluate("""[...document.querySelectorAll('#tabbar [data-tab]')].every((b) => { const r = b.getBoundingClientRect();
        return b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); })""")
    check("Fresh sheet: 4 one-line rows (Reddit, News, AM Reads checked, GitHub), tab bar uncovered",
          [r.split(" · ")[0] for r in rows] == ["Reddit", "News", "AM Reads", "GitHub"] and "checked" in rows[2] and "yesterday" in rows[0]
          and not tall and all(one) and bar_ok, str(rows))
    await pg.click("#fresh-sheet [data-fresh=news]"); await pg.wait_for_timeout(300)
    check("Fresh sheet: a row opens its tab and the sheet closes", await pg.evaluate("currentTab") == "news" and not await pg.locator("#fresh-sheet").is_visible())
    await pg.click("#btn-fresh"); await pg.mouse.click(200, 500); await pg.wait_for_timeout(200)
    check("Fresh sheet: a tap outside closes it", not await pg.locator("#fresh-sheet").is_visible())
    await ctx.close()
    # Desktop: '… · updated Xh ago'; Esc closes. Old server (no new fields): AM Reads has a plain dot, nothing breaks.
    ctx = await new_context(service_workers="block", viewport={"width": 1440, "height": 900})
    pg = await ctx.new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    # The list is dated today: on a day Ritholtz skips, the real one is old and the dot's row is hidden (23 Dec 2026).
    today = datetime.now(ZoneInfo("America/New_York")).date()
    await patch_api(ctx, lambda d: ([d["updated"].pop(k, None) for k in ("reddit_oldest", "ritholtz_checked")],
                                    [i.update(date=str(today), kind="AM READS") for i in d["ritholtz"]]))
    await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
    label = await pg.inner_text("#progress-label")
    check("Fresh dot (1440): the row reads '… · updated …'", " · updated " in label and await pg.evaluate(ONE_LINE, "#progress-label"), label)
    await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(200)
    grade = await pg.evaluate("document.getElementById('btn-fresh').dataset.grade")
    await pg.click("#btn-fresh"); await pg.wait_for_timeout(200)
    shown = await pg.locator("#fresh-sheet").is_visible()
    await pg.keyboard.press("Escape"); await pg.wait_for_timeout(200)
    check("No new fields: AM Reads dot is plain, sheet opens, Esc closes it, no errors",
          grade == "" and shown and not await pg.locator("#fresh-sheet").is_visible() and not errs, f"{grade!r} {shown} {errs}")
    await ctx.close()
    # Yesterday's list = today's is just late; older = he is on a break, and the page says since when.
    for days, want in ((1, "Today's AM Reads aren't out yet"), (6, "No AM Reads since ")):
        ctx = await new_context(service_workers="block", **PHONE)
        pg = await ctx.new_page()
        await patch_api(ctx, lambda d, n=days: [i.update(date=str(today - timedelta(days=n)), kind="AM READS") for i in d["ritholtz"]])
        await pg.goto(BASE); await pg.wait_for_selector("#feed .item", timeout=20000)
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(300)
        h2 = await pg.inner_text("#feed .state h2")
        check(f"AM Reads empty state: newest list {days} day(s) old", h2.startswith(want) and await pg.evaluate(ONE_LINE, "#feed .state h2"), h2)
        await ctx.close()
    # AM Reads before today's list: 'Last checked ritholtz.com …', amber when the check is 26 h+ old.
    for h_ago, amber in ((2, False), (30, True)):
        ctx = await new_context(service_workers="block", **PHONE)
        await patch_api(ctx, lambda d, h=h_ago: ([i.update(date="2026-10-01", kind="AM READS") for i in d["ritholtz"]], d["updated"].update(ritholtz_checked=iso(h))))
        pg = await ctx.new_page()
        await pg.goto(BASE); await pg.wait_for_selector("#feed .item, #feed .state", timeout=20000)
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(300)
        el = pg.locator("#feed .state .checked")
        txt = await el.inner_text() if await el.count() else ""
        check(f"AM Reads empty state: 'Last checked ritholtz.com' ({h_ago} h ago{', amber' if amber else ''})",
              txt.startswith("Last checked ritholtz.com ") and await pg.evaluate(ONE_LINE, "#feed .state .checked")
              and ("amber" in (await el.get_attribute("class") or "")) == amber, txt)
        await ctx.close()

    # Instant open: the last good copy paints at once ('Updating…'), read ticks from the cached read list;
    # the fresh list swaps in and only then scrolls. A failed refresh keeps the copy with "Couldn't refresh".
    shots = os.environ.get("QOL_SHOTS")
    for vp, fail in ((PHONE, False), (dict(viewport={"width": 1440, "height": 900}), False), (PHONE, True)):
        w = vp["viewport"]["width"]; tag = f"{w}{' failed refresh' if fail else ''}"
        ctx = await new_context(service_workers="block", **vp)
        pg = await ctx.new_page()
        await pg.goto(BASE); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000)
        seed = await pg.evaluate("""(() => { const x = String(allData.monthly[0].id), y = String(allData.monthly[7].id);
            setRead([x], true); cacheRead();
            const m = store.get('dr_first_seen', {}); delete m[y]; store.set('dr_first_seen', m); window.scrollTo(0, 1200);
            return [x, y, document.getElementById('progress-label').innerText, !!(store.get('dr_last', {}).data || {}).monthly]; })()""")
        check(f"Instant open ({tag}): a fresh load saves the last good copy", seed[3])
        async def slow(route):   # (no fail=fail default: Playwright passes the request as a 2nd arg)
            await asyncio.sleep(3)
            if fail: await route.abort()
            else: await route.fulfill(response=await route.fetch())
        await ctx.route("**/api/data", slow)
        await pg.reload(wait_until="domcontentloaded"); await pg.wait_for_timeout(400)
        early = await pg.evaluate(f"""(() => ({{ items: document.querySelectorAll('#feed .item').length, skel: document.querySelectorAll('.skeleton').length,
            label: document.getElementById('progress-label').innerText, xShown: !!document.querySelector('#feed .item[data-id="{seed[0]}"]'),
            yStamped: '{seed[1]}' in store.get('dr_first_seen', {{}}), y: window.scrollY }}))()""")
        if shots: await pg.screenshot(path=f"{shots}/instant-{w}{'-fail' if fail else ''}-early.png")
        check(f"Instant open ({tag}): cards within 400 ms, no skeleton, read item hidden, same count, 'Updating…' on one line, not scrolled anywhere else",
              early["items"] > 0 and not early["skel"] and not early["xShown"] and early["label"] == "Updating… · " + seed[2]
              and await pg.evaluate(ONE_LINE, "#progress-label") and 0 <= early["y"] <= 1300, f"{early} vs {seed[2]!r}")   # Chrome's own reload restore can stop short while the page grows, or sit 24-75 px past while fonts load (measured 23 Dec 2026); the final spot is checked to 2 px below
        check(f"Instant open ({tag}): the old copy stamps nothing (no New / kept / quiet tracking)", not early["yStamped"])
        await pg.wait_for_function("!document.getElementById('progress-label').innerText.startsWith('Updating')", timeout=8000)
        await pg.wait_for_timeout(300)
        late = await pg.evaluate(f"""(() => ({{ y: window.scrollY, note: (document.querySelector('#feed .data-note') || {{}}).innerText || '',
            yStamped: '{seed[1]}' in store.get('dr_first_seen', {{}}) }}))()""")
        if shots: await pg.screenshot(path=f"{shots}/instant-{w}{'-fail' if fail else ''}-late.png")
        if fail:
            check("Instant open (failed refresh): the copy stays, says \"Couldn't refresh\", no 'Updating…'", "Couldn't refresh" in late["note"], str(late))
        else:
            check(f"Instant open ({tag}): fresh list in, 'Updating…' gone, scrolled to the saved spot, New tracking runs",
                  abs(late["y"] - 1200) <= 2 and late["yStamped"], str(late))
        await ctx.close()

async def read_less(b):
    """Read less on every open (27 Dec 2026): with a cached read list (dr_read_cache, `synced`), a cold open listens only
    to ticks from 10 min before that, checks the server's count (REST aggregation), and does ONE full read when it differs.
    Docs delivered are COUNTED in the page (every read_posts docChange and get), not estimated. Real Firestore, ZZE2E key."""
    import random, string
    key = "ZZE2E" + "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    errs = []
    COUNT = """;(() => { const n = window.__reads = { docs: 0, aggs: 0 }, mine = (s) => s.docChanges().filter((c) => c.doc.ref.path.includes('/read_posts/')).length;
        const Q = firebase.firestore.Query.prototype, D = firebase.firestore.DocumentReference.prototype;
        const on = Q.onSnapshot; Q.onSnapshot = function (...a) { const i = a.findIndex((x) => typeof x === 'function'), f = a[i]; a[i] = (s) => { n.docs += mine(s); return f(s); }; return on.apply(this, a); };
        const get = Q.get; Q.get = function (...a) { return get.apply(this, a).then((s) => { n.docs += mine(s); return s; }); };
        const dget = D.get; D.get = function (...a) { return dget.apply(this, a).then((s) => { if (s.ref.path.includes('/read_posts/')) n.docs += 1; return s; }); };
        const f = window.fetch; window.fetch = function (u, ...a) { if (String(u).includes(':runAggregationQuery')) n.aggs += 1; return f.call(this, u, ...a); }; })();"""
    async def device(cache=None, key_=None, no_count=False, **vp):
        ctx = await b.new_context(service_workers="block", **(vp or PHONE))
        async def patch(route):
            r = await route.fetch(); await route.fulfill(response=r, body=(await r.text()) + COUNT)
        await ctx.route("**/firebase-firestore-compat.js", patch)
        if no_count: await ctx.route("**/*:runAggregationQuery", lambda r: r.abort())
        seed = f"localStorage.setItem('dailyReaderSyncKey', '{key_ or key}');"
        if cache: seed += f"if(!sessionStorage.rc){{localStorage.setItem('dr_read_cache', {json.dumps(json.dumps(cache))});sessionStorage.rc=1}}"
        await ctx.add_init_script(seed)
        pg = await ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto(BASE, wait_until="load")
        await pg.wait_for_function("allData && readServer && shareReady", timeout=60000)
        await pg.wait_for_timeout(2500)
        return ctx, pg
    state = lambda pg: pg.evaluate("[cloudReadPosts.size, JSON.stringify(readByDay), streakHTML(), [...cloudSkip].sort().join()]")
    counted = lambda pg: pg.evaluate("[__reads.docs, __reads.aggs]")
    cs, S = await device()
    # ~300 ticks over the last 19 days (every 90 min), each with its day; every 10th a skip.
    await S.evaluate("""(() => { const b = db.batch();
        for (let k = 0; k < 300; k++) { const at = new Date(Date.now() - (k + 1) * 90 * 60e3);
            b.set(col('read_posts').doc('zzr' + k), { readAt: at.toISOString(), day: myDate(at), ...(k % 10 ? {} : { skip: true }) }); }
        return b.commit(); })()""")
    await S.wait_for_timeout(2000)
    ref = await state(S)
    # 1. No copy on this device (as before): the whole list.
    c1, P1 = await device()
    full, st1 = await counted(P1), await state(P1)
    cache = await P1.evaluate("store.get('dr_read_cache')")
    check(f"Read less: no copy = the whole list as before ({full[0]} docs delivered, {full[1]} count calls)", full[0] >= 300 and full[1] == 0 and st1 == ref, f"{full} {st1[0]}")
    await c1.close()
    # 2. With the copy: only the new window + one count; same ticks, streak, cleared today, skips.
    c2, P2 = await device(cache)
    delta, st2 = await counted(P2), await state(P2)
    check(f"Read less: with the copy, a cold open gets {delta[0]} docs + {delta[1]} count call (was {full[0]}), same ticks, days, streak and skips",
          delta[0] <= 5 and delta[1] == 1 and st2 == ref, f"{delta} {st2[0]}")
    # 3. A tick on another device reaches it live; an Undo of that tick too.
    await S.evaluate("setRead(['zzlive'], true)"); await P2.wait_for_timeout(4000)
    live_in = await P2.evaluate("cloudReadPosts.has('zzlive') && readDay('zzlive') === myDate()")
    await S.evaluate("setRead(['zzlive'], false)"); await P2.wait_for_timeout(4000)
    check("Read less: a tick on another device arrives live, and its Undo too", live_in and not await P2.evaluate("cloudReadPosts.has('zzlive')"))
    cache = await P2.evaluate("store.get('dr_read_cache')")
    await c2.close()
    # 4. Undo of an OLD tick on another device (outside the window): the count differs -> one full read, then it is unread.
    await S.evaluate("setRead(['zzr150'], false)"); await S.wait_for_timeout(2000)
    ref = await state(S)
    c3, P3 = await device(cache)
    redo, st3 = await counted(P3), await state(P3)
    check(f"Read less: an Undo of an old tick elsewhere shows at the next open (count differed: one full read, {redo[0]} docs)",
          st3 == ref and not await P3.evaluate("cloudReadPosts.has('zzr150')") and redo[1] == 1 and redo[0] >= 299, f"{redo} {st3[0]} vs {ref[0]}")
    cache = await P3.evaluate("store.get('dr_read_cache')")
    await c3.close()
    c4, P4 = await device(cache)
    again = await counted(P4)
    check(f"Read less: after that full read the copy is current again ({again[0]} docs next open)", again[0] <= 5 and await state(P4) == ref, str(again))
    # A page left open: the stale refresh runs the same count check, so an old Undo elsewhere reaches it without a reload.
    await S.evaluate("setRead(['zzr151'], false)"); await S.wait_for_timeout(2000)
    ref = await state(S)
    had = await P4.evaluate("cloudReadPosts.has('zzr151')")
    await P4.evaluate("recountRead()"); await P4.wait_for_timeout(5000)
    check("Read less: a page left open drops an old tick undone elsewhere at its next stale refresh",
          had and await state(P4) == ref and await P4.evaluate("!cloudReadPosts.has('zzr151') && String(refreshIfStale).includes('recountRead()')"), f"{had}")
    await c4.close()
    # 5. The count call fails, or the copy is for another key: the whole list, as before.
    c5, P5 = await device(cache, no_count=True)
    nc = await counted(P5)
    check(f"Read less: count fails -> the whole list ({nc[0]} docs), nothing lost", nc[0] >= 298 and await state(P5) == ref, str(nc))
    await c5.close()
    c6, P6 = await device({**cache, "key": "ZZE2EOTH"})
    check("Read less: a copy for another key is not used", (await counted(P6))[0] >= 298 and await state(P6) == ref)
    await c6.close()
    check("Read less: no page errors", not errs, "; ".join(errs[:3]))
    await cs.close()

async def devices(b):
    """Footer sync line (27 Dec 2026): "Synced 5:00 PM · N devices"; each browser checks in to sync_state/devices
    (id -> {n, at}) at most once an hour, 30 days unseen = dropped; tap = one line per device. Real Firestore."""
    import random, string, re
    key = "ZZE2E" + "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    errs = []
    IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
    MAC_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    async def device(seed="", **kw):
        ctx = await b.new_context(service_workers="block", **kw)
        await ctx.add_init_script(f"localStorage.setItem('dailyReaderSyncKey', '{key}');" + seed)
        pg = await ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
        return ctx, pg
    async def load(pg):
        await pg.goto(BASE, wait_until="load")
        await pg.wait_for_function("allData && readServer && shareReady", timeout=30000)
        await pg.wait_for_timeout(3000)
    cloud = lambda pg: pg.evaluate("col('sync_state').doc('devices').get({ source: 'server' }).then((d) => (d.data() || {}).d || {})")
    line = lambda pg: pg.inner_text("#btn-synced")
    ca, A = await device(user_agent=IPHONE_UA, **PHONE)
    await load(A)
    await A.evaluate("col('sync_state').doc('devices').set({ d: { zzold: { n: 'Old laptop', at: Date.now() - 31 * 864e5 } } }, { merge: true })")
    cm, M = await device(user_agent=MAC_UA, viewport={"width": 1440, "height": 900}, screen={"width": 4096, "height": 1152})
    await load(M); await A.wait_for_timeout(2000)
    c = await cloud(M)
    labels = sorted(d["n"] for d in c.values())
    check("Devices: each browser checks in with a label from the browser; 31 days unseen is dropped",
          labels == ["Mac 4096×1152", "iPhone"] and "zzold" not in c, str(c))
    for pg, w in ((A, 390), (M, 1440)):
        t = (await line(pg)).strip()
        check(f"Devices ({w}): footer says 'Synced <time> · 2 devices' on one line",
              re.fullmatch(r"Synced \d{1,2}:\d\d [AP]M · 2 devices", t) is not None and await pg.evaluate(TEXT_ONE_LINE, "#btn-synced"), t)
        await pg.click("#btn-synced"); await pg.wait_for_timeout(200)
        rows = await pg.evaluate("[...document.querySelectorAll('#synced .dev')].map((e) => e.innerText)")
        me = "iPhone" if w == 390 else "Mac 4096×1152"
        check(f"Devices ({w}): tap lists one line per device (label · last check-in · this one), each one line",
              len(rows) == 2 and any(r.startswith(me) and r.endswith("· this one") for r in rows)
              and sum("this one" in r for r in rows) == 1
              and await pg.evaluate("[...document.querySelectorAll('#synced .dev')].every((e) => e.getClientRects().length === 1)")
              and await pg.evaluate("document.scrollingElement.scrollWidth <= innerWidth"), str(rows))
        await pg.evaluate("document.getElementById('footer').scrollIntoView()")
        if os.environ.get("SHOTS"): await pg.screenshot(path=f"{os.environ['SHOTS']}/devices-{w}.png")
        lines = await pg.evaluate("""[...document.querySelectorAll('#footer > span')].filter((e) => e.offsetParent).map((e) => {
            const r = document.createRange(); r.selectNodeContents(e);
            return [...e.querySelectorAll('button, .dev, strong')].every((x) => x.getClientRects().length <= 1) ? '' : e.innerText; }).filter(Boolean)""")
        check(f"Devices ({w}): every footer line stays one line with the list open", lines == [], str(lines))
    at = (await cloud(A)).get(await A.evaluate("deviceId"))["at"]
    await load(A)
    check("Devices: a reload within the hour does not check in again", (await cloud(A)).get(await A.evaluate("deviceId"))["at"] == at)
    cs, S = await device("Object.defineProperty(navigator, 'standalone', { get: () => true });", user_agent=IPHONE_UA, **PHONE)
    await S.goto(BASE, wait_until="load")
    check("Devices: the home-screen app says 'iPhone app icon'", await S.evaluate("deviceLabel()") == "iPhone app icon")
    # Offline: the line keeps the last server time and "(offline)" still shows.
    await A.context.route(lambda u: "firestore.googleapis.com" in u, lambda r: r.abort())
    await A.evaluate("syncFailed('test')"); await A.wait_for_timeout(300)
    check("Devices: offline keeps '(offline)' and the last synced time", "(offline)" in await A.inner_text("#footer") and (await line(A)).startswith("Synced"))
    check("Devices: no page errors", not errs, "; ".join(errs[:3]))
    for c in (ca, cm, cs): await c.close()

async def opened_shared(b):
    """Opened follows him (27 Dec 2026): sync_state/opened (id -> ms, the newer wins, gone after 21 days); the
    "Done with X?" prompt shows once on another device for the newest open elsewhere in the last 12 h, if unread.
    Real Firestore, one throwaway ZZE2E key."""
    import random, string
    key = "ZZE2E" + "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    errs = []
    async def device(seed="", **vp):
        ctx = await b.new_context(service_workers="block", **(vp or PHONE))
        await ctx.add_init_script(f"localStorage.setItem('dailyReaderSyncKey', '{key}');" + seed)
        pg = await ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
        return ctx, pg
    async def load(pg):
        await pg.goto(BASE, wait_until="load")
        await pg.wait_for_function("allData && readServer && shareReady", timeout=30000)
        await pg.wait_for_timeout(1500)
    prompt = lambda pg: pg.evaluate("document.getElementById('toast').classList.contains('show') && toastKind === 'done' ? document.getElementById('toast-msg').innerText : ''")
    cloud = lambda pg: pg.evaluate("col('sync_state').doc('opened').get({ source: 'server' }).then((d) => (d.data() || {}).o || {})")
    ca, A = await device(); await load(A)
    ids = await A.evaluate("allData.monthly.slice(0, 6).map((i) => String(i.id))")
    X, Y, Z, W, U, V = ids
    old, stale = "Date.now() - 22 * 864e5", "Date.now() - 13 * 36e5"
    await A.evaluate(f"col('sync_state').doc('opened').set({{ o: {{ [{json.dumps(W)}]: {old}, [{json.dumps(U)}]: {stale} }} }}, {{ merge: true }})")
    await A.wait_for_timeout(1500)
    await A.evaluate(f"noteOpened(findItem({json.dumps(X)}))"); await A.wait_for_timeout(3000)
    c = await cloud(A); ax = await A.evaluate(f"opened[{json.dumps(X)}]")
    check("Opened: an open goes to the shared copy (id -> ms); one past 21 days is dropped from it", c.get(X) == ax and W not in c, str(c))
    # B: a new phone. X shows Opened, the prompt asks about X (newest in 12 h), not U (13 h ago, still tagged).
    cb, B = await device(); await load(B)
    title = await B.evaluate(f"findItem({json.dumps(X)}).title")
    msg = await prompt(B)
    tags = await B.evaluate(f"[{json.dumps(X)}, {json.dumps(U)}].map((id) => {{ const e = document.querySelector(`#feed .item[data-id='${{id}}'] .tag`); return !!e && e.innerText.includes('Opened'); }})")
    check("Opened: another device shows the Opened tag (X, and U opened 13 h ago)", tags == [True, True], str(tags))
    check("Opened: another device asks 'Done with X?' once, for the newest open in the last 12 h", msg.startswith("Done with") and title[:20] in msg, msg)
    if os.environ.get("SHOTS"): await B.screenshot(path=f"{os.environ['SHOTS']}/opened-prompt-390.png")
    check("Opened: the prompt stays one line", await B.evaluate(TEXT_ONE_LINE, "#toast"))
    await B.click("#toast-undo"); await B.wait_for_timeout(500)
    check("Opened: its Mark read marks X read", await B.evaluate(f"cloudReadPosts.has({json.dumps(X)})"))
    await load(B)
    check("Opened: a reload does not ask again", await prompt(B) == "")
    # Live: A opens Y while B is open -> B asks about Y. Then A opens X again (newer) but X is read: no prompt.
    await A.evaluate(f"noteOpened(findItem({json.dumps(Y)}))"); await A.wait_for_timeout(5000)
    msg = await prompt(B)
    y_title = await B.evaluate(f"findItem({json.dumps(Y)}).title")
    check("Opened: an open on another device reaches an open page and asks once", y_title[:20] in msg and await B.evaluate(f"opened[{json.dumps(Y)}]") == await A.evaluate(f"opened[{json.dumps(Y)}]"), msg)
    await B.evaluate("hideToast()")
    await A.wait_for_timeout(1500)   # A sees X read
    await A.evaluate(f"noteOpened(findItem({json.dumps(X)}))"); await A.wait_for_timeout(5000)
    check("Opened: a newer open of a post already read asks nothing", await prompt(B) == "" and await B.evaluate(f"opened[{json.dumps(X)}]") == await A.evaluate(f"opened[{json.dumps(X)}]"))
    # The newer open wins: C has an older local open of Z and of X; it takes X's newer time and never sends its older one.
    ax = await A.evaluate(f"opened[{json.dumps(X)}]")
    cc, C = await device(f"if(!sessionStorage.o){{localStorage.setItem('dr_opened', JSON.stringify({{ [{json.dumps(X)}]: Date.now() - 3 * 864e5, [{json.dumps(Z)}]: Date.now() - 2 * 864e5, [{json.dumps(W)}]: {old} }}));sessionStorage.o=1}}",
                       viewport={"width": 1440, "height": 900})
    await load(C); await C.wait_for_timeout(2000)
    c = await cloud(C); cx = await C.evaluate(f"[opened[{json.dumps(X)}], {json.dumps(W)} in opened]")
    check("Opened: the newer open wins both ways (C takes X's newer time, sends its own Z), past 21 days never goes back up",
          c.get(X) == ax and cx == [ax, False] and Z in c and W not in c, f"{cx} {sorted(c)}")
    if os.environ.get("SHOTS"):
        await C.evaluate(f"toast('Done with “' + findItem({json.dumps(Z)}).title.slice(0, 46) + '…”?', () => {{}}, 'Mark read', 9000)")
        await C.screenshot(path=f"{os.environ['SHOTS']}/opened-prompt-1440.png")
    # A hidden tab (the Mac in the background) holds the question until he is back on it.
    await B.evaluate("Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true })")
    await A.evaluate(f"noteOpened(findItem({json.dumps(V)}))"); await A.wait_for_timeout(5000)
    held = await prompt(B)
    await B.evaluate("delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange'))"); await B.wait_for_timeout(500)
    v_title = await B.evaluate(f"findItem({json.dumps(V)}).title")
    msg = await prompt(B)
    check("Opened: a hidden tab holds the question and asks when he is back on it", held == "" and v_title[:20] in msg, f"{held!r} / {msg}")
    await B.evaluate("hideToast()")
    # Live, both ways: each of the three devices ends with the same map.
    await A.wait_for_timeout(2000)
    maps = [await pg.evaluate("JSON.stringify(Object.keys(opened).sort().map((k) => [k, opened[k]]))") for pg in (A, B, C)]
    check("Opened: all three devices converge on one map", maps[0] == maps[1] == maps[2], str([len(m) for m in maps]))
    check("Opened: no page errors", not errs, "; ".join(errs[:3]))
    for c in (ca, cb, cc): await c.close()

async def zones(b):
    """His day follows the device clock (27 Dec 2026: he flies Istanbul, Dhaka, Bangkok, Singapore 5 Jan-7 Feb).
    Dhaka and New York browsers on one throwaway ZZE2E key, real Firestore."""
    import random, string
    key = "ZZE2E" + "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    errs = []
    async def device(tz, seed=""):
        ctx = await b.new_context(service_workers="block", timezone_id=tz, **PHONE)
        await ctx.add_init_script(f"localStorage.setItem('dailyReaderSyncKey', '{key}');" + seed)
        pg = await ctx.new_page(); pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto(BASE, wait_until="load")
        await pg.wait_for_function("allData && readLoaded && readServer && shareReady", timeout=30000)
        await pg.wait_for_timeout(500)
        return ctx, pg
    cd, D = await device("Asia/Dhaka")
    at = "new Date('2026-12-27T20:00:00Z')"   # 3 PM in New York, 2 AM next day in Dhaka
    dz = await D.evaluate(f"[myDate({at}), etDate({at}), myDate(), document.querySelector('.date, h1') && document.querySelector('.date, h1').innerText]")
    dhaka_today = str(datetime.now(ZoneInfo("Asia/Dhaka")).date())
    check("Zones (Dhaka): his day is Dhaka's, server dates stay Eastern", dz[0] == "2026-12-28" and dz[1] == "2026-12-27" and dz[2] == dhaka_today, str(dz))
    # A tick carries the day he lived it; New York reads that day back.
    x = await D.evaluate("String(allData.monthly[0].id)")
    await D.evaluate(f"setRead([{json.dumps(x)}], true)"); await D.wait_for_timeout(2500)
    doc = await D.evaluate(f"col('read_posts').doc({json.dumps(x)}).get({{ source: 'server' }}).then((d) => d.data())")
    check("Zones: a tick stores his Dhaka day", doc.get("day") == dhaka_today and bool(doc.get("readAt")), str(doc))
    # The shared quiet score is for a later day than New York's today: New York takes it, never re-scores it.
    ny_today = str(datetime.now(ZoneInfo("America/New_York")).date())
    later = str((datetime.now(ZoneInfo("America/New_York")) + timedelta(days=1)).date())
    await D.evaluate(f"""col('sync_state').doc('quiet').set({{ score: JSON.stringify({{ day: '{later}', levels: {{ zzsub: 2 }}, stats: {{}}, base: 0, t: 4242 }}) }}, {{ merge: true }})""")
    await D.wait_for_timeout(1500)
    # New York has two leftovers: a kept post and a shown-log entry within 2 days of expiring (a device ahead dropped them),
    # and two fresh ones. Only the fresh ones go back up on its first merge.
    item = await D.evaluate("allData.monthly[1]")
    await cd.close()   # Dhaka off, so nothing it does hides what New York sends
    edge, fresh = str((datetime.now(ZoneInfo("America/New_York")) - timedelta(days=30)).date()), ny_today
    qedge = str((datetime.now(ZoneInfo("America/New_York")) - timedelta(days=38)).date())
    kseed = {"monthly": {"zzedge": {"item": {**item, "id": "zzedge"}, "gone": edge, "t": 1}, "zzfresh": {"item": {**item, "id": "zzfresh"}, "gone": fresh, "t": 1}}, "yearly": {}}
    qseed = {"zzqedge": {"s": "zzsub", "d": qedge}, "zzqfresh": {"s": "zzsub", "d": fresh}}
    cn, N = await device("America/New_York", f"if(!sessionStorage.z){{localStorage.setItem('dr_kept', {json.dumps(json.dumps(kseed))});localStorage.setItem('dr_qlog', {json.dumps(json.dumps(qseed))});sessionStorage.z=1}}")
    await N.wait_for_timeout(3000)
    q = await N.evaluate("[quiet.day, quiet.t]")
    cloud = await N.evaluate("""Promise.all(['quiet', 'qlog', 'kept0', 'kept1', 'kept2', 'kept3', 'kept4', 'kept5', 'kept6', 'kept7'].map((d) => col('sync_state').doc(d).get({ source: 'server' })))
        .then((s) => s.map((d) => d.data() || {}))""")
    sc = json.loads(cloud[0].get("score", "{}"))
    check("Zones: New York (a day behind) takes Dhaka's later quiet score and never re-scores it",
          q == [later, 4242] and sc.get("day") == later and sc.get("t") == 4242, f"{q} {sc.get('day')} {sc.get('t')}")
    up_k = {i for d in cloud[2:] for i in (d.get("monthly") or {})}
    up_q = set((cloud[1].get("q") or {}))
    check("Zones: New York's first merge re-sends fresh leftovers, not ones within 2 days of expiring (no ping-pong with a device ahead)",
          "zzfresh" in up_k and "zzedge" not in up_k and "zzqfresh" in up_q and "zzqedge" not in up_q, f"{sorted(up_k)} {sorted(up_q)}")
    check("Zones (New York): Dhaka's tick keeps its Dhaka day", await N.evaluate(f"readDay({json.dumps(x)})") == dhaka_today)
    # Streak across a trip. A daily reader ticks once every day he lives, at 8 AM local.
    async def streak(pg, ticks, now):
        return await pg.evaluate(f"""(() => {{ const saved = [cloudReadAt, cloudReadDay], T = {json.dumps(ticks)}, out = [];
            for (const withDay of [true, false]) {{ cloudReadAt = {{}}; cloudReadDay = {{}};
                T.forEach(([iso, day], n) => {{ cloudReadAt['zzs' + n] = iso; if (withDay) cloudReadDay['zzs' + n] = day; }});
                countReadDays(); out.push(streakCount()); }}
            [cloudReadAt, cloudReadDay] = saved; countReadDays(); return out; }})()""")
    def lived(tz, days, hour):
        return [[datetime(2027, m, d, hour, tzinfo=ZoneInfo(tz)).astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", ".000Z"), f"2027-{m:02d}-{d:02d}"] for m, d in days]
    # West: Singapore 31 Jan-6 Feb (8 AM there = 7 PM the evening before in New York), flies home 6 Feb, reads 7 Feb in New York.
    await N.clock.set_fixed_time(datetime(2027, 2, 7, 9, tzinfo=ZoneInfo("America/New_York")))
    west = await streak(N, lived("Asia/Singapore", [(1, 31)] + [(2, d) for d in range(1, 7)], 8) + lived("America/New_York", [(2, 7)], 8), None)
    check("Zones: flying west (Singapore home to New York) a daily reader keeps an 8-day streak (old ticks without a day would show 1)",
          west == [8, 1], str(west))
    # East: New York 1-4 Jan at 8 PM, Istanbul 5 Jan at 8 PM, Dhaka 6-7 Jan at 8 AM; the Dhaka phone on 7 Jan.
    cd, D = await device("Asia/Dhaka")
    await D.clock.set_fixed_time(datetime(2027, 1, 7, 9, tzinfo=ZoneInfo("Asia/Dhaka")))
    east = await streak(D, lived("America/New_York", [(1, d) for d in range(1, 5)], 20) + lived("Europe/Istanbul", [(1, 5)], 20) + lived("Asia/Dhaka", [(1, 6), (1, 7)], 8), None)
    check("Zones: flying east (New York to Istanbul to Dhaka) a daily reader keeps a 7-day streak (old ticks without a day would show 6)",
          east == [7, 6], str(east))
    # Ticks from before this shipped have no day. All were made at home, so they stay Eastern on the Dhaka phone:
    # 1 Jan 8 AM, 2 Jan 9 PM, 3 Jan 8 AM in New York (on the Dhaka clock 2 Jan would be empty and the streak cut to 5).
    home = lived("America/New_York", [(1, 1)], 8) + lived("America/New_York", [(1, 2)], 21) + lived("America/New_York", [(1, 3)], 8)
    trip = lived("America/New_York", [(1, 4)], 20) + lived("Europe/Istanbul", [(1, 5)], 20) + lived("Asia/Dhaka", [(1, 6), (1, 7)], 8)
    mixed = await D.evaluate(f"""(() => {{ const saved = [cloudReadAt, cloudReadDay]; cloudReadAt = {{}}; cloudReadDay = {{}};
        {json.dumps(home)}.forEach(([iso], n) => {{ cloudReadAt['zzh' + n] = iso; }});
        {json.dumps(trip)}.forEach(([iso, day], n) => {{ cloudReadAt['zzt' + n] = iso; cloudReadDay['zzt' + n] = day; }});
        countReadDays(); const out = [streakCount(), ['zzh0', 'zzh1', 'zzh2'].map(readDay)];
        [cloudReadAt, cloudReadDay] = saved; countReadDays(); return out; }})()""")
    check("Zones (Dhaka): ticks made at home before this shipped keep their Eastern days, so the streak stays 7 (on the Dhaka clock: 5)",
          mixed == [7, ["2027-01-01", "2027-01-02", "2027-01-03"]], str(mixed))
    check("Zones: no page errors", not errs, "; ".join(errs[:3]))
    await cd.close(); await cn.close()

async def kept_pile(b):
    """The kept pile (27 Dec 2026: 108 of his 133 unread were kept): past 20, the 20 with the most upvotes
    show in the list's order, the rest wait behind "Show N more" (this load only). Counts keep all of them.
    Firebase blocked, like qol()."""
    async def new_context(**kw):
        ctx = await b.new_context(**kw); await ctx.route("**/firebasejs/**", lambda r: r.abort()); return ctx
    actx = await b.new_context()
    api = await (await actx.request.get(BASE + "/api/data")).json()
    await actx.close()
    sa, sb = [s for s in dict.fromkeys(i["source"] for i in api["monthly"])][:2]
    base = api["monthly"][0]
    pile = {f"zzkeep{k}": {"item": {**base, "id": f"zzkeep{k}", "title": f"Kept fold test {k:02d}", "upvotes": str(k * 100),
                                    "source": sb if k <= 3 else sa}, "gone": str(datetime.now(ZoneInfo("America/New_York")).date())}
            for k in range(1, 26)}
    hidden = [f"zzkeep{k}" for k in range(1, 6)]   # the 5 with the fewest upvotes
    for vp in (PHONE, dict(viewport={"width": 1440, "height": 900})):
        w = vp["viewport"]["width"]
        ctx = await new_context(service_workers="block", **vp)
        await ctx.add_init_script(f"if(!sessionStorage.kp){{localStorage.setItem('dr_kept', {json.dumps(json.dumps({'monthly': pile, 'yearly': {}}))});sessionStorage.kp=1}}")
        pg = await ctx.new_page()
        await pg.goto(BASE); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000); await pg.wait_for_timeout(300)
        kept_cards = "[...document.querySelectorAll('#feed .kept-label ~ .item')].map((e) => e.dataset.id)"
        shown = await pg.evaluate(kept_cards)
        check(f"Kept pile ({w}): 20 of 25 show, the most upvoted, in the list's order",
              shown == [f"zzkeep{k}" for k in range(6, 26)], str(shown[:4]))
        more = pg.locator("#feed [data-act=keptmore]")
        label = (await pg.inner_text("#feed .kept-label")).replace("\n", " ")
        check(f"Kept pile ({w}): 'Show 5 more' row, the label counts all 25, the button says how many it marks, one line each",
              await more.count() == 1 and (await more.inner_text()).strip() == "Show 5 more" and "· 25" in label and "Mark 25 read" in label
              and await pg.evaluate(TEXT_ONE_LINE, "#feed .kept-label") and await pg.evaluate(TEXT_ONE_LINE, "#feed [data-act=keptmore]")
              and await pg.evaluate("document.scrollingElement.scrollWidth <= innerWidth"), label)
        check(f"Kept pile ({w}): the top line and the tab badge still count all 25",
              "+ 25 kept" in await pg.inner_text("#progress-label")
              and await pg.evaluate("itemsFor('monthly').filter((i) => !isRead(i)).length") == len(api["monthly"]) + 25, await pg.inner_text("#progress-label"))
        check(f"Kept pile ({w}): j/k never land on a folded card", not await pg.evaluate(f"visibleItems.some((i) => {json.dumps(hidden)}.includes(String(i.id)))"))
        shots = os.environ.get("SHOTS")
        if shots:
            for el, name in (("#feed .kept-label", "label"), ("#feed [data-act=keptmore]", "more")):
                await pg.locator(el).scroll_into_view_if_needed(); await pg.screenshot(path=f"{shots}/kept-{name}-{w}.png")
        check(f"Kept pile ({w}): his size (108 kept) still fits one line", await pg.evaluate("""(() => { const l = document.querySelector('#feed .kept-label');
            l.innerHTML = l.innerHTML.replace(/25/g, '108'); return l.innerText.includes('Mark 108 read'); })()""") and await pg.evaluate(TEXT_ONE_LINE, "#feed .kept-label"))
        # A sub chip reaches folded posts (sb has 3 kept, all folded in All), and so does search.
        await pg.click(f'#feed .sub-chips [data-sub="{sb[2:].lower()}"]'); await pg.wait_for_timeout(300)
        in_sub = await pg.evaluate(kept_cards)
        await pg.click(f'#feed .sub-chips [data-sub="{sb[2:].lower()}"]'); await pg.wait_for_timeout(300)
        await pg.click("#btn-search"); await pg.fill("#searchInput", "Kept fold test 02"); await pg.wait_for_timeout(300)
        found = await pg.evaluate("[...document.querySelectorAll('#feed .item')].map((e) => e.dataset.id)")
        await pg.click("#btn-search"); await pg.wait_for_timeout(300)
        check(f"Kept pile ({w}): a sub chip and search still reach folded posts", in_sub == ["zzkeep1", "zzkeep2", "zzkeep3"] and found == ["zzkeep2"], f"{in_sub} | {found}")
        # Mark 25 read marks the folded ones too; Undo; the eye button with Show more shows them.
        await pg.click("#feed [data-act=keptread]"); await pg.wait_for_timeout(300)
        n_read = await pg.evaluate(f"{json.dumps(list(pile))}.filter((id) => cloudReadPosts.has(id)).length")
        await pg.click("#toast-undo"); await pg.wait_for_timeout(300)
        check(f"Kept pile ({w}): 'Mark 25 read' marks all 25, folded ones too; Undo brings them back",
              n_read == 25 and await pg.evaluate(f"{json.dumps(list(pile))}.filter((id) => cloudReadPosts.has(id)).length") == 0, str(n_read))
        await pg.evaluate("setRead(['zzkeep2'], true); setShowRead(true)"); await pg.wait_for_timeout(200)
        await pg.click("#feed [data-act=keptmore]"); await pg.wait_for_timeout(300)
        allc = await pg.evaluate(kept_cards)
        check(f"Kept pile ({w}): Show more = all 25 (a read one with the eye on), no fold row, j/k reach them",
              sorted(allc) == sorted(pile) and await more.count() == 0 and await pg.evaluate("visibleItems.some((i) => i.id === 'zzkeep1')"), str(len(allc)))
        await pg.evaluate("setShowRead(false); setRead(['zzkeep2'], false)")
        await pg.reload(); await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000); await pg.wait_for_timeout(300)
        check(f"Kept pile ({w}): a reload folds them again (not saved)", len(await pg.evaluate(kept_cards)) == 20 and await more.count() == 1)
        await ctx.close()

async def shared(b):
    """Kept posts and the quiet learner are the same on every device on a key (27 Dec 2026): real
    Firestore, throwaway ZZE2E keys, two browsers per key (A/B: kept + Stop, C/D: quiet levels)."""
    import random, string, math
    rnd = lambda: "ZZE2E" + "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    actx = await b.new_context()
    api = await (await actx.request.get(BASE + "/api/data")).json()
    await actx.close()
    X, Y = str(api["monthly"][0]["id"]), str(api["monthly"][1]["id"])
    drops, errs = {}, []
    async def device(name, key, seed=""):
        ctx = await b.new_context(service_workers="block", **PHONE)
        await ctx.add_init_script(f"localStorage.setItem('dailyReaderSyncKey', '{key}');" + seed)
        async def h(route):
            r = await route.fetch(); d = await r.json()
            d["monthly"] = [i for i in d["monthly"] if str(i["id"]) not in drops.get(name, ())]
            await route.fulfill(response=r, json=d)
        await ctx.route("**/api/data", h)
        pg = await ctx.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        return ctx, pg
    async def load(pg, online=True):
        await pg.goto(BASE, wait_until="load")
        await pg.wait_for_function("allData && readLoaded && shareReady" if online else "allData && lastLoad", timeout=30000)
        await pg.wait_for_timeout(500)
    kept_of = lambda pg: pg.evaluate("carried('monthly').map((i) => String(i.id)).sort()")
    offline = lambda u: "firestore.googleapis.com" in u
    k1 = rnd()
    (ca, A), (cb, B) = await device("A", k1), await device("B", k1)
    drops.update(A={Y}, B={X})   # A never sees Y on its list, B never sees X
    await load(A); await load(B)
    subs = await A.evaluate("[...new Set(allData.monthly.map(subKey))].slice(0, 2)")
    # Both offline at once, each changes something: A's list loses X, B's loses Y; each stops a different sub.
    for c in (ca, cb): await c.route(offline, lambda r: r.abort())
    drops.update(A={X, Y}, B={X, Y})
    await load(A, False); await load(B, False)
    await A.evaluate(f"stopQuiet({json.dumps(subs[0])})"); await B.evaluate(f"stopQuiet({json.dumps(subs[1])})")
    check("Offline: each device keeps only its own change", await kept_of(A) == [X] and await kept_of(B) == [Y],
          f"A {await kept_of(A)} B {await kept_of(B)}")
    for c in (ca, cb): await c.unroute(offline)
    await load(A); await load(B)
    both = sorted([X, Y])
    try: await A.wait_for_function(f"carried('monthly').length === 2 && quiet.off[{json.dumps(subs[1])}]", timeout=20000)
    except Exception: pass
    check("Back online: both kept posts on BOTH devices (nothing wiped)", await kept_of(A) == both and await kept_of(B) == both,
          f"A {await kept_of(A)} B {await kept_of(B)}")
    offs = "%s.map((s) => !!quiet.off[s])" % json.dumps(subs)
    check("Back online: both Stop switches on BOTH devices", await A.evaluate(offs) == [True, True] and await B.evaluate(offs) == [True, True],
          f"A {await A.evaluate(offs)} B {await B.evaluate(offs)}")
    # A tick on B reaches A (already synced), and costs nothing extra in the shared state.
    await B.evaluate("window.__shares = []; const s0 = share; share = (...a) => { __shares.push(a.slice(0, 3).join(' ') + ' @' + new Error().stack.split('\\n')[2].trim()); s0(...a); }; 0")   # (an expression ending in a function would be called by Playwright)
    await B.evaluate(f"setRead([{json.dumps(X)}], true)"); await B.wait_for_timeout(2500)
    check("A tick writes nothing to the shared state", await B.evaluate("__shares") == [], str(await B.evaluate("__shares")))
    await A.wait_for_function(f"!carried('monthly').some((i) => String(i.id) === {json.dumps(X)})", timeout=20000)
    check("Reading a kept post on one device clears it on the other", await kept_of(A) == [Y], str(await kept_of(A)))
    # His 27 Dec case: each device holds its own copy of a kept post (a quieted sub shows it by its
    # upvotes). Stamped at the same time, the copy with more upvotes goes to every device.
    await B.evaluate(f"(() => {{ const m = JSON.parse(localStorage.getItem('dr_kept')); m.monthly[{json.dumps(Y)}].item.upvotes = '987.6k'; localStorage.setItem('dr_kept', JSON.stringify(m)); }})()")
    await load(B)
    try: await A.wait_for_function(f"kept.monthly[{json.dumps(Y)}].item.upvotes === '987.6k'", timeout=20000)
    except Exception: pass
    check("Kept: two copies of one post = the one with more upvotes, on both devices", await A.evaluate(f"kept.monthly[{json.dumps(Y)}].item.upvotes") == "987.6k"
          and await kept_of(A) == [Y] and await kept_of(B) == [Y], await A.evaluate(f"kept.monthly[{json.dumps(Y)}].item.upvotes"))
    # Undo of Stop on A reaches B (the newer switch wins, the older Stop does not come back).
    await A.evaluate(f"quiet.off[{json.dumps(subs[0])}] = ''; quiet.offAt[{json.dumps(subs[0])}] = Date.now(); share('quiet', 'off', {json.dumps(subs[0])}, {{ u: '', t: quiet.offAt[{json.dumps(subs[0])}] }})")
    try: await B.wait_for_function(f"quiet.off[{json.dumps(subs[0])}] === ''", timeout=20000)
    except Exception: pass
    await load(B)
    check("Stop undone on one device stays undone on the other, after a reload too", await B.evaluate(f"quiet.off[{json.dumps(subs[0])}]") == "",
          repr(await B.evaluate(f"quiet.off[{json.dumps(subs[0])}]")))
    await A.evaluate(f"setRead([{json.dumps(X)}], false)"); await A.wait_for_timeout(1500)
    # Quiet levels: C learned a sub sits unread; D (a new device, empty log) shows the same quieted list.
    subs_m = {}
    for i in api["monthly"]: subs_m.setdefault(i["source"].lower(), []).append(i)
    big = max(subs_m, key=lambda k: len(subs_m[k]))
    d6 = (datetime.now(timezone.utc).date() - timedelta(days=6)).isoformat()
    qlog = {i["id"]: {"s": i["source"][2:].lower(), "d": d6, **({} if i["source"].lower() == big else {"e": d6})}
            for tab in ("monthly", "yearly") for i in api[tab]}
    k2 = rnd()
    cc, C = await device("C", k2, f"if(!sessionStorage.qs){{localStorage.setItem('dr_qlog', {json.dumps(json.dumps(qlog))});sessionStorage.qs=1}}")
    await load(C)
    await C.wait_for_function(f"quiet.levels[{json.dumps(big[2:])}] === 2", timeout=20000)
    await C.wait_for_timeout(3000)   # the 2 s write delay
    cd, D = await device("D", k2)
    await load(D)
    try: await D.wait_for_function(f"quiet.levels[{json.dumps(big[2:])}] === 2", timeout=20000)
    except Exception: pass
    st = "JSON.stringify([quiet.day, quiet.levels, Object.keys(qlog).sort()])"
    check("Quiet: a new device takes the same levels and shown log", await D.evaluate(st) == await C.evaluate(st), (await D.evaluate(st))[:120])
    srcs = lambda pg: pg.eval_on_selector_all("#feed > .item .src .name", "els => els.map(e => e.textContent.toLowerCase())")
    await D.click('[data-tab="monthly"]:visible'); await C.click('[data-tab="monthly"]:visible'); await D.wait_for_timeout(400)
    want = max(1, math.ceil(len(subs_m[big]) * 0.25))
    check("Quiet: both devices show the same quieted Monthly list", await srcs(D) == await srcs(C)
          and sum(x.startswith(big) for x in await srcs(D)) == want, f"{sum(x.startswith(big) for x in await srcs(D))} vs {want}")
    # His 27 Dec case: both devices scored today on the old page (no time on either score), each
    # with its own levels. The shared copy wins the tie, or the two lists differ until tomorrow.
    k3 = rnd()
    await D.evaluate(f"db.collection('sync_groups').doc('{k3}').collection('sync_state').doc('quiet').set({{ score: JSON.stringify({{ day: etDate(), levels: {{ [{json.dumps(big[2:])}]: 2 }}, stats: {{}}, base: 0, t: 0 }}) }})")
    et = await D.evaluate("etDate()")
    old = {"day": et, "levels": {}, "stats": {}, "base": 0, "off": {}}
    # "New" is shared too: the cloud saw X before today and Y today; E saw X today and Y before.
    X, Y, Z = [str(i["id"]) for i in api["monthly"] if i["source"].lower() != big][:3]   # not in the quieted sub
    await D.evaluate(f"db.collection('sync_groups').doc('{k3}').collection('sync_state').doc('seen').set({{ f: {{ [{json.dumps(X)}]: 'old', [{json.dumps(Y)}]: etDate() }} }})")
    ce, E = await device("E", k3, f"if(!sessionStorage.qs){{localStorage.setItem('dr_quiet', {json.dumps(json.dumps(old))});localStorage.setItem('dr_first_seen', {json.dumps(json.dumps({X: et, Y: 'old'}))});sessionStorage.qs=1}}")
    await load(E)
    try: await E.wait_for_function(f"shareReady && quiet.levels[{json.dumps(big[2:])}] === 2", timeout=20000)
    except Exception: pass
    check("Quiet: two scores from the same day with no time on them = the shared one wins", await E.evaluate(f"quiet.levels[{json.dumps(big[2:])}]") == 2, await E.evaluate("JSON.stringify(quiet.levels)"))
    seen = f"JSON.stringify([firstSeen[{json.dumps(X)}], firstSeen[{json.dumps(Y)}], firstSeen[{json.dumps(Z)}]])"
    check("New: the earlier first-seen day wins both ways; a post nobody had seen is new today", await E.evaluate(seen) == json.dumps(["old", "old", et], separators=(",", ":")), await E.evaluate(seen))
    await E.wait_for_timeout(2500)
    cf_, F = await device("F", k3)
    await load(F)
    try: await F.wait_for_function("shareReady", timeout=20000)
    except Exception: pass
    await F.wait_for_timeout(500)
    check("New: a brand-new device takes the shared days (not everything old)", await F.evaluate(seen) == await E.evaluate(seen), await F.evaluate(seen))
    await F.click('[data-tab="monthly"]:visible'); await E.click('[data-tab="monthly"]:visible'); await F.wait_for_timeout(400)
    chip = "(() => { const c = document.querySelector(\"#feed .sub-chips [data-sub='__new']\"); return c ? c.innerText.replace(/\\s+/g, ' ') : ''; })()"
    check("New: both devices show the same New chip", await F.evaluate(chip) == await E.evaluate(chip) and (await E.evaluate(chip)).startswith("New"), f"{await E.evaluate(chip)} vs {await F.evaluate(chip)}")
    await cf_.close()
    await E.evaluate("col('sync_state').get().then((s) => Promise.all(s.docs.map((d) => d.ref.delete())))")
    await ce.close()
    check("No JS errors (shared state)", not errs, "; ".join(errs)[:200])
    for pg in (A, C):   # leave the throwaway keys empty
        await pg.evaluate("col('sync_state').get().then((s) => Promise.all(s.docs.map((d) => d.ref.delete())))")
    for c in (ca, cb, cc, cd): await c.close()

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True, args=["--disable-features=MacAppCodeSignClone"])
        # Every test browser gets a "ZZ…" sync key: the Mac's podcast puller ignores those, so a
        # request a test leaves behind can never land in the real podcast queue (10 Oct 2026).
        _new_context = b.new_context
        async def new_context(**kw):
            ctx = await _new_context(**kw)
            await ctx.add_init_script("if (!localStorage.getItem('dailyReaderSyncKey')) localStorage.setItem('dailyReaderSyncKey', 'ZZE2E' + Math.random().toString(36).slice(2, 5).toUpperCase())")
            return ctx
        b.new_context = new_context

        # ---------- phone ----------
        ctx = await b.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, color_scheme="dark")
        pg = await ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        # A site with no icon 404s on Google's favicon service (the card hides it, onerror). Chrome's
        # "Failed to load resource" text has no URL, so match the message's location url (11 Oct).
        pg.on("console", lambda m: m.type == "error" and "favicon" not in (m.text + m.location.get("url", "")).lower()
              and errs.append("console: " + m.text))
        await pg.goto(BASE + "/", wait_until="load")
        await pg.wait_for_function("allData", timeout=20000)   # a cold local server can take ~2 s
        await pg.wait_for_timeout(1500)
        api = await pg.evaluate("allData")
        # Every tab shows exactly what the API sent (nothing read yet in a fresh browser).
        for key in ("monthly", "yearly", "news"):
            await pg.click(f'[data-tab="{key}"]:visible'); await pg.wait_for_timeout(400)
            cards = await pg.locator("#feed .item").count()
            label = await pg.inner_text("#progress-label")
            check(f"{key} shows all {len(api[key])} API posts", cards == len(api[key]), f"{cards} cards | {label}")
            total = api.get("totals", {}).get(key, 0)
            if key == "news":
                check("News label says last 7 days", "last 7 days" in label, label)
            elif total > cards:
                check(f"{key} label says top {cards} of {total}", f"top {cards} of {total}" in label, label)
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(500)

        feed = await pg.inner_text("#feed")
        want = [i["upvotes"] for i in api["monthly"][:5]]
        metas = [await m.inner_text() for m in (await pg.locator("#feed .item .meta").all())[:5]]
        check("Monthly upvotes = the API's real numbers", all(w and f"{w} upvotes" in m for w, m in zip(want, metas)), f"{want[:3]} / {[m[:20] for m in metas[:2]]}")
        check("Monthly says top 50 of N", "top 50 of" in await pg.inner_text("#progress-label"), await pg.inner_text("#progress-label"))
        check("Monthly has no AskHistorians", "r/AskHistorians" not in feed)

        # open a title: stays unread, gains "Opened"
        before = await pg.inner_text("#progress-label")
        first = pg.locator("#feed .item").first
        fid = await first.get_attribute("data-id")
        title = await first.locator(".item-title").inner_text()
        async with ctx.expect_page() as pop:
            await first.locator(".item-title").click()
        popup = await pop.value
        await popup.close()
        await pg.wait_for_timeout(600)
        card = pg.locator(f'#feed .item[data-id="{fid}"]')
        after = await pg.inner_text("#progress-label")
        check("Opening leaves it unread", before == after, f"{before} -> {after}")
        meta = await card.locator(".meta").inner_text()
        check("Opened card shows 'Opened' tag", "Opened" in meta, meta)
        check("Opened card has hollow-dot class", "opened" in (await card.get_attribute("class")))

        # come back after 15 s -> prompt; tap it -> marked read
        await pg.evaluate("leftPage(); awayAt = Date.now() - 15000; backOnPage()")
        await pg.wait_for_timeout(300)
        msg = await pg.inner_text("#toast-msg"); btn = await pg.inner_text("#toast-undo")
        check("Return prompt asks 'Done with ...?'", msg.startswith("Done with") and btn == "Mark read", f"{msg} / {btn}")
        await pg.click("#toast-undo"); await pg.wait_for_timeout(700)
        after2 = await pg.inner_text("#progress-label")
        check("Prompt's Mark read marks it read", after2 != after, f"{after} -> {after2}")
        await pg.click("#toast-undo"); await pg.wait_for_timeout(700)  # Undo
        check("Undo restores it", await pg.inner_text("#progress-label") == after)

        # quick peek (<10 s) -> no prompt
        await pg.evaluate("pendingOpened = [document.querySelector('#feed .item').dataset.id]; document.getElementById('toast').classList.remove('show'); leftPage(); awayAt = Date.now() - 4000; backOnPage()")
        await pg.wait_for_timeout(300)
        shown = await pg.evaluate("document.getElementById('toast').classList.contains('show')")
        check("Quick peek gets no prompt", not shown)

        # tap-to-expand blurb (find a card with a desc)
        descs = pg.locator("#feed .desc")
        nd = await descs.count()
        if nd:
            d0 = descs.first
            await d0.click(); await pg.wait_for_timeout(200)
            check("Tapping a blurb expands it", "open" in (await d0.get_attribute("class")))
        else:
            check("Tapping a blurb expands it (no blurbs in current data)", True, "skipped: Monthly has no self-post text until the next scrape")

        # active tab tap -> top
        await pg.evaluate("window.scrollTo(0, 1500)"); await pg.wait_for_timeout(300)
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(900)
        check("Tapping the active tab scrolls to top", await pg.evaluate("window.scrollY") < 5)

        # Phone tab bar: all 6 tabs at the bottom, on screen, not covered; header chips hidden.
        bar = await pg.evaluate("""[...document.querySelectorAll('#tabbar [data-tab]')].map(b => { const r = b.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return [b.dataset.tab, Math.round(r.left), Math.round(r.right), Math.round(r.bottom), !!hit && b.contains(hit)]; })""")
        chips_hidden = await pg.evaluate("getComputedStyle(document.getElementById('tabs')).display === 'none'")
        check("Phone: all 6 tabs in the bottom bar, on screen and tappable",
              len(bar) == 6 and chips_hidden and all(l >= 0 and r <= 390 and b <= 844 and ok for _, l, r, b, ok in bar), str(bar))
        # Header tucks away scrolling down, comes back scrolling up and on a tab switch.
        tucked = lambda: pg.evaluate("document.querySelector('header').classList.contains('tucked')")
        await pg.wait_for_timeout(500)
        for y in (300, 600, 900):
            await pg.evaluate(f"window.scrollTo(0, {y})"); await pg.wait_for_timeout(120)
        await pg.wait_for_timeout(300)
        down = await tucked()
        await pg.evaluate("window.scrollTo(0, 700)"); await pg.wait_for_timeout(400)
        up = await tucked()
        await pg.evaluate("window.scrollTo(0, 1200)"); await pg.wait_for_timeout(400)
        await pg.click('[data-tab="yearly"]:visible'); await pg.wait_for_timeout(500)
        on_switch = await tucked()
        check("Header tucks scrolling down, returns scrolling up and on a tab switch", down and not up and not on_switch, f"{down}/{up}/{on_switch}")
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(300)
        await pg.evaluate("window.scrollTo(0, 0)"); await pg.wait_for_timeout(500)

        # Pull to refresh: a real touch drag down from the top re-fetches; a short one doesn't.
        cdp = await ctx.new_cdp_session(pg)
        fetches = []
        pg.on("request", lambda r: "/api/data" in r.url and fetches.append(r.url))
        async def drag(y1, y2):
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 200, "y": y1}]})
            for y in range(y1, y2 + 1, 12):
                await cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 200, "y": y}]})
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        await pg.evaluate("hideToast()")
        await drag(300, 340); await pg.wait_for_timeout(1200)
        short_ok = not fetches and not (await pg.inner_text("#toast-msg")).startswith("Refreshed")
        await drag(300, 520)
        # the local dev server answers one request at a time, so this can take a while
        try: await pg.wait_for_function("document.getElementById('toast-msg').textContent.startsWith('Refreshed')", timeout=30000)
        except Exception: pass
        msg = await pg.evaluate("document.getElementById('toast-msg').textContent")
        check("Pull down at the top refreshes; a short pull doesn't", short_ok and len(fetches) == 1 and msg.startswith("Refreshed"),
              f"short ok={short_ok} | {len(fetches)} fetch | {msg} | " + str(await pg.evaluate("[document.getElementById('ptr').className, document.getElementById('toast-msg').textContent, window.scrollY, loadError]")))
        check("Refresh leaves you at the top", await pg.evaluate("window.scrollY") < 5)
        n_errs = len(errs)
        await ctx.set_offline(True)
        await pg.evaluate("hideToast()"); await drag(300, 520)
        try: await pg.wait_for_function("document.getElementById('toast-msg').textContent.includes('offline')", timeout=25000)
        except Exception: pass
        off_msg = await pg.evaluate("document.getElementById('toast-msg').textContent")
        await ctx.set_offline(False)
        # Offline on purpose: its failed-request console lines are expected. Page crashes still count.
        errs[n_errs:] = [e for e in errs[n_errs:] if not e.startswith("console:")]
        check("Offline pull says so (the worker's saved copy), never 'Refreshed'", off_msg.startswith("You're offline"), off_msg)

        # News: relative times + one copy per story
        await pg.click('[data-tab="news"]:visible'); await pg.wait_for_timeout(500)
        nfeed = await pg.inner_text("#feed")
        check("News shows relative time", ("ago" in nfeed) or ("yesterday" in nfeed))
        titles = await pg.locator("#feed .item-title").all_inner_texts()
        norm = ["".join(c for c in t.lower() if c.isalnum())[:70] for t in titles]
        check("News has one copy per headline", len(norm) == len(set(norm)), f"{len(norm)} cards")

        # AM Reads: SatPost after its own label, if any
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(500)
        am = await pg.inner_text("#feed")
        check("AM Reads renders", ("AM Reads" in am) or ("Weekend Reads" in am) or ("aren't out yet" in am), am.split("\n")[0][:50])
        # GitHub Trending: GitHub's own top 10, in its order, with its star counts.
        await pg.click('[data-tab="github"]:visible'); await pg.wait_for_timeout(500)
        gh = api.get("github", [])
        gcards = await pg.locator("#feed .item").count()
        glabel = await pg.inner_text("#progress-label")
        check("GitHub tab shows the API's top 10", gcards == len(gh) == 10, f"{gcards} cards / {len(gh)} in API | {glabel}")
        if api.get("totals", {}).get("github", 0) > 10:
            check("GitHub label says top 10 of N", f"top 10 of {api['totals']['github']}" in glabel, glabel)
        gtitles = await pg.locator("#feed .item-title").all_inner_texts()
        check("GitHub cards in GitHub's order", gtitles == [i["title"] for i in gh], f"{gtitles[:2]}")
        gmeta = await pg.locator("#feed .item .meta").first.inner_text()
        check("GitHub card shows #1 + GitHub's own star counts",
              gmeta.startswith("#1") and f"+{gh[0]['stars_today']} stars today" in gmeta and f"{gh[0]['stars']} stars" in gmeta, gmeta)
        check("GitHub tab has its label", "Trending today on GitHub" in await pg.inner_text("#feed"))
        await pg.locator("#feed .item").first.locator('[data-act="read"]').click(); await pg.wait_for_timeout(700)
        check("Marking a GitHub repo read hides it", await pg.locator("#feed .item").count() == gcards - 1, await pg.inner_text("#progress-label"))
        streak1 = await pg.inner_text("#streak")
        check("Today line counts it: '1 cleared today'", streak1.startswith("1 cleared today"), streak1)
        await pg.click("#toast-undo"); await pg.wait_for_timeout(700)
        check("Undo brings the repo back", await pg.locator("#feed .item").count() == gcards)
        check("Undo takes it off the today line", "cleared" not in await pg.inner_text("#streak"), await pg.inner_text("#streak"))
        s = await pg.evaluate("""(() => { const saved = cloudReadAt, at = (n) => new Date(Date.now() - n * 864e5).toISOString();
            cloudReadAt = { x1: at(1), x2: at(2), x3: at(2), bad: 'not a date' }; countReadDays(); render();
            const a = document.getElementById('streak').textContent;
            cloudReadAt = { ...cloudReadAt, x4: at(0) }; countReadDays(); render();
            const b = document.getElementById('streak').textContent;
            cloudReadAt = saved; countReadDays(); render(); return [a, b]; })()""")
        check("Streak: nothing today asks to keep it; one today extends it",
              s[0] == "Keep your 2-day streak" and s[1].startswith("1 cleared today") and s[1].endswith("3-day"), str(s))   # phone wording
        print("   footer:", await pg.inner_text("#updated"))
        footer = await pg.text_content("#updated")   # the full line (phones show the newest stamp, tap for all)
        check("Footer shows update times", "Updated:" in footer)
        if api["updated"].get("reddit"):
            check("Footer shows when Reddit last came from the Mac", "Reddit " in footer, footer)
        if api["updated"].get("github"):
            check("Footer shows when GitHub Trending last landed", "GitHub " in footer, footer)
        # Order switch (Monthly/Yearly): Most upvotes = the same posts high to low, remembered; Mixed = the server's order.
        live_nums = "visibleItems.filter(i => !i._kept).map(upvoteNum)"
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(400)
        mix_ids = await pg.evaluate("visibleItems.map(i => String(i.id)).sort().join()")
        await pg.click('[data-act="sort"][data-sort="top"]'); await pg.wait_for_timeout(400)
        nums = await pg.evaluate(live_nums)
        same = await pg.evaluate("visibleItems.map(i => String(i.id)).sort().join()") == mix_ids
        check("Most upvotes: Monthly high to low, same posts", nums == sorted(nums, reverse=True) and min(nums) > 0 and same, str(nums[:6]))
        await pg.click('[data-tab="yearly"]:visible'); await pg.wait_for_timeout(400)
        ynums = await pg.evaluate(live_nums)
        check("Most upvotes applies to Yearly too", ynums == sorted(ynums, reverse=True), str(ynums[:6]))
        await pg.reload(wait_until="load")
        await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000); await pg.wait_for_timeout(500)
        remembered = await pg.evaluate("sortTop && document.querySelector('[data-sort=\"top\"]').classList.contains('on')")
        check("The order choice is remembered", remembered)
        await pg.click('[data-act="sort"][data-sort="mix"]'); await pg.wait_for_timeout(400)
        back = await pg.evaluate("""visibleItems.filter(i => !i._kept).map(i => String(i.id)).join() ===
            allData[currentTab].filter(i => !isRead(i)).map(i => String(i.id)).join()""")
        check("Mixed = the server's order again", back)
        # Sub chips: one tap = one subreddit; the label says so; Mark all read stays inside it; tap again = All.
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(400)
        all_cards = await pg.locator("#feed .item").count()
        chip = pg.locator('#feed .sub-chips [data-act="sub"]:not([data-sub=""]):not([data-sub="__new"])').first
        sub, chip_n = await chip.get_attribute("data-sub"), int(await chip.locator(".count").inner_text())
        await chip.click(); await pg.wait_for_timeout(400)
        subs_shown = await pg.evaluate("[...new Set(visibleItems.map(subKey))]")
        label = await pg.inner_text("#progress-label")
        check("Sub chip shows only that sub, count matches the chip",
              subs_shown == [sub] and await pg.locator("#feed .item").count() == chip_n and " only" in label, f"{sub}: {subs_shown} | {label}")
        others = "itemsFor('monthly').filter(i => subKey(i) !== subFilter.monthly && !isRead(i)).length"
        before_others = await pg.evaluate(others)
        await pg.click("#btn-markall"); await pg.wait_for_timeout(700)
        caught = await pg.inner_text("#feed")
        check("Mark all read stays inside the sub, chips stay to get back",
              await pg.evaluate(others) == before_others and "All caught up" in caught
              and await pg.locator("#feed .sub-chips").count() == 1, caught[:80])
        await pg.click("#toast-undo"); await pg.wait_for_timeout(700)
        await pg.click(f'#feed .sub-chips [data-sub="{sub}"]'); await pg.wait_for_timeout(400)
        check("Tapping the chosen chip again shows All",
              await pg.evaluate("subFilter.monthly === null") and await pg.locator("#feed .item").count() == all_cards,
              f"{await pg.locator('#feed .item').count()} vs {all_cards}")
        # Cleared-today list: tap "N cleared today" -> today's read items, newest first; untick = back to unread.
        first_id = await pg.locator("#feed .item").first.get_attribute("data-id")
        await pg.locator("#feed .item").first.locator('[data-act="read"]').click(); await pg.wait_for_timeout(700)
        n_today = await pg.evaluate("readByDay[etDate()] || 0")
        await pg.click("#btn-cleared"); await pg.wait_for_timeout(400)
        head = await pg.inner_text("#feed .cleared-label")
        top_id = await pg.locator("#feed .item").first.get_attribute("data-id")
        check("Cleared list opens with the item just cleared on top",
              f"Cleared today · {n_today}" in head and top_id == first_id, f"{head} | {top_id} vs {first_id}")
        await pg.locator("#feed .item").first.locator('[data-act="read"]').click(); await pg.wait_for_timeout(700)
        gone = await pg.locator(f'#feed .item[data-id="{first_id}"]').count() == 0
        check("Unticking in the list marks it unread and drops it", gone and not await pg.evaluate(f"cloudReadPosts.has('{first_id}')"))
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(400)
        check("Tapping the tab closes the list",
              not await pg.evaluate("viewCleared") and await pg.locator("#feed .item").count() == all_cards)
        ow = await pg.evaluate("document.documentElement.scrollWidth > window.innerWidth")
        check("No sideways scroll on phone", not ow)
        check("No JS errors (phone)", not errs, "; ".join(errs)[:200])
        await ctx.close()

        # ---------- stale News notice (API response edited) ----------
        # service_workers="block": route() can't see fetches the page's service worker makes.
        ctx = await b.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light",
                                  service_workers="block")
        pg = await ctx.new_page()
        errs2 = []
        pg.on("pageerror", lambda e: errs2.append(str(e)))
        async def stale(route):
            r = await route.fetch(); d = await r.json()
            d["updated"]["news"] = "2026-09-20T08:00:00Z"
            d["updated"]["reddit"] = d["updated"]["reddit_oldest"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # isolate: Reddit fresh
            await route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, "content-type": "application/json"})
        await pg.route("**/api/data", stale)
        await pg.goto(BASE + "/", wait_until="load"); await pg.wait_for_timeout(2500)
        await pg.click('[data-tab="news"]:visible'); await pg.wait_for_timeout(400)
        n = await pg.locator("#feed .notice").count()
        check("Stale News shows a notice", n == 1, (await pg.locator("#feed .notice").inner_text())[:90] if n else "")
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(400)
        check("Other tabs show no News notice", await pg.locator("#feed .notice").count() == 0)

        # ---------- stale Reddit notice (Mac mini stopped refreshing) ----------
        pg2 = await ctx.new_page()
        async def stale_reddit(route):
            r = await route.fetch(); d = await r.json()
            d["updated"]["reddit"] = "2026-09-01T11:35:00Z"
            await route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, "content-type": "application/json"})
        await pg2.route("**/api/data", stale_reddit)
        await pg2.goto(BASE + "/", wait_until="load"); await pg2.wait_for_timeout(2500)
        for key in ("monthly", "yearly"):
            await pg2.click(f'[data-tab="{key}"]:visible'); await pg2.wait_for_timeout(400)
            n = await pg2.locator("#feed .notice").count()
            check(f"Stale Reddit shows a notice on {key}", n == 1 and "Mac mini" in await pg2.inner_text("#feed .notice"))
        await pg2.click('[data-tab="news"]:visible'); await pg2.wait_for_timeout(400)
        check("News shows no Reddit notice", "Mac mini" not in await pg2.inner_text("#feed"))
        await pg2.close()

        # ---------- stale GitHub notice (the 6-hourly job stopped) ----------
        pg3 = await ctx.new_page()
        async def stale_github(route):
            r = await route.fetch(); d = await r.json()
            d["updated"]["github"] = "2026-09-01T12:41:00Z"
            d["updated"]["reddit"] = datetime.now(timezone.utc).isoformat()
            await route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, "content-type": "application/json"})
        await pg3.route("**/api/data", stale_github)
        await pg3.goto(BASE + "/", wait_until="load"); await pg3.wait_for_timeout(2500)
        await pg3.keyboard.press("5"); await pg3.wait_for_timeout(400)   # key 5 = the GitHub tab
        check("Key 5 opens the GitHub tab", await pg3.evaluate("currentTab") == "github")
        n = await pg3.locator("#feed .notice").count()
        check("Stale GitHub shows a notice", n == 1 and "GitHub Trending" in await pg3.inner_text("#feed .notice"))
        await pg3.keyboard.press("6"); await pg3.wait_for_timeout(400)
        check("Key 6 opens Favorites", await pg3.evaluate("currentTab") == "favorites")
        await pg3.click('[data-tab="monthly"]:visible'); await pg3.wait_for_timeout(400)
        check("Monthly shows no GitHub notice", "GitHub Trending" not in await pg3.inner_text("#feed"))
        await pg3.close()

        # desktop keyboard: j, r, u
        await pg.keyboard.press("j"); await pg.wait_for_timeout(200)
        b1 = await pg.inner_text("#progress-label")
        await pg.keyboard.press("r"); await pg.wait_for_timeout(600)
        b2 = await pg.inner_text("#progress-label")
        await pg.keyboard.press("u"); await pg.wait_for_timeout(600)
        b3 = await pg.inner_text("#progress-label")
        check("Keys: r marks read, u undoes", b1 != b2 and b1 == b3, f"{b1} -> {b2} -> {b3}")
        # Reviewer bug: Enter after an ignored prompt must NOT mark anything read
        e1 = await pg.inner_text("#progress-label")
        await pg.evaluate("""pendingOpened = [document.querySelector('#feed .item').dataset.id];
            leftPage(); awayAt = Date.now() - 15000; backOnPage();
            document.getElementById('toast-undo').focus(); hideToast();""")
        await pg.keyboard.press("Enter"); await pg.wait_for_timeout(600)
        pages = ctx.pages
        for extra in pages[1:]: await extra.close()
        e2 = await pg.inner_text("#progress-label")
        check("Enter after an ignored prompt marks nothing", e1 == e2, f"{e1} -> {e2}")

        # Focus follows the item when a card above it leaves the list
        await pg.evaluate("focusIndex = 1; paintFocus(false)")
        fid = await pg.evaluate("focusId")
        first_id = await pg.evaluate("visibleItems[0].id")
        await pg.evaluate(f"setRead(['{first_id}'], true)"); await pg.wait_for_timeout(500)
        now_id = await pg.evaluate("document.querySelector('#feed .item.focused').dataset.id")
        check("Focus stays on the same card", now_id == fid, f"{fid} -> {now_id}")
        await pg.evaluate(f"setRead(['{first_id}'], false)"); await pg.wait_for_timeout(400)

        check("Desktop: header chips, no bottom tab bar", await pg.evaluate(
            "getComputedStyle(document.getElementById('tabbar')).display === 'none' && getComputedStyle(document.getElementById('tabs')).display !== 'none'"))
        cols = await pg.evaluate("getComputedStyle(document.getElementById('feed')).gridTemplateColumns.split(' ').length")
        check("Desktop keeps 2 columns", cols == 2, str(cols))
        check("No JS errors (desktop)", not errs2, "; ".join(errs2)[:200])
        await ctx.close()

        # ---------- kept: an unread post that drops out of the top 50 stays ----------
        ctx = await b.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
        pg = await ctx.new_page()
        errs3 = []
        pg.on("pageerror", lambda e: errs3.append(str(e)))
        await pg.goto(BASE + "/", wait_until="load")  # 1st visit remembers the lists
        await pg.wait_for_function("allData", timeout=20000); await pg.wait_for_timeout(1000)
        first = await pg.evaluate("({gone: allData.monthly.slice(0, 2).map(i => String(i.id)),"
                                  " subs: allData.monthly.slice(0, 2).map(i => i.source.slice(2)),"
                                  " mover: String(allData.yearly[0].id)})")
        gone, mover = first["gone"], first["mover"]
        mode = {"drop": True, "move": False, "drop_sub": None}
        async def reshuffle(route):
            r = await route.fetch(); d = await r.json()
            if mode["drop"]:
                d["monthly"] = [i for i in d["monthly"] if str(i["id"]) not in gone]
            if mode["move"]:   # the server moved a Yearly post into Monthly ("one of each")
                post = next(i for i in d["yearly"] if str(i["id"]) == mover)
                d["yearly"] = [i for i in d["yearly"] if str(i["id"]) != mover]
                d["monthly"].append(post)
            if mode["drop_sub"]:
                d["reddit_subs"] = [s for s in d["reddit_subs"] if s.lower() != mode["drop_sub"].lower()]
            await route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, "content-type": "application/json"})
        await pg.route("**/api/data", reshuffle)
        async def load_monthly():
            await pg.reload(wait_until="load")
            await pg.wait_for_function("allData && (readLoaded || syncBroken)", timeout=20000)
            await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(400)
        kept_ids = lambda: pg.evaluate("[...document.querySelectorAll('#feed .kept-label ~ .item')].map(e => e.dataset.id)")
        label = lambda: pg.inner_text("#progress-label")
        await load_monthly()
        live_n = await pg.evaluate("allData.monthly.length")
        check("Unread posts that drop out stay, under their own label", sorted(await kept_ids()) == sorted(gone), f"{await kept_ids()} vs {gone}")
        check("Label counts the kept posts", f"top {live_n} of" in await label() and "+ 2 kept" in await label(), await label())
        check("Tab badge counts the kept posts", await pg.inner_text('[data-tab="monthly"]:visible .count') == str(live_n + 2))
        read_id = (await kept_ids())[0]
        await pg.click('#feed .kept-label ~ .item [data-act="read"]'); await pg.wait_for_timeout(600)
        check("Reading a kept post removes it", await kept_ids() == [x for x in gone if x != read_id] and "+ 1 kept" in await label(), await label())
        await pg.evaluate("setShowRead(true)"); await pg.wait_for_timeout(300)
        check("Eye button shows a read kept post", read_id in await kept_ids(), str(await kept_ids()))
        await pg.evaluate("setShowRead(false)"); await pg.wait_for_timeout(300)
        # Reviewer bug: a data reload right after marking read (resume after 20 min) must not lose it.
        await pg.evaluate("readLoaded = true; loadData()"); await pg.wait_for_timeout(1500)
        await pg.evaluate(f"setRead([{json.dumps(read_id)}], false)"); await pg.wait_for_timeout(600)
        check("Undo after a data reload brings a kept post back", read_id in await kept_ids(), str(await kept_ids()))
        await pg.click('[data-act="keptread"]'); await pg.wait_for_timeout(600)
        check("'Mark these read' clears the section", await pg.locator("#feed .kept-label").count() == 0
              and "kept" not in await label(), await label())
        # Expiry counts from when a post LEFT the list: unread again, one left long ago.
        await pg.evaluate(f"setRead({json.dumps(gone)}, false)"); await pg.wait_for_timeout(800)
        await pg.evaluate(f"""(() => {{ const m = JSON.parse(localStorage.getItem('dr_kept'));
            m.monthly[{json.dumps(gone[0])}].gone = '2020-01-01'; localStorage.setItem('dr_kept', JSON.stringify(m));
            flushShare();   // the shared copy says the same day (27 Dec 2026: a newer shared copy would bring it back)
            return col('sync_state').doc(keptDoc({json.dumps(gone[0])})).set({{ monthly: {{ [{json.dumps(gone[0])}]: {{ gone: '2020-01-01' }} }} }}, {{ merge: true }}); }})()""")
        await load_monthly()
        check("A kept post expires 30 days after it left", await kept_ids() == [gone[1]], str(await kept_ids()))
        # A Yearly post the server moves into Monthly shows once, not kept in Yearly too.
        mode["move"] = True
        await load_monthly()
        seen_ids = await pg.evaluate("[...document.querySelectorAll('#feed .item')].map(e => e.dataset.id)")
        await pg.click('[data-tab="yearly"]:visible'); await pg.wait_for_timeout(400)
        seen_ids += await pg.evaluate("[...document.querySelectorAll('#feed .item')].map(e => e.dataset.id)")
        check("A post moved between tabs shows once", seen_ids.count(mover) == 1, f"{seen_ids.count(mover)}x")
        # Back in the live list = shown once, in its normal place.
        mode.update(drop=False, move=False)
        await load_monthly()
        cards = await pg.evaluate("[...document.querySelectorAll('#feed .item')].map(e => e.dataset.id)")
        check("A post back in the top 50 shows once, no kept section",
              await pg.locator("#feed .kept-label").count() == 0 and len(cards) == len(set(cards)) and gone[1] in cards, f"{len(cards)} cards")
        # A sub the server stopped tracking: its kept posts go too.
        mode.update(drop=True, drop_sub=first["subs"][1])
        await load_monthly()
        want = [g for g, s in zip(gone, first["subs"]) if s.lower() != first["subs"][1].lower()]
        check("Kept posts from a removed sub disappear", sorted(await kept_ids()) == sorted(want), f"{await kept_ids()} vs {want}")
        await pg.evaluate(f"setRead({json.dumps(gone)}, false)")
        check("No JS errors (kept)", not errs3, "; ".join(errs3)[:200])
        await ctx.close()

        # ---------- quiet subs (9 Oct 2026) ----------
        # Seed a history: every post of the sub with the most Monthly slots sat
        # unread 6 days, every other sub's post was opened. That sub must get
        # quieted to level 2: a quarter of its slots, the tab refilled to its size.
        import math
        actx = await b.new_context()
        api = await (await actx.request.get(BASE + "/api/data")).json()
        await actx.close()
        subs = {}
        for i in api["monthly"]:
            subs.setdefault(i["source"].lower(), []).append(i)
        big = max(subs, key=lambda k: len(subs[k]))
        d6 = (datetime.now(timezone.utc).date() - __import__("datetime").timedelta(days=6)).isoformat()
        qlog = {i["id"]: {"s": i["source"][2:].lower(), "d": d6, **({} if i["source"].lower() == big else {"e": d6})}
                for tab in ("monthly", "yearly") for i in api[tab]}
        ctx = await b.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
        await ctx.add_init_script(f"if(!sessionStorage.qs){{localStorage.setItem('dr_qlog', {json.dumps(json.dumps(qlog))});sessionStorage.qs=1}}")
        pg = await ctx.new_page()
        errs4 = []
        pg.on("pageerror", lambda e: errs4.append(str(e)))
        await pg.goto(BASE)
        await pg.wait_for_selector("#feed .item", timeout=20000)
        await pg.wait_for_selector(".quiet-label", timeout=20000)
        srcs = await pg.eval_on_selector_all("#feed > .item .src .name", "els => els.map(e => e.textContent.toLowerCase())")
        want = max(1, math.ceil(len(subs[big]) * 0.25))
        check(f"Quiet: {big} cut to its top quarter", sum(s.startswith(big) for s in srcs) == want, f"{sum(s.startswith(big) for s in srcs)} vs {want}")
        check("Quiet: tab refilled to the server's size", len(srcs) == len(api["monthly"]), f"{len(srcs)} vs {len(api['monthly'])}")
        label = await pg.inner_text("#progress-label")
        check("Quiet: progress row counts quieted posts", "quieted" in label, label)
        check("Quiet: the why line names the sub", "sat unread 3+ days" in await pg.inner_text(".quiet-why"))
        await pg.click("[data-act=quietshow]")
        check("Quiet: Show reveals them", await pg.locator("#feed > .item").count() == len(srcs) + len(subs[big]) - want)
        await pg.click("[data-act=unquiet]")
        await pg.wait_for_timeout(400)
        check("Quiet: Stop brings the sub back, no kept leftovers",
              await pg.locator(".quiet-label").count() == 0 and "kept" not in await pg.inner_text("#progress-label"),
              await pg.inner_text("#progress-label"))
        # Ticks are neutral, Skips count (9 Oct 2026: he ticks to get rid of posts).
        sub_ids = [i for i, e in qlog.items() if e["s"] == big[2:]]
        lv = lambda js: pg.evaluate(f"""(() => {{ const ids = {json.dumps(sub_ids)}; {js};
                                     scoreQuiet(true); return quiet.levels[{json.dumps(big[2:])}] || 0; }})()""")
        ticked = await lv(f"cloudSkip = new Set(); ids.forEach((id, n) => cloudReadAt[id] = '{d6}T15:' + String(n).padStart(2, '0') + ':00.000Z')")
        check("Quiet: a plain tick counts for nothing", ticked == 0, f"level {ticked}")
        skipped = await lv("ids.forEach((id) => cloudSkip.add(id))")
        check("Quiet: Skip counts against the sub", skipped == 2, f"level {skipped}")
        await lv("ids.forEach((id) => { delete cloudReadAt[id]; cloudSkip.delete(id); })")
        # The Skip button: hides the card, and the skip is saved in the cloud.
        first_id = await pg.get_attribute("#feed > .item:has([data-act=skip])", "data-id")
        await pg.click(f"#feed > .item[data-id='{first_id}'] [data-act=skip]")
        await pg.wait_for_timeout(400)
        check("Skip: card leaves the list, toast says so",
              await pg.locator(f"#feed > .item[data-id='{first_id}']").count() == 0 and "Skipped" in await pg.inner_text("#toast-msg"))
        await pg.wait_for_timeout(2500)
        await pg.reload()
        await pg.wait_for_function(f"readLoaded && cloudSkip.has({json.dumps(first_id)})", timeout=20000)
        check("Skip: saved to the cloud (survives a reload)", True)
        await pg.evaluate(f"setRead([{json.dumps(first_id)}], false)")
        await pg.wait_for_timeout(1500)
        check("No JS errors (quiet)", not errs4, "; ".join(errs4)[:200])
        await ctx.close()

        # ---------- Top comments, Later (snooze), Podcast this (10 Oct 2026) ----------
        # A fresh browser = a fresh random sync key, so the cloud writes below land in
        # a throwaway sync group, never the owner's.
        ctx = await b.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
        pg = await ctx.new_page()
        errs5 = []
        pg.on("pageerror", lambda e: errs5.append(str(e)))
        await pg.goto(BASE)
        await pg.wait_for_function("allData && readLoaded", timeout=20000)
        withc = [(k, i) for k in ("monthly", "yearly") for i in api[k] if i.get("top_comment")]
        check("Top comment: the API carries some", bool(withc), f"{len(withc)} cards")
        if withc:
            tab, it = withc[0]
            await pg.click(f'[data-tab="{tab}"]:visible'); await pg.wait_for_timeout(400)
            tc = pg.locator(f"#feed > .item[data-id='{it['id']}'] .top-comment")
            got = await tc.inner_text() if await tc.count() else ""
            check("Top comment: shown on its card", it["top_comment"][:30] in got, got[:60])
            await tc.click(); await pg.wait_for_timeout(200)
            check("Top comment: tap opens all of it", "open" in (await tc.get_attribute("class") or ""))
        # Later: snooze the first card of the Monthly tab.
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(400)
        sid = await pg.get_attribute("#feed > .item:has([data-act=later])", "data-id")
        before = await pg.locator("#feed > .item").count()
        await pg.click(f"#feed > .item[data-id='{sid}'] [data-act=later]")
        opts = await pg.locator(f"#feed > .item[data-id='{sid}'] .snooze-menu [data-act=snoozeat]").all_inner_texts()
        check("Later: menu offers times", "Tomorrow 7 AM" in opts and any("Saturday" in o for o in opts), ", ".join(opts))
        await pg.click(f"#feed > .item[data-id='{sid}'] [data-act=snoozeat] >> nth=0")
        await pg.wait_for_timeout(400)
        check("Later: card leaves the list, toast says when",
              await pg.locator(f"#feed > .item[data-id='{sid}']").count() == 0 and "Snoozed till" in await pg.inner_text("#toast-msg"),
              await pg.inner_text("#toast-msg"))
        check("Later: 'Snoozed · 1' at the bottom", "Snoozed · 1" in await pg.inner_text(".snoozed-label"))
        check("Later: counts as wanted for the quiet learner", await pg.evaluate(f"!!(qlog[{json.dumps(sid)}] && qlog[{json.dumps(sid)}].e)"))
        await pg.wait_for_timeout(2500)
        await pg.reload()
        await pg.wait_for_function(f"allData && readLoaded && snoozed[{json.dumps(sid)}]", timeout=20000)
        await pg.wait_for_timeout(500)
        check("Later: saved to the cloud (still snoozed after a reload)",
              await pg.locator(f"#feed > .item[data-id='{sid}']").count() == 0 and await pg.locator(".snoozed-label").count() == 1)
        await pg.click("[data-act=snoozeshow]"); await pg.wait_for_timeout(300)
        check("Later: Show lists it with Wake now", await pg.locator(f"#feed > .item[data-id='{sid}'] [data-act=wake]").count() == 1)
        check("Later: this device keeps a copy (no flash of snoozed cards on load)",
              await pg.evaluate(f"!!((store.get('dr_snoozed', {{}}).data || {{}})[{json.dumps(sid)}])"))
        # Due now (as if its time came): back at the top, under "Back from snooze".
        await pg.evaluate(f"col('snoozed').doc({json.dumps(sid)}).update({{ until: new Date(Date.now() - 1000).toISOString() }})")
        await pg.wait_for_selector(".woke-label", timeout=10000)
        first = await pg.get_attribute("#feed > .item", "data-id")
        check("Later: comes back first, under 'Back from snooze'", first == sid and await pg.locator(".snoozed-label").count() == 0, first)
        await pg.click(f"#feed > .item[data-id='{sid}'] [data-act=read]"); await pg.wait_for_timeout(400)
        check("Later: reading it clears the section", await pg.locator(".woke-label").count() == 0)
        await pg.evaluate(f"setRead([{json.dumps(sid)}], false); col('snoozed').doc({json.dumps(sid)}).delete()")
        # Red-team regressions (10 Oct): the Later menu never follows you to Favorites
        # (a snooze saved there could never wake), and kept/quieted/older lists respect snoozes.
        await pg.click(f"#feed > .item[data-id='{await pg.get_attribute('#feed > .item:has([data-act=later])', 'data-id')}'] [data-act=later]")
        await pg.click('[data-tab="favorites"]:visible'); await pg.wait_for_timeout(300)
        check("Later: menu closes on a tab switch, never offered on Favorites",
              await pg.evaluate("snoozeOpen === null && originTab({ id: 'x' }) === null"))
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(300)
        leak = await pg.evaluate("""(() => {
            const it = allData.monthly[0], id = String(it.id);
            snoozed['kfake'] = { until: new Date(Date.now() + 864e5).toISOString(), tab: 'monthly', item: { ...it, id: 'kfake' } };
            kept.monthly['kfake'] = { item: { ...it, id: 'kfake' }, gone: etDate() };
            const n = carried('monthly').filter((i) => i.id === 'kfake').length;
            delete snoozed['kfake']; delete kept.monthly['kfake']; render();
            return n; })()""")
        check("Later: a snoozed kept post isn't in 'Still unread' (or its Mark these read)", leak == 0, f"{leak}")
        # Red-team round 2 (10 Oct): Wake now on a card today's lists no longer have keeps its copy.
        back = await pg.evaluate("""(() => {
            const it = { ...allData.monthly[0], id: 'wfake2', title: 'Gone from the API' };
            snoozed['wfake2'] = { until: new Date(Date.now() + 864e5).toISOString(), tab: 'monthly', item: it };
            wakeItem({ ...it, _snoozed: snoozed['wfake2'].until });
            const ok = wokeFor('monthly').some((i) => i.id === 'wfake2');
            delete snoozed['wfake2']; col('snoozed').doc('wfake2').delete(); render();
            return ok; })()""")
        check("Later: Wake now brings back a card the API dropped", back)
        o1 = await pg.evaluate("snoozeOptions(new Date(2026, 9, 10, 1, 0)).map((o) => o[0] + '@' + o[1].getDate() + ' ' + o[1].getHours())")
        o2 = await pg.evaluate("snoozeOptions(new Date(2026, 9, 10, 10, 0)).map((o) => o[0])")
        check("Later: after midnight offers this morning, Saturday = today",
              "This morning 7 AM@10 7" in o1 and "Saturday 9 AM (today)@10 9" in o1 and "Next Saturday 9 AM" in o2 and not any("morning" in x for x in o2),
              f"{o1} | {o2}")
        # Podcast this: on AM Reads cards only (yesterday's list when today's isn't out).
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(400)
        if not await pg.locator("#feed .item [data-act=podcast]").count():
            await pg.evaluate("amShowOlder = true; render()")
        pid = await pg.get_attribute("#feed .item:has([data-act=podcast])", "data-id")
        check("Podcast: button on AM Reads cards", bool(pid))
        check("Podcast: not on Reddit cards", await pg.evaluate(
            "(() => { const i = allData.monthly[0]; return !extrasHTML(i).includes('podcast'); })()"))
        check("Podcast: no button without a real link (the Mac could never pull it)", await pg.evaluate(
            "(() => { const i = { ...(allData.ritholtz[0] || { id: 'rth_x' }), url: '' }; return !extrasHTML(i).includes('podcast'); })()"))
        if pid:
            btn = f"#feed .item[data-id='{pid}'] [data-act=podcast]"
            await pg.click(btn); await pg.wait_for_timeout(300)
            check("Podcast: tap = requested", "Podcast requested" in await pg.inner_text(btn), await pg.inner_text(btn))
            await pg.wait_for_timeout(2500)
            await pg.reload()
            await pg.wait_for_function("allData && Object.keys(podcastReq).length", timeout=20000)
            await pg.evaluate("amShowOlder = true; render()")
            check("Podcast: saved to the cloud (after a reload)", "Podcast requested" in await pg.inner_text(btn))
            await pg.click(btn); await pg.wait_for_timeout(300)
            check("Podcast: tap again takes it back", (await pg.inner_text(btn)).strip() == "Podcast")
            # Live status (10 Oct eve): the Mac mirrors writing -> uploaded | failed onto the doc.
            states = await pg.evaluate(f"""(() => {{ const it = findItem({json.dumps(pid)}), k = getSafeId(it), keep = podcastReq[k];
                const out = {{}};
                for (const [st, extra] of [['writing', {{}}], ['uploaded', {{ minutes: '42' }}], ['failed', {{}}]]) {{
                    podcastReq[k] = {{ url: it.url, pulled: 'x', state: st, ...extra }}; out[st] = extrasHTML(it); }}
                if (keep) podcastReq[k] = keep; else delete podcastReq[k];
                return out; }})()""")
            check("Podcast: writing state shows on the card", "Writing the script" in states["writing"], states["writing"][-160:])
            check("Podcast: uploaded = ElevenReader link with minutes",
                  "In ElevenReader ✓ · 42 min" in states["uploaded"] and "elevenreader.io/reader/library?search=" in states["uploaded"],
                  states["uploaded"][-200:])
            q = await pg.evaluate("[ER_SEARCH(\"Tim Cook's Apple . How it works\"), ER_SEARCH('How Everything Became Gambling, Part 2'), ER_SEARCH('Why')]")
            check("Podcast: ElevenReader link searches what the Mac uploads (cut at ' . ', first words)",
                  q == ["https://elevenreader.io/reader/library?search=Tim%20Cook",
                        "https://elevenreader.io/reader/library?search=How%20Everything%20Became%20Gambling",
                        "https://elevenreader.io/reader/library?search=Why"], str(q))
            check("Podcast: failed state shows on the card", "Problem: see Telegram" in states["failed"],
                  states["failed"][-160:])
            # Paywalled (10 Oct): the Mac says needs-paste -> Option 3 link + paste box -> the paste goes to the cloud.
            sid_js = json.dumps(pid)
            await pg.evaluate(f"""(() => {{ const it = findItem({sid_js});
                col('podcast_requests').doc(getSafeId(it)).set({{ id: String(it.id), url: it.url, title: it.title || '',
                    pulled: new Date().toISOString(), state: 'needs-paste' }}); }})()""")
            await pg.wait_for_function(f"(podcastDoc(findItem({sid_js})) || {{}}).state === 'needs-paste'", timeout=10000)
            await pg.evaluate("amShowOlder = true; render()")
            box = f"#feed .item[data-id='{pid}'] .paste-box"
            href = await pg.get_attribute(box + " a", "href")
            url = await pg.evaluate(f"findItem({sid_js}).url")
            check("Paywalled: card shows the Option 3 link", href == "https://archive.is/oldest/" + url.split("#")[0].split("?")[0], href)   # query dropped
            hrefs = await pg.eval_on_selector_all(box + " a", "els => els.map((a) => a.getAttribute('href'))")
            check("Paywalled: paste box has the archive.ph backup too",
                  (href or "").replace("https://archive.is/", "https://archive.ph/", 1) in hrefs and len(hrefs) == 2, str(hrefs))
            await pg.click(box + " [data-act=pasteopen]")
            await pg.fill(box + " textarea", "too short to be an article")
            await pg.click(box + " [data-act=pastesave]"); await pg.wait_for_timeout(300)
            check("Paywalled: a too-short paste is refused", "Only 6 words" in await pg.inner_text("#toast-msg"), await pg.inner_text("#toast-msg"))
            await pg.fill(box + " textarea", "A real paragraph of the article. " * 40)
            await pg.click(box + " [data-act=pastesave]"); await pg.wait_for_timeout(300)
            btn_txt = await pg.inner_text(f"#feed .item[data-id='{pid}'] .extras")
            check("Paywalled: paste sent, card says the Mac picks it up", "Pasted" in btn_txt and await pg.locator(box).count() == 0, btn_txt[:80])
            await pg.wait_for_timeout(2500)
            await pg.reload()
            await pg.wait_for_function(f"allData && (podcastDoc(findItem({sid_js})) || {{}}).state === 'pasted'", timeout=20000)
            n = await pg.evaluate(f"(podcastDoc(findItem({sid_js})).text || '').split(/\\s+/).length")
            check("Paywalled: the paste is saved in the cloud for the Mac", n >= 200, f"{n} words")
            await pg.evaluate(f"col('podcast_requests').doc(getSafeId(findItem({sid_js}))).delete()")
        check("No JS errors (later/podcast)", not errs5, "; ".join(errs5)[:200])
        await ctx.close()

        # ---------- Paywall flag + "From your Favorites" (11 Oct 2026) ----------
        # Fresh browser = fresh ZZE2E sync key: the favorites below never touch the owner's.
        ctx = await b.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
        await ctx.route("https://archive.is/**", lambda r: r.abort())
        await ctx.route("https://archive.ph/**", lambda r: r.abort())
        pg = await ctx.new_page()
        errs6 = []
        pg.on("pageerror", lambda e: errs6.append(str(e)))
        await pg.goto(BASE)
        await pg.wait_for_function("allData && readLoaded && favLoaded", timeout=20000)
        cases = {
            "https://www.nytimes.com/2026/10/04/magazine/x.html": "wall",
            "https://www.nytimes.com/2026/10/04/x.html?unlocked_article_code=1.abc&smid=url-share": "wall",
            "https://www.wsj.com/finance/x?mod=hp_lead_pos7": "wall",
            "https://www.wsj.com/finance/x?reflink=desktopwebshare_permalink&st=6qj7my": "wall",
            "https://www.wsj.com/x?amp%3Breflink=desktopwebshare_permalink&st=1WnK3s": "wall",
            "https://www.washingtonpost.com/health/x/?pwapi_token=eyJ0&utm_source=nextdraft": "wall",
            "https://giftarticle.ft.com/giftarticle/actions/redeem/abc": "wall",
            "https://www.ft.com/content/abc?syn-25a6b1a6=1": "wall",
            "https://blogs.wsj.com/x": "wall",
            "https://notwsj.com/x": "",
            "https://www.theguardian.com/x": "",
            "https://reddit.com/r/x": "",
            "not a url": "",
        }
        got = await pg.evaluate(f"Object.fromEntries({json.dumps(list(cases))}.map((u) => [u, isPaywalled(u) ? 'wall' : '']))")
        bad = {u: (got[u], want) for u, want in cases.items() if got[u] != want}
        check("Paywall: known sites flagged (gift links too: they don't open free), free sites not", not bad, str(bad)[:300])
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(400)
        await pg.evaluate("amShowOlder = true")
        pw_url = "https://www.nytimes.com/2026/10/04/magazine/gambling.html?smid=nytcore-ios-share"
        pw_id = await pg.evaluate(f"""(() => {{ const it = allData.ritholtz.find((i) => isAmRead(i)); if (!it) return null;
            it.url = {json.dumps(pw_url)}; render(); return String(it.id); }})()""")
        check("Paywall: an AM Read to test on", bool(pw_id))
        if pw_id:
            chip = f"#feed .item[data-id='{pw_id}'] .mini-btn.wall"
            href = await pg.get_attribute(chip, "href") if await pg.locator(chip).count() else None
            check("Paywall: card shows the lock + Option 3 link (query dropped)",
                  href == "https://archive.is/oldest/https://www.nytimes.com/2026/10/04/magazine/gambling.html", href)
            async with ctx.expect_page() as popup:
                await pg.click(chip)
            await (await popup.value).close()
            check("Paywall: tapping Option 3 counts as opened, never as read",
                  await pg.evaluate(f"wasOpened(findItem({json.dumps(pw_id)})) && !isRead(findItem({json.dumps(pw_id)}))"))
            # Backup (11 Oct): the same archive at archive.ph, for when archive.is won't load.
            bk = f"#feed .item[data-id='{pw_id}'] [data-act=option3b]"
            bhref = await pg.get_attribute(bk, "href") if await pg.locator(bk).count() else None
            check("Paywall: Backup chip = the same copy on archive.ph",
                  bhref == "https://archive.ph/oldest/https://www.nytimes.com/2026/10/04/magazine/gambling.html", bhref)
            if bhref:
                await pg.evaluate(f"delete opened[{json.dumps(pw_id)}]")
                async with ctx.expect_page() as popup:
                    await pg.click(bk)
                await (await popup.value).close()
                check("Paywall: tapping Backup counts as opened, never as read",
                      await pg.evaluate(f"wasOpened(findItem({json.dumps(pw_id)})) && !isRead(findItem({json.dumps(pw_id)}))"))
            gift_html = await pg.evaluate("paywallHTML({ url: 'https://www.wsj.com/finance/x-efd4c694?reflink=desktopwebshare_permalink&st=6qj7my' })")
            check("Paywall: a gift link gets Option 3 too (gift links don't open free)",
                  'href="https://archive.is/oldest/https://www.wsj.com/finance/x-efd4c694"' in gift_html, gift_html[:160])
            hidden = await pg.evaluate(f"""(() => {{ const it = findItem({json.dumps(pw_id)}), k = getSafeId(it), keep = podcastReq[k];
                podcastReq[k] = {{ url: it.url, pulled: 'x', state: 'needs-paste' }}; const h = extrasHTML(it);
                if (keep) podcastReq[k] = keep; else delete podcastReq[k]; return h; }})()""")
            check("Paywall: no extra chip when the paste box already shows Option 3",
                  "mini-btn wall" not in hidden and "paste-box" in hidden, hidden[-120:])
        # From your Favorites: seed 3 old favorites (+ 1 too new) in this throwaway sync group.
        seed = await pg.evaluate("""(async () => {
            const at = (n) => new Date(Date.now() - n * 864e5).toISOString(), b = db.batch(), out = [];
            for (const [n, days] of [['a', 30], ['b', 10], ['c', 2]]) {
                const f = { id: 'zzfav' + n, title: 'Resurface test ' + n, desc: '', url: 'https://example.com/zz-' + n,
                            meta: '', source: 'Test', domain: 'example.com', date: '', savedAt: at(days) };
                b.set(col('favorites').doc(getSafeId(f)), f); out.push(getSafeId(f));
            }
            const legacy = { id: 'zzfavold', title: 'Legacy favorite', desc: '', url: 'https://example.com/zz-old', meta: '', source: 'Test', domain: '', date: '' };
            b.set(col('favorites').doc(getSafeId(legacy)), legacy); out.push(getSafeId(legacy));
            await b.commit(); return out; })()""")
        await pg.wait_for_function("cloudFavorites.length >= 4", timeout=15000)
        await pg.evaluate("savedAtFill = 'todo'; fillSavedAt()")
        await pg.wait_for_function("savedAtFill !== 'todo' && savedAtFill !== 'running'", timeout=15000)
        legacy_at = await pg.evaluate("(cloudFavorites.find((f) => f.id === 'zzfavold') || {}).savedAt || ''")
        check("Favorites: old ones get savedAt from Firestore's createTime",
              await pg.evaluate("savedAtFill") == "done" and await pg.evaluate(f"Math.abs(Date.now() - Date.parse({json.dumps(legacy_at)})) < 600e3"),
              f"{await pg.evaluate('savedAtFill')} {legacy_at}")
        await pg.click('[data-tab="monthly"]:visible'); await pg.wait_for_timeout(500)
        card = "#feed > .resurface"
        txt = await pg.inner_text(card) if await pg.locator(card).count() else ""
        check("Favorites: the oldest one comes back at the top", "30 days ago" in txt and "Resurface test a" in txt, txt[:80])
        check("Favorites: it's first in the feed and not a feed card (no tick/j-k)",
              await pg.evaluate("document.querySelector('#feed > *').classList.contains('resurface') && !visibleItems.some((i) => i.id === 'zzfava')"))
        await pg.click('[data-tab="ritholtz"]:visible'); await pg.wait_for_timeout(300)
        check("Favorites: same card on the other tabs", "Resurface test a" in (await pg.inner_text(card) if await pg.locator(card).count() else ""))
        await pg.wait_for_timeout(1500)
        stamp = await pg.evaluate(f"col('favorites').doc({json.dumps(seed[0])}).get().then((d) => d.data().resurfacedOn)")
        check("Favorites: today's pick is stamped in the cloud (every device shows the same one)",
              stamp == await pg.evaluate("etDate()"), stamp)
        await pg.click(card + " [data-act=rskeep]"); await pg.wait_for_timeout(300)
        check("Favorites: Keep = card gone", await pg.locator(card).count() == 0)
        await pg.wait_for_timeout(2000)
        await pg.reload()
        await pg.wait_for_function("allData && readLoaded && favLoaded && savedAtFill === 'done'", timeout=20000)
        await pg.wait_for_timeout(500)
        check("Favorites: Keep is saved (no card after a reload, nothing else picked today)", await pg.locator(card).count() == 0)
        # Next day: yesterday's pick waits its 60 days; the next oldest (10 days) comes up.
        await pg.evaluate(f"col('favorites').doc({json.dumps(seed[0])}).update({{ resurfacedOn: dayShift(-1), answeredOn: dayShift(-1) }})")
        await pg.wait_for_selector(card, timeout=10000)
        txt = await pg.inner_text(card)
        check("Favorites: next day brings the next one (too-new ones never)", "10 days ago" in txt and "Resurface test b" in txt, txt[:80])
        await pg.click(card + " [data-act=rsletgo]"); await pg.wait_for_timeout(1500)
        gone = not await pg.evaluate(f"col('favorites').doc({json.dumps(seed[1])}).get().then((d) => d.exists)")
        check("Favorites: Let go removes it from Favorites", gone and await pg.locator(card).count() == 0)
        await pg.click("#toast-undo"); await pg.wait_for_timeout(1500)
        back = await pg.evaluate(f"col('favorites').doc({json.dumps(seed[1])}).get().then((d) => d.exists && d.data().savedAt)")
        check("Favorites: Undo puts it back with its saved date", bool(back) and "Resurface test b" in await pg.inner_text(card), str(back))
        # Undo after un-starring from the feed keeps savedAt too (not reset to now).
        await pg.click('[data-tab="favorites"]:visible'); await pg.wait_for_timeout(400)
        await pg.click(f"#feed > .item[data-id='zzfava'] [data-act=fav]"); await pg.wait_for_timeout(300)
        await pg.click("#toast-undo"); await pg.wait_for_timeout(1500)
        kept_at = await pg.evaluate(f"col('favorites').doc({json.dumps(seed[0])}).get().then((d) => d.exists && d.data().savedAt)")
        check("Favorites: star off + Undo keeps the old saved date", bool(kept_at) and await pg.evaluate(f"daysAgo({json.dumps(kept_at)})") == 30, str(kept_at))
        await pg.evaluate(f"Promise.all({json.dumps(seed)}.map((k) => col('favorites').doc(k).delete()))")
        check("No JS errors (paywall/favorites)", not errs6, "; ".join(errs6)[:200])
        await ctx.close()
        await robustness(b)
        await one_line(b)
        await qol(b)
        await kept_pile(b)
        await zones(b)
        await opened_shared(b)
        await devices(b)
        await read_less(b)
        await shared(b)
        await b.close()
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)

asyncio.run(main())
