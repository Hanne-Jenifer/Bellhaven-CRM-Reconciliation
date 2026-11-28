import re
import json
import time
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse

BASE = "https://analyst-assessment-production.up.railway.app"


def get_links():
    """Collect every community link (directory pages + home + about)."""
    links = {}

    def collect(url, params=None):
        r = requests.get(url, params=params, timeout=30)
        soup = BeautifulSoup(r.text, "html.parser")
        new = 0
        for a in soup.find_all("a", href=True):
            full = urljoin(BASE, a["href"])
            path = urlparse(full).path.rstrip("/")
            if path.startswith("/communities/") and a.get_text(strip=True) and full not in links:
                links[full] = a.get_text(strip=True)
                new += 1
        return new

    for page in range(1, 10):
        if collect(f"{BASE}/communities", {"page": page}) == 0:
            break
    collect(f"{BASE}/")
    collect(f"{BASE}/about")
    return list(links.keys())


def parse_detail(url):
    """Read one community page and return its details."""
    r = requests.get(url, timeout=30)
    soup = BeautifulSoup(r.text, "html.parser")

    h1 = soup.find("h1")
    name = h1.get_text(strip=True) if h1 else None

    lines = [t for t in soup.get_text("\n", strip=True).split("\n") if t]

    street = city = state = zip_code = None
    if "Address" in lines:
        i = lines.index("Address")
        street = lines[i + 1] if i + 1 < len(lines) else None
        if i + 2 < len(lines):
            m = re.match(r"^(.*?),\s*([A-Z]{2})\s+(\d{5})", lines[i + 2])
            if m:
                city, state, zip_code = m.group(1), m.group(2), m.group(3)

    care = []
    if "Care Offerings" in lines:
        i = lines.index("Care Offerings") + 1
        while i < len(lines) and lines[i] not in ("Administrator", "Phone"):
            care.append(lines[i])
            i += 1

    return {
        "name": name,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "care_offerings": care,
        "url": url,
    }


links = get_links()
print("Links found:", len(links))

locations = []
for n, url in enumerate(links, 1):
    locations.append(parse_detail(url))
    time.sleep(0.2)  # be polite to the website

with open("locations.json", "w") as f:
    json.dump(locations, f, indent=2)

print("Saved", len(locations), "locations to locations.json")

print("\n--- First 3 ---")
for loc in locations[:3]:
    print(loc)

print("\n--- Locations with a missing field ---")
bad = 0
for loc in locations:
    missing = [k for k in ("name", "street", "city", "state", "zip") if not loc[k]]
    if missing or not loc["care_offerings"]:
        bad += 1
        print(loc["url"], "-> missing:", missing, "| care:", loc["care_offerings"])
print("Count with problems:", bad)