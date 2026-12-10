"""config.json load/save. Keep this file private: it holds your Rust+ tokens."""
from __future__ import annotations

import json
import os
import threading
from typing import Any

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
_lock = threading.Lock()

DEFAULTS: dict[str, Any] = {
    "prefix": "!",
    "bot_tag": "[BOT]",
    # post_events: alerts/status to Discord; relay_team_chat: copy team chat to Discord. Off = Discord
    # only gets replies to commands typed in Discord.
    "discord": {"token": "", "channel_id": 0, "post_events": False, "relay_team_chat": False},
    "servers": {},          # "ip:port" -> {ip, port, player_id, player_token, name, entities: {id: {name, type}}}
    "active_server": "",
    "poll_seconds": 10,
    # raid alarm Discord pings (set with /alarm in Discord): users = Discord user ids,
    # alarms = "all" or list of entity ids that should ping; cameras = up to 3 camera ids snapshotted on alarm
    "alarm_ping": {"enabled": True, "users": [], "alarms": "all", "cooldown": 60, "cameras": []},
    # /camera style:ai - Google Gemini key from https://aistudio.google.com/apikey ; model "auto" picks one
    "gemini": {"api_key": "", "model": "auto"},
    # /camera style:ai via Cloudflare Workers AI (free 10k neurons/day ~ 80 pictures); used when filled in
    "cloudflare": {"account_id": "", "api_token": "", "model": "@cf/black-forest-labs/flux-2-klein-4b"},
    # teammate logins/deaths and raid alarms (map events were removed from Rust+ by Facepunch in Aug 2026);
    # night_warning: team chat message ~1 minute before night/day; night_warning_discord: post it in Discord too
    "notify": {"team_online": True, "team_death": True, "alarms": True, "night_warning": True,
               "night_warning_discord": False},
    # Discord DM when the bot loses Rust+ for after_minutes, or crashes (watchdog.py). users = Discord user ids;
    # empty = the owner of the Discord bot application
    "down_alerts": {"enabled": True, "users": [], "after_minutes": 3},
    # update checks: every 6h the bot looks for a newer version on GitHub and asks in Discord before installing
    "update": {"check": True, "repo": "logan301/RustBot", "branch": "main", "notified": "", "skipped": ""},
    # live status message posted with /status (edited every minute): {"channel_id", "message_id"}
    "status_message": {},
}


def load_config() -> dict[str, Any]:
    with _lock:
        cfg: dict[str, Any] = {}
        if os.path.exists(PATH):
            with open(PATH, encoding="utf-8") as f:
                cfg = json.load(f)
    for k, v in DEFAULTS.items():
        if k not in cfg:
            cfg[k] = json.loads(json.dumps(v))
        elif isinstance(v, dict) and k not in ("servers",):
            for k2, v2 in v.items():
                cfg[k].setdefault(k2, v2)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    with _lock:
        # the bot never edits the gemini/cloudflare sections; keep whatever the user typed into the file meanwhile
        try:
            with open(PATH, encoding="utf-8") as f:
                disk_all = json.load(f)
            for sec in ("gemini", "cloudflare"):
                if isinstance(disk_all.get(sec), dict):
                    cfg[sec] = disk_all[sec]
        except (OSError, ValueError):
            pass
        tmp = PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, PATH)
