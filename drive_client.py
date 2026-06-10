"""
Google Drive client.

Creates folder hierarchy:
  AKPR Reporting/
    [Client Name]/
      [Campaign Name]/
        [rank]_[ad_name]_[metric].jpg

Returns a public shareable link for each uploaded file.
"""

import io
import os
import re
import time
from typing import Dict, List, Optional, Tuple

import requests
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

import config

TOKEN_FILE = os.path.join(os.path.dirname(__file__), "google_token.json")
ROOT_FOLDER_NAME = "AKPR Reporting"


def _get_creds():
    if not os.path.exists(TOKEN_FILE):
        raise FileNotFoundError("google_token.json not found. Run: python auth_google.py")
    creds = Credentials.from_authorized_user_file(TOKEN_FILE)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return creds


def _get_service():
    return build("drive", "v3", credentials=_get_creds())


def _get_docs_service():
    return build("docs", "v1", credentials=_get_creds())


def _safe_name(name: str) -> str:
    """Remove characters invalid in Drive folder/file names."""
    return re.sub(r'[/\\<>:"|?*]', "_", name).strip()[:100]


def _find_or_create_folder(service, name: str, parent_id: Optional[str] = None) -> str:
    """Return folder ID, creating it if it doesn't exist."""
    safe = _safe_name(name)
    query = (
        f"name = '{safe}' and mimeType = 'application/vnd.google-apps.folder' "
        f"and trashed = false"
    )
    if parent_id:
        query += f" and '{parent_id}' in parents"

    results = service.files().list(
        q=query,
        spaces="drive",
        fields="files(id, name)",
        pageSize=1,
    ).execute()

    files = results.get("files", [])
    if files:
        return files[0]["id"]

    # Create it
    metadata = {
        "name": safe,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if parent_id:
        metadata["parents"] = [parent_id]

    folder = service.files().create(body=metadata, fields="id").execute()
    return folder["id"]


def _make_file_public(service, file_id: str) -> str:
    """Grant anyone-with-link read access and return the shareable URL."""
    service.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
    ).execute()
    return f"https://drive.google.com/file/d/{file_id}/view?usp=sharing"


def _download_image(url: str) -> Optional[bytes]:
    try:
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        return resp.content
    except Exception as e:
        print(f"    Warning: could not download thumbnail: {e}")
        return None


def upload_winning_creatives(
    accounts: List[dict],
    access_token: str,
) -> Dict[str, str]:
    """
    For each winning ad, upload its creative thumbnail to Google Drive.
    Uses thumbnail_url already fetched by meta_client (no extra API calls).

    Returns:
        {ad_id: drive_url}
    """
    service = _get_service()
    drive_links: Dict[str, str] = {}

    root_id = _find_or_create_folder(service, ROOT_FOLDER_NAME)

    for account in accounts:
        acc_name = account["name"]
        winners = [r for r in account["rows"] if r.get("is_winner")]
        if not winners:
            continue

        client_folder_id = _find_or_create_folder(service, acc_name, root_id)

        # Group winners by campaign
        campaigns: Dict[str, list] = {}
        for w in winners:
            campaigns.setdefault(w["campaign_name"], []).append(w)

        for campaign_name, ads in campaigns.items():
            campaign_folder_id = _find_or_create_folder(service, campaign_name, client_folder_id)

            # Sort: lowest CPL first (leads), then CTR desc
            sorted_ads = sorted(
                ads,
                key=lambda x: (x["leads"] > 0, -x.get("cpl", 999) if x["leads"] > 0 else 0, x.get("ctr", 0)),
                reverse=True,
            )

            for rank, ad in enumerate(sorted_ads, start=1):
                ad_id = ad["ad_id"]

                # Use pre-fetched thumbnail URL from creative details
                thumbnail_url = ad.get("thumbnail_url", "")
                if not thumbnail_url:
                    # Fall back to API fetch only if not available
                    thumbnail_url = _fetch_thumbnail_url(ad_id, access_token) or ""
                if not thumbnail_url:
                    continue

                image_bytes = _download_image(thumbnail_url)
                if not image_bytes:
                    continue

                # File naming: CPL metric for lead accounts, CTR otherwise
                if ad.get("leads", 0) > 0 and ad.get("cpl", 0) > 0:
                    metric_label = f"CPL{ad['cpl']:.2f}"
                elif ad.get("roas", 0) > 0:
                    metric_label = f"ROAS{ad['roas']:.2f}x"
                else:
                    metric_label = f"CTR{ad['ctr']:.2f}pct"

                file_name = _safe_name(f"{rank:02d}_{ad['ad_name']}_{metric_label}") + ".jpg"

                media = MediaIoBaseUpload(io.BytesIO(image_bytes), mimetype="image/jpeg")
                file_meta = {"name": file_name, "parents": [campaign_folder_id]}
                uploaded = service.files().create(
                    body=file_meta, media_body=media, fields="id"
                ).execute()

                file_id = uploaded["id"]
                url = _make_file_public(service, file_id)
                drive_links[ad_id] = url
                print(f"    Uploaded: {file_name}")

    return drive_links


def _find_or_create_doc(service, name: str, parent_id: str) -> str:
    """Return the webViewLink for an existing Google Doc, creating it if absent."""
    safe = _safe_name(name)
    safe_escaped = safe.replace("'", "\\'")
    query = (
        f"name = '{safe_escaped}' "
        f"and mimeType = 'application/vnd.google-apps.document' "
        f"and trashed = false "
        f"and '{parent_id}' in parents"
    )
    results = service.files().list(
        q=query, spaces="drive", fields="files(id,webViewLink)", pageSize=1
    ).execute()
    files = results.get("files", [])
    if files:
        f = files[0]
        return f.get("webViewLink", f"https://docs.google.com/document/d/{f['id']}/edit")
    metadata = {
        "name": safe,
        "mimeType": "application/vnd.google-apps.document",
        "parents": [parent_id],
    }
    doc = service.files().create(body=metadata, fields="id,webViewLink").execute()
    return doc.get("webViewLink", f"https://docs.google.com/document/d/{doc['id']}/edit")


def _get_doc_id(doc_url: str) -> str:
    """Extract the document ID from a Google Docs URL."""
    m = re.search(r'/document/d/([a-zA-Z0-9_-]+)', doc_url)
    return m.group(1) if m else doc_url


def _populate_doc_content(
    docs_service,
    doc_id: str,
    adset_name: str,
    landing_url: str,
    week_label: str,
    ads: list,
    currency: str,
) -> None:
    """Overwrite a Google Doc with the current week's ad set report."""
    # Get current doc length so we can clear it
    doc = docs_service.documents().get(documentId=doc_id).execute()
    end_idx = 1
    for el in doc.get("body", {}).get("content", []):
        end_idx = max(end_idx, el.get("endIndex", 1))

    api_requests = []

    # Clear existing body (the doc always keeps one trailing newline at end_idx-1)
    if end_idx > 2:
        api_requests.append({
            "deleteContentRange": {
                "range": {"startIndex": 1, "endIndex": end_idx - 1}
            }
        })

    # Build (text, style, link_url) tuples
    # link_url is only set for the [View Creative] token
    text_parts = []  # (text, paragraph_style, link_url_or_None)

    text_parts.append((f"{adset_name}\n", "HEADING_1", None))
    text_parts.append((f"Week: {week_label}\n", "NORMAL_TEXT", None))
    if landing_url:
        text_parts.append((f"Landing Page: {landing_url}\n", "NORMAL_TEXT", None))
    text_parts.append(("\n", "NORMAL_TEXT", None))

    for ad in ads:
        results  = ad.get("leads", 0)
        spend    = ad["spend"]
        ctr      = ad["ctr"]
        cpl      = round(spend / results, 2) if results > 0 else 0
        winner   = "YES" if ad.get("is_winner") else "NO"
        cost_str = f"{currency} {cpl:.2f}" if results > 0 else "—"

        # Ad name as H2
        text_parts.append((f"{ad['ad_name']}\n", "HEADING_2", None))

        # Headlines: numbered list from asset_feed_spec if available, else single
        headlines = ad.get("headlines") or ([ad["headline"]] if ad.get("headline") else [])
        if len(headlines) == 1:
            text_parts.append((f"Headline: {headlines[0]}\n", "NORMAL_TEXT", None))
        elif len(headlines) > 1:
            text_parts.append(("Headlines:\n", "NORMAL_TEXT", None))
            for i, h in enumerate(headlines, 1):
                text_parts.append((f"  {i}. {h}\n", "NORMAL_TEXT", None))

        # Bodies: numbered list from asset_feed_spec if available, else single
        bodies = ad.get("bodies") or ([ad["body"]] if ad.get("body") else [])
        if len(bodies) == 1:
            text_parts.append((f"Primary Text:\n{bodies[0]}\n", "NORMAL_TEXT", None))
        elif len(bodies) > 1:
            text_parts.append(("Primary Texts:\n", "NORMAL_TEXT", None))
            for i, b in enumerate(bodies, 1):
                text_parts.append((f"  {i}. {b}\n", "NORMAL_TEXT", None))

        # [View Creative] hyperlink
        creative_url = ad.get("video_permalink") or ad.get("thumbnail_url") or ad.get("link_url", "")
        if creative_url:
            text_parts.append(("[View Creative]\n", "NORMAL_TEXT", creative_url))
        elif ad.get("thumbnail_url"):
            text_parts.append((f"Creative: {ad['thumbnail_url']}\n", "NORMAL_TEXT", None))

        text_parts.append((
            f"CTR: {ctr:.2f}%  |  Risultati: {results}  |  "
            f"Cost per Result: {cost_str}  |  Spend: {currency} {spend:.2f}\n",
            "NORMAL_TEXT", None,
        ))
        text_parts.append((f"Winner: {winner}\n", "NORMAL_TEXT", None))
        text_parts.append(("\n", "NORMAL_TEXT", None))

    full_text = "".join(t for t, _, __ in text_parts)

    # Insert all text at once
    api_requests.append({
        "insertText": {
            "location": {"index": 1},
            "text": full_text,
        }
    })

    # Apply paragraph styles and hyperlinks
    idx = 1
    for text, style, link_url in text_parts:
        if style != "NORMAL_TEXT" and text.strip():
            api_requests.append({
                "updateParagraphStyle": {
                    "range": {"startIndex": idx, "endIndex": idx + len(text)},
                    "paragraphStyle": {"namedStyleType": style},
                    "fields": "namedStyleType",
                }
            })
        if link_url and text.strip():
            # Apply hyperlink to the text (excluding trailing newline)
            link_text = text.rstrip("\n")
            api_requests.append({
                "updateTextStyle": {
                    "range": {"startIndex": idx, "endIndex": idx + len(link_text)},
                    "textStyle": {
                        "link": {"url": link_url},
                        "foregroundColor": {"color": {"rgbColor": {"red": 0.07, "green": 0.38, "blue": 0.78}}},
                        "underline": True,
                    },
                    "fields": "link,foregroundColor,underline",
                }
            })
        idx += len(text)

    docs_service.documents().batchUpdate(
        documentId=doc_id,
        body={"requests": api_requests},
    ).execute()


def ensure_adset_docs(
    accounts: List[dict],
    date_range: Optional[Dict] = None,
) -> Dict[Tuple[str, str], str]:
    """
    For each unique Ad Set in the given accounts, ensure a Google Doc exists.
    Docs live in: AKPR Reporting / [Account Name] / Docs / [Account] - [Ad Set].
    Returns {(account_name, adset_name): doc_url}.
    """
    service      = _get_service()
    docs_service = _get_docs_service()
    root_id      = _find_or_create_folder(service, ROOT_FOLDER_NAME)
    result: Dict[Tuple[str, str], str] = {}
    week_label = (
        f"{date_range['since']} to {date_range['until']}" if date_range else ""
    )

    for account in accounts:
        acc_name = account["name"]
        currency = account.get("currency", "EUR")
        rows     = account.get("rows", [])

        client_folder_id = _find_or_create_folder(service, acc_name, root_id)
        docs_folder_id   = _find_or_create_folder(service, "Docs", client_folder_id)

        # Group rows by ad set
        adset_rows: Dict[str, list] = {}
        for row in rows:
            adset = row.get("adset_name", "")
            if adset:
                adset_rows.setdefault(adset, []).append(row)

        for adset in sorted(adset_rows.keys()):
            ads      = adset_rows[adset]
            doc_name = f"{acc_name} - {adset}"
            doc_url  = _find_or_create_doc(service, doc_name, docs_folder_id)
            result[(acc_name, adset)] = doc_url

            landing_url = next(
                (ad.get("link_url", "") for ad in ads if ad.get("link_url")), ""
            )
            doc_id = _get_doc_id(doc_url)
            try:
                _populate_doc_content(
                    docs_service, doc_id, adset, landing_url, week_label, ads, currency
                )
                print(f"    Doc updated: {doc_name[:70]}")
            except Exception as e:
                print(f"    Warning: could not update doc '{doc_name}': {e}")

            time.sleep(0.5)  # avoid Docs API rate limits

    return result


def _fetch_thumbnail_url(ad_id: str, access_token: str) -> Optional[str]:
    """
    Fetch the thumbnail URL for an ad's creative via the Graph API.
    Returns the first available thumbnail URL or None.
    """
    try:
        # First get the creative ID
        resp = requests.get(
            f"https://graph.facebook.com/v19.0/{ad_id}",
            params={
                "access_token": access_token,
                "fields": "creative{id,thumbnail_url,image_url}",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        creative = data.get("creative", {})

        # Prefer thumbnail_url, fall back to image_url
        url = creative.get("thumbnail_url") or creative.get("image_url")
        if url:
            return url

        # If still nothing, try fetching thumbnail via adcreatives endpoint
        creative_id = creative.get("id")
        if creative_id:
            r2 = requests.get(
                f"https://graph.facebook.com/v19.0/{creative_id}/thumbnails",
                params={"access_token": access_token},
                timeout=10,
            )
            r2.raise_for_status()
            thumbs = r2.json().get("data", [])
            if thumbs:
                return thumbs[0].get("uri")

    except Exception as e:
        print(f"    Warning: thumbnail fetch failed for ad {ad_id}: {e}")

    return None
