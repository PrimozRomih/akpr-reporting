"""
Pulls ad-level Creative Intelligence metrics for all accessible Meta ad accounts.

Per ad, we fetch:
  - Daily insights for the last 90 days (time_increment=1)
  - Windowed aggregates [lifetime, 14d, 7d, 3d, 1d]: spend, results, CPL, CTR, CPM
  - frequency_7d via a separate aggregate call (not summable from daily rows)
  - Creative details: thumbnail_url, landing_page_url, headline, primary_text, status
  - days_active: days since created_time, capped at LOOKBACK_DAYS
  - ci_status: computed from CPL windows + frequency vs target_cpl
"""

import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import requests

import config

GRAPH_BASE = "https://graph.facebook.com/v19.0"

DAILY_INSIGHT_FIELDS = [
    "ad_id",
    "ad_name",
    "adset_name",
    "spend",
    "impressions",
    "inline_link_clicks",
    "actions",
    "date_start",
]

# (window_name, days) — None means all available rows (lifetime)
WINDOWS = [
    ("lifetime", None),
    ("14d", 14),
    ("7d", 7),
    ("3d", 3),
    ("1d", 1),
]

CREATIVE_FIELDS = (
    "id,link_url,image_hash,"
    "call_to_action_type,title,body,"
    "object_story_spec,asset_feed_spec"
)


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


# ── Lead/result extraction ────────────────────────────────────────────────────

def _compute_leads(row: dict) -> int:
    """Extract result count from a single insight row (daily or aggregate)."""
    actions = row.get("actions", [])

    def get_action(action_type: str) -> float:
        for entry in actions:
            if entry.get("action_type") == action_type:
                return float(entry["value"])
        return 0.0

    onsite  = get_action("onsite_conversion.lead_grouped")
    offsite = get_action("offsite_conversion.fb_pixel_lead")
    combined = onsite + offsite
    if combined > 0:
        return int(combined)

    lead = get_action("lead")
    if lead > 0:
        return int(lead)

    purchase = int(
        get_action("omni_purchase") or
        get_action("offsite_conversion.fb_pixel_purchase") or
        get_action("purchase")
    )
    if purchase > 0:
        return purchase

    custom_total = 0
    for entry in actions:
        if entry.get("action_type", "").startswith("offsite_conversion.custom."):
            custom_total += int(float(entry["value"]))
    return custom_total


# ── Daily insights ────────────────────────────────────────────────────────────

def get_daily_insights(account_id: str) -> Dict[str, List[dict]]:
    """
    Fetch last LOOKBACK_DAYS days of daily (time_increment=1) insights.
    Returns {ad_id: [daily_row, ...]} sorted by date_start ascending.
    """
    today = date.today()
    since = today - timedelta(days=config.LOOKBACK_DAYS - 1)

    try:
        rows = _get_all_pages(
            f"{GRAPH_BASE}/{account_id}/insights",
            {
                "access_token": config.META_ACCESS_TOKEN,
                "level": "ad",
                "fields": ",".join(DAILY_INSIGHT_FIELDS),
                "time_range": json.dumps({"since": since.isoformat(), "until": today.isoformat()}),
                "time_increment": "1",
                "filtering": (
                    '[{"field":"ad.effective_status","operator":"IN",'
                    '"value":["ACTIVE","PAUSED","ARCHIVED","DELETED","DISAPPROVED","WITH_ISSUES"]}]'
                ),
                "limit": 500,
            },
        )
    except Exception as e:
        print(f"    Warning: could not fetch daily insights ({e}). Skipping.")
        return {}

    by_ad: Dict[str, List[dict]] = {}
    for row in rows:
        ad_id = row.get("ad_id")
        if ad_id:
            by_ad.setdefault(ad_id, []).append(row)

    for ad_id in by_ad:
        by_ad[ad_id].sort(key=lambda r: r.get("date_start", ""))

    return by_ad


def get_frequency_7d(account_id: str) -> Dict[str, float]:
    """
    Aggregate call for last 7 days frequency per ad.
    Frequency is a reach-based metric and cannot be summed from daily rows.
    """
    try:
        rows = _get_all_pages(
            f"{GRAPH_BASE}/{account_id}/insights",
            {
                "access_token": config.META_ACCESS_TOKEN,
                "level": "ad",
                "fields": "ad_id,frequency",
                "date_preset": "last_7d",
                "filtering": (
                    '[{"field":"ad.effective_status","operator":"IN",'
                    '"value":["ACTIVE","PAUSED","ARCHIVED","DELETED","DISAPPROVED","WITH_ISSUES"]}]'
                ),
                "limit": 500,
            },
        )
    except Exception as e:
        print(f"    Warning: could not fetch frequency_7d ({e}).")
        return {}

    return {
        r["ad_id"]: round(float(r.get("frequency", 0) or 0), 2)
        for r in rows if "ad_id" in r
    }


# ── Windowed metrics ──────────────────────────────────────────────────────────

def _compute_windows(daily_rows: List[dict]) -> dict:
    """
    Compute spend, results, CPL, CTR, CPM for each window relative to the
    most recent date present in the data (max_date).

    Window "Nd" = the N most recent days: date_start > max_date - N days.
    Window "lifetime" = all rows.
    """
    if not daily_rows:
        out = {}
        for name, _ in WINDOWS:
            out[f"spend_{name}"]   = 0.0
            out[f"results_{name}"] = 0
            out[f"cpl_{name}"]     = None
            out[f"ctr_{name}"]     = None
            out[f"cpm_{name}"]     = None
        return out

    max_date = max(date.fromisoformat(r["date_start"]) for r in daily_rows)

    out = {}
    for window_name, days in WINDOWS:
        if days is None:
            subset = daily_rows
        else:
            cutoff = max_date - timedelta(days=days)
            subset = [r for r in daily_rows if date.fromisoformat(r["date_start"]) > cutoff]

        spend       = sum(float(r.get("spend", 0) or 0) for r in subset)
        impressions = sum(int(r.get("impressions", 0) or 0) for r in subset)
        clicks      = sum(int(r.get("inline_link_clicks", 0) or 0) for r in subset)
        results     = sum(_compute_leads(r) for r in subset)

        out[f"spend_{window_name}"]   = round(spend, 2)
        out[f"results_{window_name}"] = results
        out[f"cpl_{window_name}"]     = round(spend / results, 2) if results > 0 else None
        out[f"ctr_{window_name}"]     = round(clicks / impressions, 6) if impressions > 0 else None
        out[f"cpm_{window_name}"]     = round(spend / impressions * 1000, 4) if impressions > 0 else None

    return out


# ── Status logic ──────────────────────────────────────────────────────────────

def _compute_status(metrics: dict, target_cpl: Optional[float]) -> str:
    """
    Evaluates in order; first match wins.
    CPL_1d is intentionally excluded from status triggers.
    """
    spend_7d    = metrics.get("spend_7d") or 0
    results_7d  = metrics.get("results_7d") or 0
    cpl_7d      = metrics.get("cpl_7d")
    cpl_lifetime = metrics.get("cpl_lifetime")
    freq_7d     = metrics.get("frequency_7d") or 0

    # 1. Not enough data
    if spend_7d < 10:
        return "\u26aa ni podatka"

    # 2. Dead
    dead = False
    if results_7d == 0:
        dead = True
    elif target_cpl is not None and cpl_7d is not None and cpl_7d > 2 * target_cpl:
        dead = True
    elif freq_7d > 5:
        dead = True
    if dead:
        return "\U0001f534 mrtev"

    # 3. Fatiguing
    fatiguing = False
    if cpl_7d is not None and cpl_lifetime is not None and cpl_7d > cpl_lifetime * 1.3:
        fatiguing = True
    elif freq_7d > 4:
        fatiguing = True
    if fatiguing:
        return "\U0001f7e0 utruja"

    # 4. Growing — all sub-conditions must hold
    growing = (
        cpl_7d is not None
        and cpl_lifetime is not None
        and cpl_7d <= cpl_lifetime
        and (target_cpl is None or cpl_7d <= target_cpl)
        and freq_7d < 3
    )
    if growing:
        return "\U0001f7e2 raste"

    # 5. Stable
    return "\U0001f7e1 stabilno"


# ── Creative details ──────────────────────────────────────────────────────────

def _map_status(effective_status: str) -> str:
    if effective_status == "ACTIVE":
        return "Active"
    if effective_status in ("PAUSED", "ADSET_PAUSED", "CAMPAIGN_PAUSED"):
        return "Paused"
    return effective_status.title() if effective_status else ""


def _parse_creative_data(creative: dict) -> dict:
    oss        = creative.get("object_story_spec") or {}
    video_data = oss.get("video_data") or {}
    link_data  = oss.get("link_data") or {}
    afs        = creative.get("asset_feed_spec") or {}

    # ── Landing URL: afs.link_urls first, then oss fallbacks ──────────────────
    afs_links = [l.get("website_url", "") for l in afs.get("link_urls", []) if l.get("website_url")]
    link_url = (
        afs_links[0] if afs_links else (
            creative.get("link_url") or
            link_data.get("link") or
            video_data.get("call_to_action", {}).get("value", {}).get("link", "")
        )
    )

    # ── Single-value oss fallbacks ─────────────────────────────────────────────
    oss_headline = (
        creative.get("title") or
        link_data.get("name") or
        video_data.get("title", "")
    )
    oss_body = (
        creative.get("body") or
        link_data.get("message") or
        video_data.get("message", "")
    )
    oss_description = (
        link_data.get("description") or
        video_data.get("call_to_action", {}).get("value", {}).get("link_description", "")
    )

    # ── All variants from asset_feed_spec (preferred), fall back to oss ───────
    afs_titles       = [t.get("text", "") for t in afs.get("titles", [])       if t.get("text")]
    afs_bodies       = [b.get("text", "") for b in afs.get("bodies", [])       if b.get("text")]
    afs_descriptions = [d.get("text", "") for d in afs.get("descriptions", []) if d.get("text")]

    all_headlines    = afs_titles       if afs_titles       else ([oss_headline]    if oss_headline    else [])
    all_bodies       = afs_bodies       if afs_bodies       else ([oss_body]        if oss_body        else [])
    all_descriptions = afs_descriptions if afs_descriptions else ([oss_description] if oss_description else [])

    # ── Image hashes for full-res thumbnail fetch ──────────────────────────────
    image_hashes: List[str] = []
    for h in [
        creative.get("image_hash", ""),
        link_data.get("image_hash", ""),
        *(img.get("hash", "") for img in afs.get("images", [])),
    ]:
        if h and h not in image_hashes:
            image_hashes.append(h)

    # ── Video IDs for thumbnail fetch ──────────────────────────────────────────
    video_ids: List[str] = []
    for v in [
        video_data.get("video_id", ""),
        *(vid.get("video_id", "") for vid in afs.get("videos", [])),
    ]:
        if v and v not in video_ids:
            video_ids.append(v)

    return {
        "thumbnail_url":    "",
        "landing_page_url": link_url,
        "headline":         all_headlines[0]    if all_headlines    else "",
        "primary_text":     all_bodies[0]       if all_bodies       else "",
        "description":      all_descriptions[0] if all_descriptions else "",
        "headlines":        all_headlines,
        "bodies":           all_bodies,
        "descriptions":     all_descriptions,
        "image_hashes":     image_hashes,
        "video_ids":        video_ids,
    }


def _fetch_full_thumbnails(
    creative_id_to_ad_ids: Dict[str, List[str]],
    creative_to_parsed: Dict[str, dict],
    account_id: str,
    access_token: str,
    result: Dict[str, dict],
) -> None:
    """
    Fetch full-resolution, original-aspect thumbnails:
    - Image creatives: image_hash → /{account_id}/adimages (full-res CDN URL)
    - Video creatives: video_id   → /{video_id}/thumbnails (is_preferred or widest)
    - Fallback:        existing batch creative image_url / thumbnail_url
    """
    hash_to_ad_ids:     Dict[str, List[str]] = {}
    video_id_to_ad_ids: Dict[str, List[str]] = {}
    fallback_cids:      Dict[str, List[str]] = {}

    for cid, ad_ids in creative_id_to_ad_ids.items():
        parsed       = creative_to_parsed.get(cid, {})
        image_hashes = parsed.get("image_hashes", [])
        video_ids    = parsed.get("video_ids", [])
        if image_hashes:
            for ad_id in ad_ids:
                hash_to_ad_ids.setdefault(image_hashes[0], []).append(ad_id)
        elif video_ids:
            for ad_id in ad_ids:
                video_id_to_ad_ids.setdefault(video_ids[0], []).append(ad_id)
        else:
            fallback_cids[cid] = ad_ids

    # ── Image hashes → /adimages (full-res original aspect) ───────────────────
    if hash_to_ad_ids and account_id:
        hashes = list(hash_to_ad_ids.keys())
        for i in range(0, len(hashes), 50):
            batch = hashes[i:i + 50]
            try:
                resp = requests.get(
                    f"{GRAPH_BASE}/{account_id}/adimages",
                    params={
                        "access_token": access_token,
                        "hashes":       json.dumps(batch),
                        "fields":       "hash,url",
                    },
                    timeout=30,
                )
                resp.raise_for_status()
                for img in resp.json().get("data", []):
                    h   = img.get("hash", "")
                    url = img.get("url", "")
                    if h and url and h in hash_to_ad_ids:
                        for ad_id in hash_to_ad_ids[h]:
                            if ad_id in result:
                                result[ad_id]["thumbnail_url"] = url
            except Exception as e:
                print(f"    Warning: adimages fetch failed: {e}")

    # ── Video IDs → /thumbnails (is_preferred or widest) ──────────────────────
    if video_id_to_ad_ids:
        vids = list(video_id_to_ad_ids.keys())
        for i in range(0, len(vids), 50):
            batch_vids    = vids[i:i + 50]
            batch_payload = json.dumps([
                {
                    "method":       "GET",
                    "relative_url": f"{vid}/thumbnails?fields=uri,width,is_preferred",
                }
                for vid in batch_vids
            ])
            try:
                resp = requests.post(
                    GRAPH_BASE,
                    data={"access_token": access_token, "batch": batch_payload},
                    timeout=30,
                )
                resp.raise_for_status()
                for j, item in enumerate(resp.json()):
                    vid = batch_vids[j]
                    if item and item.get("code") == 200:
                        thumbs    = json.loads(item["body"]).get("data", [])
                        preferred = next((t for t in thumbs if t.get("is_preferred")), None)
                        if not preferred and thumbs:
                            preferred = max(thumbs, key=lambda t: t.get("width", 0))
                        if preferred and vid in video_id_to_ad_ids:
                            uri = preferred.get("uri", "")
                            for ad_id in video_id_to_ad_ids[vid]:
                                if ad_id in result:
                                    result[ad_id]["thumbnail_url"] = uri
            except Exception as e:
                print(f"    Warning: video thumbnail batch failed: {e}")

    # ── Fallback: batch creative image_url / thumbnail_url ────────────────────
    if fallback_cids:
        cids = list(fallback_cids.keys())
        for i in range(0, len(cids), 50):
            batch_cids    = cids[i:i + 50]
            batch_payload = json.dumps([
                {
                    "method":       "GET",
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
                for j, item in enumerate(resp.json()):
                    if item and item.get("code") == 200:
                        body  = json.loads(item["body"])
                        thumb = body.get("image_url") or body.get("thumbnail_url", "")
                        cid   = batch_cids[j]
                        for ad_id in fallback_cids[cid]:
                            if ad_id in result:
                                result[ad_id]["thumbnail_url"] = thumb
            except Exception as e:
                print(f"    Warning: thumbnail fallback batch failed: {e}")


def fetch_creative_details(
    ad_ids: List[str], access_token: str, account_id: str = ""
) -> Dict[str, dict]:
    """
    Batch-fetch creative details + effective_status + created_time for all ad IDs.
    Returns {ad_id: {thumbnail_url, landing_page_url, headline, primary_text,
                     headlines, bodies, descriptions, status, created_time, ...}}
    """
    if not ad_ids:
        return {}

    result: Dict[str, dict] = {}
    creative_id_to_ad_ids: Dict[str, List[str]] = {}
    creative_to_parsed:    Dict[str, dict]       = {}

    for i in range(0, len(ad_ids), 50):
        batch_ids     = ad_ids[i:i + 50]
        batch_payload = json.dumps([
            {
                "method": "GET",
                "relative_url": (
                    f"{ad_id}?fields=creative{{{CREATIVE_FIELDS}}},"
                    "effective_status,created_time"
                ),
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
            for j, item in enumerate(resp.json()):
                ad_id    = batch_ids[j]
                if item and item.get("code") == 200:
                    body     = json.loads(item["body"])
                    creative = body.get("creative") or {}
                    details  = _parse_creative_data(creative)
                    details["status"]       = _map_status(body.get("effective_status", ""))
                    details["created_time"] = body.get("created_time", "")
                    result[ad_id]           = details
                    cid = creative.get("id", "")
                    if cid:
                        creative_id_to_ad_ids.setdefault(cid, []).append(ad_id)
                        creative_to_parsed[cid] = details
                else:
                    result[ad_id] = {}
        except Exception as e:
            print(f"    Warning: creative batch fetch failed: {e}")

    if creative_id_to_ad_ids:
        _fetch_full_thumbnails(
            creative_id_to_ad_ids, creative_to_parsed, account_id, access_token, result
        )

    return result


# ── Main fetch ────────────────────────────────────────────────────────────────

def fetch_all() -> Dict[str, Any]:
    print("Fetching ad accounts...")
    accounts = get_ad_accounts()
    print(f"Found {len(accounts)} active ad account(s).")

    today  = date.today()
    result: Dict[str, Any] = {"accounts": [], "today": today.isoformat()}

    for acc in accounts:
        acc_id   = acc["id"]
        acc_name = acc["name"]
        print(f"  Processing: {acc_name} ({acc_id})...")

        # Daily insights — 90-day window, time_increment=1
        print(f"    Fetching daily insights (last {config.LOOKBACK_DAYS} days)...")
        daily_by_ad = get_daily_insights(acc_id)
        total_rows  = sum(len(v) for v in daily_by_ad.values())
        print(f"    Got {total_rows} daily rows for {len(daily_by_ad)} unique ads.")

        # Frequency 7d — separate aggregate (not summable from daily)
        print(f"    Fetching frequency_7d...")
        freq_7d_map = get_frequency_7d(acc_id)

        # Creative details + created_time (batch)
        ad_ids = list(daily_by_ad.keys())
        if ad_ids:
            print(f"    Fetching creative details ({len(ad_ids)} ads)...")
            creative_data = fetch_creative_details(ad_ids, config.META_ACCESS_TOKEN, acc_id)
        else:
            creative_data = {}

        target_cpl = config.TARGET_CPL.get(acc_name)
        ads: List[dict] = []

        for ad_id, daily_rows in daily_by_ad.items():
            windows = _compute_windows(daily_rows)

            # Skip ads with zero lifetime spend (no real activity in window)
            if windows["spend_lifetime"] == 0:
                continue

            freq_7d  = freq_7d_map.get(ad_id, 0.0)
            metrics  = {**windows, "frequency_7d": freq_7d}
            ci_status = _compute_status(metrics, target_cpl)

            creative         = creative_data.get(ad_id, {})
            ad_name          = daily_rows[0].get("ad_name", "")
            adset_name       = daily_rows[0].get("adset_name", "")
            created_time_str = creative.get("created_time", "")

            if created_time_str:
                try:
                    created_date = date.fromisoformat(created_time_str[:10])
                    days_active  = min((today - created_date).days + 1, config.LOOKBACK_DAYS)
                except ValueError:
                    days_active = len(daily_rows)
            else:
                days_active = len(daily_rows)

            ads.append({
                "ad_id":            ad_id,
                "ad_name":          ad_name,
                "adset_name":       adset_name,
                "status":           creative.get("status", ""),
                "days_active":      days_active,
                "thumbnail_url":    creative.get("thumbnail_url", ""),
                "landing_page_url": creative.get("landing_page_url", ""),
                "headline":         creative.get("headline", ""),
                "headlines":        creative.get("headlines", []),
                "description":      creative.get("description", ""),
                "descriptions":     creative.get("descriptions", []),
                "primary_text":     creative.get("primary_text", ""),
                "bodies":           creative.get("bodies", []),
                "frequency_7d":     freq_7d,
                "ci_status":        ci_status,
                **windows,
            })

        # Sort by spend_7d descending
        ads.sort(key=lambda a: a.get("spend_7d") or 0, reverse=True)

        result["accounts"].append({
            "id":         acc_id,
            "name":       acc_name,
            "currency":   acc.get("currency", "EUR"),
            "ads":        ads,
            "target_cpl": target_cpl,
        })
        print(f"    {len(ads)} ads with spend processed.")

    return result
