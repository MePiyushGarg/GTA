"""Agent 7: Health & Logging. Writes state/<store>.json after every step and
pushes it to the repo so the dashboard sees changes. Sends optional alerts."""
import os
import subprocess
import time

import requests

from utils.common import iso, read_json, write_json, run

BOT = ["-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]


def push_state():
    if not os.getenv("GITHUB_ACTIONS"):
        return
    try:
        run(["git", "add", "state"])
        if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
            return
        run(["git", *BOT, "commit", "-m", "state update [skip ci]"])
        run(["git", "pull", "--rebase", "--autostash"])
        run(["git", "push"])
    except Exception as e:
        print("state push failed:", e, flush=True)


class Health:
    def __init__(self, store="pipeline"):
        self.rel = f"state/{store}.json"
        self.data = read_json(self.rel, {})
        self.data.setdefault("status", "RUNNING")
        self.data.setdefault("logs", [])

    def log(self, agent, level, msg):
        print(f"[{agent}] {level}: {msg}", flush=True)
        self.data["logs"].append({"t": iso(), "agent": agent, "level": level, "msg": str(msg)[:400]})
        self.data["logs"] = self.data["logs"][-150:]

    def set(self, status, step="", force=False):
        self.data.update(status=status, step=step, updated=iso())
        self.save(force)

    def save(self, force=False):
        """Always writes the file; pushes to the repo at most every 90s unless forced."""
        write_json(self.rel, self.data)
        if force or time.time() - getattr(self, "_last_push", 0) > 90:
            self._last_push = time.time()
            push_state()

    def alert(self, text):
        """Optional Discord / Telegram alert. Never raises."""
        try:
            hook = os.getenv("ALERT_WEBHOOK_URL")
            if hook:
                requests.post(hook, json={"content": text[:1900]}, timeout=15)
            tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
            if tok and chat:
                requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                              data={"chat_id": chat, "text": text[:3900]}, timeout=15)
        except Exception as e:
            print("alert failed:", e)
