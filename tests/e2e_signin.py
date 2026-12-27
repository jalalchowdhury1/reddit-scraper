"""Google sign-in on the real page, with a FAKE Firebase (27 Dec 2026). No Google, no Firestore:
the gstatic Firebase scripts are swapped for a stand-in, so nothing reaches his database.

usage: python3 tests/e2e_signin.py [base_url]     (default http://localhost:8791)
  local: .venv/bin/uvicorn server:app --host 127.0.0.1 --port 8791, then run this
Needs Playwright (/opt/homebrew/bin/python3 has it). Exit 1 = a check failed.
"""
import sys, asyncio
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8791"
ONE_LINE = "(s) => { const e = document.querySelector(s); return e.getBoundingClientRect().height <= 1.6 * parseFloat(getComputedStyle(e).fontSize) + 1; }"
# localStorage 'fakeUser' = the user Firebase restores on load ('google' or none); window.calls = what the page asked.
FAKE = """
window.calls = [];
const user = (anon) => ({ isAnonymous: anon, getIdToken: async () => 'x' });
const snap = { forEach() {}, docChanges: () => [], metadata: { fromCache: false } };
const ref = () => ({ collection: ref, doc: ref, onSnapshot: (a, b) => { (typeof a === 'function' ? a : b)(snap); return () => {}; },
                    set: async () => {}, update: async () => {}, delete: async () => {}, get: async () => snap });
window.firebase = {
  initializeApp() {},
  firestore: Object.assign(() => ({ enablePersistence: async () => {}, collection: ref, batch: () => ({ set() {}, delete() {}, commit: async () => {} }) }),
                           { FieldValue: { delete: () => null, serverTimestamp: () => null } }),
  auth: Object.assign(() => ({
    currentUser: null,
    onAuthStateChanged(f) { calls.push('restore'); setTimeout(() => f(localStorage.getItem('fakeUser') === 'google' ? user(false) : null)); return () => {}; },
    signInAnonymously: async () => { calls.push('anonymous'); return { user: user(true) }; },
    signInWithPopup: async (p) => { calls.push('popup:' + p.id); localStorage.setItem('fakeUser', 'google'); return { user: user(false) }; },
  }), { GoogleAuthProvider: function () { this.id = 'google.com'; } }),
};
"""
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


async def page(b, **kw):
    ctx = await b.new_context(**kw)
    await ctx.route("**/firebasejs/**", lambda r: r.fulfill(
        body=FAKE if "firebase-app" in r.request.url else "", content_type="text/javascript",
        headers={"Access-Control-Allow-Origin": "*"}))
    pg = await ctx.new_page()
    await pg.goto(BASE, wait_until="domcontentloaded")
    await pg.wait_for_function("!document.getElementById('btn-signin').hidden", timeout=15000)
    return pg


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
        check("signed in: no anonymous login on load", await pg.evaluate("calls") == ["restore"], await pg.evaluate("calls"))
        check("signed in: the sync key is unchanged (data stays where it is)",
              await pg.evaluate("localStorage.getItem('dailyReaderSyncKey') === document.getElementById('sync-key').textContent"))
        desk = await page(b, viewport={"width": 1440, "height": 900})
        check("desktop: the sign-in button stays on one line", await desk.evaluate(ONE_LINE, "#btn-signin"))
        await b.close()
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)

asyncio.run(main())
