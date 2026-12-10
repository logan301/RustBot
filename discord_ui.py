"""Discord settings panel for raid alarm pings (/alarm)."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from config import save_config

if TYPE_CHECKING:
    from bot import Bot

COLOR = 0xCE422B
MAX_ALARM_CAMERAS = 3     # keep camera use on alarm minimal (Facepunch: no extensive camera automation)


def _alarms(bot: "Bot") -> dict[str, str]:
    """Paired alarms on the active server: id -> name."""
    ents = (bot.server or {}).get("entities", {})
    return {eid: e["name"] for eid, e in ents.items() if e["type"] == "alarm"}


def alarm_embed(bot: "Bot") -> discord.Embed:
    ap = bot.cfg["alarm_ping"]
    alarms = _alarms(bot)
    users = ap.get("users", [])
    chosen = ap.get("alarms", "all")

    e = discord.Embed(title="🚨 Raid Alarm Pings", color=COLOR if ap.get("enabled", True) else 0x555555,
                      description="When a paired Smart Alarm goes off, the bot posts in "
                                  f"{bot.discord_channel.mention if bot.discord_channel else 'the bot channel'} "
                                  "and pings only the members below.")
    e.add_field(name="Status", value="✅ On" if ap.get("enabled", True) else "⏸️ Off", inline=True)
    e.add_field(name="Cooldown", value=f"{ap.get('cooldown', 60)}s per alarm", inline=True)
    e.add_field(name=f"Members to ping ({len(users)})",
                value=" ".join(f"<@{u}>" for u in users) or "*Nobody yet - pick members below*", inline=False)
    if not alarms:
        alarm_text = "*No alarms paired yet. In game: hold E on a Smart Alarm → Pair.*"
    elif chosen == "all":
        alarm_text = "All alarms: " + ", ".join(alarms.values())
    else:
        alarm_text = ", ".join(alarms.get(a, f"(removed #{a})") for a in chosen) or "*None*"
    e.add_field(name="Alarms that ping", value=alarm_text, inline=False)
    cams = ap.get("cameras", [])
    e.add_field(name=f"📷 Cameras to snapshot on alarm ({len(cams)}/{MAX_ALARM_CAMERAS})",
                value=", ".join(f"`{c}`" for c in cams) or "*None - pick up to 3 below, or add one by ID*",
                inline=False)
    if cams:
        e.add_field(name="\u200b", value="-# Snapshots only work while you're offline (Rust+ rule).", inline=False)
    e.set_footer(text="Changes save instantly")
    return e


class AlarmPanel(discord.ui.View):
    def __init__(self, bot: "Bot"):
        super().__init__(timeout=900)
        self.bot = bot
        ap = bot.cfg["alarm_ping"]

        # Members to ping
        self.users = discord.ui.UserSelect(
            placeholder="Pick members to ping (up to 25)", min_values=0, max_values=25, row=0,
            default_values=[discord.Object(id=int(u)) for u in ap.get("users", [])][:25])
        self.users.callback = self.on_users
        self.add_item(self.users)

        # Which alarms ping
        alarms = _alarms(bot)
        chosen = ap.get("alarms", "all")
        options = [discord.SelectOption(label="All alarms", value="all", emoji="📢",
                                        default=chosen == "all")]
        options += [discord.SelectOption(label=name[:100], value=eid, description=f"id {eid}",
                                         default=chosen != "all" and eid in chosen)
                    for eid, name in list(alarms.items())[:24]]
        self.alarm_select = discord.ui.Select(
            placeholder="Which alarms should ping?" if alarms else "No alarms paired yet",
            min_values=1, max_values=len(options), options=options, row=1, disabled=not alarms)
        self.alarm_select.callback = self.on_alarms
        self.add_item(self.alarm_select)

        # Cameras to snapshot when an alarm goes off
        known = list(dict.fromkeys(list((bot.server or {}).get("cameras", [])) + list(ap.get("cameras", []))))[:25]
        picked = set(ap.get("cameras", []))
        cam_opts = [discord.SelectOption(label=c[:100], value=c, emoji="📷", default=c in picked) for c in known]
        self.cam_select = discord.ui.Select(
            placeholder="Cameras to snapshot on alarm (max 3)" if known else "No cameras yet - use ➕ Add camera",
            min_values=0, max_values=max(1, min(MAX_ALARM_CAMERAS, len(cam_opts))),
            options=cam_opts or [discord.SelectOption(label="none", value="none")], row=2, disabled=not known)
        self.cam_select.callback = self.on_cameras
        self.add_item(self.cam_select)

        self.toggle.label = "Turn off" if ap.get("enabled", True) else "Turn on"
        self.toggle.style = discord.ButtonStyle.secondary if ap.get("enabled", True) else discord.ButtonStyle.success

    async def _refresh(self, interaction: discord.Interaction) -> None:
        save_config(self.bot.cfg)
        await interaction.response.edit_message(embed=alarm_embed(self.bot), view=AlarmPanel(self.bot))

    async def on_users(self, interaction: discord.Interaction) -> None:
        self.bot.cfg["alarm_ping"]["users"] = [str(u.id) for u in self.users.values if not u.bot]
        await self._refresh(interaction)

    async def on_cameras(self, interaction: discord.Interaction) -> None:
        self.bot.cfg["alarm_ping"]["cameras"] = [v for v in self.cam_select.values if v != "none"][:MAX_ALARM_CAMERAS]
        await self._refresh(interaction)

    async def on_alarms(self, interaction: discord.Interaction) -> None:
        vals = self.alarm_select.values
        self.bot.cfg["alarm_ping"]["alarms"] = "all" if "all" in vals else list(vals)
        await self._refresh(interaction)

    @discord.ui.button(label="Send test ping", style=discord.ButtonStyle.primary, emoji="🧪", row=3)
    async def test(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.bot.cfg["alarm_ping"].get("users"):
            await interaction.response.send_message("Pick at least one member first.", ephemeral=True)
            return
        ok = await self.bot.alarm_ping(None, "TEST", test=True)
        await interaction.response.send_message(
            "Test ping sent." if ok else "Couldn't send - check the bot can post in the channel.", ephemeral=True)

    @discord.ui.button(label="Turn off", style=discord.ButtonStyle.secondary, row=3)
    async def toggle(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        ap = self.bot.cfg["alarm_ping"]
        ap["enabled"] = not ap.get("enabled", True)
        await self._refresh(interaction)

    @discord.ui.button(label="Cooldown", style=discord.ButtonStyle.secondary, emoji="⏱️", row=3)
    async def cooldown(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        # cycle 30s -> 1m -> 2m -> 5m
        steps = [30, 60, 120, 300]
        ap = self.bot.cfg["alarm_ping"]
        cur = ap.get("cooldown", 60)
        ap["cooldown"] = steps[(steps.index(cur) + 1) % len(steps)] if cur in steps else 60
        await self._refresh(interaction)

    @discord.ui.button(label="Add camera", style=discord.ButtonStyle.secondary, emoji="➕", row=3)
    async def add_camera(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_modal(AddCameraModal(self.bot))


class AddCameraModal(discord.ui.Modal, title="Add a camera"):
    camera_id = discord.ui.TextInput(label="Camera ID (as set in game, case-sensitive)", max_length=32,
                                     placeholder="e.g. FRONTDOOR")

    def __init__(self, bot: "Bot"):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cid = str(self.camera_id.value).strip()
        if cid:
            known = self.bot.server.setdefault("cameras", [])
            if cid not in known:
                known.append(cid)
            chosen = self.bot.cfg["alarm_ping"].setdefault("cameras", [])
            if cid not in chosen and len(chosen) < MAX_ALARM_CAMERAS:
                chosen.append(cid)
        save_config(self.bot.cfg)
        await interaction.response.edit_message(embed=alarm_embed(self.bot), view=AlarmPanel(self.bot))


def status_embed(bot: "Bot", info=None, t=None) -> discord.Embed:
    """Live status panel: server, pop, clock, team, recent events. info/t = fresh AppInfo/AppTime or None."""
    import time as _time
    import helpers as H
    now = int(_time.time())
    connected = bool(bot.client and bot.client.connected.is_set() and info)
    name = info.name if info else (bot.server or {}).get("name", "No server")
    e = discord.Embed(title=f"📊 {name}"[:256], color=0x3BA55D if connected else 0x555555)
    if not connected:
        e.description = "🔴 **Not connected** to the server right now."
    else:
        q = f" (+{info.queuedPlayers} queued)" if info.queuedPlayers else ""
        e.add_field(name="👥 Players", value=f"**{info.players}/{info.maxPlayers}**{q}", inline=True)
        if t is not None:
            day = t.sunrise <= t.time < t.sunset
            secs, measured = bot.time_left(t)
            left = H.fmt_duration(secs) if secs >= 60 else f"{int(secs)}s"
            e.add_field(name="☀️ Day" if day else "🌙 Night",
                        value=f"**{H.fmt_game_time(t.time)}**\n{'night' if day else 'day'} in "
                              f"{'~' if not measured else ''}{left}", inline=True)
        e.add_field(name="🧹 Wiped", value=f"<t:{int(info.wipeTime)}:R>", inline=True)
    team = list((bot.team or {}).values())
    if team:
        team.sort(key=lambda m: (not m.isOnline, m.name.lower()))
        rows = []
        for m in team:
            icon = "💀" if m.isOnline and not m.isAlive else ("🟢" if m.isOnline else "⚫")
            lead = " 👑" if m.steamId == bot.leader_id else ""
            spot = f" · {H.grid(m.x, m.y, bot.map_size)}" if m.isOnline else ""
            rows.append(f"{icon} {m.name or '(no name)'}{lead}{spot}")
        online = sum(m.isOnline for m in team)
        text = "\n".join(rows)
        e.add_field(name=f"Team ({online}/{len(team)} online)",
                    value=text if len(text) <= 1024 else text[:1000] + "\n…", inline=False)
    events = list(bot.events)[:4]
    if events:
        e.add_field(name="Recent", value="\n".join(events)[:1024], inline=False)
    e.add_field(name="\u200b", value=f"-# Updated <t:{now}:R> · updates every minute", inline=False)
    return e
