"""Button control panel attached to the pinned /status message.

The six buttons are a persistent view (they keep working after the bot restarts). Each opens a menu
that only the person who pressed it can see.
"""
from __future__ import annotations

import io
import time
from typing import TYPE_CHECKING

import discord

import helpers as H
from config import save_config
from rustplus_client import RustPlusError
from rustplus_proto import rustplus_pb2 as pb

if TYPE_CHECKING:
    from bot import Bot

BLURPLE = 0x5865F2
NOT_CONNECTED = "🔴 Not connected to the server right now."


def _connected(bot: "Bot") -> bool:
    return bool(bot.client and bot.client.connected.is_set())


def _ents(bot: "Bot", kind: str) -> list[tuple[int, str]]:
    return [(int(eid), e["name"]) for eid, e in (bot.server or {}).get("entities", {}).items() if e["type"] == kind]


def _state(bot: "Bot", eid: int) -> bool | None:
    st = bot.entity_state.get(eid)
    return None if st is None else bool(st.value)


# ====================================================================== main panel (persistent)
class StatusPanel(discord.ui.View):
    def __init__(self, bot: "Bot"):
        super().__init__(timeout=None)
        self.bot = bot

    async def _open(self, i: discord.Interaction, embed: discord.Embed, view: discord.ui.View) -> None:
        await i.response.send_message(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="Switches", emoji="🔌", style=discord.ButtonStyle.secondary, custom_id="kb:switches", row=0)
    async def switches(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._open(i, switches_embed(self.bot), SwitchMenu(self.bot))

    @discord.ui.button(label="Cameras", emoji="📷", style=discord.ButtonStyle.secondary, custom_id="kb:cameras", row=0)
    async def cameras(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._open(i, cameras_embed(self.bot), CameraMenu(self.bot))

    @discord.ui.button(label="Alarms", emoji="🚨", style=discord.ButtonStyle.secondary, custom_id="kb:alarms", row=0)
    async def alarms(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        from discord_ui import AlarmPanel, alarm_embed
        await self._open(i, alarm_embed(self.bot), AlarmPanel(self.bot))

    @discord.ui.button(label="Timers", emoji="⏰", style=discord.ButtonStyle.secondary, custom_id="kb:timers", row=0)
    async def timers(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._open(i, timers_embed(self.bot), TimerMenu(self.bot))

    @discord.ui.button(label="Team", emoji="👥", style=discord.ButtonStyle.secondary, custom_id="kb:team", row=1)
    async def team(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._open(i, team_embed(self.bot), TeamMenu(self.bot))

    @discord.ui.button(label="Settings", emoji="⚙️", style=discord.ButtonStyle.secondary, custom_id="kb:settings", row=1)
    async def settings(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._open(i, settings_embed(self.bot), SettingsMenu(self.bot))


# ====================================================================== switches
def switches_embed(bot: "Bot", note: str = "") -> discord.Embed:
    sw = _ents(bot, "switch")
    e = discord.Embed(title="🔌 Switches", color=BLURPLE)
    if not sw:
        e.description = "No smart switches paired yet. In game: hold E on a Smart Switch → Pair."
    else:
        e.description = "\n".join(
            f"{ {True: '🟢', False: '🔴', None: '⚪'}[_state(bot, eid)] } {name}" for eid, name in sw)
        e.description += "\n\nTap a switch to flip it."
    if not _connected(bot):
        e.add_field(name="\u200b", value=NOT_CONNECTED, inline=False)
    if note:
        e.set_footer(text=note[:2000])
    return e


class SwitchMenu(discord.ui.View):
    def __init__(self, bot: "Bot"):
        super().__init__(timeout=600)
        self.bot = bot
        sw = _ents(bot, "switch")[:20]
        for n, (eid, name) in enumerate(sw):
            on = _state(bot, eid)
            b = discord.ui.Button(
                label=f"{name[:60]}: {'ON' if on else 'OFF' if on is False else '?'}", row=n // 5,
                style=discord.ButtonStyle.success if on else
                discord.ButtonStyle.danger if on is False else discord.ButtonStyle.secondary)
            b.callback = self._cb([eid], None)
            self.add_item(b)
        if sw:
            for label, value, style in (("All on", True, discord.ButtonStyle.success),
                                        ("All off", False, discord.ButtonStyle.danger)):
                b = discord.ui.Button(label=label, style=style, row=4)
                b.callback = self._cb([eid for eid, _ in sw], value)
                self.add_item(b)
        b = discord.ui.Button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, row=4)
        b.callback = self.refresh
        self.add_item(b)

    def _cb(self, eids: list[int], value: bool | None):
        async def cb(i: discord.Interaction) -> None:
            await self.flip(i, eids, value)
        return cb

    async def flip(self, i: discord.Interaction, eids: list[int], value: bool | None) -> None:
        await i.response.defer()
        bot = self.bot
        names = dict(_ents(bot, "switch"))
        if not _connected(bot):
            note = "Not connected - nothing changed."
        else:
            done, errors = [], []
            for eid in eids:
                new = (not _state(bot, eid)) if value is None else value
                try:
                    await bot.client.set_entity_value(eid, new)
                    bot.entity_state[eid] = pb.AppEntityPayload(value=new)
                    done.append(f"{names.get(eid, eid)} {'ON' if new else 'OFF'}")
                except RustPlusError as e:
                    errors.append(f"{names.get(eid, eid)}: {e}")
            note = ("Turned " + ", ".join(done) if done else "") + ("  ⚠️ " + "; ".join(errors) if errors else "")
        await i.edit_original_response(embed=switches_embed(bot, note.strip()), view=SwitchMenu(bot))

    async def refresh(self, i: discord.Interaction) -> None:
        await i.response.defer()
        bot = self.bot
        note = "Refreshed."
        if _connected(bot):
            for eid, name in _ents(bot, "switch"):
                try:
                    bot.entity_state[eid] = (await bot.client.get_entity_info(eid)).payload
                except RustPlusError as e:
                    note = f"⚠️ {name}: {e}"
        await i.edit_original_response(embed=switches_embed(bot, note), view=SwitchMenu(bot))


# ====================================================================== cameras
def cameras_embed(bot: "Bot", choice: str | None = None) -> discord.Embed:
    cams = (bot.server or {}).get("cameras", [])
    e = discord.Embed(title="📷 Cameras", color=BLURPLE)
    if cams:
        e.description = (f"Selected: **{choice or cams[0]}**\n\n📸 **Snapshot** posts the camera view in the channel. "
                         "🤖 **AI style** repaints it to look like Rust.")
    else:
        e.description = "No cameras yet. Tap ➕ **Add camera** and type its ID (set in game: hold E on the camera)."
    e.set_footer(text="Cameras only work while you're offline (Rust+ rule).")
    return e


class CameraMenu(discord.ui.View):
    def __init__(self, bot: "Bot", choice: str | None = None):
        super().__init__(timeout=600)
        self.bot = bot
        cams = list((bot.server or {}).get("cameras", []))[-25:]
        self.choice = choice if choice in cams else (cams[0] if cams else None)
        if cams:
            sel = discord.ui.Select(placeholder="Pick a camera", row=0, options=[
                discord.SelectOption(label=c[:100], value=c, emoji="📷", default=c == self.choice) for c in cams])

            async def on_pick(i: discord.Interaction) -> None:
                self.choice = sel.values[0]
                await i.response.edit_message(embed=cameras_embed(bot, self.choice), view=CameraMenu(bot, self.choice))
            sel.callback = on_pick
            self.add_item(sel)

    async def _snap(self, i: discord.Interaction, style: str) -> None:
        if not self.choice:
            await i.response.send_message("Add a camera first.", ephemeral=True)
            return
        if not getattr(self.bot, "send_camera", None):
            await i.response.send_message("Discord isn't ready yet - try again in a moment.", ephemeral=True)
            return
        await self.bot.send_camera(i, self.choice, style)

    @discord.ui.button(label="Snapshot", emoji="📸", style=discord.ButtonStyle.primary, row=1)
    async def snapshot(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._snap(i, "accurate")

    @discord.ui.button(label="AI style", emoji="🤖", style=discord.ButtonStyle.secondary, row=1)
    async def ai(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._snap(i, "ai")

    @discord.ui.button(label="Add camera", emoji="➕", style=discord.ButtonStyle.secondary, row=1)
    async def add(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await i.response.send_modal(NewCameraModal(self.bot))


class NewCameraModal(discord.ui.Modal, title="Add a camera"):
    camera_id = discord.ui.TextInput(label="Camera ID (as set in game, case-sensitive)", max_length=32,
                                     placeholder="FRONTDOOR")

    def __init__(self, bot: "Bot"):
        super().__init__()
        self.bot = bot

    async def on_submit(self, i: discord.Interaction) -> None:
        cid = str(self.camera_id.value).strip()
        if cid and self.bot.server is not None:
            known = self.bot.server.setdefault("cameras", [])
            if cid not in known:
                known.append(cid)
                save_config(self.bot.cfg)
        await i.response.edit_message(embed=cameras_embed(self.bot, cid), view=CameraMenu(self.bot, cid))


# ====================================================================== timers
def timers_embed(bot: "Bot", note: str = "") -> discord.Embed:
    e = discord.Embed(title="⏰ Timers", color=BLURPLE)
    if bot.timers:
        e.description = "\n".join(
            f"**#{tid}** {t['label']} · {H.fmt_duration(max(0, t['end'] - time.time()))} left "
            f"(<t:{int(t['end'])}:t>)" for tid, t in sorted(bot.timers.items()))
    else:
        e.description = "No timers running. Start one below."
    e.set_footer(text=(note + "\n" if note else "") + "Timers started here announce in this channel, "
                                                       "with a 1-minute warning.")
    return e


class TimerMenu(discord.ui.View):
    def __init__(self, bot: "Bot"):
        super().__init__(timeout=600)
        self.bot = bot
        for n, (tid, t) in enumerate(sorted(bot.timers.items())[:10]):
            b = discord.ui.Button(label=f"Stop #{tid} {t['label']}"[:80], style=discord.ButtonStyle.danger,
                                  row=n // 5)
            b.callback = self._stop(tid)
            self.add_item(b)
        for label, secs in (("5m", 300), ("15m", 900), ("1h", 3600)):
            b = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=2)
            b.callback = self._start(secs)
            self.add_item(b)
        b = discord.ui.Button(label="Custom…", style=discord.ButtonStyle.primary, row=2)
        b.callback = self.custom
        self.add_item(b)
        b = discord.ui.Button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, row=3)
        b.callback = self.refresh
        self.add_item(b)

    def _stop(self, tid: int):
        async def cb(i: discord.Interaction) -> None:
            t = self.bot.timers.pop(tid, None)
            if t:
                t["task"].cancel()
            note = f"Stopped #{tid} {t['label']}." if t else f"Timer #{tid} already finished."
            await i.response.edit_message(embed=timers_embed(self.bot, note), view=TimerMenu(self.bot))
        return cb

    def _start(self, secs: int):
        async def cb(i: discord.Interaction) -> None:
            tid = self.bot.start_timer(secs, "timer", "discord")
            await i.response.edit_message(embed=timers_embed(self.bot, f"Started #{tid} for {H.fmt_duration(secs)}."),
                                          view=TimerMenu(self.bot))
        return cb

    async def custom(self, i: discord.Interaction) -> None:
        await i.response.send_modal(TimerModal(self.bot))

    async def refresh(self, i: discord.Interaction) -> None:
        await i.response.edit_message(embed=timers_embed(self.bot), view=TimerMenu(self.bot))


class TimerModal(discord.ui.Modal, title="New timer"):
    length = discord.ui.TextInput(label="How long? (15m, 1h30m, 90s, 2:30)", max_length=12, placeholder="15m")
    label = discord.ui.TextInput(label="Label (optional)", max_length=60, required=False, placeholder="locked crate")

    def __init__(self, bot: "Bot"):
        super().__init__()
        self.bot = bot

    async def on_submit(self, i: discord.Interaction) -> None:
        secs = H.parse_duration(str(self.length.value).strip())
        if not secs or secs > 24 * 3600:
            note = f"Can't use '{self.length.value}'. Try 15m, 1h30m, 90s or 2:30 (max 24h)."
        else:
            name = str(self.label.value).strip() or "timer"
            tid = self.bot.start_timer(secs, name, "discord")
            note = f"Started #{tid} '{name}' for {H.fmt_duration(secs)}."
        await i.response.edit_message(embed=timers_embed(self.bot, note), view=TimerMenu(self.bot))


# ====================================================================== team
def team_embed(bot: "Bot") -> discord.Embed:
    e = discord.Embed(title="👥 Team", color=BLURPLE)
    team = sorted((bot.team or {}).values(), key=lambda m: (not m.isOnline, m.name.lower()))
    if not team:
        e.description = "No team info yet." if _connected(bot) else NOT_CONNECTED
        return e
    now = time.time()
    rows = []
    for m in team:
        lead = " 👑" if m.steamId == bot.leader_id else ""
        if not m.isOnline:
            rows.append(f"⚫ **{m.name or '(no name)'}**{lead} · offline")
            continue
        moved = bot.last_moved.get(m.steamId)
        idle = now - moved[2] if moved else 0
        state = "💀 dead" if not m.isAlive else (f"💤 AFK {H.fmt_duration(idle)}" if idle > 300 else "🟢 online")
        rows.append(f"{state.split()[0]} **{m.name or '(no name)'}**{lead} · {' '.join(state.split()[1:])} · "
                    f"{bot.where(m.x, m.y)}")
    e.description = "\n".join(rows)[:4000]
    if not _connected(bot):
        e.add_field(name="\u200b", value=NOT_CONNECTED + " (showing last known)", inline=False)
    return e


class TeamMenu(discord.ui.View):
    def __init__(self, bot: "Bot"):
        super().__init__(timeout=600)
        self.bot = bot

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def refresh(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await i.response.defer()
        if _connected(self.bot):
            try:
                await self.bot.update_team(await self.bot.client.get_team_info())
            except RustPlusError:
                pass
        await i.edit_original_response(embed=team_embed(self.bot), view=self)

    @discord.ui.button(label="Show map", emoji="🗺️", style=discord.ButtonStyle.secondary)
    async def show_map(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        if not _connected(self.bot):
            await i.response.send_message(NOT_CONNECTED, ephemeral=True)
            return
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            m = await self.bot.client.get_map()
        except RustPlusError as e:
            await i.followup.send(f"Couldn't get the map: `{e}`", ephemeral=True)
            return
        await i.followup.send(file=discord.File(io.BytesIO(m.jpgImage), "map.jpg"), ephemeral=True)


# ====================================================================== settings
SETTINGS = [  # (label, path in cfg)
    ("Post events to Discord", ("discord", "post_events")),
    ("Relay team chat", ("discord", "relay_team_chat")),
    ("Login alerts", ("notify", "team_online")),
    ("Death alerts", ("notify", "team_death")),
    ("Alarm alerts", ("notify", "alarms")),
    ("Night warning", ("notify", "night_warning")),
    ("Night warning in Discord", ("notify", "night_warning_discord")),
    ("Bot down DMs", ("down_alerts", "enabled")),
    ("Update checks", ("update", "check")),
]
OFF_BY_DEFAULT = {("notify", "night_warning_discord")}


def _get(bot: "Bot", path) -> bool:
    return bool(bot.cfg[path[0]].get(path[1], path[0] == "notify" and path not in OFF_BY_DEFAULT))


def settings_embed(bot: "Bot", note: str = "") -> discord.Embed:
    e = discord.Embed(title="⚙️ Settings", color=BLURPLE)
    e.description = "\n".join(f"{'✅' if _get(bot, p) else '⬜'} {label}" for label, p in SETTINGS)
    e.add_field(name="What these do", inline=False, value=(
        "**Post events** - logins, deaths, switch changes and connection notes go to Discord too\n"
        "**Relay team chat** - copies in-game team chat here\n"
        "**Login / Death / Alarm alerts** - announce those in team chat (and Discord if Post events is on)\n"
        "**Night warning** - team chat message about a minute before night and before day\n"
        "**Night warning in Discord** - post that warning in this channel too\n"
        "**Bot down DMs** - DM you if the bot loses the server for a few minutes, or crashes\n"
        "**Update checks** - ask here when there's a new RustBot version on GitHub"))
    srv = bot.server
    e.add_field(name="Active server", value=(srv or {}).get("name", "none") if srv else "none", inline=False)
    if note:
        e.set_footer(text=note)
    return e


class SettingsMenu(discord.ui.View):
    def __init__(self, bot: "Bot"):
        super().__init__(timeout=600)
        self.bot = bot
        for n, (label, path) in enumerate(SETTINGS):
            on = _get(bot, path)
            b = discord.ui.Button(label=f"{label}: {'ON' if on else 'OFF'}", row=n // 3,
                                  style=discord.ButtonStyle.success if on else discord.ButtonStyle.secondary)
            b.callback = self._toggle(path)
            self.add_item(b)
        servers = list(bot.cfg["servers"].items())[:25]
        if servers:
            sel = discord.ui.Select(placeholder="Switch server", row=3, options=[
                discord.SelectOption(label=(s.get("name") or k)[:100], value=k,
                                     default=k == bot.cfg.get("active_server")) for k, s in servers])

            async def on_server(i: discord.Interaction) -> None:
                key = sel.values[0]
                note = "Already on that server."
                if key != bot.cfg.get("active_server"):
                    bot.cfg["active_server"] = key
                    save_config(bot.cfg)
                    bot.reconnect.set()
                    note = f"Switching to {bot.cfg['servers'][key].get('name', key)}…"
                await i.response.edit_message(embed=settings_embed(bot, note), view=SettingsMenu(bot))
            sel.callback = on_server
            self.add_item(sel)

    def _toggle(self, path):
        async def cb(i: discord.Interaction) -> None:
            self.bot.cfg[path[0]][path[1]] = not _get(self.bot, path)
            save_config(self.bot.cfg)
            await i.response.edit_message(embed=settings_embed(self.bot), view=SettingsMenu(self.bot))
        return cb
