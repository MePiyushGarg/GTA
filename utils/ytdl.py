"""yt-dlp options shared by every agent. If a cookies.txt file exists (written
by the workflow from the YT_COOKIES secret) it is repaired and sent with every
request. Pasting from a phone often turns tabs/newlines into spaces, which
yt-dlp rejects, so the file is rebuilt in proper Netscape format first."""
import os
import re

from utils.common import path

_REC = re.compile(r"(#HttpOnly_)?(\.?[\w.\-]+)\s+(TRUE|FALSE)\s+(/\S*)\s+(TRUE|FALSE)\s+(-?\d+)\s+(\S+)\s+(\S+)")
_done = False


def repair_cookies(f):
    global _done
    if _done:
        return
    _done = True
    try:
        text = open(f, encoding="utf-8", errors="ignore").read()
        recs = _REC.findall(text)
        if not recs:
            print("cookies.txt: no cookie records found", flush=True)
            return
        lines = ["# Netscape HTTP Cookie File"]
        for http, dom, sub, p, sec, exp, name, val in recs:
            lines.append("\t".join([("#HttpOnly_" if http else "") + dom, sub, p, sec, exp, name, val]))
        with open(f, "w", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
        print(f"cookies.txt: {len(recs)} cookies loaded", flush=True)
    except Exception as e:
        print("cookie repair skipped:", e, flush=True)


def cookie_opts():
    f = path("cookies.txt")
    if os.path.exists(f) and os.path.getsize(f) > 0:
        repair_cookies(f)
        return {"cookiefile": f}
    return {}


def opts(**extra):
    return {"quiet": True, "no_warnings": True, **cookie_opts(), **extra}
