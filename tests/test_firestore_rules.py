"""firestore.rules (27 Dec 2026): only his Google account + the Mac's own login, plus the ZZE2E test
sandbox. Text checks only (no emulator on the Mac); the console's Rules Playground is the real test."""
import re
from pathlib import Path

RULES = (Path(__file__).resolve().parent.parent / "firestore.rules").read_text()
ALLOWS = re.findall(r"allow ([\w, ]+): if (.+?);", RULES)


def test_every_allow_needs_the_owner_or_a_test_key():
    assert ALLOWS and all("owner()" in cond or "key.matches('ZZE2E" in cond for _, cond in ALLOWS), ALLOWS


def test_owner_is_two_fixed_uids_not_any_login():
    owner = re.search(r"function owner\(\) \{\s*return (.+?);", RULES, re.S).group(1)
    assert re.fullmatch(r"request\.auth != null && request\.auth\.uid in \['[^']+', '[^']+'\]", owner), owner


def test_the_test_sandbox_is_only_zze2e_keys():
    assert re.search(r"match /sync_groups/\{key\}/\{rest=\*\*\} \{\s*allow read, write: if request\.auth != null "
                     r"&& key\.matches\('ZZE2E\[A-Z0-9\]\{1,8\}'\);", RULES)


def test_the_page_uses_only_covered_paths():
    """The page's top-level collections: sync_groups (owner + the ZZE2E sandbox, its sync_state too) and
    sync_config, which only the owner can reach and the page only reads (27 Dec 2026, one key per account)."""
    page = (Path(__file__).resolve().parent.parent / "templates" / "index.html").read_text()
    assert set(re.findall(r"db\.collection\('(\w+)'\)", page)) == {"sync_groups", "sync_config"}
    assert re.findall(r"sync_config'\)\.doc\('main'\)\.\w+", page) == ["sync_config').doc('main').get"]   # read, never written
    assert "match /{path=**} {\n      allow read, write: if owner();" in RULES   # sync_config: owner only
