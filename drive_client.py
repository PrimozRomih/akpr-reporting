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
from datetime import date
from typing import Dict, List, Optional, Tuple

import requests
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

import config

from google.oauth2.service_account import Credentials as SACredentials

TOKEN_FILE = os.path.join(os.path.dirname(__file__), "google_token.json")
ROOT_FOLDER_NAME  = "AKPR Reporting"
THUMB_FOLDER_NAME = "Thumbnails"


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
    ads: list,
) -> None:
    """Overwrite a Google Doc with the ad set's copy + performance snapshot."""
    doc = docs_service.documents().get(documentId=doc_id).execute()
    end_idx = 1
    for el in doc.get("body", {}).get("content", []):
        end_idx = max(end_idx, el.get("endIndex", 1))

    api_requests = []
    if end_idx > 2:
        api_requests.append({
            "deleteContentRange": {
                "range": {"startIndex": 1, "endIndex": end_idx - 1}
            }
        })

    text_parts = []  # (text, paragraph_style, link_url_or_None)
    text_parts.append((f"{adset_name}\n", "HEADING_1", None))
    text_parts.append((f"Updated: {date.today().isoformat()}\n\n", "NORMAL_TEXT", None))

    for ad in ads:
        ad_name     = ad.get("ad_name", "")
        landing_url = ad.get("landing_page_url", "")
        ci_status   = ad.get("ci_status", "")
        spend_7d    = ad.get("spend_7d") or 0
        results_7d  = ad.get("results_7d") or 0
        cpl_7d      = ad.get("cpl_7d")

        # Multi-variant fields — fall back to single value if lists absent
        headlines    = ad.get("headlines")    or ([ad.get("headline")]    if ad.get("headline")    else [])
        descriptions = ad.get("descriptions") or ([ad.get("description")] if ad.get("description") else [])
        bodies       = ad.get("bodies")       or ([ad.get("primary_text")] if ad.get("primary_text") else [])

        text_parts.append((f"{ad_name}\n", "HEADING_2", None))

        for i, h in enumerate(headlines, 1):
            label = "Headline" if len(headlines) == 1 else f"Headline {i}"
            text_parts.append((f"{label}: {h}\n", "NORMAL_TEXT", None))

        for i, d in enumerate(descriptions, 1):
            label = "Description" if len(descriptions) == 1 else f"Description {i}"
            text_parts.append((f"{label}: {d}\n", "NORMAL_TEXT", None))

        for i, b in enumerate(bodies, 1):
            label = "Primary Text" if len(bodies) == 1 else f"Primary Text {i}"
            text_parts.append((f"{label}:\n{b}\n\n", "NORMAL_TEXT", None))

        if landing_url:
            text_parts.append(("Landing Page: ", "NORMAL_TEXT", None))
            text_parts.append((f"{landing_url}\n", "NORMAL_TEXT", landing_url))

        cpl_str = f"\u20ac{cpl_7d:.2f}" if cpl_7d is not None else "\u2014"
        text_parts.append((
            f"{ci_status}  |  Spend 7d: \u20ac{spend_7d:.2f}  |  "
            f"Results 7d: {results_7d}  |  CPL 7d: {cpl_str}\n\n",
            "NORMAL_TEXT", None,
        ))

    full_text = "".join(t for t, _, __ in text_parts)
    api_requests.append({
        "insertText": {"location": {"index": 1}, "text": full_text}
    })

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
            link_text = text.rstrip("\n")
            if link_text:
                api_requests.append({
                    "updateTextStyle": {
                        "range": {"startIndex": idx, "endIndex": idx + len(link_text)},
                        "textStyle": {
                            "link": {"url": link_url},
                            "foregroundColor": {"color": {"rgbColor": {
                                "red": 0.07, "green": 0.38, "blue": 0.78
                            }}},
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


def ensure_adset_docs(accounts: List[dict]) -> Dict[Tuple[str, str], str]:
    """
    For each unique Ad Set in the given accounts, ensure a Google Doc exists.
    Docs live in: AKPR Reporting / [Account Name] / Docs / [Account] - [Ad Set].
    Returns {(account_name, adset_name): doc_url}.
    """
    service      = _get_service()
    docs_service = _get_docs_service()
    root_id      = _find_or_create_folder(service, ROOT_FOLDER_NAME)
    result: Dict[Tuple[str, str], str] = {}

    for account in accounts:
        acc_name = account["name"]
        ads      = account.get("ads", [])

        client_folder_id = _find_or_create_folder(service, acc_name, root_id)
        docs_folder_id   = _find_or_create_folder(service, "Docs", client_folder_id)

        # Group ads by ad set
        adset_ads: Dict[str, list] = {}
        for ad in ads:
            adset = ad.get("adset_name", "")
            if adset:
                adset_ads.setdefault(adset, []).append(ad)

        for adset_name in sorted(adset_ads.keys()):
            adset_ad_list = adset_ads[adset_name]
            doc_name      = f"{acc_name} - {adset_name}"
            doc_url       = _find_or_create_doc(service, doc_name, docs_folder_id)
            result[(acc_name, adset_name)] = doc_url

            doc_id = _get_doc_id(doc_url)
            try:
                _populate_doc_content(docs_service, doc_id, adset_name, adset_ad_list)
                print(f"    Doc updated: {doc_name[:70]}")
            except Exception as e:
                print(f"    Warning: could not update doc '{doc_name}': {e}")

            time.sleep(0.5)  # avoid Docs API rate limits

    return result


def _get_sa_drive_service():
    """Drive v3 service using service account credentials (no user OAuth needed)."""
    creds = SACredentials.from_service_account_file(
        config.GOOGLE_SERVICE_ACCOUNT_FILE,
        scopes=["https://www.googleapis.com/auth/drive"],
    )
    return build("drive", "v3", credentials=creds)


def _find_file_in_folder(service, file_name: str, folder_id: str) -> Optional[str]:
    """Return file_id if name exists (non-trashed) in folder, else None."""
    safe = file_name.replace("'", "\\'")
    results = service.files().list(
        q=(
            f"name = '{safe}' and '{folder_id}' in parents "
            "and trashed = false"
        ),
        fields="files(id)",
        pageSize=1,
    ).execute()
    files = results.get("files", [])
    return files[0]["id"] if files else None


def upload_thumbnails_for_ci(ads: List[dict], account_name: str) -> Dict[str, str]:
    """
    For every ad that has a thumbnail_url, download it and upload to Drive
    under AKPR Reporting/Thumbnails/{account_name}/ using user OAuth credentials
    (google_token.json — same auth as the existing Docs flow).

    Files are named thumb_{ad_id}.jpg.  Existing files are reused.
    Returns {ad_id: 'https://drive.google.com/thumbnail?id=FILE_ID&sz=w400'}.
    On any failure the affected ad is silently skipped.
    """
    result: Dict[str, str] = {}
    try:
        service   = _get_service()          # user OAuth (google_token.json)
        root_id   = _find_or_create_folder(service, ROOT_FOLDER_NAME)
        thumb_id  = _find_or_create_folder(service, THUMB_FOLDER_NAME, root_id)
        folder_id = _find_or_create_folder(service, _safe_name(account_name), thumb_id)
    except Exception as e:
        print(f"    Warning: Drive thumbnail folder setup failed: {e}")
        return result

    for ad in ads:
        ad_id    = ad.get("ad_id", "")
        src_url  = ad.get("thumbnail_url", "")
        if not ad_id or not src_url:
            continue

        file_name = f"thumb_{ad_id}.jpg"
        try:
            image_bytes = _download_image(src_url)
            if not image_bytes:
                continue

            media       = MediaIoBaseUpload(io.BytesIO(image_bytes), mimetype="image/jpeg")
            existing_id = _find_file_in_folder(service, file_name, folder_id)

            if existing_id:
                # Update content in-place (keeps same file_id / Drive URL)
                service.files().update(
                    fileId=existing_id,
                    media_body=media,
                ).execute()
                file_id = existing_id
            else:
                uploaded = service.files().create(
                    body={"name": file_name, "parents": [folder_id]},
                    media_body=media,
                    fields="id",
                ).execute()
                file_id = uploaded["id"]
                service.permissions().create(
                    fileId=file_id,
                    body={"type": "anyone", "role": "reader"},
                ).execute()

            result[ad_id] = (
                f"https://drive.google.com/thumbnail?id={file_id}&sz=w400"
            )
        except Exception as e:
            print(f"    Warning: thumb upload failed for {ad_id}: {e}")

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
