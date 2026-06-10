"""
Step 1 diagnostic: print ALL raw action types from Meta API for SunContract account.
No filtering. Shows exactly what Meta returns in the actions[] array.
"""
import json
import sys
import requests
from dotenv import load_dotenv
import os
from datetime import date, timedelta

load_dotenv()

ACCESS_TOKEN = os.environ.get("META_ACCESS_TOKEN", "")
GRAPH_BASE = "https://graph.facebook.com/v19.0"

def get_date_range():
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    return {"since": start.isoformat(), "until": end.isoformat()}

def get_all_pages(url, params):
    results = []
    while url:
        resp = requests.get(url, params=params, timeout=30)
        if not resp.ok:
            print(f"HTTP {resp.status_code}: {resp.text}")
            break
        data = resp.json()
        if "error" in data:
            print(f"API error: {json.dumps(data['error'], indent=2)}")
            break
        results.extend(data.get("data", []))
        url = data.get("paging", {}).get("next")
        params = {}
    return results

# 1. List all ad accounts
print("Fetching ad accounts...")
accounts = get_all_pages(
    f"{GRAPH_BASE}/me/adaccounts",
    {"access_token": ACCESS_TOKEN, "fields": "id,name,account_status", "limit": 100}
)
print(f"Found {len(accounts)} accounts total.\n")

# 2. Find SunContract
suncontract = None
for acc in accounts:
    name = acc.get("name", "")
    print(f"  [{acc['account_status']}] {name} ({acc['id']})")
    if "suncontract" in name.lower() or "sun" in name.lower():
        suncontract = acc

if not suncontract:
    print("\nNo SunContract account found. Showing ALL accounts above — pick one and re-run.")
    sys.exit(1)

print(f"\nUsing account: {suncontract['name']} ({suncontract['id']})")

# 3. Pull insights — ask for ALL fields including actions
date_range = get_date_range()
print(f"Date range: {date_range['since']} to {date_range['until']}\n")

rows = get_all_pages(
    f"{GRAPH_BASE}/{suncontract['id']}/insights",
    {
        "access_token": ACCESS_TOKEN,
        "level": "ad",
        "fields": "ad_id,ad_name,adset_name,campaign_name,spend,impressions,reach,actions,action_values,cost_per_action_type",
        "time_range": json.dumps({"since": date_range["since"], "until": date_range["until"]}),
        "limit": 500,
    }
)

print(f"Got {len(rows)} ad rows.\n")
print("=" * 70)
print("RAW ACTION TYPES PER AD")
print("=" * 70)

all_action_types = set()

for row in rows:
    ad_name = row.get("ad_name", "?")
    ad_id   = row.get("ad_id", "?")
    actions = row.get("actions", [])
    action_values = row.get("action_values", [])
    cost_per_action = row.get("cost_per_action_type", [])

    print(f"\nAD: {ad_name} ({ad_id})")
    print(f"  actions[]:")
    if actions:
        for a in actions:
            print(f"    action_type={a['action_type']!r:55s}  value={a['value']}")
            all_action_types.add(a["action_type"])
    else:
        print("    (none)")

    print(f"  action_values[]:")
    if action_values:
        for a in action_values:
            print(f"    action_type={a['action_type']!r:55s}  value={a['value']}")
    else:
        print("    (none)")

    print(f"  cost_per_action_type[]:")
    if cost_per_action:
        for a in cost_per_action:
            print(f"    action_type={a['action_type']!r:55s}  value={a['value']}")
    else:
        print("    (none)")

print("\n" + "=" * 70)
print("ALL UNIQUE action_type VALUES ACROSS ALL ADS:")
print("=" * 70)
for at in sorted(all_action_types):
    print(f"  {at}")
print(f"\nTotal unique action types: {len(all_action_types)}")
