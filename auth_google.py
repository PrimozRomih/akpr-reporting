"""
Google OAuth flow for Drive access (run once).

Requires google_client_secrets.json (Desktop app type) downloaded from
Google Cloud Console → APIs & Services → Credentials.

Saves token to google_token.json for use by drive_client.py.
"""

import http.server
import json
import os
import urllib.parse
import webbrowser
from typing import Optional

from google_auth_oauthlib.flow import Flow

SCOPES = ["https://www.googleapis.com/auth/drive"]
REDIRECT_URI = "http://localhost:8889/callback"

CLIENT_SECRETS_FILE = os.path.join(os.path.dirname(__file__), "google_client_secrets.json")
TOKEN_FILE = os.path.join(os.path.dirname(__file__), "google_token.json")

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
            self.wfile.write(b"<h2>Google auth successful! You can close this tab.</h2>")
        else:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"<h2>Auth failed. Check terminal.</h2>")

    def log_message(self, *args):
        pass


def run():
    if not os.path.exists(CLIENT_SECRETS_FILE):
        raise FileNotFoundError(
            "google_client_secrets.json not found.\n"
            "Download it from Google Cloud Console → APIs & Services → Credentials\n"
            "(OAuth 2.0 Client ID, Desktop app type)"
        )

    flow = Flow.from_client_secrets_file(
        CLIENT_SECRETS_FILE,
        scopes=SCOPES,
        redirect_uri=REDIRECT_URI,
    )

    auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")

    print("Open this URL in your browser to authorise Google Drive access:\n")
    print(f"  {auth_url}\n")
    webbrowser.open(auth_url)
    print("Waiting for authorisation (complete login in browser)...")

    # Local callback server — polls until code received
    server = http.server.HTTPServer(("localhost", 8889), _CallbackHandler)
    server.timeout = 5
    while not _auth_code:
        server.handle_request()
    server.server_close()

    print("Code received. Fetching token...")
    flow.fetch_token(code=_auth_code)
    creds = flow.credentials

    with open(TOKEN_FILE, "w") as f:
        f.write(creds.to_json())

    print(f"Google token saved to {TOKEN_FILE}")
    print("Drive access authorised. You can now run: python main.py")


if __name__ == "__main__":
    run()
