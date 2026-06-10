"""
breakdown_scraper.py

Uses the Meta Ads Insights API with image_asset breakdown to fetch
per-creative-image metrics for every active ad in SunContract and MH+.

Writes results to a "Breakdowns" tab in the Google Sheet with columns:
  Week | Account | Ad Set | Ad Name | Image URL | Impressions | Spend | Risultati | CPL

The image_asset breakdown works for Dynamic Creative ads.
For non-dynamic ads the API returns one row per ad (no per-image split).

Usage:
    python breakdown_scraper.py

Run after main.py every Monday.
"""

import sys
from datetime import date, timedelta
from typing import List

import gspread
from google.oauth2.service_account import Credentials

import config
import meta_client
import sheets_client

# ── Constants ─────────────────────────────────────────────────────────────────

BREAKDOWN_TAB = "Breakdowns"
GRAPH_BASE = "https://graph.facebook.com/v19.0"

BREAKDOWN_HEADERS = [
    "Week",
    "Account",
    "Ad Set",
    "Ad Name",
    "Image URL",
    "Impressions",
    "Spend",
    "Risultati",
    "CPL",
]

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# ── Meta API: image_asset breakdown ──────────────────────────────────────────


def _fetch_breakdown(account_id: str, date_range: dict) -> List[dict]:
    """
    Fetch ad-level insights broken down by image_asset for one account.

    image_asset is a Dynamic Creative breakdown — it splits each ad row into
    one row per image/video used.  For non-dynamic ads the API returns a single
    row per ad (same as a regular insights call).

    Returns a list of normalised dicts ready to be written to the sheet.
    """
    url = f"{GRAPH_BASE}/{account_id}/insights"
    params = {
        "access_token": config.META_ACCESS_TOKEN,
        "fields": (
            "account_name,adset_name,ad_id,ad_name,"
            "impressions,spend,actions,cost_per_action_type"
        ),
        "breakdowns": "image_asset",
        "level": "ad",
        "time_range": (
            f'{{"since":"{date_range["since"]}","until":"{date_range["until"]}"}}'
        ),
        "filtering": (
            '[{"field":"ad.effective_status","operator":"IN",'
            '"value":["ACTIVE","PAUSED"]}]'
        ),
        "limit": 500,
    }

    rows = []
    try:
        raw_rows = meta_client._get_all_pages(url, params)
    except Exception as exc:
        # The image_asset breakdown requires a specific account feature flag.
        # If the account doesn't support it, fall back gracefully.
        print(f"    image_asset breakdown not supported ({exc}). Trying without breakdown...")
        params.pop("breakdowns")
        try:
            raw_rows = meta_client._get_all_pages(url, params)
        except Exception as exc2:
            print(f"    Fallback also failed: {exc2}")
            return []

    for r in raw_rows:
        image_asset = r.get("image_asset") or {}
        image_url = (
            image_asset.get("url")
            or image_asset.get("image_url")
            or ""
        )

        leads = meta_client._compute_leads(r)
        spend = float(r.get("spend", 0) or 0)
        cpl = round(spend / leads, 2) if leads > 0 else 0.0

        rows.append({
            "account_name": r.get("account_name", ""),
            "adset_name":   r.get("adset_name", ""),
            "ad_name":      r.get("ad_name", ""),
            "image_url":    image_url,
            "impressions":  int(r.get("impressions", 0) or 0),
            "spend":        round(spend, 2),
            "leads":        leads,
            "cpl":          cpl,
        })

    return rows


# ── Google Sheets: Breakdowns tab ─────────────────────────────────────────────


def _write_breakdowns_tab(
    spreadsheet: gspread.Spreadsheet,
    all_rows: List[dict],
    week_label: str,
) -> None:
    """
    Idempotently write breakdown rows to the Breakdowns tab.
    Rows for the current week are replaced; older weeks are kept.
    """
    try:
        ws = spreadsheet.worksheet(BREAKDOWN_TAB)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(
            title=BREAKDOWN_TAB,
            rows=10000,
            cols=len(BREAKDOWN_HEADERS) + 2,
        )

    existing = ws.get_all_values()
    if existing and existing[0] == BREAKDOWN_HEADERS:
        rows_to_keep = [r for r in existing[1:] if any(r) and r[0] != week_label]
    else:
        rows_to_keep = []

    n = len(BREAKDOWN_HEADERS)
    col_image = BREAKDOWN_HEADERS.index("Image URL")

    new_rows = []
    for row in all_rows:
        new_rows.append([
            week_label,
            row["account_name"],
            row["adset_name"],
            row["ad_name"],
            row["image_url"],
            row["impressions"],
            row["spend"],
            row["leads"],
            row["cpl"] if row["leads"] > 0 else "",
        ])

    all_data = rows_to_keep + new_rows
    ws.clear()
    ws.update(range_name="A1", values=[BREAKDOWN_HEADERS] + all_data, value_input_option="USER_ENTERED")

    fmt_reqs = [
        sheets_client._freeze_fmt(ws.id, 1),
        sheets_client._header_fmt(ws.id, 0, n),
        sheets_client._autoresize_fmt(ws.id, n),
    ]
    link_reqs = [
        sheets_client._link_request(ws.id, i + 1, col_image, row[col_image])
        for i, row in enumerate(all_data)
        if len(row) > col_image and row[col_image]
    ]
    spreadsheet.batch_update({"requests": fmt_reqs + link_reqs})

    print(
        f"  Breakdowns tab: {len(new_rows)} new row(s) added, "
        f"{len(rows_to_keep)} prior week(s) kept."
    )


# ── Main ──────────────────────────────────────────────────────────────────────


def run() -> None:
    today = date.today()
    end = today - timedelta(days=1)
    start = end - timedelta(days=config.REPORT_DAYS - 1)
    date_range = {"since": start.isoformat(), "until": end.isoformat()}
    week_label = f"{date_range['since']} to {date_range['until']}"

    print("=" * 60)
    print("Breakdown Scraper — Meta Ads Insights API (image_asset)")
    print(f"Range: {week_label}")
    print("=" * 60)

    print("\nFetching active ad accounts...")
    all_accounts = meta_client.get_ad_accounts()
    client_accounts = [a for a in all_accounts if a["name"] in config.CLIENT_ACCOUNTS]

    if not client_accounts:
        print("ERROR: No client accounts found. Check META_ACCESS_TOKEN.")
        sys.exit(1)

    all_rows: List[dict] = []
    for acc in client_accounts:
        print(f"\n  {acc['name']} ({acc['id']})...")
        rows = _fetch_breakdown(acc["id"], date_range)
        print(f"    {len(rows)} row(s) returned.")
        all_rows.extend(rows)

    if not all_rows:
        print("\nNo breakdown data returned for this date range.")
        return

    print("\nWriting to Google Sheets...")
    creds = Credentials.from_service_account_file(
        config.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES
    )
    spreadsheet = gspread.authorize(creds).open_by_key(
        config.GOOGLE_SHEETS_SPREADSHEET_ID
    )
    _write_breakdowns_tab(spreadsheet, all_rows, week_label)

    print(f"\nDone. {len(all_rows)} breakdown row(s) written to '{BREAKDOWN_TAB}' tab.")


if __name__ == "__main__":
    run()
