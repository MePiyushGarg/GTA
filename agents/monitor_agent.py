"""Agent 1: Stream & VOD Monitor. Finds live streams and recent VODs about GTA 6
on the tracked channels (max 10) using free RSS feeds + yt-dlp metadata."""
import re
import xml.etree.ElementTree as ET

import requests
import yt_dlp

from utils.common import read_json, retry, settings, utcnow, parse_iso

RSS = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
MAX_CHANNELS = 10


def _ydl(**opts):
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, **opts})


@retry(tries=3)
def resolve_channel_id(value):
    value = value.strip()
    m = re.search(r"(UC[\w-]{22})", value)
    if m:
        return m.group(1)
    url = value if value.startswith("http") else f"https://www.youtube.com/{value.lstrip('/')}"
    with _ydl(extract_flat=True, playlist_items="1") as y:
        info = y.extract_info(url, download=False)
    cid = info.get("channel_id") or info.get("id")
    if not cid or not cid.startswith("UC"):
        raise ValueError(f"Could not resolve channel: {value}")
    return cid


@retry(tries=3)
def rss_entries(cid):
    r = requests.get(RSS.format(cid), timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    for e in root.findall("a:entry", NS):
        yield (e.find("yt:videoId", NS).text, e.find("a:published", NS).text)


@retry(tries=3)
def fetch_info(video_id):
    with _ydl() as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)


def is_gta6(info, keywords):
    text = " ".join([
        info.get("title") or "",
        " ".join(info.get("tags") or []),
        " ".join(info.get("categories") or []),
        (info.get("description") or "")[:500],
    ]).lower()
    return any(k in text for k in keywords)


def run(h, state):
    """Returns a list of targets. Mutates state: channel_ids, ignored, live."""
    cfg = settings()
    chans = [c for c in read_json("config/channels.json", {"channels": []})["channels"] if c.get("active", True)]
    if len(chans) > MAX_CHANNELS:
        h.log("monitor", "WARN", f"{len(chans)} active channels; only the first {MAX_CHANNELS} are used")
    processed, ignored = set(state.get("processed", [])), set(state.get("ignored", []))
    ids = state.setdefault("channel_ids", {})
    keywords, targets, live = cfg["keywords"], [], []
    cutoff = utcnow().timestamp() - cfg["lookback_hours"] * 3600

    for c in chans[:MAX_CHANNELS]:
        try:
            cid = ids.get(c["channel"]) or resolve_channel_id(c["channel"])
            ids[c["channel"]] = cid
            for vid, published in rss_entries(cid):
                if vid in processed or vid in ignored:
                    continue
                if parse_iso(published).timestamp() < cutoff:
                    continue
                info = fetch_info(vid)
                status = info.get("live_status")
                if status not in ("is_live", "was_live"):
                    if status == "not_live":  # normal upload, never a stream
                        ignored.add(vid)
                    continue  # upcoming / post_live: check again next run
                if not is_gta6(info, keywords):
                    if status == "was_live":
                        ignored.add(vid)
                    continue
                t = {
                    "video_id": vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "title": info.get("title", ""),
                    "creator": info.get("channel") or info.get("uploader") or c["name"],
                    "channel_id": cid,
                    "is_live": status == "is_live",
                    "duration": info.get("duration") or 0,
                    "heatmap": info.get("heatmap") or [],
                    "start_ts": info.get("release_timestamp") or info.get("timestamp") or 0,
                }
                targets.append(t)
                if t["is_live"]:
                    live.append({"video_id": vid, "creator": t["creator"], "title": t["title"]})
        except Exception as e:
            h.log("monitor", "ERROR", f"{c.get('name')}: {e}")
    # 'upcoming' / 'post_live' videos must be re-checked later, so only keep final decisions
    state["ignored"] = sorted(ignored)[-500:]
    state["live"] = live
    h.log("monitor", "INFO", f"{len(targets)} GTA 6 targets ({len(live)} live)")
    return targets
