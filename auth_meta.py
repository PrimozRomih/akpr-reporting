"""
Meta OAuth flow.

Run once to get a long-lived user access token:
    python auth_meta.py

This opens a browser for login, captures the code via a local callback server,
exchanges it for a short-lived token, then exchanges that for a 60-day
long-lived token, and saves it to .env.
"""

import http.server
import os
import threading
import urllib.parse
import webbrowser
from typing import Optional

import requests
from dotenv import set_key

import config

REDIRECT_URI = "http://localhost:8888/callback"
AUTH_URL = "https://www.facebook.com/v19.0/dialog/oauth"
TOKEN_URL = "https://graph.facebook.com/v19.0/oauth/access_token"
EXTEND_URL = "https://graph.facebook.com/v19.0/oauth/access_token"

SCOPES = [
    "ads_read",
    "ads_management",
    "business_management",
]

_auth_code: Optional[str] = None


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        global _auth_code
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if "code" in params:
            _auth_code = params["code"][0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<h2>Auth successful! You can close this tab.</h2>")
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"<h2>Auth failed. Check terminal.</h2>")

    def log_message(self, *args):
        pass  # suppress request logs


def get_short_lived_token(code: str) -> str:
    resp = requests.get(TOKEN_URL, params={
        "client_id": config.META_APP_ID,
        "client_secret": config.META_APP_SECRET,
        "redirect_uri": REDIRECT_URI,
        "code": code,
    })
    resp.raise_for_status()
    return resp.json()["access_token"]


def get_long_lived_token(short_token: str) -> dict:
    resp = requests.get(EXTEND_URL, params={
        "grant_type": "fb_exchange_token",
        "client_id": config.META_APP_ID,
        "client_secret": config.META_APP_SECRET,
        "fb_exchange_token": short_token,
    })
    resp.raise_for_status()
    return resp.json()


def run():
    # 1. Build login URL
    params = urllib.parse.urlencode({
        "client_id": config.META_APP_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": ",".join(SCOPES),
        "response_type": "code",
    })
    url = f"{AUTH_URL}?{params}"
    print("Opening browser for Meta login...")
    print(f"If it doesn't open automatically, visit:\n  {url}\n")
    print("Waiting for you to complete login in the browser...")
    webbrowser.open(url)

    # 2. Start local callback server — loops until code is received
    server = http.server.HTTPServer(("localhost", 8888), _CallbackHandler)
    server.timeout = 5  # handle_request polls every 5s
    while not _auth_code:
        server.handle_request()
    server.server_close()

    print("Auth code received. Exchanging for tokens...")

    # 4. Get tokens
    short = get_short_lived_token(_auth_code)
    data = get_long_lived_token(short)
    long_token = data["access_token"]
    expires_in = data.get("expires_in", "unknown")

    print(f"Long-lived token obtained (expires in {expires_in}s / ~60 days).")

    # 5. Save to .env
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if not os.path.exists(env_path):
        open(env_path, "a").close()
    set_key(env_path, "META_ACCESS_TOKEN", long_token)
    print(f"Token saved to .env")

    # 6. List accessible ad accounts
    resp = requests.get(
        "https://graph.facebook.com/v19.0/me/adaccounts",
        params={
            "access_token": long_token,
            "fields": "id,name,account_status",
            "limit": 100,
        },
    )
    resp.raise_for_status()
    accounts = resp.json().get("data", [])
    print(f"\nAccessible ad accounts ({len(accounts)}):")
    for acc in accounts:
        status = "active" if acc.get("account_status") == 1 else acc.get("account_status")
        print(f"  {acc['id']}  {acc['name']}  [{status}]")


if __name__ == "__main__":
    run()
