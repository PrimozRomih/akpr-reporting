"""Delete all spreadsheet tabs except the ones we want to keep."""
import gspread
from google.oauth2.service_account import Credentials
import config

KEEP = {"OVERVIEW", "SunContract", "MH+"}

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

creds = Credentials.from_service_account_file(config.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES)
client = gspread.authorize(creds)
spreadsheet = client.open_by_key(config.GOOGLE_SHEETS_SPREADSHEET_ID)

sheets = spreadsheet.worksheets()
print(f"Found {len(sheets)} tabs:")
for ws in sheets:
    print(f"  {'KEEP' if ws.title in KEEP else 'DELETE':6s}  {ws.title!r}")

to_delete = [ws for ws in sheets if ws.title not in KEEP]

if not to_delete:
    print("\nNothing to delete.")
else:
    # Google Sheets requires at least 1 sheet — delete all but last in one pass
    print(f"\nDeleting {len(to_delete)} tab(s)...")
    reqs = [{"deleteSheet": {"sheetId": ws.id}} for ws in to_delete]
    spreadsheet.batch_update({"requests": reqs})
    print("Done.")

remaining = [ws.title for ws in spreadsheet.worksheets()]
print(f"\nRemaining tabs: {remaining}")
