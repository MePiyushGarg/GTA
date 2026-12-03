"""Agent 1: Stream & VOD Monitor. Uses free RSS feeds to find new videos and the
YouTube Data API (not blocked on GitHub servers) for stream status, title/tags
and viewer counts. Returns targets ranked by viewers: live streams first."""
import re
import xml.etree.ElementTree as ET

import requests
from googleapiclient.discovery import build

from utils.common import parse_iso, read_json, retry, settings, utcnow
from utils.google import credentials

RSS = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
MAX_CHANNELS = 10
DUR = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def _secs(d):
    m = DUR.match(d or "")
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def _ts(s):
    return parse_iso(s).timestamp() if s else 0


@retry(tries=3)
def resolve_channel_id(yt, value):
    value = (value or "").strip()
    m = re.search(r"(UC[\w-]{22})", value)
    if m:
        return m.group(1)
    h = re.search(r"@[\w.\-]+", value)
    if h:
        items = yt.channels().list(part="id", forHandle=h.group(0)).execute().get("items", [])
        if items:
            return items[0]["id"]
    raise ValueError(f"Could not resolve channel: {value!r}")


@retry(tries=3)
def rss_entries(cid):
    r = requests.get(RSS.format(cid), timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    return [(e.find("yt:videoId", NS).text, e.find("a:published", NS).text) for e in root.findall("a:entry", NS)]


def run(h, state):
    """Returns targets ranked by viewers. Mutates state: channel_ids, ignored, live."""
    cfg = settings()
    chans = [c for c in read_json("config/channels.json", {"channels": []}).get("channels", []) if c.get("active", True)]
    if len(chans) > MAX_CHANNELS:
        h.log("monitor", "WARN", f"{len(chans)} active channels; only the first {MAX_CHANNELS} are used")
    yt = build("youtube", "v3", credentials=credentials(), cache_discovery=False)
    processed, ignored = set(state.get("processed", [])), set(state.get("ignored", []))
    ids = state.setdefault("channel_ids", {})
    cutoff = utcnow().timestamp() - cfg["lookback_hours"] * 3600
    cand = {}  # video_id -> (channel_id, name)

    for c in chans[:MAX_CHANNELS]:
        name = c.get("name") or c.get("channel") or "?"
        try:
            key = c.get("channel")
            if not key:
                raise ValueError("entry has no 'channel' value")
            cid = ids.get(key) or resolve_channel_id(yt, key)
            ids[key] = cid
            for vid, published in rss_entries(cid):
                if vid in processed or vid in ignored or vid in cand:
                    continue
                if parse_iso(published).timestamp() >= cutoff:
                    cand[vid] = (cid, name)
        except Exception as e:
            h.log("monitor", "ERROR", f"{name}: {e}")

    targets, vids = [], list(cand)
    for i in range(0, len(vids), 50):
        try:
            resp = yt.videos().list(part="snippet,liveStreamingDetails,contentDetails,statistics",
                                    id=",".join(vids[i:i + 50])).execute()
        except Exception as e:
            h.log("monitor", "ERROR", f"video lookup failed: {e}")
            continue
        for it in resp.get("items", []):
            vid, sn, lsd = it["id"], it["snippet"], it.get("liveStreamingDetails")
            if not lsd:  # a normal upload, never a stream
                ignored.add(vid)
                continue
            kind = sn.get("liveBroadcastContent")
            is_live = kind == "live"
            duration = _secs(it.get("contentDetails", {}).get("duration"))
            if kind == "upcoming" or (not is_live and (not lsd.get("actualEndTime") or duration == 0)):
                continue  # not started yet / replay still processing: check next run
            text = " ".join([sn.get("title", ""), " ".join(sn.get("tags", [])), sn.get("description", "")[:500]]).lower()
            if not any(k in text for k in cfg["keywords"]):
                if not is_live:
                    ignored.add(vid)
                continue
            cid, name = cand[vid]
            viewers = int(lsd.get("concurrentViewers") or it.get("statistics", {}).get("viewCount") or 0)
            targets.append({
                "video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": sn.get("title", ""),
                "creator": sn.get("channelTitle") or name, "channel_id": sn.get("channelId", cid),
                "is_live": is_live, "duration": duration, "heatmap": [],
                "start_ts": _ts(lsd.get("actualStartTime")), "viewers": viewers})

    targets.sort(key=lambda t: (not t["is_live"], -t["viewers"]))  # most-watched live stream first
    state["ignored"] = sorted(ignored)[-500:]
    state["live"] = [{"video_id": t["video_id"], "creator": t["creator"], "title": t["title"], "viewers": t["viewers"]}
                     for t in targets if t["is_live"]]
    ranking = ", ".join(f"{t['creator']} ({t['viewers']})" for t in targets[:6]) or "none"
    h.log("monitor", "INFO", f"{len(targets)} GTA 6 targets ({len(state['live'])} live). Ranked: {ranking}")
    return targets


def lookup(video_id):
    """Manual mode: describe one video/stream by ID, with no GTA 6 keyword filter."""
    yt = build("youtube", "v3", credentials=credentials(), cache_discovery=False)
    items = yt.videos().list(part="snippet,liveStreamingDetails,contentDetails,statistics", id=video_id).execute().get("items", [])
    if not items:
        raise ValueError("Video not found, or it is private")
    it = items[0]
    sn, lsd = it["snippet"], it.get("liveStreamingDetails") or {}
    kind = sn.get("liveBroadcastContent")
    if kind == "upcoming":
        raise ValueError("That stream has not started yet")
    is_live = kind == "live"
    duration = _secs(it.get("contentDetails", {}).get("duration"))
    if not is_live and duration == 0:
        raise ValueError("The video is still processing. Try again in a few minutes")
    viewers = int(lsd.get("concurrentViewers") or it.get("statistics", {}).get("viewCount") or 0)
    return {"video_id": video_id, "url": f"https://www.youtube.com/watch?v={video_id}", "title": sn.get("title", ""),
            "creator": sn.get("channelTitle", ""), "channel_id": sn.get("channelId", ""), "is_live": is_live,
            "duration": duration, "heatmap": [], "start_ts": _ts(lsd.get("actualStartTime")), "viewers": viewers}
