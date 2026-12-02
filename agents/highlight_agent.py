"""Agent 2: Peak Moment Detector. Scores moments with replay heatmap, chat
velocity/hype words and audio spikes. Returns non-overlapping clip windows."""
import glob
import os
import re
import tempfile
import wave

import numpy as np
import yt_dlp

from utils.common import retry, run, utcnow
from utils.ytdl import cookie_opts, opts as ydl_opts

BIN = 5  # seconds per scoring bin


def _hype_regex(words):
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.I)


def heat_bins(heatmap, lo, hi):
    out = {}
    for p in heatmap or []:
        mid = (p["start_time"] + p["end_time"]) / 2
        if lo <= mid <= hi:
            out[int(mid // BIN)] = float(p["value"])
    return out


def chat_signal(url, start, end, cfg, timeout=240):
    """Weighted chat volume per bin. Fails soft (chat may be disabled)."""
    sig, hits, samples = {}, 0, []
    rx, emojis = _hype_regex(cfg["hype_words"]), set(cfg["hype_emojis"])
    try:
        from chat_downloader import ChatDownloader
        ck = cookie_opts().get("cookiefile")
        chat = (ChatDownloader(cookies=ck) if ck else ChatDownloader()).get_chat(url, start_time=int(max(start, 0)), end_time=int(end),
                                         timeout=timeout, message_types=["text_message"])
        for m in chat:
            t, msg = m.get("time_in_seconds"), m.get("message", "") or ""
            if t is None:
                continue
            n = min(len(rx.findall(msg)) + sum(ch in emojis for ch in msg), 3)
            hits += n
            sig[int(t // BIN)] = sig.get(int(t // BIN), 0) + 1 + 2 * n
            if n and len(samples) < 5:
                samples.append(msg[:60])
    except Exception as e:
        print("chat unavailable:", e, flush=True)
    return sig, hits, samples


@retry(tries=2, delay=3)
def audio_score(url, start, end, live=False):
    """0..1 score for sudden loud bursts (screams, laughter, explosions)."""
    with tempfile.TemporaryDirectory() as d:
        opts = {"quiet": True, "no_warnings": True, "format": "bestaudio/best",
                "outtmpl": os.path.join(d, "a.%(ext)s"), "live_from_start": live,
                "download_ranges": yt_dlp.utils.download_range_func(None, [(max(start, 0), end)])}
        opts.update(cookie_opts())
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([url])
        src = glob.glob(os.path.join(d, "a.*"))[0]
        wav = os.path.join(d, "a.wav")
        run(["ffmpeg", "-y", "-i", src, "-ac", "1", "-ar", "16000", "-f", "wav", wav], timeout=300)
        with wave.open(wav) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    n = len(x) // 1600
    if n < 10:
        return 0.0
    rms = np.sqrt((x[: n * 1600].reshape(n, 1600) ** 2).mean(axis=1))
    base = np.median(rms) + 1e-6
    ratio = np.percentile(rms, 98) / base
    spikes = float((rms > 3 * base).mean())
    return float(min(1, (ratio - 1) / 9) * 0.7 + min(1, spikes * 5) * 0.3)


@retry(tries=2, delay=5)
def fetch_heatmap(url):
    """'Most replayed' graph; needs yt-dlp, so it is only fetched for chosen streams."""
    with yt_dlp.YoutubeDL(ydl_opts(skip_download=True)) as y:
        return y.extract_info(url, download=False).get("heatmap") or []


def _top(scores, k, gap=12):
    picked = []
    for b, _ in sorted(scores.items(), key=lambda kv: -kv[1]):
        if all(abs(b - p) >= gap for p in picked):
            picked.append(b)
        if len(picked) >= k:
            break
    return picked


def detect(target, cfg, existing=(), cursor=0, h=None):
    """Returns (clips, new_cursor). clips: dicts with start,end,hype_score,context_summary."""
    live = target["is_live"]
    if live:
        elapsed = utcnow().timestamp() - target["start_ts"] if target["start_ts"] else 0
        lo, hi = max(cursor, 0), elapsed - 40
    else:
        lo, hi = 0, target["duration"]
    if hi - lo < cfg["clip_min_s"] + 10:
        return [], cursor
    w, url = cfg["weights"], target["url"]
    heatmap = target.get("heatmap") or []
    if not heatmap and not live:
        try:
            heatmap = fetch_heatmap(url)
        except Exception as e:
            print("heatmap unavailable:", e, flush=True)
    heat = heat_bins(heatmap, lo, hi)
    cand_bins = _top(heat, 12) if heat else []

    chat, hits, samples = {}, 0, []
    if cand_bins:
        for b in cand_bins:
            s, n, smp = chat_signal(url, b * BIN - 60, b * BIN + 60, cfg, timeout=60)
            for k, v in s.items():
                chat[k] = chat.get(k, 0) + v
            hits, samples = hits + n, samples + smp
    else:
        chat, hits, samples = chat_signal(url, lo, hi, cfg, timeout=480)
        cand_bins = _top(chat, 12)
    if not cand_bins:  # no heatmap, no chat: sample evenly and rely on audio
        step = max((hi - lo) / 12, 60)
        cand_bins = [int((lo + i * step) // BIN) for i in range(int((hi - lo) // step))][:12]

    def chat_vel(b):
        return sum(chat.get(k, 0) for k in range(b - 2, b + 3)) / (5 * BIN)

    cands = [{"bin": b, "heat": heat.get(b, 0.0), "chat": chat_vel(b)} for b in cand_bins]
    top_chat = max([c["chat"] for c in cands] + [1e-6])
    for c in cands:
        c["chat_n"] = c["chat"] / top_chat if chat else None
    pre = sorted(cands, key=lambda c: -(c["heat"] * w["heatmap"] + (c["chat_n"] or 0) * w["chat"]))
    for c in pre[: cfg["audio_candidates"]]:
        center = c["bin"] * BIN
        try:
            c["audio"] = audio_score(url, center - 40, center + 25, live)
        except Exception as e:
            print("audio analysis failed:", e, flush=True)
    for c in cands:
        parts = [(c["heat"], w["heatmap"])] if heat else []
        if c["chat_n"] is not None:
            parts.append((c["chat_n"], w["chat"]))
        if "audio" in c:
            parts.append((c["audio"], w["audio"]))
        tot = sum(wt for _, wt in parts) or 1
        c["score"] = sum(v * wt for v, wt in parts) / tot

    clips, spans = [], list(existing)
    length = min(cfg["clip_max_s"] - 5, 45)
    for c in sorted(cands, key=lambda c: -c["score"]):
        start = max(lo, c["bin"] * BIN - 30)
        end = min(hi, start + length)
        if end - start < cfg["clip_min_s"]:
            continue
        if any(start < e + 15 and end > s - 15 for s, e in spans):
            continue
        spans.append((start, end))
        clips.append({
            "start": round(start), "end": round(end), "hype_score": int(c["score"] * 100),
            "context_summary": f"chat {c['chat']:.1f} msg/s, replay heat {c['heat']:.2f}, "
                               f"audio {c.get('audio', 0):.2f}; chat: {' | '.join(samples[:3])}"[:300],
        })
        if len(clips) >= cfg["clips_per_video"]:
            break
    return clips, (hi if live else cursor)
