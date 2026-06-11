"""
Google Sheets writer — Creative Intelligence tabs.

One tab per client account (SunContract, MH+).

Tab layout:
  Row 1  : 4 summary labels  (CPL this week | vs last week | Top mover | Biggest faller)
  Row 2  : 4 summary values
  Row 3  : column headers  [frozen through row 3]
  Row 4+ : one row per ad, sorted by spend_7d desc

Columns:
  Thumbnail | Ad Name | Ad Set | Days Active | Spend 7d | Results 7d |
  CPL Lifetime | CPL 7d | CPL 3d | CPL 1d | CTR 7d | Freq 7d | Status | Copy | LP
"""

from typing import Dict, List, Optional

import gspread
from google.oauth2.service_account import Credentials

import config
import drive_client

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

CI_HEADERS = [
    "Thumbnail",    # 0
    "Ad Name",      # 1
    "Ad Set",       # 2
    "Days Active",  # 3
    "Spend 7d",     # 4
    "Results 7d",   # 5
    "CPL Lifetime", # 6
    "CPL 7d",       # 7
    "CPL 3d",       # 8
    "CPL 1d",       # 9
    "CTR 7d",       # 10
    "Freq 7d",      # 11
    "Status",       # 12
    "Copy",         # 13
    "LP",           # 14
]

COL_THUMBNAIL   = CI_HEADERS.index("Thumbnail")    # 0
COL_AD_NAME     = CI_HEADERS.index("Ad Name")      # 1
COL_AD_SET      = CI_HEADERS.index("Ad Set")       # 2
COL_CPL_FIRST   = CI_HEADERS.index("CPL Lifetime") # 6
COL_CPL_LAST    = CI_HEADERS.index("CPL 1d")       # 9
COL_CTR         = CI_HEADERS.index("CTR 7d")       # 10
COL_FREQ        = CI_HEADERS.index("Freq 7d")      # 11
COL_STATUS      = CI_HEADERS.index("Status")       # 12
COL_COPY        = CI_HEADERS.index("Copy")         # 13
COL_LP          = CI_HEADERS.index("LP")           # 14
NUM_COLS        = len(CI_HEADERS)                  # 15

SUMMARY_LABEL_ROW = 0
SUMMARY_VALUE_ROW = 1
HEADER_ROW        = 2
DATA_START        = 3

THUMBNAIL_COL_WIDTH  = 120
THUMBNAIL_ROW_HEIGHT = 110

# ── Colors ────────────────────────────────────────────────────────────────────
HEADER_BG  = {"red": 0.26, "green": 0.26, "blue": 0.26}
HEADER_FG  = {"red": 1.0,  "green": 1.0,  "blue": 1.0}
SUMMARY_BG = {"red": 0.93, "green": 0.96, "blue": 1.0}
DARK_TEXT  = {"red": 0.13, "green": 0.13, "blue": 0.13}

# ~15% opacity tint (15% pure hue + 85% white)
STATUS_COLORS = {
    "\u26aa":         {"red": 0.97, "green": 0.97, "blue": 0.97},  # ⚪ ni podatka
    "\U0001f534":     {"red": 1.00, "green": 0.85, "blue": 0.85},  # 🔴 mrtev
    "\U0001f7e0":     {"red": 1.00, "green": 0.91, "blue": 0.80},  # 🟠 utruja
    "\U0001f7e2":     {"red": 0.85, "green": 0.97, "blue": 0.85},  # 🟢 raste
    "\U0001f7e1":     {"red": 1.00, "green": 1.00, "blue": 0.82},  # 🟡 stabilno
}


# ── Auth ──────────────────────────────────────────────────────────────────────

def _get_client() -> gspread.Client:
    creds = Credentials.from_service_account_file(
        config.GOOGLE_SERVICE_ACCOUNT_FILE,
        scopes=SCOPES,
    )
    return gspread.authorize(creds)


def _safe_tab_name(name: str) -> str:
    return "".join(c for c in name if c not in r'\/*?[]')[:100]


# ── Cell value helpers ────────────────────────────────────────────────────────

def _fmt_eur(val: Optional[float]) -> str:
    return f"\u20ac{val:.2f}" if val is not None else "\u2014"


def _thumbnail_cell(drive_url: str, fallback_url: str) -> str:
    """Return IMAGE formula for Drive URLs; HYPERLINK for everything else."""
    if drive_url:
        safe = drive_url.replace('"', "%22")
        return f'=IMAGE("{safe}")'
    if fallback_url:
        safe = fallback_url.replace('"', "%22")
        return f'=HYPERLINK("{safe}","\u25b6 ogled")'
    return ""


def _hyperlink(url: str, text: str) -> str:
    """HYPERLINK formula using ';' separator (Slovenian locale)."""
    if not url:
        return ""
    safe_url  = url.replace('"', "%22")
    safe_text = text.replace('"', "'")
    return f'=HYPERLINK("{safe_url}";"{safe_text}")'


def _ad_label(ad: dict) -> str:
    """Disambiguated display name: truncated ad_name + last-4 of ad_id."""
    name   = ad.get("ad_name", "")
    ad_id  = ad.get("ad_id", "")
    label  = name[:40] if len(name) <= 40 else name[:37] + "..."
    suffix = f" #{ad_id[-4:]}" if ad_id else ""
    return label + suffix


# ── Summary rows ──────────────────────────────────────────────────────────────

def _build_summary_rows(ads: List[dict]):
    """Return (label_row, value_row) — each a list of NUM_COLS strings."""
    total_spend_7d    = sum(a.get("spend_7d")    or 0 for a in ads)
    total_results_7d  = sum(a.get("results_7d")  or 0 for a in ads)
    total_spend_14d   = sum(a.get("spend_14d")   or 0 for a in ads)
    total_results_14d = sum(a.get("results_14d") or 0 for a in ads)

    cpl_7d = (
        round(total_spend_7d / total_results_7d, 2)
        if total_results_7d > 0 else None
    )
    prev_spend   = total_spend_14d   - total_spend_7d
    prev_results = total_results_14d - total_results_7d
    cpl_prev7d   = (
        round(prev_spend / prev_results, 2)
        if prev_results > 0 else None
    )

    vs_pct = None
    if cpl_7d is not None and cpl_prev7d and cpl_prev7d > 0:
        vs_pct = round((cpl_7d - cpl_prev7d) / cpl_prev7d * 100, 1)

    # Top mover: lowest CPL_7d (spend >= 10, results > 0)
    movers = [
        a for a in ads
        if (a.get("spend_7d") or 0) >= 10
        and (a.get("results_7d") or 0) > 0
        and a.get("cpl_7d") is not None
    ]
    top_mover = min(movers, key=lambda a: a["cpl_7d"]) if movers else None

    # Biggest faller: highest relative CPL_7d rise vs lifetime (spend >= 10)
    faller_pool = [
        a for a in ads
        if (a.get("spend_7d") or 0) >= 10
        and a.get("cpl_7d") is not None
        and (a.get("cpl_lifetime") or 0) > 0
        and a["cpl_7d"] > a["cpl_lifetime"]
    ]
    top_mover_id = top_mover["ad_id"] if top_mover else None
    eligible_fallers = [
        a for a in faller_pool if a["ad_id"] != top_mover_id
    ] or faller_pool  # fall back to all if every faller == mover

    biggest_faller = (
        max(
            eligible_fallers,
            key=lambda a: (a["cpl_7d"] - a["cpl_lifetime"]) / a["cpl_lifetime"],
        )
        if eligible_fallers else None
    )

    # --- values ---
    cpl_val = _fmt_eur(cpl_7d)

    if vs_pct is None:
        vs_val = "\u2014"
    elif vs_pct > 0:
        vs_val = f"\u25b2 +{vs_pct:.1f}%"
    else:
        vs_val = f"\u25bc {vs_pct:.1f}%"

    mover_val = (
        f"{_ad_label(top_mover)}\nCPL 7d: {_fmt_eur(top_mover['cpl_7d'])}"
        if top_mover else "\u2014"
    )

    if biggest_faller and biggest_faller.get("cpl_lifetime", 0) > 0:
        delta = round(
            (biggest_faller["cpl_7d"] - biggest_faller["cpl_lifetime"])
            / biggest_faller["cpl_lifetime"] * 100, 1
        )
        faller_val = f"{_ad_label(biggest_faller)}\n+{delta}% vs lifetime"
    else:
        faller_val = "\u2014"

    labels = ["CPL this week", "vs last week", "Top mover", "Biggest faller"]
    values = [cpl_val, vs_val, mover_val, faller_val]

    pad = [""] * (NUM_COLS - 4)
    return labels + pad, values + pad


# ── Format request builders ───────────────────────────────────────────────────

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


def _summary_label_fmt(sheet_id: int) -> dict:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": SUMMARY_LABEL_ROW,
                "endRowIndex": SUMMARY_LABEL_ROW + 1,
                "startColumnIndex": 0, "endColumnIndex": 4,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": SUMMARY_BG,
                    "textFormat": {
                        "bold": True,
                        "fontSize": 9,
                        "foregroundColor": {"red": 0.35, "green": 0.35, "blue": 0.45},
                    },
                    "wrapStrategy": "WRAP",
                }
            },
            "fields": "userEnteredFormat(backgroundColor,textFormat,wrapStrategy)",
        }
    }


def _summary_value_fmt(sheet_id: int) -> dict:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": SUMMARY_VALUE_ROW,
                "endRowIndex": SUMMARY_VALUE_ROW + 1,
                "startColumnIndex": 0, "endColumnIndex": 4,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": SUMMARY_BG,
                    "textFormat": {"bold": True, "fontSize": 11},
                    "wrapStrategy": "WRAP",
                }
            },
            "fields": "userEnteredFormat(backgroundColor,textFormat,wrapStrategy)",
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


def _col_width_fmt(sheet_id: int, col_idx: int, px: int) -> dict:
    return {
        "updateDimensionProperties": {
            "range": {
                "sheetId": sheet_id, "dimension": "COLUMNS",
                "startIndex": col_idx, "endIndex": col_idx + 1,
            },
            "properties": {"pixelSize": px},
            "fields": "pixelSize",
        }
    }


def _autoresize_cols(sheet_id: int, start_col: int, end_col: int) -> dict:
    return {
        "autoResizeDimensions": {
            "dimensions": {
                "sheetId": sheet_id, "dimension": "COLUMNS",
                "startIndex": start_col, "endIndex": end_col,
            }
        }
    }


def _row_height_fmt(sheet_id: int, start_row: int, end_row: int, px: int) -> dict:
    return {
        "updateDimensionProperties": {
            "range": {
                "sheetId": sheet_id, "dimension": "ROWS",
                "startIndex": start_row, "endIndex": end_row,
            },
            "properties": {"pixelSize": px},
            "fields": "pixelSize",
        }
    }


def _wrap_col_fmt(sheet_id: int, row_start: int, row_end: int, col_idx: int) -> dict:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_start, "endRowIndex": row_end,
                "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1,
            },
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP"}},
            "fields": "userEnteredFormat.wrapStrategy",
        }
    }


def _number_fmt_request(
    sheet_id: int, row_start: int, row_end: int, col_idx: int, pattern: str
) -> dict:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_start, "endRowIndex": row_end,
                "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1,
            },
            "cell": {
                "userEnteredFormat": {
                    "numberFormat": {"type": "NUMBER", "pattern": pattern}
                }
            },
            "fields": "userEnteredFormat.numberFormat",
        }
    }


def _resize_sheet(sheet_id: int, rows: int, cols: int) -> dict:
    return {
        "updateSheetProperties": {
            "properties": {
                "sheetId": sheet_id,
                "gridProperties": {"rowCount": rows, "columnCount": cols},
            },
            "fields": "gridProperties(rowCount,columnCount)",
        }
    }


def _status_cf_rule(
    sheet_id: int, emoji: str, color: dict, start_row: int, end_row: int
) -> dict:
    """Conditional format: only on the Status column, light tint + dark text."""
    return {
        "addConditionalFormatRule": {
            "rule": {
                "ranges": [{
                    "sheetId": sheet_id,
                    "startRowIndex": start_row, "endRowIndex": end_row,
                    "startColumnIndex": COL_STATUS, "endColumnIndex": COL_STATUS + 1,
                }],
                "booleanRule": {
                    "condition": {
                        "type": "TEXT_CONTAINS",
                        "values": [{"userEnteredValue": emoji}],
                    },
                    "format": {
                        "backgroundColor": color,
                        "textFormat": {"foregroundColor": DARK_TEXT},
                    },
                },
            },
            "index": 0,
        }
    }


# ── Sheet reset helpers ───────────────────────────────────────────────────────

def _hard_reset_sheet(spreadsheet: gspread.Spreadsheet, ws: gspread.Worksheet) -> None:
    """Wipe ALL cell values + explicit formatting on the entire sheet."""
    spreadsheet.batch_update({"requests": [{
        "updateCells": {
            "range": {"sheetId": ws.id},
            "fields": "userEnteredValue,userEnteredFormat",
        }
    }]})


def _clear_all_cf_rules(spreadsheet: gspread.Spreadsheet, sheet_id: int) -> None:
    """Delete all conditional format rules one at a time (stops when none left)."""
    for _ in range(50):
        try:
            spreadsheet.batch_update({"requests": [
                {"deleteConditionalFormatRule": {"sheetId": sheet_id, "index": 0}}
            ]})
        except Exception:
            break


# ── Main tab writer ───────────────────────────────────────────────────────────

def write_ci_tab(
    spreadsheet: gspread.Spreadsheet,
    account: dict,
    doc_links: Optional[dict] = None,
) -> None:
    acc_name  = account["name"]
    tab_name  = config.TAB_NAME_MAP.get(acc_name, _safe_tab_name(acc_name))
    ads       = account["ads"]
    doc_links = doc_links or {}

    # Get or create worksheet
    try:
        ws = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=tab_name, rows=5000, cols=NUM_COLS + 2)

    # ── Hard reset (values + all explicit formatting + CF rules) ──────────────
    _clear_all_cf_rules(spreadsheet, ws.id)
    _hard_reset_sheet(spreadsheet, ws)

    # ── Thumbnail upload to Drive (IMAGE formula) or fallback HYPERLINK ───────
    print(f"    Uploading thumbnails to Drive for '{acc_name}'...")
    drive_urls = drive_client.upload_thumbnails_for_ci(ads, acc_name)
    uploaded   = sum(1 for a in ads if a["ad_id"] in drive_urls)
    print(f"    {uploaded}/{len(ads)} thumbnails ready in Drive.")

    # ── Build data rows ───────────────────────────────────────────────────────
    data_rows = []
    for ad in ads:
        ad_id        = ad.get("ad_id", "")
        adset_name   = ad.get("adset_name", "")
        drive_url    = drive_urls.get(ad_id, "")
        fallback_url = ad.get("thumbnail_url", "")
        landing_url  = ad.get("landing_page_url", "")
        doc_url      = doc_links.get((acc_name, adset_name), "")
        data_rows.append([
            _thumbnail_cell(drive_url, fallback_url),
            ad.get("ad_name", ""),
            adset_name,
            ad.get("days_active", ""),
            ad.get("spend_7d")      if ad.get("spend_7d")      is not None else "",
            ad.get("results_7d")    if ad.get("results_7d")    is not None else "",
            ad.get("cpl_lifetime")  if ad.get("cpl_lifetime")  is not None else "\u2014",
            ad.get("cpl_7d")        if ad.get("cpl_7d")        is not None else "\u2014",
            ad.get("cpl_3d")        if ad.get("cpl_3d")        is not None else "\u2014",
            ad.get("cpl_1d")        if ad.get("cpl_1d")        is not None else "\u2014",
            ad.get("ctr_7d")        if ad.get("ctr_7d")        is not None else "\u2014",
            ad.get("frequency_7d")  if ad.get("frequency_7d")  is not None else "",
            ad.get("ci_status", ""),
            _hyperlink(doc_url, "copy") if doc_url else "",
            _hyperlink(landing_url, "LP") if landing_url else "",
        ])

    # ── Write all values ──────────────────────────────────────────────────────
    label_row, value_row = _build_summary_rows(ads)
    all_rows = [label_row, value_row, CI_HEADERS] + data_rows
    ws.update(range_name="A1", values=all_rows, value_input_option="USER_ENTERED")

    # ── Formatting batch ──────────────────────────────────────────────────────
    n_data = len(data_rows)
    d_end  = DATA_START + n_data   # exclusive end row for data range

    fmt_reqs = [
        # Freeze through header row
        _freeze_fmt(ws.id, HEADER_ROW + 1),
        # Header + summary styling
        _header_fmt(ws.id, HEADER_ROW, NUM_COLS),
        _summary_label_fmt(ws.id),
        _summary_value_fmt(ws.id),
        # Column widths
        _col_width_fmt(ws.id, COL_THUMBNAIL, THUMBNAIL_COL_WIDTH),
        _autoresize_cols(ws.id, COL_THUMBNAIL + 1, NUM_COLS),
    ]

    if n_data:
        fmt_reqs += [
            _row_height_fmt(ws.id, DATA_START, d_end, THUMBNAIL_ROW_HEIGHT),
            _wrap_col_fmt(ws.id, DATA_START, d_end, COL_AD_NAME),
            _wrap_col_fmt(ws.id, DATA_START, d_end, COL_AD_SET),
            # Number formats — CPL columns
            *[
                _number_fmt_request(ws.id, DATA_START, d_end, col, "\u20ac0.00")
                for col in range(COL_CPL_FIRST, COL_CPL_LAST + 1)
            ],
            # CTR (stored as ratio 0.0–1.0)
            _number_fmt_request(ws.id, DATA_START, d_end, COL_CTR, "0.00%"),
            # Frequency — 1 decimal
            _number_fmt_request(ws.id, DATA_START, d_end, COL_FREQ, "0.0"),
            # Status CF rules — status column only, exact data range, light tint + dark text
            *[
                _status_cf_rule(ws.id, emoji, color, DATA_START, d_end)
                for emoji, color in STATUS_COLORS.items()
            ],
        ]

    # Trim sheet to exact data dimensions (removes stray rows/cols + bands)
    target_rows = max(d_end, DATA_START + 1)  # at least 1 row below header
    fmt_reqs.append(_resize_sheet(ws.id, target_rows, NUM_COLS))

    spreadsheet.batch_update({"requests": fmt_reqs})
    print(f"  Tab '{tab_name}': {n_data} ads written.")


# ── Main ──────────────────────────────────────────────────────────────────────

def write_all(data: dict, doc_links: Optional[dict] = None) -> None:
    print("Connecting to Google Sheets...")
    client      = _get_client()
    spreadsheet = client.open_by_key(config.GOOGLE_SHEETS_SPREADSHEET_ID)
    print(f"Opened spreadsheet: {spreadsheet.title}")

    for account in data["accounts"]:
        if account["name"] in config.CLIENT_ACCOUNTS:
            write_ci_tab(spreadsheet, account, doc_links)

    print(f"Done. Spreadsheet URL: {spreadsheet.url}")
