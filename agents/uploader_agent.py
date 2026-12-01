"""Agent 6: Multi-Platform Uploader. YouTube Shorts via Data API v3, Instagram
Reels via the Graph API (container -> poll -> publish)."""
import time

import requests
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from utils import storage
from utils.common import env, retry
from utils.google import credentials

_yt_blocked = False


class QuotaExceeded(Exception):
    pass


@retry(tries=3, delay=10, exceptions=(HttpError, ConnectionError, OSError))
def yt_upload(clip, live):
    yt = build("youtube", "v3", credentials=credentials(), cache_discovery=False)
    status = {"privacyStatus": "public" if live else "private", "selfDeclaredMadeForKids": False}
    if not live and clip.get("publish_at"):
        status["publishAt"] = clip["publish_at"]  # RFC 3339 UTC, 15 min before the peak
    body = {"snippet": {"title": clip["title"], "description": clip["description"], "tags": clip["tags"],
                        "categoryId": "20"}, "status": status}
    media = MediaFileUpload(clip["file"], mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    try:
        req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
        resp = None
        while resp is None:
            _, resp = req.next_chunk()
        return resp["id"]
    except HttpError as e:
        if e.resp.status == 403 and (b"quotaExceeded" in e.content or b"uploadLimitExceeded" in e.content):
            raise QuotaExceeded("YouTube API quota / upload limit reached")
        raise


@retry(tries=2, delay=20, exceptions=(requests.RequestException, TimeoutError))
def ig_publish(video_url, caption, cfg):
    uid, tok = env("IG_USER_ID"), env("IG_ACCESS_TOKEN")
    g = f"https://graph.facebook.com/{cfg['ig_graph_version']}"
    r = requests.post(f"{g}/{uid}/media", timeout=60, data={
        "media_type": "REELS", "video_url": video_url, "caption": caption[:2200],
        "share_to_feed": "true", "access_token": tok})
    if not r.ok:
        raise RuntimeError(f"Instagram container failed: {r.text[:300]}")
    cid = r.json()["id"]
    for _ in range(40):  # poll up to ~10 minutes
        s = requests.get(f"{g}/{cid}", params={"fields": "status_code,status", "access_token": tok}, timeout=30).json()
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram processing failed: {s}")
        time.sleep(15)
    else:
        raise TimeoutError("Instagram container not ready in time")
    p = requests.post(f"{g}/{uid}/media_publish", data={"creation_id": cid, "access_token": tok}, timeout=60)
    if not p.ok:
        raise RuntimeError(f"Instagram publish failed: {p.text[:300]}")
    return p.json()["id"]


def upload(clip, cfg, h=None):
    """Live clip: YouTube public + Instagram now. VOD clip: YouTube scheduled now,
    Instagram published later by publisher.py at publish_at."""
    global _yt_blocked
    live = clip["mode"] == "live"
    key = f"clips/{clip['id']}.mp4"
    clip["public_url"], clip["storage_key"] = storage.upload(clip["file"], key), key
    if _yt_blocked:
        clip["yt_error"] = "skipped: API quota reached earlier in this run"
    else:
        try:
            clip["yt_id"] = yt_upload(clip, live)
        except QuotaExceeded as e:
            _yt_blocked, clip["yt_error"] = True, str(e)
            if h:
                h.alert(f"[{cfg['brand']}] {e}")
        except Exception as e:
            clip["yt_error"] = str(e)[:200]
            if h:
                h.log("uploader", "ERROR", f"YouTube upload failed for {clip['id']}: {e}")
    if live:
        try:
            clip["ig_id"] = ig_publish(clip["public_url"], clip["caption"], cfg)
            storage.delete(key)
        except Exception as e:
            clip["ig_error"] = str(e)[:200]  # publisher.py retries it
            if h:
                h.log("uploader", "ERROR", f"Instagram failed for {clip['id']}: {e}")
        clip["status"] = "live_posted"
    else:
        clip["status"] = "scheduled"
    return clip
