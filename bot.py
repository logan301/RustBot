"""Rust+ bot: pairing listener, team chat commands, event alerts, smart devices, Discord bridge.

Run:  python bot.py      (after: python setup_pairing.py)
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import time
from collections import deque

import fcm
import helpers as H
from config import load_config, save_config
from rustplus_client import RustPlusClient, RustPlusError, token_expiry
from rustplus_proto import rustplus_pb2 as pb

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
logging.getLogger("firebase_messaging").setLevel(logging.WARNING)
log = logging.getLogger("bot")

ENTITY_TYPES = {1: "switch", 2: "alarm", 3: "storage"}

# command -> (usage, description). Usage omits the prefix.
COMMAND_HELP: dict[str, tuple[str, str]] = {
    "help": ("help [command]", "Lists all commands, or explains one command in detail."),
    "pop": ("pop", "Shows the server's current player count, max players and queue size."),
    "time": ("time", "Shows the in-game time and roughly how long (in real time) until day or night."),
    "wipe": ("wipe", "Shows how long ago the server last wiped."),
    "team": ("team", "Lists teammates with online/offline, dead/alive status, grid position and who is leader. Alias: online."),
    "afk": ("afk", "Lists online teammates who haven't moved for 5+ minutes, and for how long."),
    "events": ("events", "Shows the 5 most recent events (teammate logins/deaths, raid alarms...)."),
    "sw": ("sw <name> [on|off]", "Turns a paired smart switch on or off. Leave out on/off to toggle it. "
           "The name can be partial, e.g. `sw turr on`. Alias: switch."),
    "switches": ("switches", "Lists paired smart switches with their id and ON/OFF state."),
    "alarms": ("alarms", "Lists paired smart alarms. Triggered alarms are announced automatically."),
    "monitors": ("monitors", "Lists paired storage monitors."),
    "entities": ("entities", "Lists every paired device (switches, alarms, storage monitors) with its id."),
    "sm": ("sm <name>", "Shows what's inside a storage monitor's box, plus upkeep time if it's on a TC. Alias: storage."),
    "upkeep": ("upkeep", "Shows how long upkeep lasts on every TC that has a storage monitor."),
    "leader": ("leader", "Makes the person who typed it team leader. Team chat only, and the bot's account must be leader."),
    "rename": ("rename <id> <new name>", "Renames a paired device. Get the id from `entities`. Example: `rename 55 turrets`."),
    "servers": ("servers", "Lists every server the bot is paired with, marking the active one."),
    "server": ("server <number>", "Switches the bot to another paired server (number from `servers`)."),
    "map": ("map", "Posts the server map image. Discord only."),
    "timer": ("timer <time> [label]", "Starts a countdown and announces it when done (plus a 1-minute warning "
              "for longer timers). Time can be 15m, 1h30m, 90s, 2:30 or just 10 (minutes). Examples: "
              "`timer 15m locked crate`, `timer 1h upkeep`. Stop one with `timer stop <#>` or `timer stop all`. "
              "Timers set in Discord announce in Discord; timers set in game announce in team chat."),
    "timers": ("timers", "Lists running timers with their number and time left."),
    "camera": ("/camera <camera id> [style: accurate|ai]", "Discord slash command. Posts a snapshot from a camera, drone or turret "
               "with the names of any players in view, plus a Refresh button. Set a camera's ID in game by "
               "holding E on it. IDs you've used are suggested as you type. The picture is a low-res depth "
               "view (how Rust+ shows cameras), not a real screenshot. style:ai has an AI image model repaint it "
               "to look like Rust (needs a free Cloudflare Workers AI token or a Gemini key in config.json; it may invent details, so the "
               "accurate view is shown small next to it)."),
    "alarm": ("/alarm","Discord slash command. Opens a settings panel: pick which "
              "Discord members get pinged when a raid alarm goes off, which alarms ping, a cooldown, "
              "on/off, a test ping button, and up to 3 cameras whose snapshots are posted with the ping "
              "(cameras only work while you're offline)."),
    "update": ("/update", "Discord slash command. Checks GitHub for a newer RustBot. The bot also checks by itself "
               "every 6 hours and posts in Discord when there's one, with Download & install / Not now / Skip this "
               "version buttons (only the bot's owner or a server admin can install). Your config, logins and "
               "downloads are kept; the bot restarts itself after installing."),
    "status": ("/status [remove]", "Discord slash command. Posts and pins a live status message (players, "
               "day/night, wipe, who's online and where, recent events) that updates itself every minute, with "
               "buttons for Switches, Cameras, Alarms, Timers, Team and Settings (menus only you can see). "
               "Run it again to move it to the bottom; /status remove deletes it."),
}
HELP_ALIASES = {"online": "team", "switch": "sw", "storage": "sm"}


def help_text(command: str | None, prefix: str) -> list[str]:
    if not command:
        names = " ".join(("/" if COMMAND_HELP[c][0].startswith("/") else prefix) + c for c in COMMAND_HELP)
        return [f"Commands: {names}", f"Type {prefix}help <command> for details."]
    key = command.lower().lstrip(prefix).lstrip("/")
    key = HELP_ALIASES.get(key, key)
    if key not in COMMAND_HELP:
        return [f"Unknown command '{command}'. Type {prefix}help for the list."]
    usage, desc = COMMAND_HELP[key]
    return [usage if usage.startswith("/") else f"{prefix}{usage}", desc]


class Bot:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.client: RustPlusClient | None = None
        self.reconnect = asyncio.Event()
        self.discord = None
        self.discord_channel = None
        # timers survive reconnects: id -> {"end", "label", "source", "task"}
        self.timers: dict[int, dict] = {}
        self._alarm_last: dict[str, float] = {}   # alarm id -> last ping time (cooldown)
        self._camera_lock = asyncio.Lock()          # one camera at a time (the API allows one)
        self._camera_frames: asyncio.Queue | None = None
        self._camera_entities: dict | None = None    # premium view: entityId -> VisibleEntity
        self._camera_view_count = 0
        self._camera_last_view = None
        self.next_timer_id = 1
        self._status_msg = None                     # cached discord.Message for the live status panel
        self._down_since: float | None = None       # when the Rust+ connection was lost (down alerts)
        self._down_reason = ""
        self._down_alerted = False
        self.reset_state()

    # ------------------------------------------------------------------ timers
    def start_timer(self, seconds: int, label: str, source: str) -> int:
        tid = self.next_timer_id
        self.next_timer_id += 1
        info = {"end": time.time() + seconds, "label": label, "source": source}
        info["task"] = asyncio.create_task(self._run_timer(tid, seconds, info))
        self.timers[tid] = info
        return tid

    async def _run_timer(self, tid: int, seconds: int, info: dict) -> None:
        try:
            if seconds > 60:  # one-minute warning for longer timers
                await asyncio.sleep(seconds - 60)
                await self._timer_say(info, f"Timer #{tid} '{info['label']}': 1 minute left!")
                seconds = 60
            await asyncio.sleep(seconds)
            await self._timer_say(info, f"TIMER #{tid} DONE: {info['label']}")
        finally:
            self.timers.pop(tid, None)

    async def _timer_say(self, info: dict, text: str) -> None:
        if info["source"] == "discord":
            await self.discord_send(f"⏰ {text}", force=True)
        else:
            await self.say(text)

    def reset_state(self) -> None:
        self._warned_phase = None   # day/night phase already warned about (night warning)
        self.map_size = 4000
        self.monuments: list = []
        self.info = None
        self.team: dict[int, pb.AppTeamInfo.Member] | None = None
        self.leader_id = 0
        self.last_moved: dict[int, tuple[float, float, float]] = {}  # steamId -> (x, y, t)
        self.events: deque[str] = deque(maxlen=20)
        self.entity_state: dict[int, pb.AppEntityPayload] = {}
        # Rust's clock doesn't run at a constant speed (it changes through the day and night is much
        # faster), so learn the speed for each in-game hour: hour -> in-game hours per real second.
        self.time_sample: tuple[float, float] | None = None
        self.time_profile: dict[int, float] = {}
        self._profile_dirty = 0

    def load_time_profile(self) -> None:
        saved = (self.server or {}).get("time_profile", {})
        self.time_profile = {int(h): float(r) for h, r in saved.items()}

    def save_time_profile(self) -> None:
        if self.server is not None:
            self.server["time_profile"] = {str(h): r for h, r in sorted(self.time_profile.items())}
            save_config(self.cfg)

    def record_time(self, t: pb.AppTime) -> None:
        now = time.monotonic()
        if self.time_sample:
            prev_real, prev_g = self.time_sample
            dt, dg = now - prev_real, (t.time - prev_g) % 24
            if 3 < dt < 180 and 0 < dg < 2:
                hour = int((prev_g + dg / 2) % 24)
                rate = dg / dt
                old = self.time_profile.get(hour)
                self.time_profile[hour] = rate if old is None else old * 0.5 + rate * 0.5
                self._profile_dirty += 1
                if old is None or self._profile_dirty >= 30:  # new hour learned, or every ~5 min
                    self._profile_dirty = 0
                    self.save_time_profile()
        self.time_sample = (now, t.time)

    def _rate_for(self, hour: int, t: pb.AppTime) -> tuple[float, bool]:
        if hour in self.time_profile:
            return self.time_profile[hour], True
        is_day = lambda h: t.sunrise <= h + 0.5 < t.sunset  # noqa: E731
        same_phase = [r for h, r in self.time_profile.items() if is_day(h) == is_day(hour)]
        if same_phase:
            return sum(same_phase) / len(same_phase), False
        return 24 / (t.dayLengthMinutes * 60), False

    def time_left(self, t: pb.AppTime) -> tuple[float, bool]:
        """Real seconds until the next sunrise/sunset, walking hour by hour through the learned speeds.
        Second value is True when every hour on the way has been measured."""
        day = t.sunrise <= t.time < t.sunset
        remaining = ((t.sunset if day else t.sunrise) - t.time) % 24
        cur, secs, exact = t.time, 0.0, True
        while remaining > 1e-6:
            hour = int(cur % 24)
            step = min(hour + 1 - (cur % 24), remaining)
            rate, known = self._rate_for(hour, t)
            exact &= known
            secs += step / rate
            cur, remaining = cur + step, remaining - step
        return secs, exact

    # ------------------------------------------------------------------ helpers
    @property
    def server(self) -> dict | None:
        return self.cfg["servers"].get(self.cfg.get("active_server", ""))

    def where(self, x: float, y: float) -> str:
        return H.where(x, y, self.map_size, self.monuments)

    async def say(self, text: str) -> None:
        """Send to in-game team chat (tagged so we ignore our own echo)."""
        if self.client and self.client.connected.is_set():
            try:
                await self.client.send_team_message(f"{self.cfg['bot_tag']} {text}")
            except Exception as e:
                log.warning("team chat send failed: %s", e)

    async def discord_send(self, text: str = "", file=None, force: bool = False) -> None:
        """Post to Discord. Unprompted posts (events, alarms, status) only if discord.post_events is on;
        force=True is for replies to something asked in Discord (e.g. a timer set there)."""
        if not force and not self.cfg["discord"].get("post_events", False):
            return
        if self.discord_channel:
            try:
                await self.discord_channel.send(text[:2000] if text else None, file=file)
            except Exception as e:
                log.warning("discord send failed: %s", e)

    async def camera_snapshot(self, camera_id: str, timeout: float = 20, style: str = "accurate"):
        """Subscribe to a camera, collect frames until one full sampling cycle arrived, render a PNG.
        Returns (png_bytes, info dict). Raises RustPlusError with the server's reason on failure."""
        import camera as cam
        if not (self.client and self.client.connected.is_set()):
            raise RustPlusError("not connected to a Rust server")
        async with self._camera_lock:
            self._camera_frames = asyncio.Queue()
            self._camera_entities = {}
            self._camera_view_count = 0
            self._camera_last_view = None
            frames = []
            bad = 0
            image = None
            entities: dict = {}
            view = None
            want = int(self.cfg.get("camera_view_version", 2))   # 2 = premium extras; server falls back to 1
            try:
                info = await self.client.camera_subscribe(camera_id, want)
                try:
                    image = cam.CameraImage(info.width, info.height)
                except cam.CameraDataError as e:
                    raise RustPlusError(str(e))
                loop = asyncio.get_running_loop()
                deadline = loop.time() + timeout
                while image.samples < image.pat.cycle:
                    left = deadline - loop.time()
                    if left <= 0:
                        break
                    try:
                        f = await asyncio.wait_for(self._camera_frames.get(), left)
                    except asyncio.TimeoutError:
                        break
                    frames.append(f)
                    try:
                        await asyncio.to_thread(image.add, f)
                    except cam.CameraDataError as e:
                        bad += 1
                        log.warning("camera frame skipped: %s", e)
                # premium view stream: give it a moment if nothing has arrived yet
                if info.version >= 2 and self._camera_view_count == 0:
                    for _ in range(20):
                        await asyncio.sleep(0.1)
                        if self._camera_view_count:
                            break
                    await asyncio.sleep(0.3)
                entities = dict(self._camera_entities or {})
                view = self._camera_last_view
            finally:
                self._camera_frames = None
                self._camera_entities = None
                try:
                    await self.client.camera_unsubscribe()
                except Exception:
                    pass
        if not frames:
            raise RustPlusError("camera connected but sent no image data")
        if image.samples == 0:
            raise RustPlusError(f"couldn't decode the camera data ({bad} bad frames)")
        players = sorted({e.name for f in frames for e in f.entities
                          if e.type == pb.AppCameraRays.Player and e.name})
        details = self._describe_view(entities)
        for d in details:
            if d["name"] and d["name"] not in players:
                players.append(d["name"])
        # camera placement: premium view has it; frames carry it too on new servers
        last = frames[-1]
        src = view if view is not None else last
        pos = (src.cameraPosition.x, src.cameraPosition.y, src.cameraPosition.z) \
            if src.HasField("cameraPosition") else None
        rot = (src.cameraRotation.x, src.cameraRotation.y, src.cameraRotation.z) \
            if src.HasField("cameraRotation") else None
        fov = (view.verticalFov if view is not None and view.verticalFov else last.verticalFov) or 65.0
        hour = view.hour if view is not None and view.HasField("hour") else None
        V = pb.AppCameraView
        heads = {V.Sleeping: 0.6, V.Wounded: 0.6, V.Ducked: 1.3, V.Swimming: 0.5}
        tags = [(e.name or "player", (e.position.x, e.position.y, e.position.z), heads.get(e.player.pose, 1.9))
                for e in entities.values() if e.HasField("player")]
        far = info.farPlane or 250.0
        kind = ("Auto turret" if info.controlFlags & cam.CONTROL_CROSSHAIR else
                "PTZ camera" if info.controlFlags & cam.CONTROL_MOUSE else
                "Drone" if info.controlFlags & cam.CONTROL_MOVEMENT else "CCTV camera")
        plain = None
        try:
            if entities and pos and rot:
                import camera_scene
                plain = await asyncio.to_thread(camera_scene.render, image, far, fov, pos, rot, hour, entities, ())
            else:
                plain = await asyncio.to_thread(image.render, far, fov, pos, rot, hour, ())
            png = await asyncio.to_thread(self._tag_png, plain, image, far, fov, pos, rot, tags)
        except Exception:
            log.exception("nice camera render failed, using basic render")
            png = await asyncio.to_thread(image.png)
        ai = {}
        if style == "ai" and plain is not None:
            import gemini_art
            fresh = load_config()                      # read fresh: keys may be pasted in while running
            try:
                for d in details:                       # where each player is on screen, for the prompt
                    sp = cam.project(d["pos"], pos, rot, fov, image.w, image.h) if pos and rot else None
                    if sp and 0 <= sp[0] < image.w:
                        x = sp[0] / image.w
                        d["where"] = "left side" if x < 0.33 else "right side" if x > 0.67 else "middle"
                desc = gemini_art.describe(entities, details, hour, kind)
                refs = gemini_art.pick_refs(gemini_art.scene_keywords(entities, details, hour))
                art, model = await gemini_art.restyle_auto(plain, desc, fresh, refs)
                ai = {"ai_png": await asyncio.to_thread(self._tag_png, art, image, far, fov, pos, rot, tags,
                                                        True),
                      "ai_model": model, "ai_refs": [label for _, label in refs]}
            except gemini_art.GeminiError as e:
                ai = {"ai_error": str(e)}
            except Exception as e:
                log.exception("gemini restyle failed")
                ai = {"ai_error": f"{type(e).__name__}: {e}"}
        cov = image.coverage
        # remember it for /camera autocomplete
        cams = self.server.setdefault("cameras", [])
        if camera_id not in cams:
            cams.append(camera_id)
            save_config(self.cfg)
        return png, {"players": players, "coverage": cov, "kind": kind,
                     "size": f"{info.width}x{info.height}", "frames": len(frames),
                     "version": info.version if info.HasField("version") else None, "wanted": want,
                     "details": details, "objects": sum(1 for e in entities.values() if not e.HasField("player")),
                     **ai}

    @staticmethod
    def _tag_png(png: bytes, image, far, fov, pos, rot, tags, fit: bool = False) -> bytes:
        """Draw player name tags onto a rendered PNG (fit=True resizes e.g. an AI image to 3x first)."""
        import numpy as np
        from PIL import Image as PILImage
        import camera as cam
        w, h, scale = image.w, image.h, 3
        im = PILImage.open(io.BytesIO(png)).convert("RGB")
        if fit or im.size != (w * scale, h * scale):
            im = im.resize((w * scale, h * scale), PILImage.LANCZOS)
        if tags and pos and rot:
            R = np.array(image.rays, dtype=np.int64).reshape(h, w)[::-1]
            valid = (R >= 0) & (R != cam.SKY)
            dist = np.where(valid, (R >> 16) / 1023.0 * far, 0.0)
            im = cam.draw_tags(im, tags, pos, rot, fov, w, h, scale, valid, dist)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()

    @staticmethod
    def _describe_view(entities: dict) -> list[dict]:
        """Premium camera view -> readable player info (pose, gear, held item state)."""
        V = pb.AppCameraView
        poses = {V.Standing: "standing", V.Ducked: "crouching", V.Sleeping: "sleeping",
                 V.Wounded: "wounded", V.Mounted: "mounted", V.Swimming: "swimming"}
        out = []
        for e in entities.values():
            if not e.HasField("player"):
                continue
            p = e.player
            gear = [H.item_name(i) for i in p.wearing]
            gear = [g for g in gear if not g.startswith("item#")] or ([f"{len(p.wearing)} items"] if p.wearing else [])
            if p.HasField("held") and p.held.prefabId and not p.held.holstered:
                held = "item in hand"
            else:
                held = "nothing in hand"
            out.append({"name": e.name, "pose": poses.get(p.pose, "standing"), "gear": gear, "held": held,
                        "pos": (e.position.x, e.position.y, e.position.z)})
        return out

    async def alarm_ping(self, eid: str | None, name: str, detail: str = "", test: bool = False) -> bool:
        """Ping the chosen Discord members for a raid alarm. Returns True if a message was sent."""
        ap = self.cfg["alarm_ping"]
        if not self.discord_channel or (not ap.get("enabled", True) and not test):
            return False
        alarms = ap.get("alarms", "all")
        if not test and alarms != "all" and eid is not None and eid not in alarms:
            return False
        if not test:
            key = eid or name
            last = self._alarm_last.get(key, 0)
            if time.time() - last < ap.get("cooldown", 60):
                return False
            self._alarm_last[key] = time.time()
        import discord
        mentions = " ".join(f"<@{u}>" for u in ap.get("users", []))
        head = "🧪 **TEST raid alarm**" if test else f"🚨 **RAID ALARM: {name}**"
        server = self.info.name if self.info else (self.server or {}).get("name", "")
        text = f"{head} {mentions}".strip()
        if detail:
            text += f"\n{detail}"
        if server:
            text += f"\n-# {server}"
        try:
            msg = await self.discord_channel.send(
                text[:2000], allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        except Exception as e:
            log.warning("alarm ping failed: %s", e)
            return False
        cams = list(ap.get("cameras", []))[:3]
        if cams:
            asyncio.get_running_loop().create_task(self._alarm_snapshots(msg, cams))
        return True

    async def _alarm_snapshots(self, msg, cams: list[str]) -> None:
        """One snapshot per chosen camera (max 3), posted as replies to the alarm ping."""
        import discord
        quiet = discord.AllowedMentions.none()
        for cid in cams:
            try:
                png, info = await self.camera_snapshot(cid)
            except RustPlusError as e:
                reason = str(e)
                if reason == "player_online":
                    await msg.reply("📷 Camera snapshots skipped - Rust+ only shows cameras while you're "
                                    "**offline**. Use `/camera` once you've left the server.",
                                    allowed_mentions=quiet, mention_author=False)
                    return
                await msg.reply(f"📷 Couldn't view **{cid}**: `{reason}`", allowed_mentions=quiet,
                                mention_author=False)
                continue
            except Exception as e:
                log.exception("alarm snapshot failed")
                await msg.reply(f"📷 Camera **{cid}** error: {e}", allowed_mentions=quiet, mention_author=False)
                continue
            seen = ", ".join(info["players"]) if info["players"] else "nobody"
            embed = discord.Embed(title=f"📷 {cid}", color=0xCE422B, description=f"**Players in view:** {seen}")
            embed.set_image(url="attachment://camera.png")
            embed.set_footer(text=f"{info['kind']} · snapshot taken when the alarm went off")
            try:
                await msg.reply(embed=embed, file=discord.File(io.BytesIO(png), "camera.png"),
                                allowed_mentions=quiet, mention_author=False)
            except Exception as e:
                log.warning("couldn't post alarm snapshot: %s", e)

    # ------------------------------------------------------------------ live status message (/status)
    async def _status_data(self):
        info = t = None
        if self.client and self.client.connected.is_set():
            try:
                info = await self.client.get_info()
                t = await self.client.get_time()
                self.record_time(t)
                self.info = info
            except Exception as e:
                log.debug("status fetch failed: %s", e)
        return info, t

    async def _status_message(self):
        """The saved status message, or None if there isn't one (or it was deleted)."""
        sm = self.cfg.get("status_message") or {}
        if not sm.get("message_id") or not self.discord:
            return None
        if self._status_msg is not None and self._status_msg.id == int(sm["message_id"]):
            return self._status_msg
        import discord
        try:
            ch = self.discord.get_channel(int(sm["channel_id"])) or await self.discord.fetch_channel(int(sm["channel_id"]))
            self._status_msg = await ch.fetch_message(int(sm["message_id"]))
            return self._status_msg
        except discord.NotFound:
            log.info("Status message was deleted - use /status to post a new one")
            self.cfg["status_message"] = {}
            save_config(self.cfg)
        except Exception as e:
            log.warning("couldn't load status message: %s", e)
        return None

    async def update_status(self) -> None:
        msg = await self._status_message()
        if msg is None:
            return
        from discord_ui import status_embed
        import discord
        info, t = await self._status_data()
        try:
            from panel_ui import StatusPanel
            await msg.edit(content=None, embed=status_embed(self, info, t), view=StatusPanel(self))
        except discord.NotFound:
            self.cfg["status_message"] = {}
            self._status_msg = None
            save_config(self.cfg)
        except Exception as e:
            log.warning("status update failed: %s", e)

    async def status_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await self.update_status()
            except Exception:
                log.exception("status loop")

    async def notify(self, key: str, text: str) -> None:
        log.info("EVENT %s", text)
        self.events.appendleft(f"{time.strftime('%H:%M')} {text}")
        if not self.cfg["notify"].get(key, True):
            return
        await asyncio.gather(self.say(text), self.discord_send(f"**{text}**"))

    # ------------------------------------------------------------------ push notifications (pairing / alarms)
    def on_push(self, n: dict) -> None:
        asyncio.get_running_loop().create_task(self.handle_push(n))

    async def handle_push(self, n: dict) -> None:
        data = n.get("data", {})
        channel = n.get("channelId", "")
        kind = data.get("type")
        log.info("Push: channel=%s type=%s title=%s", channel, kind, n.get("title"))
        try:  # keep the last raw push locally for debugging (contains tokens - stays on this PC)
            import json, os
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "last_push.json"), "w",
                      encoding="utf-8") as f:
                json.dump(n, f, indent=2, default=str)
        except OSError:
            pass

        if kind in ("server", "entity") and (data.get("ip") or data.get("id")):
            # Since Nov 2026 pushes carry only Facepunch's server id (no ip/port) -> connect via relay.
            relay_id = data.get("id")
            if data.get("ip") and data.get("port"):
                key = f"{data['ip']}:{data['port']}"
            else:
                key = next((k for k, s in self.cfg["servers"].items() if s.get("relay_id") == relay_id),
                           f"relay-{relay_id}")
            srv = self.cfg["servers"].setdefault(key, {"entities": {}})
            srv.update(player_id=int(data["playerId"]), player_token=int(data["playerToken"]),
                       name=data.get("name") or srv.get("name") or key)
            if relay_id:
                srv["relay_id"] = relay_id
            if data.get("ip") and data.get("port"):
                srv.update(ip=data["ip"], port=int(data["port"]))
            if kind == "server":
                switching = self.cfg.get("active_server") != key
                self.cfg["active_server"] = key
                save_config(self.cfg)
                await self.discord_send(f"Paired with server **{srv['name']}**")
                if switching or not (self.client and self.client.connected.is_set()):
                    self.reconnect.set()
            else:
                eid = str(data["entityId"])
                etype = ENTITY_TYPES.get(int(data.get("entityType", 0)), "unknown")
                if eid not in srv["entities"]:
                    base = data.get("entityName") or etype.title()
                    names = {e["name"] for e in srv["entities"].values()}
                    name, i = base, 2
                    while name in names:
                        name, i = f"{base} {i}", i + 1
                    srv["entities"][eid] = {"name": name, "type": etype}
                    save_config(self.cfg)
                    msg = f"Paired {etype} '{name}' (id {eid}). Rename: {self.cfg['prefix']}rename {eid} <name>"
                    await asyncio.gather(self.say(msg), self.discord_send(msg))
                if key == self.cfg.get("active_server") and self.client and self.client.connected.is_set():
                    await self.subscribe_entity(int(eid))
            return

        if channel == "alarm":
            # While connected, the alarm's entityChanged broadcast already handled it. This push is the
            # backup for when the bot's game connection is down (e.g. server restart).
            if not (self.client and self.client.connected.is_set()):
                eid = str(data.get("entityId", "")) or None
                title = n.get("title") or "Smart Alarm"
                await self.alarm_ping(eid, title, detail=n.get("message", ""))

    # ------------------------------------------------------------------ connection loop
    async def connection_loop(self) -> None:
        delay = 5
        while True:
            self.reconnect.clear()
            srv = self.server
            if not srv:
                log.info("No server paired yet. In Rust: ESC -> Rust+ -> Pair with Server.")
                await self.reconnect.wait()
                continue
            # Prefer the relay: Facepunch no longer hands out server ip/port for pairing.
            relay = srv.get("relay_id")
            auth = self.cfg.get("rustplus_auth_token")
            exp = token_expiry(auth) if auth else None
            if relay and exp and exp < time.time():
                log.error("Rust+ login token expired - run setup_pairing.py again (it lasts ~14 days)")
                await self.discord_send("Rust+ login expired. Run `setup_pairing.py` again to log in with Steam.")
                self.mark_down("your Rust+ login expired (it lasts ~14 days) - run **Log In Again (every 14 "
                               "days).bat** on your PC")
                await self.reconnect.wait()
                continue
            self.client = RustPlusClient(srv.get("ip"), srv.get("port"), srv["player_id"], srv["player_token"],
                                         on_broadcast=self.on_broadcast,
                                         relay_id=relay, auth_token=auth)
            try:
                await self.client.connect()
                await self.on_connected()
                delay = 5
                poll = asyncio.create_task(self.poll_loop())
                closed = asyncio.create_task(self.client.wait_closed())
                switch = asyncio.create_task(self.reconnect.wait())
                await asyncio.wait({closed, switch}, return_when=asyncio.FIRST_COMPLETED)
                for t in (poll, closed, switch):
                    t.cancel()
                if not switch.done():
                    self.mark_down("the connection to the server closed (server restart or wipe?)")
            except Exception as e:
                log.warning("Connection to %s failed: %s", srv.get("name"), e)
                self.mark_down(f"it can't connect: {e}")
            finally:
                await self.client.close()
            if not self.reconnect.is_set():
                log.info("Reconnecting in %ds", delay)
                try:
                    await asyncio.wait_for(self.reconnect.wait(), delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, 120)

    def mark_down(self, reason: str) -> None:
        if self._down_since is None:
            self._down_since = time.time()
        self._down_reason = reason

    async def down_alert_loop(self) -> None:
        """DM the owner when Rust+ has been down for a few minutes, and again when it's back."""
        while True:
            await asyncio.sleep(30)
            try:
                da = self.cfg["down_alerts"]
                if (self._down_since and not self._down_alerted
                        and time.time() - self._down_since >= float(da.get("after_minutes", 3)) * 60):
                    from down_alerts import dm_async
                    name = (self.server or {}).get("name", "the server")
                    mins = int((time.time() - self._down_since) // 60)
                    self._down_alerted = await dm_async(
                        self.discord, self.cfg, f"⚠️ **RustBot is disconnected** from {name} for {mins} min - "
                        f"{self._down_reason}. Alarms won't reach you until it's back. It keeps retrying by itself.")
            except Exception:
                log.exception("down alert")

    async def on_connected(self) -> None:
        if self._down_alerted:
            from down_alerts import dm_async
            asyncio.get_running_loop().create_task(dm_async(
                self.discord, self.cfg, f"✅ **RustBot is back online** on {(self.server or {}).get('name', 'the server')}."))
        self._down_since, self._down_alerted = None, False
        self.reset_state()
        self.load_time_profile()
        c = self.client
        self.info = await c.get_info()
        self.map_size = self.info.mapSize
        try:
            m = await c.get_map()
            self.monuments = list(m.monuments)
        except Exception as e:
            log.warning("getMap failed: %s", e)
        await self.update_team(await c.get_team_info())
        for eid in list(self.server["entities"]):
            await self.subscribe_entity(int(eid))
        log.info("Ready on %s (%d/%d players)", self.info.name, self.info.players, self.info.maxPlayers)
        await self.discord_send(f"Connected to **{self.info.name}**")
        await self.say(f"Bot connected! Type {self.cfg['prefix']}help for commands.")

    async def subscribe_entity(self, eid: int) -> None:
        try:
            info = await self.client.get_entity_info(eid)   # also subscribes to entityChanged
            self.entity_state[eid] = info.payload
        except RustPlusError as e:
            log.warning("Entity %s unavailable: %s", eid, e)

    # ------------------------------------------------------------------ polling (team + clock)
    # Map markers (cargo, heli, Chinook, crates, vending) are no longer sent by Rust+ (Facepunch removed
    # them on 6 Aug 2026; crates/explosions in 2023), so the bot doesn't poll them.
    async def poll_loop(self) -> None:
        while True:
            try:
                await self.update_team(await self.client.get_team_info())
                t = await self.client.get_time()
                self.record_time(t)
                await self.check_night_warning(t)
            except RustPlusError as e:
                log.warning("poll failed: %s", e)
            await asyncio.sleep(self.cfg["poll_seconds"])

    async def check_night_warning(self, t: pb.AppTime) -> None:
        """Say once, about a minute before sunset (and sunrise), that night (or day) is coming."""
        day = t.sunrise <= t.time < t.sunset
        secs, _ = self.time_left(t)
        if self._warned_phase is not None and self._warned_phase != day:
            self._warned_phase = None                       # the phase changed: arm the next warning
        if secs > 75 or self._warned_phase == day:
            return
        self._warned_phase = day
        if secs < 20:                                       # just connected right before it changes
            return
        text = f"{'Night' if day else 'Day'} in about 1 minute"
        self.events.appendleft(f"{time.strftime('%H:%M')} {text}")
        n = self.cfg["notify"]
        if n.get("night_warning", True):
            await self.say(text)
        if n.get("night_warning_discord", False):
            await self.discord_send(f"{'🌙' if day else '☀️'} **{text}**", force=True)

    async def update_team(self, team: pb.AppTeamInfo) -> None:
        now = time.time()
        self.leader_id = team.leaderSteamId
        members = {m.steamId: m for m in team.members}
        for sid, m in members.items():
            prev_pos = self.last_moved.get(sid)
            if not prev_pos or math.hypot(prev_pos[0] - m.x, prev_pos[1] - m.y) > 2:
                self.last_moved[sid] = (m.x, m.y, now)
        old = self.team
        self.team = members
        if old is None:
            return
        for sid, m in members.items():
            o = old.get(sid)
            if not o:
                await self.notify("team_online", f"{m.name} joined the team")
                continue
            if m.isOnline != o.isOnline:
                await self.notify("team_online", f"{m.name} is now {'online' if m.isOnline else 'offline'}")
            if o.isAlive and not m.isAlive:
                await self.notify("team_death", f"{m.name} died at {self.where(o.x, o.y)}")
        for sid, o in old.items():
            if sid not in members:
                await self.notify("team_online", f"{o.name} left the team")

    # ------------------------------------------------------------------ broadcasts
    async def on_broadcast(self, b: pb.AppBroadcast) -> None:
        if b.HasField("teamMessage"):
            msg = b.teamMessage.message
            if msg.message.startswith(self.cfg["bot_tag"]):
                return
            if self.cfg["discord"].get("relay_team_chat", False):
                await self.discord_send(f"**{msg.name}**: {msg.message}", force=True)
            if msg.message.startswith(self.cfg["prefix"]):
                reply = await self.run_command(msg.message[len(self.cfg["prefix"]):], msg.steamId, msg.name)
                for line in reply:
                    await self.say(line)
        elif b.HasField("teamChanged"):
            await self.update_team(b.teamChanged.teamInfo)
        elif b.HasField("entityChanged"):
            await self.on_entity_changed(b.entityChanged.entityId, b.entityChanged.payload)
        elif b.HasField("cameraRays"):
            if self._camera_frames is not None:
                self._camera_frames.put_nowait(b.cameraRays)
        elif b.HasField("cameraView"):   # premium (view version 2): what's in view, ~20/s
            if self._camera_entities is not None:
                v = b.cameraView
                if v.allEntities:
                    self._camera_entities.clear()
                for eid in v.removedEntities:
                    self._camera_entities.pop(eid, None)
                for e in v.visibleEntities:
                    self._camera_entities[e.entityId] = e
                self._camera_view_count += 1
                self._camera_last_view = v

    async def on_entity_changed(self, eid: int, payload: pb.AppEntityPayload) -> None:
        ent = self.server["entities"].get(str(eid))
        prev = self.entity_state.get(eid)
        self.entity_state[eid] = payload
        if not ent:
            return
        if ent["type"] == "alarm" and payload.value:
            await asyncio.gather(self.notify("alarms", f"ALARM: {ent['name']} triggered!"),
                                 self.alarm_ping(str(eid), ent["name"]))
        elif ent["type"] == "switch" and (prev is None or prev.value != payload.value):
            await self.discord_send(f"Switch **{ent['name']}** is now {'ON' if payload.value else 'OFF'}")

    # ------------------------------------------------------------------ commands
    def find_entity(self, query: str, etype: str | None = None) -> tuple[int, dict] | None:
        ents = self.server["entities"] if self.server else {}
        q = query.strip().lower()
        for eid, e in ents.items():
            if (eid == q or e["name"].lower() == q) and (not etype or e["type"] == etype):
                return int(eid), e
        for eid, e in ents.items():
            if q and q in e["name"].lower() and (not etype or e["type"] == etype):
                return int(eid), e
        return None

    async def run_command(self, text: str, steam_id: int = 0, name: str = "", source: str = "game") -> list[str]:
        parts = text.strip().split()
        if not parts:
            return []
        cmd, args = parts[0].lower(), parts[1:]
        p = self.cfg["prefix"]
        if cmd == "help":
            return help_text(args[0] if args else None, p)
        if cmd == "timer":
            if not args:
                return [f"Usage: {p}timer <time> [label]  e.g. {p}timer 15m crate. Also {p}timers, {p}timer stop <#>"]
            if args[0].lower() in ("stop", "cancel", "del", "remove"):
                which = args[1].lstrip("#") if len(args) > 1 else ""
                if which == "all":
                    for tid in list(self.timers):
                        self.timers.pop(tid)["task"].cancel()
                    return ["All timers stopped."]
                if not which.isdigit() or int(which) not in self.timers:
                    return [f"No timer #{which}. See {p}timers"]
                t = self.timers.pop(int(which))
                t["task"].cancel()
                return [f"Timer #{which} '{t['label']}' stopped."]
            secs = H.parse_duration(args[0])
            if not secs:
                return [f"Can't read '{args[0]}'. Try 15m, 1h30m, 90s or 2:30."]
            if secs > 24 * 3600:
                return ["Max timer is 24h."]
            label = " ".join(args[1:]) or "timer"
            tid = self.start_timer(secs, label, source)
            return [f"Timer #{tid} '{label}' set for {H.fmt_duration(secs)}."]
        if cmd == "timers":
            if not self.timers:
                return ["No timers running."]
            return [f"#{tid} {t['label']}: {H.fmt_duration(t['end'] - time.time())} left"
                    for tid, t in sorted(self.timers.items())]
        c = self.client
        if not c or not c.connected.is_set():
            return ["Not connected to a server."]
        try:
            if cmd == "pop":
                i = await c.get_info()
                q = f", {i.queuedPlayers} queued" if i.queuedPlayers else ""
                return [f"{i.players}/{i.maxPlayers} players{q}"]
            if cmd == "time":
                t = await c.get_time()
                self.record_time(t)
                day = t.sunrise <= t.time < t.sunset
                secs, measured = self.time_left(t)
                left = H.fmt_duration(secs) if secs >= 60 else f"{int(secs)}s"
                note = "" if measured else " (rough - still learning this server's clock)"
                return [f"{H.fmt_game_time(t.time)} ({'day' if day else 'night'}) - "
                        f"{'night' if day else 'day'} in ~{left}{note}"]
            if cmd == "wipe":
                i = await c.get_info()
                return [f"Wiped {H.ago(i.wipeTime)} ago"]
            if cmd in ("team", "online"):
                t = await c.get_team_info()
                lines = []
                for m in t.members:
                    status = "online" if m.isOnline else "offline"
                    if not m.isAlive:
                        status += ", dead"
                    lead = " (leader)" if m.steamId == t.leaderSteamId else ""
                    lines.append(f"{m.name}{lead}: {status} @ {H.grid(m.x, m.y, self.map_size)}")
                return lines or ["No team."]
            if cmd == "afk":
                now = time.time()
                afk = [f"{m.name} ({H.fmt_duration(now - self.last_moved[m.steamId][2])})"
                       for m in (self.team or {}).values()
                       if m.isOnline and m.steamId in self.last_moved and now - self.last_moved[m.steamId][2] > 300]
                return ["AFK: " + ", ".join(afk)] if afk else ["Nobody is AFK."]
            if cmd == "events":
                return list(self.events)[:5] or ["No events yet."]
            if cmd in ("sw", "switch"):
                if not args:
                    return ["Usage: sw <name> [on|off]"]
                state = args[-1].lower() if args[-1].lower() in ("on", "off") else None
                q = " ".join(args[:-1] if state else args)
                found = self.find_entity(q, "switch")
                if not found:
                    return [f"No switch named '{q}'"]
                eid, e = found
                if state is None:
                    cur = self.entity_state.get(eid)
                    state = "off" if cur and cur.value else "on"
                await c.set_entity_value(eid, state == "on")
                self.entity_state[eid] = pb.AppEntityPayload(value=state == "on")
                return [f"{e['name']} turned {state.upper()}"]
            if cmd in ("switches", "alarms", "monitors", "entities"):
                want = {"switches": "switch", "alarms": "alarm", "monitors": "storage"}.get(cmd)
                out = []
                for eid, e in (self.server or {}).get("entities", {}).items():
                    if want and e["type"] != want:
                        continue
                    st = self.entity_state.get(int(eid))
                    val = "?" if st is None else ("ON" if st.value else "OFF")
                    out.append(f"[{eid}] {e['name']} ({e['type']}) {val if e['type'] != 'storage' else ''}".strip())
                return out or [f"No {cmd} paired."]
            if cmd in ("sm", "storage"):
                found = self.find_entity(" ".join(args), "storage")
                if not found:
                    return ["No storage monitor by that name."]
                eid, e = found
                info = await c.get_entity_info(eid)
                self.entity_state[eid] = info.payload
                items: dict[str, int] = {}
                for it in info.payload.items:
                    n = H.item_name(it.itemId) + (" BP" if it.itemIsBlueprint else "")
                    items[n] = items.get(n, 0) + it.quantity
                top = sorted(items.items(), key=lambda kv: -kv[1])[:8]
                line = ", ".join(f"{n} x{q}" for n, q in top) or "empty"
                out = [f"{e['name']}: {line}"]
                if info.payload.hasProtection:
                    out.append(f"Upkeep: {H.fmt_duration(info.payload.protectionExpiry - time.time())} left")
                return out
            if cmd == "upkeep":
                out = []
                for eid, e in (self.server or {}).get("entities", {}).items():
                    if e["type"] != "storage":
                        continue
                    info = await c.get_entity_info(int(eid))
                    p = info.payload
                    if p.hasProtection or p.protectionExpiry:
                        out.append(f"{e['name']}: {H.fmt_duration(p.protectionExpiry - time.time())}")
                return out or ["No TC storage monitors paired."]
            if cmd == "leader":
                if not steam_id:
                    return ["Use this in team chat."]
                await c.promote_to_leader(steam_id)
                return [f"Promoted {name} to leader"]
            if cmd == "rename" and len(args) >= 2:
                ents = self.server["entities"]
                if args[0] not in ents:
                    return ["Unknown entity id. See: entities"]
                ents[args[0]]["name"] = " ".join(args[1:])
                save_config(self.cfg)
                return [f"Renamed to {ents[args[0]]['name']}"]
            if cmd == "servers":
                return [f"{i + 1}. {s.get('name', k)}{' (active)' if k == self.cfg['active_server'] else ''}"
                        for i, (k, s) in enumerate(self.cfg["servers"].items())]
            if cmd == "server" and args and args[0].isdigit():
                keys = list(self.cfg["servers"])
                idx = int(args[0]) - 1
                if not 0 <= idx < len(keys):
                    return ["No such server."]
                self.cfg["active_server"] = keys[idx]
                save_config(self.cfg)
                self.reconnect.set()
                return [f"Switching to {self.cfg['servers'][keys[idx]].get('name')}"]
            return [f"Unknown command. Try {self.cfg['prefix']}help"]
        except RustPlusError as e:
            return [f"Error: {e}"]

    # ------------------------------------------------------------------ discord
    async def start_discord(self) -> None:
        dc = self.cfg["discord"]
        if not dc.get("token") or not dc.get("channel_id"):
            log.info("Discord not configured (set discord.token and discord.channel_id in config.json)")
            return
        import discord

        intents = discord.Intents.default()
        intents.message_content = True
        client = discord.Client(intents=intents)
        self.discord = client
        prefix = self.cfg["prefix"]
        tree = discord.app_commands.CommandTree(client)

        async def help_autocomplete(_: discord.Interaction, current: str):
            cur = current.lower().lstrip(prefix)
            return [discord.app_commands.Choice(name=c, value=c) for c in COMMAND_HELP if c.startswith(cur)][:25]

        @tree.command(name="help", description="Show bot commands, or how to use one command")
        @discord.app_commands.describe(command="The command to explain (leave empty to list all)")
        @discord.app_commands.autocomplete(command=help_autocomplete)
        async def slash_help(interaction: discord.Interaction, command: str | None = None):
            if command:
                key = HELP_ALIASES.get(command.lower().lstrip(prefix), command.lower().lstrip(prefix))
                if key in COMMAND_HELP:
                    usage, desc = COMMAND_HELP[key]
                    slash = usage.startswith("/")
                    shown = usage if slash else f"{prefix}{usage}"
                    embed = discord.Embed(title=shown.split()[0], description=desc, color=0xCE422B)
                    embed.add_field(name="Usage", value=f"`{shown}`", inline=False)
                    aliases = [a for a, k in HELP_ALIASES.items() if k == key]
                    if aliases:
                        embed.add_field(name="Aliases", value=", ".join(f"`{prefix}{a}`" for a in aliases), inline=False)
                    embed.set_footer(text="Discord only" if slash or key == "map" else "Works in Discord and in-game team chat")
                    await interaction.response.send_message(embed=embed, ephemeral=True)
                    return
            embed = discord.Embed(title="Rust+ Bot Commands", color=0xCE422B,
                                  description="\n".join(
                                      f"`{u if u.startswith('/') else prefix + u}` - {d.split('.')[0]}"
                                      for u, d in COMMAND_HELP.values()))
            embed.set_footer(text="Use /help <command> for details")
            if command:
                embed.title = f"Unknown command '{command}'. All commands:"
            await interaction.response.send_message(embed=embed, ephemeral=True)

        @tree.command(name="alarm", description="Set who gets pinged when a raid alarm goes off")
        @discord.app_commands.guild_only()
        async def slash_alarm(interaction: discord.Interaction):
            from discord_ui import AlarmPanel, alarm_embed
            await interaction.response.send_message(embed=alarm_embed(self), view=AlarmPanel(self), ephemeral=True)

        async def camera_autocomplete(_: discord.Interaction, current: str):
            cams = (self.server or {}).get("cameras", [])
            return [discord.app_commands.Choice(name=c, value=c) for c in cams
                    if current.lower() in c.lower()][:25]

        async def send_camera(interaction: discord.Interaction, camera_id: str, style: str = "accurate") -> None:
            await interaction.response.defer(thinking=True)
            try:
                png, info = await self.camera_snapshot(camera_id, style=style)
            except RustPlusError as e:
                reason = str(e)
                hint = {"not_found": "No camera with that ID that you control and are in range of "
                                     "(IDs are case-sensitive; destroyed cameras show this too).",
                        "no_player": "The server can't find your character.",
                        "player_online": "Rust+ only shows cameras while you're **offline** - leave the "
                                         "server and try again.",
                        "access_denied": "Monument CCTV cameras can't be viewed through Rust+.",
                        "not_enabled": "This server has Rust+ cameras turned off.",
                        "server_error": "The server's camera renderer isn't running.",
                        "update_app": "The server wants a newer camera protocol than the bot speaks.",
                        }.get(reason, "")
                await interaction.followup.send(f"📷 Couldn't view **{camera_id}**: `{reason}`. {hint}".strip())
                return
            except Exception as e:
                log.exception("camera snapshot failed")
                await interaction.followup.send(f"📷 Camera error: {e}")
                return
            seen = ", ".join(info["players"]) if info["players"] else "nobody"
            embed = discord.Embed(title=f"📷 {camera_id}", color=0xCE422B,
                                  description=f"**Players in view:** {seen}")
            for d in info["details"][:10]:
                gear = ", ".join(d["gear"][:8]) if d["gear"] else "nothing visible"
                embed.add_field(name=f"👤 {d['name'] or 'Unknown player'}",
                                value=f"{d['pose'].capitalize()} · {d['held']}\n**Wearing:** {gear}"[:1024],
                                inline=False)
            granted = info["version"]
            if granted is None:
                tier = "view v1"
            elif granted >= 2:
                tier = f"⭐ premium view v{granted} · {info['objects']} objects in view"
            elif info["wanted"] >= 2:
                tier = "view v1 (premium not active for this Steam account yet)"
            else:
                tier = f"view v{granted}"
            files = [discord.File(io.BytesIO(png), "camera.png")]
            footer = f"{info['kind']} · {info['size']} · {int(info['coverage'] * 100)}% of pixels · {tier}"
            if info.get("ai_png"):
                files.insert(0, discord.File(io.BytesIO(info["ai_png"]), "camera_ai.png"))
                embed.set_image(url="attachment://camera_ai.png")
                embed.set_thumbnail(url="attachment://camera.png")
                footer += f"\n🤖 AI-enhanced by {info['ai_model']} - details may be invented; the small " \
                          f"picture is the accurate view"
                if info.get("ai_refs"):
                    footer += f"\n🖼️ References: {', '.join(info['ai_refs'])}"
            else:
                embed.set_image(url="attachment://camera.png")
                if info.get("ai_error"):
                    embed.add_field(name="🤖 AI style unavailable", value=info["ai_error"][:1024], inline=False)
            embed.set_footer(text=footer)
            view = discord.ui.View(timeout=600)
            refresh = discord.ui.Button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary)

            async def on_refresh(i: discord.Interaction):
                await send_camera(i, camera_id, style)
            refresh.callback = on_refresh
            view.add_item(refresh)
            await interaction.followup.send(embed=embed, files=files, view=view)

        self.send_camera = send_camera   # used by the panel's Cameras menu

        @tree.command(name="camera", description="Post a snapshot from a CCTV/PTZ camera, drone or turret")
        @discord.app_commands.describe(camera_id="The camera's identifier, set in game (hold E on the camera)",
                                       style="accurate = true view (default); ai = repainted by an AI image model "
                                             "to look like Rust (may invent details)")
        @discord.app_commands.choices(style=[discord.app_commands.Choice(name="accurate", value="accurate"),
                                             discord.app_commands.Choice(name="ai", value="ai")])
        @discord.app_commands.autocomplete(camera_id=camera_autocomplete)
        @discord.app_commands.guild_only()
        async def slash_camera(interaction: discord.Interaction, camera_id: str,
                               style: str | None = None):
            await send_camera(interaction, camera_id.strip(), style or "accurate")

        @tree.command(name="status", description="Post a live status message that updates itself every minute")
        @discord.app_commands.describe(action="post (default) a new pinned status message, or remove it")
        @discord.app_commands.choices(action=[discord.app_commands.Choice(name="post", value="post"),
                                              discord.app_commands.Choice(name="remove", value="remove")])
        async def slash_status(interaction: discord.Interaction, action: str | None = None):
            from discord_ui import status_embed
            old = await self._status_message()
            if old is not None:
                try:
                    await old.delete()
                except Exception:
                    pass
            self._status_msg = None
            self.cfg["status_message"] = {}
            if action == "remove":
                save_config(self.cfg)
                await interaction.response.send_message("Status message removed.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            info, t = await self._status_data()
            from panel_ui import StatusPanel
            msg = await interaction.channel.send(embed=status_embed(self, info, t), view=StatusPanel(self))
            self._status_msg = msg
            self.cfg["status_message"] = {"channel_id": str(msg.channel.id), "message_id": str(msg.id)}
            save_config(self.cfg)
            try:
                await msg.pin(reason="RustBot live status")
                note = "Posted and pinned."
            except discord.Forbidden:
                note = "Posted, but I couldn't pin it - give the bot **Manage Messages** (or pin it yourself)."
            except Exception as e:
                note = f"Posted, but pinning failed: {e}"
            await interaction.followup.send(f"{note} It updates every minute.", ephemeral=True)

        import update_ui
        update_ui.register(self, tree)              # /update

        @client.event
        async def on_ready():
            self.discord_channel = client.get_channel(int(dc["channel_id"]))
            if self.discord_channel is None:
                try:
                    self.discord_channel = await client.fetch_channel(int(dc["channel_id"]))
                except discord.NotFound:
                    log.error("Discord channel %s doesn't exist - check channel_id", dc["channel_id"])
                except discord.Forbidden:
                    log.error("Bot can't see channel %s - invite it to that server / give it View Channel",
                              dc["channel_id"])
            log.info("Discord ready as %s (channel: %s, servers: %s)", client.user, self.discord_channel,
                     ", ".join(g.name for g in client.guilds) or "none")
            if self.discord_channel and getattr(self.discord_channel, "guild", None):
                guild = self.discord_channel.guild
                tree.copy_global_to(guild=guild)   # guild sync shows up instantly
                await tree.sync(guild=guild)
                log.info("Slash commands synced to %s", guild.name)
            if not getattr(self, "_panel_added", False):
                from panel_ui import StatusPanel
                client.add_view(StatusPanel(self))   # status buttons keep working after a restart
                client.add_view(update_ui.UpdateView(self))
                self._panel_added = True
                self._update_task = asyncio.create_task(update_ui.update_loop(self))
            if not getattr(self, "_status_task", None):
                self._status_task = asyncio.create_task(self.status_loop())

        @client.event
        async def on_message(message):
            if message.author.bot or message.channel.id != int(dc["channel_id"]):
                return
            content = message.content.strip()
            if content.lower() == f"{prefix}map":
                if not (self.client and self.client.connected.is_set()):
                    await message.channel.send("Not connected.")
                    return
                m = await self.client.get_map()
                await message.channel.send(file=discord.File(io.BytesIO(m.jpgImage), "map.jpg"))
                return
            if content.startswith(prefix):
                reply = await self.run_command(content[len(prefix):], source="discord")
                if reply:
                    await message.channel.send("\n".join(reply))
                return
            await self.say(f"{message.author.display_name}: {content}")

        asyncio.create_task(client.start(dc["token"]))

    # ------------------------------------------------------------------ main
    async def run(self) -> None:
        creds = self.cfg.get("fcm_credentials")
        listener = None
        if creds:
            listener = fcm.RustPlusPushListener(creds, self.on_push, self.cfg.get("fcm_persistent_ids", []))
            await listener.start()
            log.info("Listening for Rust+ pairing notifications")
        else:
            log.warning("No FCM credentials - run setup_pairing.py to enable in-game pairing")
        await self.start_discord()
        self._down_task = asyncio.create_task(self.down_alert_loop())
        try:
            await self.connection_loop()
        finally:
            if listener:
                await listener.stop()


if __name__ == "__main__":
    import os
    pid_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.pid")
    with open(pid_file, "w") as f:   # lets "Stop Bot" find exactly this process
        f.write(str(os.getpid()))
    try:
        asyncio.run(Bot().run())
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if open(pid_file).read().strip() == str(os.getpid()):
                os.remove(pid_file)
        except OSError:
            pass
