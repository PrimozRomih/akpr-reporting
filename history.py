"""
Historical tracking: ALLTIME tab, per-account Trends tabs, Copy Library tab.

All tabs are append-only (one run per week, idempotent).
"""

import time
from typing import Any, Dict, List, Optional

import gspread
from gspread.exceptions import APIError
from google.oauth2.service_account import Credentials

import config

# Only track history for client accounts
_CLIENT_ACCOUNTS = config.CLIENT_ACCOUNTS


def _with_backoff(fn, *args, **kwargs):
    """Call fn(*args, **kwargs), retrying up to 4x on 429 rate-limit errors."""
    for attempt in range(5):
        try:
            return fn(*args, **kwargs)
        except APIError as e:
            if e.response.status_code == 429 and attempt < 4:
                wait = 15 * (attempt + 1)
                print(f"    Rate limit hit, waiting {wait}s...")
                time.sleep(wait)
            else:
                raise

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

ALLTIME_HEADERS = [
    "Week Start", "Account", "Campaign", "Ad Set", "Ad ID", "Ad Name",
    "Spend", "Impressions", "Reach", "CTR (%)", "CPC", "CPM",
    "Leads", "CPL", "Purchases", "ROAS", "Winner", "Win Reason",
    "Landing Page",
]

TRENDS_HEADERS = [
    "Week Start", "Ad ID", "Ad Name", "Campaign", "Ad Set",
    "Spend", "Impressions", "CTR (%)", "Leads", "CPL", "Purchases", "ROAS", "Winner",
]

COPY_HEADERS = [
    "Week Start", "Account", "Campaign", "Ad Set", "Ad Name",
    "Headline", "Body", "Description", "CTA",
    "CTR (%)", "Leads", "CPL", "Spend", "Winner",
]

# Colors
HEADER_BG  = {"red": 0.26, "green": 0.26, "blue": 0.26}
HEADER_FG  = {"red": 1.0,  "green": 1.0,  "blue": 1.0}
GREEN_BG   = {"red": 0.71, "green": 0.87, "blue": 0.71}
SECTION_BG = {"red": 0.90, "green": 0.90, "blue": 0.90}


def _get_client() -> gspread.Client:
    creds = Credentials.from_service_account_file(
        config.GOOGLE_SERVICE_ACCOUNT_FILE,
        scopes=SCOPES,
    )
    return gspread.authorize(creds)


def _safe_tab_name(name: str, suffix: str = "") -> str:
    cleaned = "".join(c for c in name if c not in r'\/*?[]')
    max_len = 100 - len(suffix)
    return cleaned[:max_len] + suffix


def _get_or_create_tab(
    spreadsheet: gspread.Spreadsheet,
    name: str,
    rows: int = 10000,
    cols: int = 22,
) -> gspread.Worksheet:
    try:
        return spreadsheet.worksheet(name)
    except gspread.WorksheetNotFound:
        return spreadsheet.add_worksheet(title=name, rows=rows, cols=cols)


def _ensure_header(
    ws: gspread.Worksheet,
    headers: List[str],
    spreadsheet: gspread.Spreadsheet,
) -> None:
    existing = ws.row_values(1)
    if existing and existing[0] == headers[0]:
        return
    _with_backoff(ws.update, range_name="A1", values=[headers], value_input_option="USER_ENTERED")
    spreadsheet.batch_update({"requests": [{
        "repeatCell": {
            "range": {
                "sheetId": ws.id,
                "startRowIndex": 0, "endRowIndex": 1,
                "startColumnIndex": 0, "endColumnIndex": len(headers),
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": HEADER_BG,
                    "textFormat": {"bold": True, "foregroundColor": HEADER_FG},
                }
            },
            "fields": "userEnteredFormat(backgroundColor,textFormat)",
        }
    }]})


def _week_exists(ws: gspread.Worksheet, week_start: str) -> bool:
    col_a = ws.col_values(1)
    return week_start in col_a


# ── ALLTIME tab ───────────────────────────────────────────────────────────────

def append_alltime(
    spreadsheet: gspread.Spreadsheet,
    accounts: List[dict],
    date_range: dict,
) -> None:
    week_start = date_range["since"]
    ws = _get_or_create_tab(spreadsheet, "ALLTIME")
    _ensure_header(ws, ALLTIME_HEADERS, spreadsheet)

    if _week_exists(ws, week_start):
        print(f"  ALLTIME: week {week_start} already recorded, skipping.")
        return

    new_rows = []
    for acc in accounts:
        if acc["name"] not in _CLIENT_ACCOUNTS:
            continue
        for row in acc.get("rows", []):
            landing = row.get("link_url", "")
            new_rows.append([
                week_start,
                acc["name"],
                row["campaign_name"],
                row["adset_name"],
                row["ad_id"],
                row["ad_name"],
                row["spend"],
                row["impressions"],
                row["reach"],
                row["ctr"],
                row["cpc"],
                row["cpm"],
                row["leads"],
                row["cpl"] if row["leads"] > 0 else "",
                row["purchases"],
                row["roas"],
                "YES" if row.get("is_winner") else "",
                row.get("win_reason", ""),
                landing,
            ])

    if new_rows:
        _with_backoff(ws.append_rows, new_rows, value_input_option="USER_ENTERED")
    print(f"  ALLTIME: appended {len(new_rows)} rows for week {week_start}.")


# ── Per-account Trends tab ────────────────────────────────────────────────────

def update_trends_tab(
    spreadsheet: gspread.Spreadsheet,
    account: dict,
    date_range: dict,
) -> None:
    week_start = date_range["since"]
    rows = account.get("rows", [])
    if not rows:
        return

    tab_name = _safe_tab_name(account["name"], suffix=" Trends")
    ws = _get_or_create_tab(spreadsheet, tab_name)
    _ensure_header(ws, TRENDS_HEADERS, spreadsheet)

    if _week_exists(ws, week_start):
        return

    new_rows = []
    for row in rows:
        new_rows.append([
            week_start,
            row["ad_id"],
            row["ad_name"],
            row["campaign_name"],
            row["adset_name"],
            row["spend"],
            row["impressions"],
            row["ctr"],
            row["leads"],
            row["cpl"] if row["leads"] > 0 else "",
            row["purchases"],
            row["roas"],
            "YES" if row.get("is_winner") else "",
        ])

    _with_backoff(ws.append_rows, new_rows, value_input_option="USER_ENTERED")
    time.sleep(1)  # brief pause between accounts to avoid rate limits


# ── Copy Library tab ──────────────────────────────────────────────────────────

def update_copy_library(
    spreadsheet: gspread.Spreadsheet,
    accounts: List[dict],
    date_range: dict,
) -> None:
    week_start = date_range["since"]
    ws = _get_or_create_tab(spreadsheet, "COPY LIBRARY")
    _ensure_header(ws, COPY_HEADERS, spreadsheet)

    if _week_exists(ws, week_start):
        print(f"  COPY LIBRARY: week {week_start} already recorded, skipping.")
        return

    all_rows = []
    for acc in accounts:
        if acc["name"] not in _CLIENT_ACCOUNTS:
            continue
        for row in acc.get("rows", []):
            all_rows.append({
                "week_start": week_start,
                "account":    acc["name"],
                "campaign":   row["campaign_name"],
                "adset":      row["adset_name"],
                "ad_name":    row["ad_name"],
                "headline":   row.get("headline", ""),
                "body":       row.get("body", ""),
                "description": row.get("description", ""),
                "cta":        row.get("cta", ""),
                "ctr":        row["ctr"],
                "leads":      row["leads"],
                "cpl":        row["cpl"] if row["leads"] > 0 else None,
                "spend":      row["spend"],
                "is_winner":  row.get("is_winner", False),
            })

    # Sort: lowest CPL first (ads with leads), then highest CTR
    with_leads    = sorted([r for r in all_rows if r["leads"] > 0 and r["cpl"]], key=lambda x: x["cpl"])
    without_leads = sorted([r for r in all_rows if r["leads"] == 0], key=lambda x: -x["ctr"])
    sorted_rows   = with_leads + without_leads

    new_rows = []
    for r in sorted_rows:
        new_rows.append([
            r["week_start"],
            r["account"],
            r["campaign"],
            r["adset"],
            r["ad_name"],
            r["headline"],
            r["body"],
            r["description"],
            r["cta"],
            r["ctr"],
            r["leads"] if r["leads"] > 0 else "",
            r["cpl"] if r["cpl"] else "",
            r["spend"],
            "YES" if r["is_winner"] else "",
        ])

    if new_rows:
        _with_backoff(ws.append_rows, new_rows, value_input_option="USER_ENTERED")
    print(f"  COPY LIBRARY: appended {len(new_rows)} rows for week {week_start}.")


# ── Main entry point ──────────────────────────────────────────────────────────

def run_history_updates(data: Dict[str, Any]) -> None:
    # ALLTIME and COPY LIBRARY tabs have been removed from the sheet.
    # Historical tracking is now done exclusively via the per-client tabs.
    print("  Historical tabs (ALLTIME, COPY LIBRARY) are disabled.")
