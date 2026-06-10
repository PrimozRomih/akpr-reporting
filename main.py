"""
Main entry point for the AKPR Meta Ads reporting pipeline.

Usage:
    python main.py               # full run
    python main.py --no-docs     # skip Google Docs creation
    python main.py --no-history  # skip historical tab updates
"""

import argparse
import sys

import config
import meta_client
import sheets_client
import drive_client


def run(create_docs: bool = True) -> None:
    # Validate config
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

    # 1. Pull Meta data (insights + creative details + ad status)
    print("=" * 60)
    print("STEP 1: Fetching Meta Ads data")
    print("=" * 60)
    data = meta_client.fetch_all()

    total_ads     = sum(len(a["rows"]) for a in data["accounts"])
    total_results = sum(
        sum(r["leads"] for r in a["rows"])
        for a in data["accounts"]
    )
    total_winners = sum(
        sum(1 for r in a["rows"] if r.get("is_winner"))
        for a in data["accounts"]
    )
    print(f"\nPulled {total_ads} ads across {len(data['accounts'])} accounts.")
    print(f"Total results this week: {total_results}")
    print(f"Identified {total_winners} winning ads.")

    # 2. Create / verify Google Docs for all ad sets in client accounts
    doc_links: dict = {}
    if create_docs:
        print("\n" + "=" * 60)
        print("STEP 2: Creating Google Docs for ad sets")
        print("=" * 60)
        client_accounts = [
            a for a in data["accounts"] if a["name"] in config.CLIENT_ACCOUNTS
        ]
        doc_links = drive_client.ensure_adset_docs(client_accounts, date_range=data["date_range"])
        print(f"Google Docs ready: {len(doc_links)} ad sets.")
    else:
        print("\nSkipping Google Docs creation (--no-docs).")

    # 3. Write weekly report to Google Sheets
    print("\n" + "=" * 60)
    print("STEP 3: Writing weekly report to Google Sheets")
    print("=" * 60)
    sheets_client.write_all(data, doc_links)

    print("\nReport complete!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AKPR Meta Ads weekly report")
    parser.add_argument("--no-docs", action="store_true", help="Skip Google Docs creation")
    args = parser.parse_args()
    run(create_docs=not args.no_docs)
