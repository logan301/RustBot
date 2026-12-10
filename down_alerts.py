"""'Bot is down' Discord DMs.

Used two ways:
  * inside the bot (async, through discord.py) when the Rust+ connection is lost for a few minutes
  * by watchdog.py (plain HTTP, no discord.py event loop) when the bot itself crashes

Who gets the DM: config "down_alerts.users" (Discord user ids), or if that's empty, the owner of the Discord
bot application (whoever made the bot in the Discord Developer Portal).
"""
from __future__ import annotations

import json
import logging
import urllib.request

log = logging.getLogger("down")
API = "https://discord.com/api/v10"
UA = "DiscordBot (https://github.com/logan301/RustBot, 1.0)"


# ---------------------------------------------------------------- inside the bot (discord.py)
async def recipients_async(client, cfg: dict) -> list[int]:
    ids = [int(u) for u in cfg.get("down_alerts", {}).get("users", []) if str(u).isdigit()]
    if ids:
        return ids
    try:
        app = await client.application_info()
        if app.team and app.team.owner_id:
            return [app.team.owner_id]
        return [app.owner.id] if app.owner else []
    except Exception as e:
        log.warning("couldn't look up the Discord app owner: %s", e)
        return []


async def dm_async(client, cfg: dict, text: str) -> bool:
    if client is None or not cfg.get("down_alerts", {}).get("enabled", True):
        return False
    sent = False
    for uid in await recipients_async(client, cfg):
        try:
            user = client.get_user(uid) or await client.fetch_user(uid)
            await user.send(text[:2000])
            sent = True
        except Exception as e:
            log.warning("couldn't DM %s: %s", uid, e)
    return sent


# ---------------------------------------------------------------- from the watchdog (plain HTTP)
def _req(token: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method,
                               headers={"Authorization": f"Bot {token}", "User-Agent": UA,
                                        "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=20) as resp:
        return json.loads(resp.read() or b"{}")


def dm_sync(cfg: dict, text: str) -> bool:
    token = cfg.get("discord", {}).get("token")
    if not token or not cfg.get("down_alerts", {}).get("enabled", True):
        return False
    ids = [str(u) for u in cfg.get("down_alerts", {}).get("users", []) if str(u).isdigit()]
    try:
        if not ids:
            app = _req(token, "GET", "/oauth2/applications/@me")
            owner = (app.get("team") or {}).get("owner_user_id") or (app.get("owner") or {}).get("id")
            ids = [str(owner)] if owner else []
        sent = False
        for uid in ids:
            ch = _req(token, "POST", "/users/@me/channels", {"recipient_id": uid})
            _req(token, "POST", f"/channels/{ch['id']}/messages", {"content": text[:2000]})
            sent = True
        return sent
    except Exception as e:
        print(f"[watchdog] couldn't send the Discord DM: {e}")
        return False
