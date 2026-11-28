import subprocess
import sys

for script in ["fetch_crm.py", "scrape_bellhaven.py", "build_proposals.py"]:
    print("=== Running", script, "===")
    result = subprocess.run([sys.executable, script])
    if result.returncode != 0:
        sys.exit(f"{script} failed")