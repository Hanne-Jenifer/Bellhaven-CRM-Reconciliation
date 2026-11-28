# Bellhaven CRM Reconciliation

A pipeline that compares the Bellhaven Senior Living website with the CRM sandbox, proposes fixes with evidence, and writes to the CRM only after a person approves each one.

## How it works
1. `fetch_crm.py` downloads all CRM accounts through the API.
2. `scrape_bellhaven.py` scrapes every community (name, street, city, state, zip, care offerings). It reads the directory pages plus the home and About pages, because one community (Findlay) is only linked from the home page.
3. `build_proposals.py` matches locations to accounts and saves proposals with evidence to `proposals.db`. It never writes to the CRM.
4. `review_app.py` is a local Flask app. A reviewer sees each proposal with its evidence and approves or rejects it. Only approval writes to the CRM.
5. `run_pipeline.py` runs steps 1 to 3 in order. A GitHub Actions workflow (`.github/workflows/daily.yml`) runs it daily at 06:00 UTC.

## Matching rules
1. **Address + zip**, normalized (lowercase, "Street" to "st", "Northwest" to "nw", punctuation removed). This is the strongest signal.
2. **Same name and city** with a different address, which catches wrong CRM addresses.
3. **No match** creates a new-account proposal. If similar accounts exist, it is marked low confidence.

Proposal types: UPDATE, CREATE, DUPLICATE, ORPHAN, CHOW, CHOW_LINK. Each has a confidence level.

## Choices
- **Billing SOP:** if an account needs a new parent and has revenue and outstanding AR above zero, it is left unchanged. A new account is created under Bellhaven, and `chow_current_account` is set on the old one. Otherwise the existing account is re-parented. The review app re-reads the account before approving and stops if the billing data has changed.
- **Duplicates:** the API has no delete, so the extra copy gets `duplicate_of_account` and `Inactive`. A copy with billing history gets `Needs Review` instead. When two accounts look equal, the survivor is chosen by a fixed rule: already under Bellhaven, then higher revenue, then lowest id. Those are marked low confidence.
- **Orphans:** accounts under Bellhaven but missing from the website get `Needs Review` and a note, not `Inactive`, because a missing listing is weak proof that a facility closed.
- **care_type:** the website-to-CRM mapping was learned from clean matches. With more than one offering it is left empty and not guessed.

## Safe re-runs
Each proposal has a fixed ID built from its type, target and proposed change. Proposals are saved with `INSERT OR IGNORE`, so a decided proposal is never proposed again. The daily workflow saves `proposals.db` back to the repo, because the runner starts clean each time.

## Run it yourself
1. `pip install -r requirements.txt`
2. Create a `.env` file with `BH_TOKEN=your_token` (never commit it).
3. `python run_pipeline.py` creates proposals.
4. `python review_app.py` and open http://127.0.0.1:5000 to review.

For the daily run, add `BH_TOKEN` as a repository secret (Settings, Secrets and variables, Actions).

## Result in the sandbox
25 proposals: 24 approved, 1 rejected. The CRM went from 121 to 126 accounts. A second run found 0 new proposals.

## Next
Tests for the billing rule and matching, an alert when the website layout changes, more matching signals (phone, care offerings), and a login for the review app.
