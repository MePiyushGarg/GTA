"""Agent 4: SEO & Metadata. Uses Gemini or OpenAI to write title, description,
hashtags and tags. Falls back to a safe template if the LLM call fails."""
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


@retry(tries=3, delay=6)
def call_llm(prompt, cfg):
    key = env("LLM_API_KEY")
    provider, model = cfg["llm"]["provider"], cfg["llm"]["model"]
    if provider == "openai":
        r = requests.post("https://api.openai.com/v1/chat/completions",
                          headers={"Authorization": f"Bearer {key}"}, timeout=60,
                          json={"model": model, "response_format": {"type": "json_object"},
                                "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                      headers={"x-goog-api-key": key}, timeout=60,
                      json={"contents": [{"parts": [{"text": prompt}]}],
                            "generationConfig": {"responseMimeType": "application/json"}})
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"]


def build(clip, target, cfg, h=None):
    brand, data = cfg["brand"], {}
    try:
        raw = call_llm(PROMPT.format(brand=brand, title=target["title"], creator=target["creator"],
                                     transcript=clip.get("transcript", "")[:1200] or "(no speech)",
                                     context=clip.get("context_summary", "")), cfg)
        data = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip()).strip())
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
    link = f"{target['url']}&t={clip['start']}s"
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
