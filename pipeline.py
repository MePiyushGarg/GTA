"""Orchestrator: runs monitor -> highlight -> edit -> SEO -> schedule -> upload.
Every step is isolated: a failure is logged/alerted and the run carries on."""
import shutil
from datetime import timedelta

from agents import editor_agent, highlight_agent, monitor_agent, scheduler_agent, seo_agent, uploader_agent
from agents.logger_agent import Health
from utils import clipstore
from utils.common import iso, parse_iso, path, read_json, settings, utcnow, write_json


def step(h, errors, name, fn, *a):
    h.set("WORKING", name)
    try:
        return fn(*a)
    except Exception as e:
        errors.append(name)
        h.log(name.split()[0], "ERROR", f"{type(e).__name__}: {e}")
        h.alert(f"[{settings().get('brand', 'GTA6')}] {name} failed: {type(e).__name__}: {e}")
        return None


def process_clip(clip, t, cfg, h):
    """Download -> AI review (score, trim, subtitles, title) -> render. Returns fields to merge into
    the clip, or the string "rejected" when the moment is not good enough to post."""
    work = editor_agent.fetch(clip, t)
    try:
        wav, frames, dur = editor_agent.extract_media(work)
        analysis = seo_agent.analyze(clip, t, cfg, wav, frames, dur)
    except Exception as e:
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError(f"AI review failed, clip skipped: {e}")
    h.log("review", "INFO", f"{clip['id']} score {analysis['score']:.0f}/10: {analysis['reason'][:140]}")
    if analysis["score"] < cfg.get("min_score", 6):
        shutil.rmtree(work, ignore_errors=True)
        return "rejected"
    ss = analysis["trim_start"]
    clip["link_start"] = clip["start"] + int(ss)
    out = editor_agent.render_final(clip, t, cfg, work, editor_agent.phrases_to_words(analysis["subtitles"]),
                                    ss, analysis["trim_end"] - ss)
    out.update(seo_agent.build(clip, t, cfg, h, analysis))
    out["score"] = round(analysis["score"], 1)
    return out


def reconcile(clips):
    items = read_json("state/publish.json", {}).get("items", {})
    now = utcnow()
    for c in clips:
        it = items.get(c["id"], {})
        if it.get("ig_id") and not c.get("ig_id"):
            c["ig_id"] = it["ig_id"]
        due = parse_iso(c["publish_at"]) if c.get("publish_at") else parse_iso(c["created"])
        if c["status"] in ("scheduled", "live_posted") and due < now - timedelta(hours=1):
            c["status"] = "published" if (c.get("ig_id") or c.get("yt_id")) else "failed"


def main():
    cfg, h, errors, new = settings(), Health("pipeline"), [], []
    state = h.data
    for k in ("processed", "attempts", "live_cursor"):
        state.setdefault(k, [] if k == "processed" else {})
    doc = read_json("state/clips.json", {"clips": []})
    clips = doc["clips"]
    h.set("WORKING", "starting", force=True)
    try:
        reconcile(clips)
        targets = step(h, errors, "monitor", monitor_agent.run, h, state) or []
        ranked = sorted(targets, key=lambda t: (not t["is_live"], -t.get("viewers", 0)))  # most-watched first
        budget = cfg["max_clips_per_run"]
        pending = sum(1 for c in clips if c["status"] in ("scheduled", "go_live"))
        queues, results, evaluated = [], {}, 0
        rejected = state.setdefault("rejected", {})
        max_eval = cfg.get("max_candidates_per_run", 6)
        for t in ranked[: cfg.get("max_streams_per_run", 3)]:
            vid = t["video_id"]
            existing = [(c["start"], c["end"]) for c in clips if c["video_id"] == vid] + \
                [tuple(x) for x in rejected.get(vid, [])]
            if not t["is_live"] and len(existing) >= cfg["clips_per_video"]:
                state["processed"].append(vid)
                continue
            res = step(h, errors, f"highlight {vid}", highlight_agent.detect, t, cfg, existing,
                       state["live_cursor"].get(vid, 0), h)
            if res is None:
                continue
            found, cursor = res
            if t["is_live"]:
                state["live_cursor"][vid] = cursor
            elif not found:
                state["processed"].append(vid)
            room = max(cfg["clips_per_video"] - len(existing), 0)
            queues.append((t, found[:room]))
            results[vid] = {"live": t["is_live"], "rendered": 0, "failed": 0, "rejected": 0}

        # take turns: best clip of the most-watched stream, then of the next one, and so on
        for i in range(max((len(f) for _, f in queues), default=0)):
            for t, found in queues:
                if (i >= len(found) or len(new) >= budget or evaluated >= max_eval
                        or pending + len(new) >= cfg["max_queue"]):
                    continue
                m, vid = found[i], t["video_id"]
                clip = {"id": f"{vid}_{m['start']}", "video_id": vid, "creator": t["creator"],
                        "mode": "live" if t["is_live"] else "vod", "created": iso(), "status": "ready", **m}
                evaluated += 1
                out = step(h, errors, f"edit {clip['id']}", process_clip, clip, t, cfg, h)
                if out == "rejected":
                    rejected.setdefault(vid, []).append([m["start"], m["end"]])
                    results[vid]["rejected"] += 1
                    continue
                if not out:
                    results[vid]["failed"] += 1
                    continue
                clip.update(out)
                new.append(clip)
                results[vid]["rendered"] += 1
        for vid, r in results.items():
            if r["failed"] and not r["rendered"] and not r["live"]:
                tries = state["attempts"].get(vid, 0) + 1
                state["attempts"][vid] = tries
                if tries >= 3:
                    state["processed"].append(vid)

        step(h, errors, "scheduler", scheduler_agent.schedule, new, clips, cfg, h)
        for c in new:
            if c["status"] in ("go_live", "scheduled"):
                step(h, errors, f"upload {c['id']}", uploader_agent.upload, c, cfg, h)
            c.pop("file", None)
            c["transcript"] = c.get("transcript", "")[:300]
    finally:
        clips.extend(new)
        doc["clips"] = clipstore.merge_save(clips)
        today = scheduler_agent.today_local(cfg)
        state["processed"] = state["processed"][-500:]
        state["rejected"] = dict(list(state.get("rejected", {}).items())[-60:])
        state["daily"] = {"date": today, "quota": cfg.get("daily_quota") or None, "count": sum(
            1 for c in doc["clips"] if c.get("slot_day") == today and c["status"] in scheduler_agent.COUNTED)}
        state["last_run"] = iso()
        h.log("pipeline", "INFO", f"run finished: {len(new)} new clips, {len(errors)} errors")
        shutil.rmtree(path("build"), ignore_errors=True)
        h.set("ERROR" if errors else "RUNNING", "", force=True)


if __name__ == "__main__":
    main()
