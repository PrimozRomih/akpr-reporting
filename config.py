import os
from dotenv import load_dotenv

load_dotenv()

META_APP_ID = os.environ["META_APP_ID"]
META_APP_SECRET = os.environ["META_APP_SECRET"]
META_ACCESS_TOKEN = os.environ.get("META_ACCESS_TOKEN", "")

GOOGLE_SERVICE_ACCOUNT_FILE = os.environ.get(
    "GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json"
)
GOOGLE_SHEETS_SPREADSHEET_ID = os.environ["GOOGLE_SHEETS_SPREADSHEET_ID"]

# Reporting window: last 7 days
REPORT_DAYS = 7

# Winning ads threshold: top 20%
WINNING_ADS_PERCENTILE = 0.80

# Tab name overrides: Meta account name → Sheet tab name
TAB_NAME_MAP = {
    "SunContract NORDSTAR": "SunContract",
    "MH+": "MH+",
}

# Only these accounts get their own weekly client tab
CLIENT_ACCOUNTS = set(TAB_NAME_MAP.keys())
