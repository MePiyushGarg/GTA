"""Scheduled publisher: posts pre-rendered clips to Instagram Reels when their
publish_at time (15 min before the peak) arrives. YouTube clips publish by
themselves via publishAt, so only Instagram needs this job."""
from datetime import timedelta

from agents import uploader_agent
from agents.logger_agent import Health
from utils import storage
from utils.common import parse_iso, read_json, settings, utcnow


def main():
    cfg, h = settings(), Health("publish")
    items = h.data.setdefault("items", {})
    clips = read_json("state/clips.json", {"clips": []})["clips"]
    now, changed = utcnow(), False
    for c in clips:
        if c["status"] not in ("scheduled", "live_posted") or c.get("ig_id") or not c.get("public_url"):
            continue
        it = items.setdefault(c["id"], {})
        if it.get("ig_id") or it.get("attempts", 0) >= 3:
            continue
        if c.get("publish_at") and parse_iso(c["publish_at"]) > now + timedelta(minutes=5):
            continue
        changed = True
        try:
            it["ig_id"] = uploader_agent.ig_publish(c["public_url"], c["caption"], cfg)
            storage.delete(c["storage_key"])
            h.log("publisher", "INFO", f"Reel published for {c['id']}")
        except Exception as e:
            it["attempts"], it["error"] = it.get("attempts", 0) + 1, str(e)[:200]
            h.log("publisher", "ERROR", f"{c['id']}: {e}")
            h.alert(f"[{cfg['brand']}] Instagram publish failed ({it['attempts']}/3): {e}")
    if changed:
        h.data["status"], h.data["updated"] = "RUNNING", now.strftime("%Y-%m-%dT%H:%M:%SZ")
        h.save(force=True)


if __name__ == "__main__":
    main()
