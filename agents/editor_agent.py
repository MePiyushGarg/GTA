"""Agent 3: Video Editor & Subtitle. Downloads only the clip segment, converts to
1080x1920 H.264/AAC, burns word-level animated captions and a creator credit."""
import json
import os

import yt_dlp

from utils.common import path, retry, run, settings
from utils.ytdl import cookie_opts

W, H = 1080, 1920


@retry(tries=3, delay=10)
def download_clip(url, start, end, work, live=False):
    for f in os.listdir(work):
        if f.startswith("raw."):
            os.remove(os.path.join(work, f))
    opts = {
        "quiet": True, "no_warnings": True, "outtmpl": os.path.join(work, "raw.%(ext)s"),
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b", "merge_output_format": "mp4",
        "download_ranges": yt_dlp.utils.download_range_func(None, [(start, end)]),
        "force_keyframes_at_cuts": True, "live_from_start": live,
        "retries": 5, "fragment_retries": 5,
    }
    opts.update(cookie_opts())
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([url])
    return os.path.join(work, "raw.mp4")


def probe(video):
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height,r_frame_rate", "-of", "json", video])
    s = json.loads(out)["streams"][0]
    n, d = s["r_frame_rate"].split("/")
    return int(s["width"]), int(s["height"]), float(n) / float(d or 1)


def detect_facecam(video, w, h):
    """Returns (x, y, cw, ch) crop box of a corner facecam, or None."""
    try:
        import cv2
        cap = cv2.VideoCapture(video)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        found = []
        for i in range(8):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / 8))
            ok, frame = cap.read()
            if not ok:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            for (x, y, fw, fh) in casc.detectMultiScale(gray, 1.1, 6, minSize=(int(w * 0.04), int(w * 0.04))):
                cx, cy = x + fw / 2, y + fh / 2
                if (cx < 0.35 * w or cx > 0.65 * w) and (cy < 0.35 * h or cy > 0.65 * h):
                    found.append((cx, cy, fw))
        cap.release()
        if len(found) < 4:
            return None
        cx = sorted(f[0] for f in found)[len(found) // 2]
        cy = sorted(f[1] for f in found)[len(found) // 2]
        fw = sorted(f[2] for f in found)[len(found) // 2]
        cw = int(max(fw * 3.2, w * 0.16)) // 2 * 2
        ch = cw // 2
        x = int(min(max(cx - cw / 2, 0), w - cw))
        y = int(min(max(cy - ch / 2, 0), h - ch))
        return x, y, cw, ch
    except Exception as e:
        print("facecam detection skipped:", e, flush=True)
        return None


def transcribe(video, cfg):
    from faster_whisper import WhisperModel
    wav = video.replace(".mp4", ".wav")
    run(["ffmpeg", "-y", "-i", video, "-ac", "1", "-ar", "16000", wav], timeout=300)
    model = WhisperModel(cfg["whisper_model"], device="cpu", compute_type="int8")
    segs, _ = model.transcribe(wav, word_timestamps=True, vad_filter=True)
    words = []
    for s in segs:
        for w in s.words or []:
            if w.word.strip():
                words.append((w.word.strip(), w.start, w.end))
    return words


def _t(sec):
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def make_ass(words, out, cfg):
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{cfg['font_name']},78,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,540,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= 3 or w[1] - cur[-1][2] > 0.6):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if w[0][-1] in ".?!":
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    lines = []
    for ch in chunks:
        for i, (_, s, e) in enumerate(ch):
            end = ch[i + 1][1] if i + 1 < len(ch) else e
            text = " ".join(
                ("{\\c&H00FFFF&\\fscx80\\fscy80\\t(0,90,\\fscx115\\fscy115)}" + t.upper() + "{\\r}") if j == i else t.upper()
                for j, (t, _, _) in enumerate(ch))
            lines.append(f"Dialogue: 0,{_t(s)},{_t(max(end, s + 0.08))},Default,,0,0,0,,{text}")
    with open(out, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(lines) + "\n")
    return bool(lines)


def probe_duration(video):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video]).strip())


def fetch(clip, target, root="build"):
    """Download only this clip's segment. Returns the work folder."""
    work = path(root, clip["id"])
    os.makedirs(work, exist_ok=True)
    download_clip(target["url"], clip["start"], clip["end"], work, target["is_live"])
    return work


def extract_media(work):
    """16 kHz mono wav + 3 small frames for the AI reviewer. Returns (wav, frames, duration)."""
    raw = os.path.join(work, "raw.mp4")
    dur = probe_duration(raw)
    wav = os.path.join(work, "a.wav")
    run(["ffmpeg", "-y", "-i", raw, "-ac", "1", "-ar", "16000", wav], timeout=300)
    frames = []
    for i, f in enumerate((0.2, 0.5, 0.8)):
        out = os.path.join(work, f"f{i}.jpg")
        run(["ffmpeg", "-y", "-ss", f"{dur * f:.2f}", "-i", raw, "-frames:v", "1", "-vf", "scale=480:-2", out])
        frames.append(out)
    return wav, frames, dur


def phrases_to_words(phrases):
    """AI subtitle phrases -> per-word timings (spread by word length) for the caption animation."""
    words = []
    for p in phrases or []:
        try:
            toks, s, e = str(p.get("text", "")).split(), float(p["start"]), float(p["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not toks or e <= s:
            continue
        total, t0 = sum(len(t) for t in toks) or 1, s
        for t in toks:
            d = (e - s) * len(t) / total
            words.append((t, t0, t0 + d))
            t0 += d
    return words


def render_final(clip, target, cfg, work, words, ss=0.0, length=None):
    """9:16 render of raw.mp4 from second `ss` for `length` seconds, with captions + credit.
    `words` are (word, start, end) in raw-clip time. Returns {'file', 'transcript'}."""
    raw = os.path.join(work, "raw.mp4")
    sw, sh, fps = probe(raw)
    total = probe_duration(raw)
    length = max(min(length or (total - ss), cfg["clip_max_s"], total - ss), 5.0)
    sub_words = []
    for w, a, b in words:
        a, b = a - ss, b - ss
        if b > 0.05 and a < length:
            sub_words.append((w, max(a, 0.0), min(b, length)))
    has_subs = make_ass(sub_words, os.path.join(work, "subs.ass"), cfg) if sub_words else False
    with open(os.path.join(work, "credit.txt"), "w", encoding="utf-8") as f:
        f.write(f"Credit: @{target['creator']}")

    cam = detect_facecam(raw, sw, sh)
    if cam:
        x, y, cw, ch = cam
        base = (f"[0:v]split=2[a][b];[a]crop={cw}:{ch}:{x}:{y},scale={W}:540[cam];"
                f"[b]crop=trunc(ih*{W}/1380/2)*2:ih,scale={W}:1380[game];[cam][game]vstack[v0]")
    else:
        base = (f"[0:v]split=2[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,"
                f"crop={W}:{H},boxblur=30:5[bg];[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2-100[v0]")
    tail = "[v0]" + ("ass=subs.ass," if has_subs else "") + (
        f"drawtext=fontfile={cfg['font_file']}:textfile=credit.txt:fontsize=36:fontcolor=white:"
        "borderw=3:bordercolor=black@0.9:x=40:y=120[v]")
    out = os.path.join(work, "final.mp4")
    cmd = ["ffmpeg", "-y", "-ss", f"{ss:.2f}", "-i", "raw.mp4", "-filter_complex", base + ";" + tail,
           "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-t", f"{length:.2f}"]
    if fps > 60:
        cmd += ["-r", "60"]
    run(cmd + ["final.mp4"], timeout=900, cwd=work)
    for junk in ("raw.mp4", "raw.wav", "a.wav", "f0.jpg", "f1.jpg", "f2.jpg"):
        try:
            os.remove(os.path.join(work, junk))
        except OSError:
            pass
    return {"file": out, "transcript": " ".join(w[0] for w in words)[:1500], "length": round(length, 1)}


def render(clip, target, cfg, root="build"):
    """Old one-step path (Whisper captions, no AI review). Kept as a fallback."""
    work = fetch(clip, target, root)
    return render_final(clip, target, cfg, work, transcribe(os.path.join(work, "raw.mp4"), cfg))
