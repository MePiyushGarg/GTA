"""Manual mode: turn ONE YouTube video or live link into review candidates.
Nothing is posted. Candidates (with a watchable preview) go to state/review.json,
and you pick which ones to schedule from the dashboard."""
import os
import re
import shutil
import sys
from datetime import timedelta

from agents import editor_agent, highlight_agent, monitor_agent, seo_agent
from agents.logger_agent import Health
from utils import storage
from utils.common import iso, parse_iso, read_json, settings, utcnow, write_json

ID = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/|/embed/)([\w-]{11})")


def video_id(url):
    m = ID.search(url) or re.fullmatch(r"([\w-]{11})", url.strip())
    if not m:
        raise ValueError("Could not find a YouTube video ID in that link")
    return m.group(1)


def review_one(clip, t, cfg, h):
    """Download, AI-review and render one candidate, upload its preview. None if too weak."""
    work = editor_agent.fetch(clip, t)
    analysis = None
    try:
        wav, frames, dur = editor_agent.extract_media(work)
        analysis = seo_agent.analyze(clip, t, cfg, wav, frames, dur)
    except Exception as e:
        h.log("review", "WARN", f"{clip['id']}: AI review unavailable, using Whisper captions ({str(e)[:160]})")
    if analysis:
        h.log("review", "INFO", f"{clip['id']} score {analysis['score']:.0f}/10: {analysis['reason'][:120]}")
        if analysis["score"] < cfg.get("manual_min_score", 3):
            shutil.rmtree(work, ignore_errors=True)
            return None
        ss = analysis["trim_start"]
        clip["link_start"] = clip["start"] + int(ss)
        out = editor_agent.render_final(clip, t, cfg, work, editor_agent.phrases_to_words(analysis["subtitles"]),
                                        ss, analysis["trim_end"] - ss)
        meta = seo_agent.build(clip, t, cfg, h, analysis)
        extra = {"score": round(analysis["score"], 1), "reason": analysis["reason"][:200]}
    else:
        words = editor_agent.transcribe(os.path.join(work, "raw.mp4"), cfg)
        out = editor_agent.render_final(clip, t, cfg, work, words)
        clip["transcript"] = out["transcript"]
        meta = seo_agent.build(clip, t, cfg, h)
        extra = {"score": None, "reason": "AI review unavailable: picked from chat, audio and replay signals only"}
    key = f"review/{clip['id']}.mp4"
    url = storage.upload(out["file"], key)
    shutil.rmtree(work, ignore_errors=True)
    keep = ("id", "video_id", "creator", "channel_id", "start", "end", "link_start", "mode", "created", "source_url", "source_title")
    return {**{k: clip[k] for k in keep if k in clip}, **meta, **extra, "length": out["length"],
            "preview_url": url, "storage_key": key}


def prune(items, done):
    """Drop old candidates and delete their preview files."""
    cutoff = utcnow() - timedelta(days=7)
    kept = []
    for it in items:
        if parse_iso(it["created"]) < cutoff and it["id"] not in done:
            storage.delete(it["storage_key"])
        elif it["id"] in done and parse_iso(it["created"]) < utcnow() - timedelta(days=2):
            continue
        else:
            kept.append(it)
    return kept


def main(url):
    cfg, h = settings(), Health("manual")
    errors, items = 0, []
    h.set("WORKING", "reading the video", force=True)
    try:
        t = monitor_agent.lookup(video_id(url))
        h.log("manual", "INFO", f"{'LIVE' if t['is_live'] else 'Video'}: {t['creator']} - {t['title'][:80]}")
        h.set("WORKING", "finding the best moments")
        mcfg = {**cfg, "clips_per_video": cfg.get("manual_candidates", 8)}
        found, _ = highlight_agent.detect(t, mcfg, [], 0, h)
        h.log("manual", "INFO", f"{len(found)} candidate moments found")
        for i, m in enumerate(found, 1):
            h.set("WORKING", f"building preview {i} of {len(found)}")
            clip = {"id": f"{t['video_id']}_{m['start']}", "video_id": t["video_id"], "creator": t["creator"],
                    "channel_id": t["channel_id"], "mode": "live" if t["is_live"] else "vod", "created": iso(),
                    "source_url": t["url"], "source_title": t["title"], **m}
            try:
                item = review_one(clip, t, cfg, h)
                if item:
                    items.append(item)
            except Exception as e:
                errors += 1
                h.log("manual", "ERROR", f"{clip['id']}: {type(e).__name__}: {e}")
        if not found:
            h.log("manual", "WARN", "No strong moments found in this video")
    except Exception as e:
        errors += 1
        h.log("manual", "ERROR", f"{type(e).__name__}: {e}")
        h.alert(f"[{cfg['brand']}] manual video failed: {e}")
    finally:
        doc = read_json("state/review.json", {"items": []})
        done = read_json("state/review_done.json", {"items": {}}).get("items", {})
        doc["items"] = prune(items + [i for i in doc["items"] if i["id"] not in {x["id"] for x in items}], done)[:80]
        write_json("state/review.json", doc)
        h.log("manual", "INFO", f"finished: {len(items)} previews ready to review, {errors} errors")
        h.set("ERROR" if errors and not items else "RUNNING", "", force=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
