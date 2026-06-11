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

# Max lookback window for daily insights
LOOKBACK_DAYS = 90

# Tab name overrides: Meta account name -> Sheet tab name
TAB_NAME_MAP = {
    "SunContract NORDSTAR": "SunContract",
    "MH+": "MH+",
}

# Only these accounts get their own CI tab
CLIENT_ACCOUNTS = set(TAB_NAME_MAP.keys())

# Target CPL per account (EUR). None = not yet configured.
TARGET_CPL = {
    "SunContract NORDSTAR": 9.0,
    "MH+": None,
}
