"""Discord settings panel for raid alarm pings (/alarm)."""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from config import save_config

if TYPE_CHECKING:
    from bot import Bot

COLOR = 0xCE422B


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

        self.toggle.label = "Turn off" if ap.get("enabled", True) else "Turn on"
        self.toggle.style = discord.ButtonStyle.secondary if ap.get("enabled", True) else discord.ButtonStyle.success

    async def _refresh(self, interaction: discord.Interaction) -> None:
        save_config(self.bot.cfg)
        await interaction.response.edit_message(embed=alarm_embed(self.bot), view=AlarmPanel(self.bot))

    async def on_users(self, interaction: discord.Interaction) -> None:
        self.bot.cfg["alarm_ping"]["users"] = [str(u.id) for u in self.users.values if not u.bot]
        await self._refresh(interaction)

    async def on_alarms(self, interaction: discord.Interaction) -> None:
        vals = self.alarm_select.values
        self.bot.cfg["alarm_ping"]["alarms"] = "all" if "all" in vals else list(vals)
        await self._refresh(interaction)

    @discord.ui.button(label="Send test ping", style=discord.ButtonStyle.primary, emoji="🧪", row=2)
    async def test(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.bot.cfg["alarm_ping"].get("users"):
            await interaction.response.send_message("Pick at least one member first.", ephemeral=True)
            return
        ok = await self.bot.alarm_ping(None, "TEST", test=True)
        await interaction.response.send_message(
            "Test ping sent." if ok else "Couldn't send - check the bot can post in the channel.", ephemeral=True)

    @discord.ui.button(label="Turn off", style=discord.ButtonStyle.secondary, row=2)
    async def toggle(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        ap = self.bot.cfg["alarm_ping"]
        ap["enabled"] = not ap.get("enabled", True)
        await self._refresh(interaction)

    @discord.ui.button(label="Cooldown", style=discord.ButtonStyle.secondary, emoji="⏱️", row=2)
    async def cooldown(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        # cycle 30s -> 1m -> 2m -> 5m
        steps = [30, 60, 120, 300]
        ap = self.bot.cfg["alarm_ping"]
        cur = ap.get("cooldown", 60)
        ap["cooldown"] = steps[(steps.index(cur) + 1) % len(steps)] if cur in steps else 60
        await self._refresh(interaction)
