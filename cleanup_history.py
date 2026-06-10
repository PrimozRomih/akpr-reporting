"""
One-time cleanup: remove non-client-account rows from ALLTIME and COPY LIBRARY.
Safe to re-run (already-clean tabs are left untouched).
"""
import gspread
from google.oauth2.service_account import Credentials
import config

KEEP_ACCOUNTS = config.CLIENT_ACCOUNTS  # {"SunContract NORDSTAR", "MH+"}

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

creds = Credentials.from_service_account_file(config.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES)
client = gspread.authorize(creds)
spreadsheet = client.open_by_key(config.GOOGLE_SHEETS_SPREADSHEET_ID)


def clean_tab(tab_name: str, account_col: int) -> None:
    """Keep only rows where column `account_col` (0-based) is in KEEP_ACCOUNTS."""
    try:
        ws = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        print(f"  {tab_name}: tab not found, skipping.")
        return

    all_rows = ws.get_all_values()
    if not all_rows:
        print(f"  {tab_name}: empty, skipping.")
        return

    header = all_rows[0]
    data   = all_rows[1:]

    kept    = [r for r in data if len(r) > account_col and r[account_col] in KEEP_ACCOUNTS]
    removed = len(data) - len(kept)

    print(f"  {tab_name}: {len(data)} rows → keeping {len(kept)}, removing {removed}.")

    if removed == 0:
        return

    ws.clear()
    ws.update([header] + kept, "A1", value_input_option="USER_ENTERED")
    print(f"  {tab_name}: rewritten.")


# ALLTIME headers: Week Start | Account | Campaign | ...  → account at col 1
clean_tab("ALLTIME", account_col=1)

# COPY LIBRARY headers: Week Start | Account | Campaign | ...  → account at col 1
clean_tab("COPY LIBRARY", account_col=1)

print("\nDone.")
