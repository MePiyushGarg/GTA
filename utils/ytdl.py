"""yt-dlp options shared by every agent. If a cookies.txt file exists (written
by the workflow from the YT_COOKIES secret) it is sent with every request."""
import os

from utils.common import path


def cookie_opts():
    f = path("cookies.txt")
    return {"cookiefile": f} if os.path.exists(f) and os.path.getsize(f) > 0 else {}


def opts(**extra):
    return {"quiet": True, "no_warnings": True, **cookie_opts(), **extra}
