"""
Pulls weekly ad metrics + creative details for all accessible Meta ad accounts.
"""

import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import requests

import config

GRAPH_BASE = "https://graph.facebook.com/v19.0"

LEAD_ACTION_TYPES = [
    "onsite_conversion.lead_grouped",
    "offsite_conversion.fb_pixel_lead",
    "lead",
]

INSIGHT_FIELDS = [
    "account_id",
    "account_name",
    "ad_id",
    "ad_name",
    "adset_name",
    "campaign_name",
    "spend",
    "impressions",
    "reach",
    "frequency",
    "ctr",
    "cpc",
    "cpm",
    "actions",
    "action_values",
]

# Fields fetched from the creative object via the ad batch (no thumbnail — fetched separately)
CREATIVE_FIELDS = (
    "id,link_url,"
    "call_to_action_type,title,body,"
    "object_story_spec,asset_feed_spec"
)


# ── Date range ────────────────────────────────────────────────────────────────

def _date_range() -> Dict[str, str]:
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=config.REPORT_DAYS - 1)
    return {"since": start.isoformat(), "until": end.isoformat()}


# ── Pagination helper ─────────────────────────────────────────────────────────

def _get_all_pages(url: str, params: dict) -> List[dict]:
    results = []
    while url:
        resp = requests.get(url, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        results.extend(data.get("data", []))
        url = data.get("paging", {}).get("next")
        params = {}
    return results


# ── Account list ──────────────────────────────────────────────────────────────

def get_ad_accounts() -> List[dict]:
    accounts = _get_all_pages(
        f"{GRAPH_BASE}/me/adaccounts",
        {
            "access_token": config.META_ACCESS_TOKEN,
            "fields": "id,name,account_status,currency",
            "limit": 100,
        },
    )
    return [a for a in accounts if a.get("account_status") == 1]


# ── Action extraction helpers ─────────────────────────────────────────────────

def _extract_action_value(row: dict, action_type: str) -> float:
    for entry in row.get("action_values", []):
        if entry.get("action_type") == action_type:
            return float(entry["value"])
    return 0.0


def _extract_action_count(row: dict, action_type: str) -> float:
    for entry in row.get("actions", []):
        if entry.get("action_type") == action_type:
            return float(entry["value"])
    return 0.0


def _compute_leads(row: dict) -> int:
    # 1. Standard lead types
    onsite = _extract_action_count(row, "onsite_conversion.lead_grouped")
    offsite = _extract_action_count(row, "offsite_conversion.fb_pixel_lead")
    combined = onsite + offsite
    if combined > 0:
        return int(combined)
    lead = _extract_action_count(row, "lead")
    if lead > 0:
        return int(lead)
    # 2. Purchase types (e-commerce accounts, e.g. MH+)
    purchase = int(
        _extract_action_count(row, "omni_purchase") or
        _extract_action_count(row, "offsite_conversion.fb_pixel_purchase") or
        _extract_action_count(row, "purchase")
    )
    if purchase > 0:
        return purchase
    # 3. Custom conversions (e.g. SunContract uses offsite_conversion.custom.*)
    custom_total = 0
    for entry in row.get("actions", []):
        if entry.get("action_type", "").startswith("offsite_conversion.custom."):
            custom_total += int(float(entry["value"]))
    return custom_total


def _map_status(effective_status: str) -> str:
    if effective_status == "ACTIVE":
        return "Active"
    if effective_status in ("PAUSED", "ADSET_PAUSED", "CAMPAIGN_PAUSED"):
        return "Paused"
    return effective_status.title() if effective_status else ""


def _compute_roas(row: dict) -> float:
    spend = float(row.get("spend", 0) or 0)
    if spend == 0:
        return 0.0
    purchase_value = _extract_action_value(row, "omni_purchase") or \
                     _extract_action_value(row, "purchase")
    return round(purchase_value / spend, 4)


# ── Row normalisation ─────────────────────────────────────────────────────────

def _normalize_row(row: dict) -> dict:
    spend = float(row.get("spend", 0) or 0)
    impressions = int(row.get("impressions", 0) or 0)
    reach = int(row.get("reach", 0) or 0)
    frequency = round(float(row.get("frequency", 0) or 0), 2)
    ctr = float(row.get("ctr", 0) or 0)
    cpc = float(row.get("cpc", 0) or 0)
    cpm = float(row.get("cpm", 0) or 0)
    roas = _compute_roas(row)
    purchases = int(_extract_action_count(row, "omni_purchase") or
                    _extract_action_count(row, "purchase"))
    purchase_value = _extract_action_value(row, "omni_purchase") or \
                     _extract_action_value(row, "purchase")
    leads = _compute_leads(row)
    cpl = round(spend / leads, 2) if leads > 0 else 0.0

    return {
        "account_id":     row.get("account_id", ""),
        "account_name":   row.get("account_name", ""),
        "campaign_name":  row.get("campaign_name", ""),
        "adset_name":     row.get("adset_name", ""),
        "ad_id":          row.get("ad_id", ""),
        "ad_name":        row.get("ad_name", ""),
        "spend":          round(spend, 2),
        "impressions":    impressions,
        "reach":          reach,
        "frequency":      frequency,
        "ctr":            round(ctr, 4),
        "cpc":            round(cpc, 4),
        "cpm":            round(cpm, 4),
        "leads":          leads,
        "cpl":            cpl,
        "purchases":      purchases,
        "purchase_value": round(purchase_value, 2),
        "roas":           roas,
        # Creative/ad fields filled in later by enrich_with_creative_details
        "thumbnail_url":   "",
        "link_url":        "",
        "is_video":        False,
        "video_permalink": "",
        "headline":        "",
        "body":            "",
        "description":     "",
        "cta":             "",
        "status":          "",
        "headlines":       [],
        "bodies":          [],
    }


# ── Creative details (batch API) ──────────────────────────────────────────────



def _parse_creative_data(creative: dict) -> dict:
    oss = creative.get("object_story_spec") or {}
    video_data = oss.get("video_data") or {}
    link_data = oss.get("link_data") or {}

    is_video = bool(video_data)
    video_id = video_data.get("video_id")

    # thumbnail_url is filled in by a dedicated second-pass batch (fetch_creative_thumbnails)
    thumbnail_url = ""

    link_url = (
        creative.get("link_url") or
        link_data.get("link") or
        video_data.get("call_to_action", {}).get("value", {}).get("link", "")
    )
    headline = (
        creative.get("title") or
        link_data.get("name") or
        video_data.get("title", "")
    )
    body = (
        creative.get("body") or
        link_data.get("message") or
        video_data.get("message", "")
    )
    description = link_data.get("description") or video_data.get("call_to_action", {}).get("value", {}).get("link_description", "")
    cta = creative.get("call_to_action_type") or link_data.get("call_to_action", {}).get("type", "")

    # Dynamic creative: multiple headlines/bodies via asset_feed_spec
    afs = creative.get("asset_feed_spec") or {}
    afs_titles = [t.get("text", "") for t in afs.get("titles", []) if t.get("text")]
    afs_bodies = [b.get("text", "") for b in afs.get("bodies", []) if b.get("text")]
    # If asset_feed_spec has content, use it; otherwise fall back to single values
    all_headlines = afs_titles if afs_titles else ([headline] if headline else [])
    all_bodies    = afs_bodies if afs_bodies else ([body] if body else [])

    return {
        "thumbnail_url":   thumbnail_url,
        "link_url":        link_url,
        "is_video":        is_video,
        "video_id":        video_id,
        "video_permalink": "",
        "headline":        headline,
        "body":            body,
        "description":     description,
        "cta":             cta,
        "headlines":       all_headlines,
        "bodies":          all_bodies,
    }


def _fetch_creative_thumbnails(
    creative_id_to_ad_ids: Dict[str, List[str]],
    access_token: str,
    result: Dict[str, dict],
) -> None:
    """Second-pass batch: fetch thumbnail_url at 1280x720 directly from each creative ID."""
    cids = list(creative_id_to_ad_ids.keys())
    for i in range(0, len(cids), 50):
        batch_cids = cids[i:i + 50]
        batch_payload = json.dumps([
            {
                "method": "GET",
                "relative_url": (
                    f"{cid}?fields=thumbnail_url,image_url"
                    "&thumbnail_width=1280&thumbnail_height=720"
                ),
            }
            for cid in batch_cids
        ])
        try:
            resp = requests.post(
                GRAPH_BASE,
                data={"access_token": access_token, "batch": batch_payload},
                timeout=30,
            )
            resp.raise_for_status()
            items = resp.json()
            for j, item in enumerate(items):
                if item and item.get("code") == 200:
                    body = json.loads(item["body"])
                    # Prefer image_url (full-res static image); fall back to sized thumbnail
                    thumb = body.get("image_url") or body.get("thumbnail_url", "")
                    cid = batch_cids[j]
                    for ad_id in creative_id_to_ad_ids[cid]:
                        if ad_id in result:
                            result[ad_id]["thumbnail_url"] = thumb
        except Exception as e:
            print(f"    Warning: thumbnail batch fetch failed: {e}")


def fetch_creative_details(ad_ids: List[str], access_token: str) -> Dict[str, dict]:
    """Batch-fetch creative details for all ad IDs (50 per request)."""
    if not ad_ids:
        return {}

    result: Dict[str, dict] = {}
    creative_id_to_ad_ids: Dict[str, List[str]] = {}

    # Pass 1: get creative metadata + creative ID (no thumbnail — too small when nested)
    for i in range(0, len(ad_ids), 50):
        batch_ids = ad_ids[i:i + 50]
        batch_payload = json.dumps([
            {
                "method": "GET",
                "relative_url": f"{ad_id}?fields=creative{{{CREATIVE_FIELDS}}},effective_status",
            }
            for ad_id in batch_ids
        ])
        try:
            resp = requests.post(
                GRAPH_BASE,
                data={"access_token": access_token, "batch": batch_payload},
                timeout=30,
            )
            resp.raise_for_status()
            items = resp.json()
            for j, item in enumerate(items):
                ad_id = batch_ids[j]
                if item and item.get("code") == 200:
                    body = json.loads(item["body"])
                    creative = body.get("creative") or {}
                    details = _parse_creative_data(creative)
                    details["status"] = _map_status(body.get("effective_status", ""))
                    result[ad_id] = details
                    cid = creative.get("id", "")
                    if cid:
                        creative_id_to_ad_ids.setdefault(cid, []).append(ad_id)
                else:
                    result[ad_id] = {}
        except Exception as e:
            print(f"    Warning: creative batch fetch failed: {e}")

    # Pass 2: fetch thumbnails at 1280×720 directly from creative IDs
    if creative_id_to_ad_ids:
        _fetch_creative_thumbnails(creative_id_to_ad_ids, access_token, result)

    # Second pass: fetch video permalink for video ads
    video_id_to_ad: Dict[str, str] = {}
    for ad_id, details in result.items():
        if details.get("is_video") and details.get("video_id"):
            video_id_to_ad[details["video_id"]] = ad_id

    if video_id_to_ad:
        vid_ids = list(video_id_to_ad.keys())
        for i in range(0, len(vid_ids), 50):
            batch_vids = vid_ids[i:i + 50]
            batch_payload = json.dumps([
                {"method": "GET", "relative_url": f"{vid}?fields=permalink_url"}
                for vid in batch_vids
            ])
            try:
                resp = requests.post(
                    GRAPH_BASE,
                    data={"access_token": access_token, "batch": batch_payload},
                    timeout=30,
                )
                resp.raise_for_status()
                items = resp.json()
                for j, item in enumerate(items):
                    if item and item.get("code") == 200:
                        body = json.loads(item["body"])
                        permalink = body.get("permalink_url", "")
                        vid_id = batch_vids[j]
                        ad_id = video_id_to_ad[vid_id]
                        if ad_id in result:
                            result[ad_id]["video_permalink"] = permalink
            except Exception as e:
                print(f"    Warning: video permalink batch fetch failed: {e}")

    return result


def enrich_with_creative_details(rows: List[dict], access_token: str) -> None:
    """Merge creative details into rows in-place. Adds [VIDEO] prefix for video ads."""
    ad_ids = [r["ad_id"] for r in rows if r.get("ad_id")]
    if not ad_ids:
        return

    creative_data = fetch_creative_details(ad_ids, access_token)

    for row in rows:
        details = creative_data.get(row["ad_id"], {})
        if not details:
            continue
        row["thumbnail_url"]   = details.get("thumbnail_url", "")
        row["link_url"]        = details.get("link_url", "")
        row["is_video"]        = details.get("is_video", False)
        row["video_permalink"] = details.get("video_permalink", "")
        row["headline"]        = details.get("headline", "")
        row["body"]            = details.get("body", "")
        row["description"]     = details.get("description", "")
        row["cta"]             = details.get("cta", "")
        row["status"]          = details.get("status", "")
        row["headlines"]       = details.get("headlines", [])
        row["bodies"]          = details.get("bodies", [])

        if details.get("is_video") and not row["ad_name"].startswith("[VIDEO]"):
            row["ad_name"] = "[VIDEO] " + row["ad_name"]


# ── Insights fetch ────────────────────────────────────────────────────────────

def get_insights_for_account(account_id: str) -> List[dict]:
    date_preset = _date_range()
    try:
        rows = _get_all_pages(
            f"{GRAPH_BASE}/{account_id}/insights",
            {
                "access_token": config.META_ACCESS_TOKEN,
                "level": "ad",
                "fields": ",".join(INSIGHT_FIELDS),
                "time_range": f'{{"since":"{date_preset["since"]}","until":"{date_preset["until"]}"}}',
                "filtering": (
                    '[{"field":"ad.effective_status","operator":"IN",'
                    '"value":["ACTIVE","PAUSED","ARCHIVED","DELETED","DISAPPROVED","WITH_ISSUES"]}]'
                ),
                "limit": 500,
            },
        )
    except Exception as e:
        print(f"    Warning: could not fetch insights ({e}). Skipping.")
        return []
    return [_normalize_row(r) for r in rows]


# ── Winning ad logic ──────────────────────────────────────────────────────────

def identify_winning_ads(rows: List[dict]) -> List[dict]:
    """
    Priority:
    1. Ads with >= 1 lead: top 20% lowest CPL are winners.
    2. No lead data: CTR > 2% AND spend > €5 are winners.
    """
    if not rows:
        return rows

    for r in rows:
        r["is_winner"] = False
        r["win_reason"] = ""

    ads_with_leads = [r for r in rows if r["leads"] > 0 and r["cpl"] > 0]

    if ads_with_leads:
        sorted_by_cpl = sorted(ads_with_leads, key=lambda x: x["cpl"])
        top_n = max(1, int(len(sorted_by_cpl) * (1 - config.WINNING_ADS_PERCENTILE)))
        winner_ids = {r["ad_id"] for r in sorted_by_cpl[:top_n]}
        for r in rows:
            if r["ad_id"] in winner_ids:
                r["is_winner"] = True
                r["win_reason"] = f"CPL €{r['cpl']:.2f}"
    else:
        for r in rows:
            if r["ctr"] > 2.0 and r["spend"] > 5.0:
                r["is_winner"] = True
                r["win_reason"] = f"CTR {r['ctr']:.2f}%"

    return rows


# ── Account summary ───────────────────────────────────────────────────────────

def get_account_summary(rows: List[dict]) -> dict:
    if not rows:
        return {}
    spend         = sum(r["spend"] for r in rows)
    impressions   = sum(r["impressions"] for r in rows)
    reach         = max(r["reach"] for r in rows)
    purchases     = sum(r["purchases"] for r in rows)
    purchase_value = sum(r["purchase_value"] for r in rows)
    leads         = sum(r["leads"] for r in rows)
    ctr           = (sum(r["ctr"] * r["impressions"] for r in rows) / impressions) if impressions else 0
    cpm           = (spend / impressions * 1000) if impressions else 0
    roas          = (purchase_value / spend) if spend else 0
    cpl           = round(spend / leads, 2) if leads > 0 else 0.0

    return {
        "account_name":  rows[0]["account_name"],
        "spend":         round(spend, 2),
        "impressions":   impressions,
        "reach":         reach,
        "ctr":           round(ctr, 4),
        "cpm":           round(cpm, 4),
        "leads":         leads,
        "cpl":           cpl,
        "purchases":     purchases,
        "purchase_value": round(purchase_value, 2),
        "roas":          round(roas, 4),
    }


# ── Main fetch ────────────────────────────────────────────────────────────────

def fetch_all() -> Dict[str, Any]:
    print("Fetching ad accounts...")
    accounts = get_ad_accounts()
    print(f"Found {len(accounts)} active ad account(s).")

    date_range = _date_range()
    result: Dict[str, Any] = {"accounts": [], "date_range": date_range}

    for acc in accounts:
        acc_id   = acc["id"]
        acc_name = acc["name"]
        print(f"  Pulling insights for: {acc_name} ({acc_id})...")
        rows = get_insights_for_account(acc_id)

        if rows:
            print(f"    Fetching creative details ({len(rows)} ads)...")
            enrich_with_creative_details(rows, config.META_ACCESS_TOKEN)

        rows = identify_winning_ads(rows)
        summary = get_account_summary(rows)

        result["accounts"].append({
            "id":       acc_id,
            "name":     acc_name,
            "currency": acc.get("currency", "EUR"),
            "rows":     rows,
            "summary":  summary,
        })
        print(f"    {len(rows)} ads fetched.")

    return result
