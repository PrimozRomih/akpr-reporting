"""
AKPR Meta Ads — Creative Intelligence reporting pipeline.

Usage:
    python main.py

Pulls ad-level daily insights for the last 90 days, computes windowed metrics
and status per ad, and writes Creative Intelligence tabs to Google Sheets.
"""

import sys

import config
import drive_client
import meta_client
import sheets_client


def run() -> None:
    missing = []
    if not config.META_ACCESS_TOKEN:
        missing.append("META_ACCESS_TOKEN (run: python auth_meta.py)")
    if not config.GOOGLE_SHEETS_SPREADSHEET_ID:
        missing.append("GOOGLE_SHEETS_SPREADSHEET_ID")
    if missing:
        print("ERROR: Missing required config:")
        for m in missing:
            print(f"  - {m}")
        sys.exit(1)

    # 1. Pull Meta Ads data (daily breakdowns + creative details)
    print("=" * 60)
    print("STEP 1: Fetching Meta Ads data")
    print("=" * 60)
    data = meta_client.fetch_all()

    total_ads = sum(len(a["ads"]) for a in data["accounts"])
    print(f"\nProcessed {total_ads} ads across {len(data['accounts'])} accounts.")

    # 2. Generate / update per-ad-set Copy Docs in Google Drive
    print("\n" + "=" * 60)
    print("STEP 2: Updating Copy Docs in Google Drive")
    print("=" * 60)
    doc_links = {}
    client_accounts = [a for a in data["accounts"] if a["name"] in config.CLIENT_ACCOUNTS]
    try:
        doc_links = drive_client.ensure_adset_docs(client_accounts)
        print(f"  {len(doc_links)} docs updated.")
    except Exception as e:
        print(f"  Warning: Copy Docs step failed ({e}). Continuing without doc links.")

    # 3. Write Creative Intelligence tabs to Google Sheets
    print("\n" + "=" * 60)
    print("STEP 3: Writing Creative Intelligence report")
    print("=" * 60)
    sheets_client.write_all(data, doc_links)

    print("\nReport complete!")


if __name__ == "__main__":
    run()
