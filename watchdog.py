"""Runs bot.py and restarts it if it crashes, sending you a Discord DM each time.

Start Bot.bat runs this instead of bot.py directly. Stopping the bot normally (Stop Bot.bat, closing the
"Rust Bot" window, Ctrl+C) stops this too and sends nothing.
"""
from __future__ import annotations

import collections
import os
import subprocess
import sys
import time

from config import load_config
from down_alerts import dm_sync

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_CRASHES, WINDOW = 5, 600          # give up after 5 crashes in 10 minutes
RESTART_DELAY = 10

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass


def run_once() -> tuple[int, list[str]]:
    """Run the bot, echoing its log to this window. Returns (exit code, last log lines)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "bot.py")], cwd=HERE, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tail: collections.deque[str] = collections.deque(maxlen=12)
    try:
        for raw in iter(p.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            print(line, flush=True)
            tail.append(line)
        return p.wait(), list(tail)
    except KeyboardInterrupt:
        p.terminate()
        return 0, list(tail)


def main() -> None:
    crashes: collections.deque[float] = collections.deque()
    while True:
        code, tail = run_once()
        if code == 0:
            return                                    # stopped on purpose
        if code == 3:                                 # updater.RESTART_CODE: installed an update
            print("[watchdog] restarting after an update", flush=True)
            continue
        now = time.time()
        crashes.append(now)
        while crashes and now - crashes[0] > WINDOW:
            crashes.popleft()
        last = "\n".join(tail[-6:])[-1200:]
        cfg = load_config()
        if len(crashes) >= MAX_CRASHES:
            print(f"[watchdog] the bot crashed {len(crashes)} times in 10 minutes - giving up.", flush=True)
            dm_sync(cfg, f"🛑 **RustBot keeps crashing** ({len(crashes)} times in 10 minutes), so it's been left "
                         f"stopped. Check the \"Rust Bot\" window on your PC.\n```\n{last}\n```")
            return
        print(f"[watchdog] the bot stopped unexpectedly (code {code}) - restarting in {RESTART_DELAY}s", flush=True)
        dm_sync(cfg, f"⚠️ **RustBot crashed** and is restarting by itself.\n```\n{last}\n```")
        time.sleep(RESTART_DELAY)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
