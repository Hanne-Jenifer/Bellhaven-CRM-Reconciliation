import json
import re
import sqlite3
import hashlib
from datetime import datetime, timezone
from rapidfuzz import fuzz

BELLHAVEN = "0015QAPLGS3FVYEEEM"

REPLACEMENTS = {
    "street": "st", "road": "rd", "avenue": "ave", "drive": "dr",
    "lane": "ln", "boulevard": "blvd", "court": "ct", "circle": "cir",
    "highway": "hwy", "place": "pl",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
}


def norm_street(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return " ".join(REPLACEMENTS.get(w, w) for w in s.split())


def norm_zip(z):
    return (z or "").strip()[:5]


def norm_name(s):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return " ".join(w for w in s.split() if w != "the")


def key(street, zip_code):
    return (norm_street(street), norm_zip(zip_code))


def money(x):
    try:
        return float(str(x or 0).replace("$", "").replace(",", ""))
    except ValueError:
        return 0.0


def billing_history(a):
    """SOP: revenue history AND outstanding AR greater than zero."""
    return money(a.get("lifetime_revenue")) > 0 and money(a.get("outstanding_ar")) > 0


def same(x, y):
    return (x or "").strip().lower() == (y or "").strip().lower()


def snapshot(a):
    fields = ["account_id", "name", "parent_name", "billing_street", "billing_city",
              "billing_state", "billing_zip", "status", "lifetime_revenue",
              "outstanding_ar", "note"]
    return {f: a.get(f) for f in fields}


def nochange(a, changes):
    return all((a.get(k) or "") == (v or "") for k, v in changes.items())


with open("locations.json") as f:
    locations = json.load(f)
with open("crm_accounts.json") as f:
    accounts = json.load(f)

# Accounts already handled (superseded by a CHOW, or marked duplicate) are ignored
pool = [a for a in accounts
        if not a.get("chow_current_account") and not a.get("duplicate_of_account")]
pool_by_key = {}
for a in pool:
    pool_by_key.setdefault(key(a.get("billing_street"), a.get("billing_zip")), []).append(a)

proposals = []


def add(ptype, target, title, changes, evidence, confidence):
    raw = json.dumps([ptype, target, changes], sort_keys=True)
    k = hashlib.sha1(raw.encode()).hexdigest()[:16]
    proposals.append({"key": k, "type": ptype, "target": target, "title": title,
                      "changes": changes, "evidence": evidence, "confidence": confidence})


CARE_MAP = {
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
}


def care_type_for(loc):
    """Only translate a single offering. With several offerings we do not guess."""
    offers = loc.get("care_offerings") or []
    if len(offers) == 1:
        return CARE_MAP.get(offers[0])
    return None


def new_account_payload(loc):
    payload = {"name": loc["name"], "parent_id": BELLHAVEN, "billing_street": loc["street"],
               "billing_city": loc["city"], "billing_state": loc["state"],
               "billing_zip": loc["zip"], "status": "Active"}
    care = care_type_for(loc)
    if care:
        payload["care_type"] = care
    return payload

def plan_account(a, loc, reasons, confidence):
    """Compare one CRM account with its website location and propose fixes."""
    changes = {}
    if fuzz.ratio(norm_name(loc["name"]), norm_name(a.get("name"))) < 90:
        changes["name"] = loc["name"]
        reasons.append(f'Name differs: CRM "{a.get("name")}" vs website "{loc["name"]}"')
    if norm_street(a.get("billing_street")) != norm_street(loc["street"]):
        changes["billing_street"] = loc["street"]
        reasons.append(f'Street differs: CRM "{a.get("billing_street")}" vs website "{loc["street"]}"')
    if norm_zip(a.get("billing_zip")) != loc["zip"]:
        changes["billing_zip"] = loc["zip"]
        reasons.append(f'Zip differs: CRM "{a.get("billing_zip")}" vs website "{loc["zip"]}"')
    if not same(a.get("billing_city"), loc["city"]):
        changes["billing_city"] = loc["city"]
        reasons.append("City differs")
    if not same(a.get("billing_state"), loc["state"]):
        changes["billing_state"] = loc["state"]
        reasons.append("State differs")
    if a.get("status") != "Active":
        changes["status"] = "Active"
        reasons.append(f'Status is {a.get("status")} but the location is on the website')

    rev, ar = money(a.get("lifetime_revenue")), money(a.get("outstanding_ar"))
    if a.get("parent_id") != BELLHAVEN:
        if billing_history(a):
            reasons.append(
                f'Parent is {a.get("parent_name") or "none"}, website says Bellhaven. '
                f'Revenue {rev} and AR {ar} are both above zero, so SOP applies: keep the old '
                f'account unchanged, create a new account under Bellhaven, and link the old '
                f'one with chow_current_account.')
            add("CHOW", a["account_id"], f'Change of ownership: {loc["name"]}',
                {"old_account_id": a["account_id"], "new_account": new_account_payload(loc)},
                {"website": loc, "crm": snapshot(a), "reasons": reasons}, confidence)
            return
        changes["parent_id"] = BELLHAVEN
        reasons.append(
            f'Parent is {a.get("parent_name") or "none"}, website says Bellhaven. '
            f'Revenue {rev}, AR {ar}: no billing hold, so re-parent the existing account.')

    if changes and not nochange(a, changes):
        add("UPDATE", a["account_id"], f'Update account: {loc["name"]}', changes,
            {"website": loc, "crm": snapshot(a), "reasons": reasons}, confidence)


handled = set()
unmatched = []

# PASS 1: match by address + zip
for loc in locations:
    found = pool_by_key.get(key(loc["street"], loc["zip"]), [])
    if len(found) == 1:
        handled.add(found[0]["account_id"])
        plan_account(found[0], loc, ["Matched by address + zip"], "high")
    elif len(found) > 1:
        for a in found:
            handled.add(a["account_id"])
        survivor = min(found, key=lambda a: (a.get("parent_id") != BELLHAVEN,
                                             -money(a.get("lifetime_revenue")),
                                             a["account_id"]))
        losers = [a for a in found if a is not survivor]
        clear = survivor.get("parent_id") == BELLHAVEN and all(
            l.get("parent_id") != BELLHAVEN for l in losers)
        conf = "high" if clear else "low"
        why = (f'{len(found)} accounts share this address. Survivor chosen by rule: '
               f'(1) already under Bellhaven, (2) higher revenue, (3) lowest account id.')
        plan_account(survivor, loc, [why], conf)
        for l in losers:
            if billing_history(l):
                changes = {"status": "Needs Review",
                           "note": f"Possible duplicate of {survivor['account_id']}, but it has "
                                   f"billing history. Billing team to review."}
            else:
                changes = {"duplicate_of_account": survivor["account_id"], "status": "Inactive"}
            if not nochange(l, changes):
                add("DUPLICATE", l["account_id"], f'Duplicate of {survivor["name"]}', changes,
                    {"website": loc, "crm": snapshot(l), "survivor": snapshot(survivor),
                     "reasons": [why, "Same address and zip as the survivor."]}, conf)
    else:
        unmatched.append(loc)

# PASS 2: locations with no account at that address
for loc in unmatched:
    candidates = [a for a in pool if a["account_id"] not in handled]
    fix = None
    for a in candidates:
        if (fuzz.ratio(norm_name(loc["name"]), norm_name(a.get("name"))) >= 90
                and same(a.get("billing_city"), loc["city"])
                and same(a.get("billing_state"), loc["state"])):
            fix = a
            break
    if fix:
        handled.add(fix["account_id"])
        plan_account(fix, loc, ["No account at this address, but same name and city exist, "
                                "so the CRM address looks wrong"], "high")
        continue
    similar = [a for a in candidates
               if norm_zip(a.get("billing_zip")) == loc["zip"]
               or fuzz.ratio(norm_name(loc["name"]), norm_name(a.get("name"))) >= 85]
    reasons = ["No CRM account at this address, and no account with the same name in the same city"]
    if similar:
        reasons.append("Some similar accounts exist, so a person should confirm this is a new location")
    add("CREATE", loc["url"], f'Create account: {loc["name"]}', new_account_payload(loc),
        {"website": loc, "similar_accounts": [snapshot(a) for a in similar], "reasons": reasons},
        "low" if similar else "high")

# PASS 3: Bellhaven accounts that are not on the website
for a in pool:
    if a.get("parent_id") != BELLHAVEN or a["account_id"] in handled:
        continue
    others = [b for b in pool_by_key.get(key(a.get("billing_street"), a.get("billing_zip")), [])
              if b["account_id"] != a["account_id"] and b.get("parent_id") != BELLHAVEN]
    if billing_history(a) and others:
        o = others[0]
        add("CHOW_LINK", a["account_id"], f'Link old account to new owner: {a["name"]}',
            {"chow_current_account": o["account_id"]},
            {"crm": snapshot(a), "possible_new_owner_account": snapshot(o),
             "reasons": ["Not on the Bellhaven website",
                         "Has revenue and AR, so the account must stay as it is",
                         f'Another account ({o["name"]}, {o.get("parent_name")}) exists at the same address']},
            "medium")
    else:
        if billing_history(a):
            note = ("Not on Bellhaven website. Has revenue and open AR: billing team must review. "
                    "Do not deactivate or re-parent.")
        else:
            note = "Not listed on Bellhaven website. Please verify whether this facility closed or was sold."
        changes = {"status": "Needs Review", "note": note}
        if not nochange(a, changes):
            add("ORPHAN", a["account_id"], f'Not on website: {a["name"]}', changes,
                {"crm": snapshot(a), "reasons": ["Under the Bellhaven parent but not listed on the website"]},
                "medium")

# Save to the database. INSERT OR IGNORE skips proposals we already have.
db = sqlite3.connect("proposals.db")
db.execute("""CREATE TABLE IF NOT EXISTS proposals (
    key TEXT PRIMARY KEY, type TEXT, target TEXT, title TEXT,
    changes TEXT, evidence TEXT, confidence TEXT,
    status TEXT DEFAULT 'pending', created_at TEXT, decided_at TEXT)""")

now = datetime.now(timezone.utc).isoformat()
new_ones = []
for p in proposals:
    cur = db.execute(
        "INSERT OR IGNORE INTO proposals (key,type,target,title,changes,evidence,confidence,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (p["key"], p["type"], p["target"], p["title"], json.dumps(p["changes"]),
         json.dumps(p["evidence"]), p["confidence"], now))
    if cur.rowcount:
        new_ones.append(p)
db.commit()

print("Proposals computed:", len(proposals))
print("NEW this run:", len(new_ones))
print("Already in database (skipped):", len(proposals) - len(new_ones))
print("\nNew proposals by type:")
counts = {}
for p in new_ones:
    counts[p["type"]] = counts.get(p["type"], 0) + 1
for t, n in counts.items():
    print("  ", t, n)
print()
for p in new_ones:
    print(f'[{p["confidence"]:6}] {p["type"]:9} {p["title"]}')