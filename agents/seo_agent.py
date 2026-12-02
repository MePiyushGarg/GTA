"""Agent 4: SEO & Metadata. Uses Gemini or OpenAI to write title, description,
hashtags and tags. Falls back to a safe template if the LLM call fails."""
import base64
import json
import re

import requests

from utils.common import env, retry

PROMPT = """You write metadata for YouTube Shorts and Instagram Reels for "{brand}", a GTA 6 clips channel.
Original stream title: {title}
Creator: {creator}
Clip transcript: {transcript}
Context: {context}
Return ONLY JSON: {{"title": "", "summary": "", "hashtags": ["#GTA6"], "tags": ["gta 6"]}}
Rules: title under 60 characters with a strong GTA 6 hook, honest (no invented leaks or fake claims), at most one emoji.
summary: 1-2 sentences on what happens in the clip. 6-8 hashtags mixing broad (#GTA6 #GTAVI #Shorts) and niche. 10-15 tags."""


_picked = {}
BAD = ("lite", "image", "tts", "live", "audio", "native", "embed", "thinking", "robotics", "computer", "vision")
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"


def pick_gemini_model(key):
    """Newest Gemini 'flash' model this key can use (old model names get retired)."""
    if "m" in _picked:
        return _picked["m"]
    r = requests.get(GEMINI, headers={"x-goog-api-key": key}, params={"pageSize": 200}, timeout=30)
    r.raise_for_status()
    best = None
    for m in r.json().get("models", []):
        n = m["name"].split("/")[-1]
        if "generateContent" not in m.get("supportedGenerationMethods", []) or "flash" not in n or any(b in n for b in BAD):
            continue
        v = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        score = (float(v.group(1)) if v else 0, "preview" not in n and "exp" not in n)
        if best is None or score > best[0]:
            best = (score, n)
    if not best:
        raise RuntimeError("no Gemini flash model available for this API key")
    _picked["m"] = best[1]
    return best[1]


class Transient(RuntimeError):
    """Rate limit / server hiccup: worth retrying."""


SAFETY = [{"category": c, "threshold": "BLOCK_NONE"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]


@retry(tries=3, delay=15, exceptions=(Transient, requests.RequestException))
def gemini_generate(parts, cfg):
    key = env("LLM_API_KEY")
    model = cfg["llm"]["model"]

    def post(m):
        return requests.post(f"{GEMINI}/{m}:generateContent", headers={"x-goog-api-key": key}, timeout=120,
                             json={"contents": [{"parts": parts}], "safetySettings": SAFETY,
                                   "generationConfig": {"responseMimeType": "application/json",
                                                        "temperature": 0.4, "maxOutputTokens": 8192}})

    r = post(pick_gemini_model(key) if model == "auto" else model)
    if r.status_code == 404:  # configured model was retired: switch to the newest one
        r = post(pick_gemini_model(key))
    if r.status_code == 429 or r.status_code >= 500:
        raise Transient(f"Gemini HTTP {r.status_code}: {r.text[:200]}")
    if r.status_code >= 400:
        raise RuntimeError(f"Gemini HTTP {r.status_code}: {r.text[:250]}")
    data = r.json()
    cand = (data.get("candidates") or [None])[0]
    if not cand or not (cand.get("content") or {}).get("parts"):
        raise RuntimeError(f"Gemini returned no content (finish: {cand and cand.get('finishReason')}, "
                           f"feedback: {data.get('promptFeedback')})")
    return cand["content"]["parts"][0]["text"]


def call_llm(prompt, cfg):
    if cfg["llm"]["provider"] == "openai":
        key = env("LLM_API_KEY")
        r = requests.post("https://api.openai.com/v1/chat/completions",
                          headers={"Authorization": f"Bearer {key}"}, timeout=60,
                          json={"model": cfg["llm"]["model"], "response_format": {"type": "json_object"},
                                "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    return gemini_generate([{"text": prompt}], cfg)


REVIEW = """You edit "@BRAND@", a GTA 6 Shorts/Reels channel. You get the audio and 3 frames (at 20%, 50%, 80%) of ONE candidate clip cut from a live stream by @CREATOR@. Stream title: @TITLE@. Detector hints: @CONTEXT@.
Decide whether this clip would make viewers STOP scrolling and watch to the end.
Score 0-10. Give 8-10 only for a clear, self-contained moment: a funny or shocked reaction, wild gameplay chaos, a big surprise, a clear payoff. Give 0-4 if it is mostly silence, rambling or unrelated talk, an intro/outro, asking for subscribe or donations, reading chat, menus or loading screens, a facecam-only talk, frames that do not show GTA 6 gameplay, or there is no payoff.
Pick the best part to keep: trim_start and trim_end are seconds from the start of this clip (clip length @DUR@ s). Keep 20-50 seconds, start right where the moment begins (a hook in the first 3 seconds) and end right after the payoff, never mid-sentence.
Subtitles: short phrases of 2-6 words, with start and end in seconds from the start of the audio. Use the language that is spoken. If it is Hindi or Hinglish, write it in Roman letters only, never Devanagari. Skip filler noises. At most 40 phrases.
Title: under 60 characters, a strong hook, honest (no invented leaks), at most one emoji, English or Hinglish. summary: 1-2 sentences. hashtags: 6-8 including #GTA6. tags: 10-15 keywords.
Return ONLY JSON: {"score": 0, "reason": "", "trim_start": 0, "trim_end": 0, "title": "", "summary": "", "hashtags": [], "tags": [], "subtitles": [{"start": 0, "end": 0, "text": ""}]}"""


def _b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def analyze(clip, target, cfg, wav, frames, dur):
    """AI review of one candidate: score, best trim, Roman-script subtitles, title and tags."""
    prompt = (REVIEW.replace("@BRAND@", cfg["brand"]).replace("@CREATOR@", target["creator"])
              .replace("@TITLE@", target["title"]).replace("@CONTEXT@", clip.get("context_summary", ""))
              .replace("@DUR@", f"{dur:.0f}"))
    parts = [{"inline_data": {"mime_type": "audio/wav", "data": _b64(wav)}}]
    parts += [{"inline_data": {"mime_type": "image/jpeg", "data": _b64(f)}} for f in frames]
    parts.append({"text": prompt})
    raw = gemini_generate(parts, cfg)
    try:
        data = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip()).strip())
    except ValueError:
        raise RuntimeError(f"unreadable AI reply: {raw[:150]!r}")
    if isinstance(data, list):
        data = data[0]
    data["score"] = float(data.get("score", 0))
    t0, t1 = float(data.get("trim_start", 0) or 0), float(data.get("trim_end", dur) or dur)
    if not (0 <= t0 < t1 <= dur + 0.5) or t1 - t0 < 12:
        t0, t1 = 0.0, min(dur, cfg["clip_max_s"])
    data["trim_start"], data["trim_end"] = t0, min(t1, t0 + cfg["clip_max_s"])
    data["subtitles"] = data.get("subtitles") or []
    data["reason"] = str(data.get("reason", ""))
    return data


def build(clip, target, cfg, h=None, analysis=None):
    brand, data = cfg["brand"], (analysis if analysis and analysis.get("title") else {})
    try:
        if data:
            raise StopIteration  # the AI review already wrote the metadata
        raw = call_llm(PROMPT.format(brand=brand, title=target["title"], creator=target["creator"],
                                     transcript=clip.get("transcript", "")[:1200] or "(no speech)",
                                     context=clip.get("context_summary", "")), cfg)
        data = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip()).strip())
    except StopIteration:
        pass
    except Exception as e:
        if h:
            h.log("seo", "WARN", f"LLM failed, using template: {e}")
    title = re.sub(r"[<>]", "", data.get("title") or f"GTA 6 chaos from {target['creator']}").strip()[:62]
    base = ["#GTA6", "#GTAVI", "#ChaosOfGTA6", "#Shorts", "#GTA6Clips"]
    tags_h, seen = [], set()
    for t in base + list(data.get("hashtags", [])):
        t = "#" + re.sub(r"\W", "", t.lstrip("#"))
        if len(t) > 1 and t.lower() not in seen:
            seen.add(t.lower())
            tags_h.append(t)
    tags_h = tags_h[:12]
    link = f"{target['url']}&t={int(clip.get('link_start', clip['start']))}s"
    summary = data.get("summary") or f"A wild GTA 6 moment from {target['creator']}'s stream."
    desc = (f"{summary}\n\nCredit: {target['creator']} - original stream: {link}\n"
            f"Channel: https://www.youtube.com/channel/{target['channel_id']}\n\n"
            f"Follow {brand} for more GTA 6 chaos.\n\n{' '.join(tags_h)}")
    tags, total = [], 0
    for t in ["gta 6", "gta vi", brand.lower(), "gta 6 clips"] + list(data.get("tags", [])):
        if t and total + len(t) < 450 and t not in tags:
            tags.append(t)
            total += len(t) + 1
    return {"title": title, "description": desc[:4500], "caption": desc[:2100], "tags": tags}
