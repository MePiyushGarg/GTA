"""Schedules the review candidates you picked in the dashboard: YouTube (scheduled
or public now) now, Instagram Reels at publish time via publisher.py."""
import os
import shutil

import requests

from agents import scheduler_agent, uploader_agent
from agents.logger_agent import Health
from utils import clipstore, storage
from utils.common import iso, path, read_json, settings, write_json


def download(url, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


def main():
    cfg, h = settings(), Health("selected")
    ids = [x.strip() for x in os.environ.get("IDS", "").split(",") if x.strip()]
    discard = [x.strip() for x in os.environ.get("DISCARD", "").split(",") if x.strip()]
    post_now = os.environ.get("POST_NOW", "").lower() == "true"
    review = {i["id"]: i for i in read_json("state/review.json", {"items": []})["items"]}
    done_doc = read_json("state/review_done.json", {"items": {}})
    done = done_doc.setdefault("items", {})
    errors, new = 0, []
    h.set("WORKING", "scheduling your selection", force=True)
    try:
        for cid in ids:
            it = review.get(cid)
            if not it or cid in done:
                h.log("select", "WARN", f"{cid}: not found or already handled")
                continue
            clip = {k: it[k] for k in ("id", "video_id", "creator", "start", "end", "link_start", "title",
                                       "description", "caption", "tags", "score") if k in it}
            clip.update(mode="live" if post_now else "vod", created=iso(), status="ready",
                        file=path("build", f"{cid}.mp4"))
            try:
                download(it["preview_url"], clip["file"])
                new.append(clip)
            except Exception as e:
                errors += 1
                h.log("select", "ERROR", f"{cid}: could not download preview: {e}")
        scheduler_agent.schedule(new, clipstore.latest(), cfg, h)
        for c in new:
            try:
                if c["status"] in ("go_live", "scheduled"):
                    uploader_agent.upload(c, cfg, h)
                    storage.delete(review[c["id"]]["storage_key"])
                    done[c["id"]] = {"status": c["status"], "publish_at": c.get("publish_at")}
                    h.log("select", "INFO", f"{c['id']}: {'posted now' if c['mode']=='live' else 'scheduled for '+str(c.get('publish_at'))}")
                else:
                    done[c["id"]] = {"status": "no_slot"}
                    h.log("select", "WARN", f"{c['id']}: no free slot")
            except Exception as e:
                errors += 1
                h.log("select", "ERROR", f"{c['id']}: {type(e).__name__}: {e}")
            c.pop("file", None)
        scheduled = [c for c in new if c["id"] in done and c["status"] in ("go_live", "scheduled", "live_posted")]
        for c in scheduled:
            c["transcript"] = ""
        if scheduled:
            clipstore.merge_save(scheduled)
        for cid in discard:
            if cid in review and cid not in done:
                storage.delete(review[cid]["storage_key"])
                done[cid] = {"status": "discarded"}
        write_json("state/review_done.json", done_doc)
    except Exception as e:
        errors += 1
        h.log("select", "ERROR", f"{type(e).__name__}: {e}")
        h.alert(f"[{cfg['brand']}] scheduling selection failed: {e}")
    finally:
        shutil.rmtree(path("build"), ignore_errors=True)
        h.log("select", "INFO", f"finished: {len(new)} selected, {errors} errors")
        h.set("ERROR" if errors else "RUNNING", "", force=True)


if __name__ == "__main__":
    main()
