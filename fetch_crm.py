import os
import json
import requests
from dotenv import load_dotenv

load_dotenv()
BASE = "https://analyst-assessment-production.up.railway.app/api/v1"
TOKEN = os.environ["BH_TOKEN"]
headers = {"Authorization": f"Bearer {TOKEN}"}

all_accounts = []
page = 1
while True:
    r = requests.get(f"{BASE}/accounts", headers=headers,
                     params={"page": page, "page_size": 50}, timeout=30)
    r.raise_for_status()
    data = r.json()
    batch = data["data"]
    if not batch:
        break
    all_accounts.extend(batch)
    if len(all_accounts) >= data["total"]:
        break
    page += 1

with open("crm_accounts.json", "w") as f:
    json.dump(all_accounts, f, indent=2)
print("Saved", len(all_accounts), "accounts to crm_accounts.json")