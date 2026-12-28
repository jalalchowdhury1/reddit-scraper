"""Google sign-in on the real page, with a FAKE Firebase (27 Dec 2026). No Google, no Firestore:
the gstatic Firebase scripts are swapped for a stand-in, so nothing reaches his database.

usage: python3 tests/e2e_signin.py [base_url]     (default http://localhost:8791)
  local: .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8791, then run this
Needs Playwright (/opt/homebrew/bin/python3 has it). Exit 1 = a check failed.
"""
import sys, os, asyncio
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8791"
SHOTS = os.environ.get("SHOTS", "/tmp/")   # where the footer screenshots go
ONE_LINE = "(s) => { const e = document.querySelector(s); return e.getBoundingClientRect().height <= 1.6 * parseFloat(getComputedStyle(e).fontSize) + 1; }"
# localStorage 'fakeUser' = the user Firebase restores on load ('google' or none); window.calls = what the page asked.
# localStorage 'fakeDb' = the fake database ({'sync_groups/K/read_posts/ID': data}); 'fakeCommits' = sizes of every
# batch committed ('read_posts:400'), across reloads; sessionStorage 'loads' = page loads in this tab (counts reloads).
FAKE = """(() => {   // own scope: the page has its own db, ref ...
window.calls = [];
const user = (anon) => ({ isAnonymous: anon, getIdToken: async () => 'x' });
const db = () => JSON.parse(localStorage.getItem('fakeDb') || '{}');
const save = (d) => localStorage.setItem('fakeDb', JSON.stringify(d));
const isCol = (p) => p.split('/').length % 2 === 1;
const docSnap = (p, d = db()) => ({ id: p.split('/').pop(), exists: p in d, data: () => d[p] });
const colSnap = (p) => { const d = db(); const ds = Object.keys(d).filter((k) => k.startsWith(p + '/') && !k.slice(p.length + 1).includes('/')).map((k) => docSnap(k, d));
  return { forEach: (f) => ds.forEach(f), docChanges: () => [], metadata: { fromCache: false } }; };
const write = (p, v, o) => { const d = db(); d[p] = o && o.merge ? Object.assign(d[p] || {}, v) : v; save(d); };
const ref = (p) => ({ path: p, collection: (n) => ref(p ? p + '/' + n : n), doc: (n) => ref(p + '/' + n), where: () => ref(p),
  onSnapshot: (...a) => { a.find((x) => typeof x === 'function')(isCol(p) ? colSnap(p) : docSnap(p)); return () => {}; },
  get: async () => { calls.push('get:' + p); return isCol(p) ? colSnap(p) : docSnap(p); },
  set: async (v, o) => write(p, v, o), update: async (v) => write(p, v, { merge: true }), delete: async () => { const d = db(); delete d[p]; save(d); } });
window.firebase = {
  initializeApp() {},
  firestore: Object.assign(() => ({ enablePersistence: async () => {}, collection: (n) => ref(n), batch: () => {
      const ops = [];
      return { set: (r, v, o) => ops.push([r.path, () => write(r.path, v, o)]), delete: (r) => ops.push([r.path, () => { const d = db(); delete d[r.path]; save(d); }]),
               commit: async () => { ops.forEach((o) => o[1]()); if (ops.length) localStorage.setItem('fakeCommits', JSON.stringify([...JSON.parse(localStorage.getItem('fakeCommits') || '[]'), ops[0][0].split('/')[2] + ':' + ops.length])); } };
    } }), { FieldValue: { delete: () => null, serverTimestamp: () => null } }),
  auth: Object.assign(() => ({
    currentUser: null,
    onAuthStateChanged(f) { calls.push('restore'); setTimeout(() => f(localStorage.getItem('fakeUser') === 'google' ? user(false) : null)); return () => {}; },
    signInAnonymously: async () => { calls.push('anonymous'); return { user: user(true) }; },
    signInWithPopup: async (p) => { calls.push('popup:' + p.id); localStorage.setItem('fakeUser', 'google'); return { user: user(false) }; },
  }), { GoogleAuthProvider: function () { this.id = 'google.com'; } }),
};
})();
"""
# A browser that can't keep the main key (some private modes): the page must not reload forever.
NO_SAVE = """sessionStorage.loads = +(sessionStorage.loads || 0) + 1;
if (localStorage.getItem('fakeNoSave')) { const set = Storage.prototype.setItem;
  Storage.prototype.setItem = function (k, v) { if (k === 'dailyReaderSyncKey' && v === 'MAINK1') throw new Error('quota'); return set.call(this, k, v); }; }"""
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


async def page(b, **kw):
    ctx = await b.new_context(**kw)
    await ctx.add_init_script(NO_SAVE)
    await ctx.route("**/firebasejs/**", lambda r: r.fulfill(
        body=FAKE if "firebase-app" in r.request.url else "", content_type="text/javascript",
        headers={"Access-Control-Allow-Origin": "*"}))
    pg = await ctx.new_page()
    await pg.goto(BASE, wait_until="domcontentloaded")
    await pg.wait_for_function("!document.getElementById('btn-signin').hidden", timeout=15000)
    return pg


async def signed_in_load(pg, db, no_save=False):
    """This browser's key + db + Google signed in, then one load; returns when the page is settled."""
    await pg.evaluate("""([db, noSave]) => { const k = localStorage.getItem('dailyReaderSyncKey');
        localStorage.setItem('fakeDb', JSON.stringify(db(k))); localStorage.setItem('fakeUser', 'google');
        localStorage.removeItem('fakeCommits'); localStorage.removeItem('dr_prev_key');
        if (noSave) localStorage.setItem('fakeNoSave', '1'); else localStorage.removeItem('fakeNoSave');
        sessionStorage.loads = 0; }""".replace("db(k)", db), [None, no_save])
    await pg.reload(wait_until="domcontentloaded")
    await pg.wait_for_function("!document.getElementById('btn-signin').hidden", timeout=15000)
    await pg.wait_for_timeout(2500)   # time for a second (looping) reload to show itself
    return await pg.evaluate("({ loads: +sessionStorage.loads, key: localStorage.getItem('dailyReaderSyncKey'), calls,"
                             " db: JSON.parse(localStorage.getItem('fakeDb')), commits: JSON.parse(localStorage.getItem('fakeCommits') || '[]'),"
                             " link: !document.getElementById('link-wrap').hidden, shown: document.getElementById('sync-key').textContent })")


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True, args=["--disable-features=MacAppCodeSignClone"])
        pg = await page(b, viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        btn = pg.locator("#btn-signin")
        check("not signed in: the old anonymous login still runs (works until the rules are locked)",
              await pg.evaluate("calls") == ["restore", "anonymous"], await pg.evaluate("calls"))
        check("not signed in: footer offers Sign in with Google", await btn.inner_text() == "Sign in with Google"
              and await btn.is_enabled(), await btn.inner_text())
        check("phone: the sign-in button stays on one line", await pg.evaluate(ONE_LINE, "#btn-signin"))
        check("phone: the sync key line stays on one line", await pg.evaluate(ONE_LINE, "footer > span:first-child"))
        async with pg.expect_navigation():
            await btn.click()
        await pg.wait_for_function("!document.getElementById('btn-signin').hidden", timeout=15000)
        check("tap = Google popup, then the page reloads signed in", await btn.inner_text() == "Signed in with Google"
              and not await btn.is_enabled(), await btn.inner_text())
        check("signed in: no anonymous login on load", "anonymous" not in await pg.evaluate("calls"), await pg.evaluate("calls"))
        check("signed in: the sync key is unchanged (data stays where it is)",
              await pg.evaluate("localStorage.getItem('dailyReaderSyncKey') === document.getElementById('sync-key').textContent"))
        # ---- one key per account (sync_config/main) ----
        anon = await page(b, viewport={"width": 390, "height": 844})
        check("anonymous: sync_config is never read", not any("sync_config" in c for c in await anon.evaluate("calls")), await anon.evaluate("calls"))
        check("anonymous: Link another device still shows", await anon.is_visible("#btn-link"))
        await anon.close()
        r = await signed_in_load(pg, "({})")
        check("signed in, no sync_config doc: key unchanged, no reload", r["loads"] == 1 and r["key"] == r["shown"]
              and "get:sync_config/main" in r["calls"], f"{r['loads']} loads, {r['calls']}")
        check("signed in: Link another device is hidden, the sync key stays", not r["link"] and len(r["shown"]) == 6, r["shown"])
        check("phone, signed in: the sync key line stays on one line", await pg.evaluate(ONE_LINE, "footer > span:first-child"))
        for bad in ("'abc'", "'abcdef'", "12", "'TOOLONG1'"):
            k0 = await pg.evaluate("localStorage.getItem('dailyReaderSyncKey')")
            r = await signed_in_load(pg, "({'sync_config/main': {key: %s}})" % bad)
            check(f"signed in, sync_config key {bad}: nothing happens", r["loads"] == 1 and r["key"] == k0, f"{r['loads']} loads, {r['key']}")
        k0 = await pg.evaluate("localStorage.getItem('dailyReaderSyncKey')")
        r = await signed_in_load(pg, "({'sync_config/main': {key: k}})")
        check("signed in, main key = this key: nothing copied, no reload", r["loads"] == 1 and r["key"] == k0 and not any(c.split(":")[0] in ("read_posts", "favorites", "snoozed") for c in r["commits"]), f"{r['loads']} loads, {r['commits']}")
        # Main key differs: 450 ticks (two batches), a favorite and a snooze come along; what main has stays.
        seed = """(() => { const o = {'sync_config/main': {key: 'MAINK1'}};
            for (let i = 0; i < 450; i++) o['sync_groups/' + k + '/read_posts/p' + i] = {readAt: 'old'};
            o['sync_groups/MAINK1/read_posts/p0'] = {readAt: 'main'};
            o['sync_groups/' + k + '/favorites/f1'] = {title: 'fav'}; o['sync_groups/' + k + '/snoozed/s1'] = {until: 'x', item: {}};
            return o; })()"""
        r = await signed_in_load(pg, seed, no_save=True)
        check("main key differs but this browser can't save it: no reload, old key kept", r["loads"] == 1 and r["key"] == k0, f"{r['loads']} loads, {r['key']}")
        r = await signed_in_load(pg, seed)
        d = r["db"]
        main_reads = sorted(k.split("/")[-1] for k in d if k.startswith("sync_groups/MAINK1/read_posts/"))
        check("main key differs: key adopted after exactly ONE reload, no loop", r["loads"] == 2 and r["key"] == "MAINK1" == r["shown"], f"{r['loads']} loads, {r['key']}")
        check("main key differs: every old tick, favorite and snooze copied", len(main_reads) == 450
              and "sync_groups/MAINK1/favorites/f1" in d and "sync_groups/MAINK1/snoozed/s1" in d, f"{len(main_reads)} ticks")
        check("main key differs: what main already had is not overwritten", d["sync_groups/MAINK1/read_posts/p0"] == {"readAt": "main"})
        check("main key differs: nothing deleted from the old key", sum(k.startswith(f"sync_groups/{k0}/read_posts/") for k in d) == 450)
        check("main key differs: batches of at most 400 writes", sorted(int(c[11:]) for c in r["commits"] if c.startswith("read_posts:")) == [49, 400], str(r["commits"]))
        check("after the move: no 'Switched from' Undo toast", "Switched from" not in await pg.inner_text("#toast-msg"))
        await pg.screenshot(path=SHOTS + "signed-in-390.png", full_page=False)
        desk = await page(b, viewport={"width": 1440, "height": 900})
        check("desktop: the sign-in button stays on one line", await desk.evaluate(ONE_LINE, "#btn-signin"))
        r = await signed_in_load(desk, "({'sync_config/main': {key: 'MAINK2'}})")
        check("desktop, signed in: the footer key line stays on one line", r["key"] == "MAINK2" and not r["link"]
              and await desk.evaluate(ONE_LINE, "footer > span:first-child"), r["key"])
        await desk.evaluate("document.getElementById('footer').scrollIntoView()")
        await desk.screenshot(path=SHOTS + "signed-in-1440.png")
        await b.close()
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)

asyncio.run(main())
