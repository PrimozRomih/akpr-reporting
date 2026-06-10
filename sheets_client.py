"""
Google Sheets writer.

Tabs written each run:
  OVERVIEW     — cross-account summary, always rewritten
  SunContract  — append-by-week, rows > 4 weeks auto-archived
  MH+          — append-by-week, rows > 4 weeks auto-archived
  Archive      — append-only, receives rows moved out of client tabs

Columns for client tabs (in order):
  Week | Ad Name | Ad Set | Campaign | Risultati | Reach | Frequency |
  Cost per Result | Spend | Impressions | CPM | CPC | Status |
  Winner | Thumbnail URL | Google Doc | Landing Page
"""

from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

import gspread
from google.oauth2.service_account import Credentials

import config

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

CLIENT_HEADERS = [
    "Week",
    "Ad Name",
    "Ad Set",
    "Campaign",
    "Risultati",
    "Reach",
    "Frequency",
    "Cost per Result",
    "Spend",
    "Impressions",
    "CPM",
    "CPC",
    "Status",
    "Winner",
    "Thumbnail URL",
    "Google Doc",
    "Landing Page",
]

ARCHIVE_HEADERS = ["Account"] + CLIENT_HEADERS

# 0-based column indices
COL_WEEK       = CLIENT_HEADERS.index("Week")
COL_RISULTATI  = CLIENT_HEADERS.index("Risultati")
COL_WINNER     = CLIENT_HEADERS.index("Winner")
COL_THUMBNAIL  = CLIENT_HEADERS.index("Thumbnail URL")
COL_GOOGLE_DOC = CLIENT_HEADERS.index("Google Doc")
COL_LANDING    = CLIENT_HEADERS.index("Landing Page")

ARCHIVE_CUTOFF_DAYS = 28  # 4 weeks

# Colors
GREEN_BG  = {"red": 0.71, "green": 0.87, "blue": 0.71}
HEADER_BG = {"red": 0.26, "green": 0.26, "blue": 0.26}
HEADER_FG = {"red": 1.0,  "green": 1.0,  "blue": 1.0}
RED_BG    = {"red": 0.96, "green": 0.80, "blue": 0.80}
YELLOW_BG = {"red": 1.0,  "green": 0.95, "blue": 0.60}
LIGHT_GREEN = {"red": 0.85, "green": 0.93, "blue": 0.83}
WHITE     = {"red": 1.0,  "green": 1.0,  "blue": 1.0}
ORANGE_MAX = {"red": 1.0, "green": 0.60, "blue": 0.20}
LINK_FG   = {"red": 0.06, "green": 0.46, "blue": 0.87}


def _get_client() -> gspread.Client:
    creds = Credentials.from_service_account_file(
        config.GOOGLE_SERVICE_ACCOUNT_FILE,
        scopes=SCOPES,
    )
    return gspread.authorize(creds)


def _safe_tab_name(name: str) -> str:
    cleaned = "".join(c for c in name if c not in r'\/*?[]')
    return cleaned[:100]


def _pad(row: list, length: int) -> list:
    return list(row) + [""] * max(0, length - len(row))


# ── Formatting helpers ────────────────────────────────────────────────────────

def _link_request(sheet_id: int, row_idx: int, col_idx: int, url: str) -> dict:
    """
    Write a clickable hyperlink. The URL is stored as the cell value so it can
    be read back on subsequent runs and the link rebuilt correctly.
    """
    return {
        "updateCells": {
            "rows": [{"values": [{
                "userEnteredValue": {"stringValue": url},
                "userEnteredFormat": {
                    "textFormat": {
                        "link": {"uri": url},
                        "foregroundColor": LINK_FG,
                        "underline": True,
                    }
                },
            }]}],
            "fields": (
                "userEnteredValue,"
                "userEnteredFormat.textFormat.link,"
                "userEnteredFormat.textFormat.foregroundColor,"
                "userEnteredFormat.textFormat.underline"
            ),
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_idx,
                "endRowIndex": row_idx + 1,
                "startColumnIndex": col_idx,
                "endColumnIndex": col_idx + 1,
            },
        }
    }


def _header_fmt(sheet_id: int, row_idx: int, num_cols: int) -> dict:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                "startColumnIndex": 0, "endColumnIndex": num_cols,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": HEADER_BG,
                    "textFormat": {"bold": True, "foregroundColor": HEADER_FG},
                }
            },
            "fields": "userEnteredFormat(backgroundColor,textFormat)",
        }
    }


def _winner_fmt(sheet_id: int, row_idx: int, num_cols: int) -> dict:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                "startColumnIndex": 0, "endColumnIndex": num_cols,
            },
            "cell": {"userEnteredFormat": {"backgroundColor": GREEN_BG}},
            "fields": "userEnteredFormat.backgroundColor",
        }
    }


def _freeze_fmt(sheet_id: int, frozen_rows: int) -> dict:
    return {
        "updateSheetProperties": {
            "properties": {
                "sheetId": sheet_id,
                "gridProperties": {"frozenRowCount": frozen_rows},
            },
            "fields": "gridProperties.frozenRowCount",
        }
    }


def _autoresize_fmt(sheet_id: int, num_cols: int) -> dict:
    return {
        "autoResizeDimensions": {
            "dimensions": {
                "sheetId": sheet_id,
                "dimension": "COLUMNS",
                "startIndex": 0, "endIndex": num_cols,
            }
        }
    }


def _spend_gradient(sheet_id: int, col_idx: int, start_row: int, end_row: int) -> dict:
    return {
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{
                    "sheetId": sheet_id,
                    "startRowIndex": start_row, "endRowIndex": end_row,
                    "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1,
                }],
                "gradientRule": {
                    "minpoint": {"color": WHITE,      "type": "MIN"},
                    "maxpoint": {"color": ORANGE_MAX, "type": "MAX"},
                },
            },
            "index": 0,
        }
    }


# ── Archive ───────────────────────────────────────────────────────────────────

def _ensure_archive_header(ws: gspread.Worksheet, spreadsheet: gspread.Spreadsheet) -> None:
    existing = ws.row_values(1)
    if existing and existing[0] == ARCHIVE_HEADERS[0]:
        return
    ws.update("A1", [ARCHIVE_HEADERS], value_input_option="USER_ENTERED")
    spreadsheet.batch_update({"requests": [_header_fmt(ws.id, 0, len(ARCHIVE_HEADERS))]})


def _append_to_archive(
    spreadsheet: gspread.Spreadsheet,
    account_tab_name: str,
    rows_to_archive: List[list],
) -> None:
    if not rows_to_archive:
        return
    try:
        ws = spreadsheet.worksheet("Archive")
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(
            title="Archive", rows=50000, cols=len(ARCHIVE_HEADERS) + 2
        )
    _ensure_archive_header(ws, spreadsheet)
    archive_rows = [[account_tab_name] + _pad(list(r), len(CLIENT_HEADERS)) for r in rows_to_archive]
    ws.append_rows(archive_rows, value_input_option="USER_ENTERED")
    print(f"    Archived {len(archive_rows)} old rows → Archive tab.")


# ── Client tab (append-by-week) ───────────────────────────────────────────────

def write_client_tab(
    spreadsheet: gspread.Spreadsheet,
    account: dict,
    date_range: dict,
    doc_links: Optional[Dict[Tuple[str, str], str]] = None,
) -> None:
    acc_name   = account["name"]
    tab_name   = config.TAB_NAME_MAP.get(acc_name, _safe_tab_name(acc_name))
    week_label = f"{date_range['since']} to {date_range['until']}"
    rows       = account["rows"]
    doc_links  = doc_links or {}
    n          = len(CLIENT_HEADERS)

    # Get or create worksheet
    try:
        ws = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=tab_name, rows=5000, cols=n + 2)

    # Read existing data (URLs are stored as plain text so they survive read-back)
    existing_data = ws.get_all_values()
    if existing_data and existing_data[0] == CLIENT_HEADERS:
        existing_rows = [_pad(list(r), n) for r in existing_data[1:] if any(r)]
        # Normalise: empty Risultati → "0"
        for row in existing_rows:
            if row[COL_RISULTATI] == "":
                row[COL_RISULTATI] = "0"
    else:
        existing_rows = []

    # Idempotency check
    already_present = any(
        r[COL_WEEK] == week_label for r in existing_rows if len(r) > COL_WEEK
    )

    # Separate: keep (≤4 weeks old) vs archive (>4 weeks)
    cutoff = date.today() - timedelta(days=ARCHIVE_CUTOFF_DAYS)
    rows_to_keep: List[list] = []
    rows_to_archive: List[list] = []
    for row in existing_rows:
        week_field = row[COL_WEEK] if len(row) > COL_WEEK else ""
        try:
            row_week_start = date.fromisoformat(week_field.split(" to ")[0].strip())
            if row_week_start < cutoff:
                rows_to_archive.append(row)
            else:
                rows_to_keep.append(row)
        except (ValueError, IndexError):
            rows_to_keep.append(row)

    if rows_to_archive:
        _append_to_archive(spreadsheet, tab_name, rows_to_archive)

    # Build new rows for current week
    new_rows: List[list] = []
    if not already_present:
        for ad in rows:
            results    = ad.get("leads", 0)
            spend      = ad["spend"]
            cost_per_r = round(spend / results, 2) if results > 0 else ""
            doc_url    = doc_links.get((acc_name, ad["adset_name"]), "")
            thumb_url  = ad.get("thumbnail_url", "")
            land_url   = ad.get("link_url", "")

            new_rows.append(_pad([
                week_label,
                ad["ad_name"],
                ad["adset_name"],
                ad["campaign_name"],
                results,  # always write number, 0 if no conversions
                ad["reach"],
                ad.get("frequency", ""),
                cost_per_r,
                ad["spend"],
                ad["impressions"],
                ad["cpm"],
                ad["cpc"],
                ad.get("status", ""),
                "YES" if ad.get("is_winner") else "",
                thumb_url,
                doc_url,
                land_url,
            ], n))

    # Rewrite: header + kept rows + new rows
    all_data_rows = rows_to_keep + new_rows
    ws.clear()
    ws.update(range_name="A1", values=[CLIENT_HEADERS] + all_data_rows, value_input_option="USER_ENTERED")

    # Formatting + hyperlinks
    fmt_reqs = [
        _freeze_fmt(ws.id, 1),
        _header_fmt(ws.id, 0, n),
        _autoresize_fmt(ws.id, n),
    ]

    # Spend gradient (col index 8 = "Spend")
    col_spend = CLIENT_HEADERS.index("Spend")
    if all_data_rows:
        fmt_reqs.append(_spend_gradient(ws.id, col_spend, 1, 1 + len(all_data_rows)))

    link_reqs = []
    for i, row in enumerate(all_data_rows):
        sheet_row_idx = i + 1  # 0-based; row 0 is header
        if row[COL_WINNER] == "YES":
            fmt_reqs.append(_winner_fmt(ws.id, sheet_row_idx, n))
        if row[COL_THUMBNAIL]:
            link_reqs.append(_link_request(ws.id, sheet_row_idx, COL_THUMBNAIL, row[COL_THUMBNAIL]))
        if row[COL_GOOGLE_DOC]:
            link_reqs.append(_link_request(ws.id, sheet_row_idx, COL_GOOGLE_DOC, row[COL_GOOGLE_DOC]))
        if row[COL_LANDING]:
            link_reqs.append(_link_request(ws.id, sheet_row_idx, COL_LANDING, row[COL_LANDING]))

    all_reqs = fmt_reqs + link_reqs
    if all_reqs:
        spreadsheet.batch_update({"requests": all_reqs})

    winners_this_week = sum(1 for ad in rows if ad.get("is_winner"))
    print(
        f"  Tab '{tab_name}': {len(new_rows)} new rows, {len(rows_to_keep)} kept, "
        f"{len(rows_to_archive)} archived. "
        f"({winners_this_week} winners, {len(rows)} ads this week)"
    )


# ── Overview tab ──────────────────────────────────────────────────────────────

def write_overview_tab(
    spreadsheet: gspread.Spreadsheet,
    accounts: List[dict],
    date_range: dict,
) -> None:
    tab_name   = "OVERVIEW"
    week_label = f"{date_range['since']} to {date_range['until']}"

    try:
        ws = spreadsheet.worksheet(tab_name)
        ws.clear()
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=tab_name, rows=200, cols=16)
        spreadsheet.reorder_worksheets(
            [ws] + [s for s in spreadsheet.worksheets() if s.id != ws.id]
        )

    acct_headers = [
        "Account", "Currency", "Spend",
        "Risultati", "Cost per Result",
        "CTR (%)", "CPM",
        "Purchases", "ROAS",
    ]

    all_data: List[list] = [
        [f"Meta Ads — All Accounts Overview — Week: {week_label}"],
        [],
        acct_headers,
    ]

    accounts_with_data = [
        a for a in accounts
        if a.get("summary") and a["name"] in config.CLIENT_ACCOUNTS
    ]
    for acc in accounts_with_data:
        s       = acc["summary"]
        leads   = s.get("leads", 0)
        cpl     = s.get("cpl", 0)
        all_data.append([
            acc["name"],
            acc.get("currency", "EUR"),
            s.get("spend", 0),
            leads,
            cpl if leads > 0 else "—",
            s.get("ctr", 0),
            s.get("cpm", 0),
            s.get("purchases", 0),
            s.get("roas", 0),
        ])

    # Total Spend row
    total_spend = sum(a["summary"].get("spend", 0) for a in accounts_with_data)
    total_risultati = sum(a["summary"].get("leads", 0) for a in accounts_with_data)
    all_data.append(["TOTAL", "", total_spend, total_risultati] + [""] * (len(acct_headers) - 4))
    total_row_idx = len(all_data) - 1  # 0-based, used for formatting below

    # Top 5 winners — client accounts only
    all_winners = []
    for acc in accounts:
        if acc["name"] not in config.CLIENT_ACCOUNTS:
            continue
        for row in acc.get("rows", []):
            if row.get("is_winner"):
                all_winners.append({**row, "_account": acc["name"], "_currency": acc.get("currency", "EUR")})

    with_leads    = sorted([w for w in all_winners if w["leads"] > 0], key=lambda x: x["cpl"])
    without_leads = sorted([w for w in all_winners if w["leads"] == 0], key=lambda x: -x["ctr"])
    top5 = (with_leads + without_leads)[:5]

    winner_headers = [
        "Rank", "Account", "Ad Name", "Campaign",
        "Spend", "Risultati", "Cost per Result", "CTR (%)", "Win Reason",
    ]
    sep_row_idx = len(all_data) + 1

    all_data.append([])
    all_data.append(["TOP 5 WINNING ADS THIS WEEK"])
    all_data.append(winner_headers)

    for rank, w in enumerate(top5, 1):
        currency = w["_currency"]
        all_data.append([
            rank,
            w["_account"],
            w["ad_name"],
            w["campaign_name"],
            w["spend"],
            w["leads"] if w["leads"] > 0 else "—",
            f'{currency} {w["cpl"]:.2f}' if w["leads"] > 0 else "—",
            w["ctr"],
            w.get("win_reason", ""),
        ])

    ws.update("A1", all_data, value_input_option="USER_ENTERED")

    acct_header_row   = 2
    winner_header_row = sep_row_idx + 2

    fmt_reqs = [
        _header_fmt(ws.id, acct_header_row, len(acct_headers)),
        # Total Spend row — bold
        {
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": total_row_idx, "endRowIndex": total_row_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": len(acct_headers),
                },
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold",
            }
        },
        # TOP 5 section title
        {
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": sep_row_idx + 1, "endRowIndex": sep_row_idx + 2,
                    "startColumnIndex": 0, "endColumnIndex": len(winner_headers),
                },
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 11}}},
                "fields": "userEnteredFormat.textFormat",
            }
        },
        _header_fmt(ws.id, winner_header_row, len(winner_headers)),
        *[_winner_fmt(ws.id, winner_header_row + 1 + i, len(winner_headers)) for i in range(len(top5))],
        _autoresize_fmt(ws.id, max(len(acct_headers), len(winner_headers))),
    ]

    spreadsheet.batch_update({"requests": fmt_reqs})
    print(f"  OVERVIEW tab written ({len(accounts_with_data)} accounts, {len(top5)} top winners).")


# ── Main ──────────────────────────────────────────────────────────────────────

def write_all(
    data: dict,
    doc_links: Optional[Dict[Tuple[str, str], str]] = None,
) -> None:
    print("Connecting to Google Sheets...")
    client = _get_client()
    spreadsheet = client.open_by_key(config.GOOGLE_SHEETS_SPREADSHEET_ID)
    print(f"Opened spreadsheet: {spreadsheet.title}")

    accounts   = data["accounts"]
    date_range = data["date_range"]
    doc_links  = doc_links or {}

    write_overview_tab(spreadsheet, accounts, date_range)

    for account in accounts:
        if account["name"] in config.CLIENT_ACCOUNTS:
            write_client_tab(spreadsheet, account, date_range, doc_links)

    print(f"Done. Spreadsheet URL: {spreadsheet.url}")
