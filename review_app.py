import json
import os
import sqlite3
from datetime import datetime, timezone

import requests
from flask import Flask, redirect, render_template_string

BASE = "https://analyst-assessment-production.up.railway.app/api/v1"

from dotenv import load_dotenv
load_dotenv()
TOKEN = os.environ["BH_TOKEN"]

HEADERS = {"Authorization": f"Bearer {TOKEN}"}
BELLHAVEN_NAME = "Bellhaven Senior Living (Parent Account)"

app = Flask(__name__)


# ---------- database ----------
def db():
    con = sqlite3.connect("proposals.db")
    con.row_factory = sqlite3.Row
    return con


def init_db():
    con = db()
    cols = [r["name"] for r in con.execute("PRAGMA table_info(proposals)")]
    for c in ("result", "last_error"):
        if c not in cols:
            con.execute(f"ALTER TABLE proposals ADD COLUMN {c} TEXT")
    con.commit()
    con.close()


# ---------- CRM calls ----------
def money(x):
    try:
        return float(str(x or 0).replace("$", "").replace(",", ""))
    except ValueError:
        return 0.0


def billing_history(a):
    return money(a.get("lifetime_revenue")) > 0 and money(a.get("outstanding_ar")) > 0


def api(method, path, **kwargs):
    r = requests.request(method, BASE + path, headers=HEADERS, timeout=30, **kwargs)
    try:
        body = r.json()
    except ValueError:
        body = r.text
    return r.status_code, body


def get_account(account_id):
    code, body = api("GET", f"/accounts/{account_id}")
    if code != 200 or not isinstance(body, dict):
        raise RuntimeError(f"Could not read account {account_id}: {code} {body}")
    data = body.get("data")
    return data if isinstance(data, dict) else body


def patch_account(account_id, changes):
    code, body = api("PATCH", f"/accounts/{account_id}", json=changes)
    if code != 200:
        raise RuntimeError(f"CRM refused the update ({code}): {body}")


def create_account(payload):
    code, body = api("POST", "/accounts", json=payload)
    if code not in (200, 201) or not isinstance(body, dict):
        raise RuntimeError(f"CRM refused the new account ({code}): {body}")
    data = body.get("data")
    new_id = body.get("account_id") or (data.get("account_id") if isinstance(data, dict) else None)
    if not new_id:
        raise RuntimeError(f"Account was created but no id was found in the response: {body}")
    return new_id


def save_result(con, key, result):
    con.execute("UPDATE proposals SET result=? WHERE key=?", (json.dumps(result), key))
    con.commit()


# ---------- applying an approved proposal ----------
def apply_proposal(row, con):
    ptype = row["type"]
    changes = json.loads(row["changes"])
    result = json.loads(row["result"] or "{}")

    if ptype in ("UPDATE", "DUPLICATE", "ORPHAN", "CHOW_LINK"):
        acc = get_account(row["target"])
        if "parent_id" in changes and billing_history(acc):
            raise RuntimeError(
                "SOP STOP: this account now has revenue AND outstanding AR, so its parent must "
                "not change. Reject this proposal and re-run build_proposals.py.")
        patch_account(row["target"], changes)

    elif ptype == "CREATE":
        new_id = result.get("new_account_id")
        if not new_id:
            new_id = create_account(changes)
            result["new_account_id"] = new_id
            save_result(con, row["key"], result)

    elif ptype == "CHOW":
        old_id = changes["old_account_id"]
        old = get_account(old_id)
        if not billing_history(old):
            raise RuntimeError(
                "This account no longer has both revenue and AR, so the SOP outcome would be "
                "different. Reject this proposal and re-run build_proposals.py.")
        new_id = result.get("new_account_id")
        if not new_id:
            new_id = create_account(changes["new_account"])
            result["new_account_id"] = new_id
            save_result(con, row["key"], result)
        patch_account(old_id, {"chow_current_account": new_id})

    else:
        raise RuntimeError(f"Unknown proposal type: {ptype}")


# ---------- what the page shows ----------
def view_rows(row):
    changes = json.loads(row["changes"])
    ev = json.loads(row["evidence"])
    crm = ev.get("crm") or {}
    rows = []

    def shown(k, v):
        return BELLHAVEN_NAME if k == "parent_id" else v

    if row["type"] == "CREATE":
        for k, v in changes.items():
            rows.append((k, "(new account)", shown(k, v)))
    elif row["type"] == "CHOW":
        rows.append(("OLD account", f'{crm.get("name")} ({changes["old_account_id"]})',
                     "stays exactly as it is; chow_current_account is set to the new account"))
        for k, v in changes["new_account"].items():
            rows.append((k, "(new account)", shown(k, v)))
    else:
        for k, v in changes.items():
            cur = crm.get("parent_name") if k == "parent_id" else crm.get(k)
            rows.append((k, cur if cur not in (None, "") else "(empty)", shown(k, v)))
    return rows


PAGE = """
<!doctype html>
<title>Bellhaven review</title>
<style>
 body{font-family:system-ui,Arial,sans-serif;max-width:900px;margin:20px auto;padding:0 12px;color:#222}
 .card{border:1px solid #ccc;border-radius:8px;padding:12px 14px;margin:14px 0}
 .tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;background:#eee;margin-right:6px}
 .low{background:#fde2e2}.medium{background:#fff3cd}.high{background:#dff5e1}
 table{border-collapse:collapse;width:100%;margin:8px 0}
 td,th{border:1px solid #ddd;padding:4px 8px;text-align:left;font-size:14px;vertical-align:top}
 .err{background:#fde2e2;padding:8px;border-radius:6px;margin:8px 0}
 button{padding:6px 14px;margin-right:8px;cursor:pointer}
 pre{background:#f6f6f6;padding:8px;overflow:auto;font-size:12px}
</style>
<h1>Bellhaven review queue</h1>
<p>Pending: {{ pending|length }} | Applied: {{ counts.get('applied', 0) }} | Rejected: {{ counts.get('rejected', 0) }}</p>

{% for p in pending %}
<div class="card">
  <span class="tag">{{ p.type }}</span><span class="tag {{ p.confidence }}">{{ p.confidence }} confidence</span>
  <b>{{ p.title }}</b>
  <ul>{% for r in p.reasons %}<li>{{ r }}</li>{% endfor %}</ul>
  <table>
    <tr><th>Field</th><th>Now in CRM</th><th>Proposed</th></tr>
    {% for f, cur, new in p.rows %}<tr><td>{{ f }}</td><td>{{ cur }}</td><td>{{ new }}</td></tr>{% endfor %}
  </table>
  {% if p.error %}<div class="err"><b>Last attempt failed:</b> {{ p.error }}</div>{% endif %}
  <details><summary>Full evidence</summary><pre>{{ p.evidence }}</pre></details>
  <form method="post" action="/decide/{{ p.key }}/approve" style="display:inline"><button>Approve</button></form>
  <form method="post" action="/decide/{{ p.key }}/reject" style="display:inline"><button>Reject</button></form>
</div>
{% else %}
<p><b>Nothing pending.</b></p>
{% endfor %}

<h2>Decided</h2>
<table>
  <tr><th>Status</th><th>Type</th><th>Proposal</th><th>When</th></tr>
  {% for d in decided %}<tr><td>{{ d.status }}</td><td>{{ d.type }}</td><td>{{ d.title }}</td><td>{{ d.decided_at }}</td></tr>{% endfor %}
</table>
"""


@app.route("/")
def index():
    con = db()
    pending, decided, counts = [], [], {}
    for row in con.execute("SELECT * FROM proposals ORDER BY type, title"):
        counts[row["status"]] = counts.get(row["status"], 0) + 1
        if row["status"] == "pending":
            ev = json.loads(row["evidence"])
            pending.append({
                "key": row["key"], "type": row["type"], "title": row["title"],
                "confidence": row["confidence"], "reasons": ev.get("reasons", []),
                "rows": view_rows(row), "error": row["last_error"],
                "evidence": json.dumps(ev, indent=2),
            })
        else:
            decided.append(row)
    con.close()
    return render_template_string(PAGE, pending=pending, decided=decided, counts=counts)


@app.route("/decide/<key>/<action>", methods=["POST"])
def decide(key, action):
    con = db()
    row = con.execute("SELECT * FROM proposals WHERE key=?", (key,)).fetchone()
    if row is None or row["status"] != "pending":
        con.close()
        return redirect("/")
    now = datetime.now(timezone.utc).isoformat()
    if action == "reject":
        con.execute("UPDATE proposals SET status='rejected', decided_at=?, last_error=NULL WHERE key=?",
                    (now, key))
    elif action == "approve":
        try:
            apply_proposal(row, con)
            con.execute("UPDATE proposals SET status='applied', decided_at=?, last_error=NULL WHERE key=?",
                        (now, key))
        except Exception as e:
            con.execute("UPDATE proposals SET last_error=? WHERE key=?", (str(e), key))
    con.commit()
    con.close()
    return redirect("/")


if __name__ == "__main__":
    init_db()
    app.run(port=5000)