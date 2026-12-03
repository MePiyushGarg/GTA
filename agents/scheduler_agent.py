"""Agent 5: Analytics & Smart Scheduler. Enforces the daily quota and assigns
publish times 15 minutes before peak windows for VOD clips; live clips go now.

Note: the YouTube Analytics API has no hourly breakdown, so peak HOURS come from
config/settings.json (peak_hours_local). Analytics (daily views) only ranks weekdays."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from utils.common import iso, utcnow

COUNTED = ("go_live", "scheduled", "live_posted", "published")


def today_local(cfg):
    return utcnow().astimezone(ZoneInfo(cfg["timezone"])).date().isoformat()


def day_weights(h=None):
    """Weekday weights 0..1 from 8 weeks of daily views, or None if the channel is too new."""
    try:
        from googleapiclient.discovery import build
        from utils.google import credentials
        api = build("youtubeAnalytics", "v2", credentials=credentials(), cache_discovery=False)
        end = utcnow().date()
        rows = api.reports().query(ids="channel==MINE", startDate=(end - timedelta(days=56)).isoformat(),
                                   endDate=end.isoformat(), metrics="views", dimensions="day").execute().get("rows", [])
        if len(rows) < 21 or sum(r[1] for r in rows) < 500:
            return None
        by = {i: [] for i in range(7)}
        for d, v in rows:
            by[date.fromisoformat(d).weekday()].append(v)
        avg = {k: (sum(v) / len(v) if v else 0) for k, v in by.items()}
        top = max(avg.values()) or 1
        return {k: v / top for k, v in avg.items()}
    except Exception as e:
        if h:
            h.log("scheduler", "WARN", f"analytics unavailable, using default peak hours: {e}")
        return None


def slots(cfg, weights):
    tz, now, today, out = ZoneInfo(cfg["timezone"]), utcnow(), today_local(cfg), []
    peaks = set(cfg["peak_hours_local"])
    hours = sorted(peaks | set(cfg.get("slot_hours_local") or []))
    for d in range(5):
        day = (now.astimezone(tz) + timedelta(days=d)).date()
        for hr in hours:
            slot = datetime.combine(day, time(hr), tzinfo=tz)
            at = (slot - timedelta(minutes=cfg["lead_minutes"])).astimezone(timezone.utc)
            if at > now + timedelta(minutes=20):  # YouTube needs a future publishAt
                out.append({"day": day.isoformat(), "at": at, "peak": hr in peaks})
    out.sort(key=lambda s: (s["day"], not s["peak"], s["at"]))  # earliest day first, peak hours first within a day
    if weights:  # today first, then the best-performing weekdays
        out.sort(key=lambda s: (s["day"] != today, 0 if s["day"] == today else -weights.get(date.fromisoformat(s["day"]).weekday(), 0.5),
                                not s["peak"], s["at"]))
    return out


def schedule(new, clips, cfg, h=None):
    quota, today = cfg.get("daily_quota") or None, today_local(cfg)  # None = no daily cap
    used, taken = {}, set()
    for c in clips:
        if c.get("slot_day") and c["status"] in COUNTED:
            used[c["slot_day"]] = used.get(c["slot_day"], 0) + 1
            if c.get("publish_at"):
                taken.add(c["publish_at"])
    sl = slots(cfg, day_weights(h)) if any(c["mode"] == "vod" for c in new) else []
    for c in new:
        if c["mode"] == "live":  # Mode A: ride the hype, post immediately
            if quota and used.get(today, 0) >= quota:
                c["status"] = "skipped_quota"
                continue
            c.update(status="go_live", slot_day=today, publish_at=None)
            used[today] = used.get(today, 0) + 1
            continue
        c["status"] = "skipped_quota"  # Mode B: next free slot, 15 min before the peak
        for s in sl:
            at = iso(s["at"])
            if at in taken or (quota and used.get(s["day"], 0) >= quota):
                continue
            c.update(status="scheduled", slot_day=s["day"], publish_at=at)
            taken.add(at)
            used[s["day"]] = used.get(s["day"], 0) + 1
            break
        if c["status"] == "skipped_quota" and h:
            h.log("scheduler", "WARN", f"no free slot for {c['id']}")
