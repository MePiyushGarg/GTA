"""state/clips.json is written by several jobs (auto pipeline, manual scheduling).
Always merge into the newest copy so nobody overwrites another job's clips."""
import os

from utils.common import read_json, run, write_json


def _pull():
    if os.getenv("GITHUB_ACTIONS"):
        try:
            run(["git", "pull", "--rebase", "--autostash"])
        except Exception as e:
            print("git pull skipped:", e, flush=True)


def latest():
    _pull()
    return read_json("state/clips.json", {"clips": []})["clips"]


def merge_save(mine, keep=120):
    _pull()
    theirs = read_json("state/clips.json", {"clips": []})["clips"]
    ids = {c["id"] for c in mine}
    merged = [c for c in theirs if c["id"] not in ids] + list(mine)
    merged.sort(key=lambda c: c.get("created", ""))
    write_json("state/clips.json", {"clips": merged[-keep:]})
    return merged[-keep:]
