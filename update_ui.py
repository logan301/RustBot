"""Discord side of updates: 'new version available' message with Install / Skip buttons, and /update."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING

import discord

import updater
from config import save_config

if TYPE_CHECKING:
    from bot import Bot

log = logging.getLogger("update")
GREEN, BLURPLE = 0x3BA55D, 0x5865F2
CHECK_EVERY = 6 * 3600


def update_embed(info: dict, repo: str) -> discord.Embed:
    lines = [f"• {c}" for c in info["changes"][:12]]
    if len(info["changes"]) > 12:
        lines.append(f"…and {len(info['changes']) - 12} more")
    e = discord.Embed(title="⬆️ A RustBot update is available", color=BLURPLE,
                      url=f"https://github.com/{repo}/commits/{info['sha']}",
                      description="**What's new:**\n" + ("\n".join(lines) or "• small fixes"))
    e.set_footer(text=f"{info['behind']} change(s) · version {info['short']} · your settings and logins are kept")
    return e


async def can_install(bot: "Bot", user: discord.abc.User) -> bool:
    """Owner of the Discord app, the down-alert users, or anyone who can manage the Discord server."""
    from down_alerts import recipients_async
    if user.id in await recipients_async(bot.discord, bot.cfg):
        return True
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and (perms.manage_guild or perms.administrator))


class UpdateView(discord.ui.View):
    """Persistent (works after restarts). Always installs the newest version at the time you click."""

    def __init__(self, bot: "Bot"):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Download & install", emoji="⬇️", style=discord.ButtonStyle.success,
                       custom_id="kb:update:install")
    async def install(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        if not await can_install(self.bot, i.user):
            await i.response.send_message("Only the bot's owner or a server admin can install updates.",
                                          ephemeral=True)
            return
        await i.response.defer(thinking=True)
        repo, branch = _repo(self.bot)
        loop = asyncio.get_running_loop()
        try:
            info = await loop.run_in_executor(None, updater.check, repo, branch)
            if not info:
                await i.followup.send("✅ Already up to date.")
                return
            changed = await loop.run_in_executor(None, updater.install, repo, info["sha"])
        except updater.UpdateError as e:
            await i.followup.send(f"❌ Update failed: {e}")
            return
        except Exception as e:
            log.exception("update failed")
            await i.followup.send(f"❌ Update failed: `{e}`")
            return
        try:
            await i.message.edit(view=None)
        except Exception:
            pass
        await i.followup.send(f"✅ Updated to **{info['short']}** ({len(changed)} file(s)). Restarting - back in "
                              "about 20 seconds.")
        log.info("updated to %s, restarting", info["sha"])
        await asyncio.sleep(1)
        os._exit(updater.RESTART_CODE)          # watchdog.py starts it again straight away

    @discord.ui.button(label="Not now", style=discord.ButtonStyle.secondary, custom_id="kb:update:later")
    async def later(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await i.response.send_message("OK - use `/update` whenever you want it.", ephemeral=True)

    @discord.ui.button(label="Skip this version", style=discord.ButtonStyle.secondary, custom_id="kb:update:skip")
    async def skip(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        if not await can_install(self.bot, i.user):
            await i.response.send_message("Only the bot's owner or a server admin can skip updates.", ephemeral=True)
            return
        self.bot.cfg["update"]["skipped"] = self.bot.cfg["update"].get("notified", "")
        save_config(self.bot.cfg)
        await i.response.edit_message(view=None)
        await i.followup.send("Skipped. I'll ask again when there's a newer version than this.", ephemeral=True)


def _repo(bot: "Bot") -> tuple[str, str]:
    u = bot.cfg["update"]
    return u.get("repo") or "logan301/RustBot", u.get("branch") or "main"


async def check_and_post(bot: "Bot", force: bool = False) -> dict | None:
    """Check GitHub; post the update message once per new version (or always when force=True)."""
    repo, branch = _repo(bot)
    info = await asyncio.get_running_loop().run_in_executor(None, updater.check, repo, branch)
    u = bot.cfg["update"]
    if not info or not bot.discord_channel:
        return info
    if not force and info["sha"] in (u.get("notified"), u.get("skipped")):
        return info
    u["notified"] = info["sha"]
    save_config(bot.cfg)
    if not force:
        await bot.discord_channel.send(embed=update_embed(info, repo), view=UpdateView(bot))
    return info


async def update_loop(bot: "Bot") -> None:
    await asyncio.sleep(120)
    while True:
        if bot.cfg["update"].get("check", True):
            try:
                await check_and_post(bot)
            except Exception as e:
                log.warning("update check failed: %s", e)
        await asyncio.sleep(CHECK_EVERY)


def register(bot: "Bot", tree: discord.app_commands.CommandTree) -> None:
    @tree.command(name="update", description="Check GitHub for a newer RustBot and offer to install it")
    async def slash_update(interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            info = await check_and_post(bot, force=True)
        except Exception as e:
            await interaction.followup.send(f"Couldn't check for updates: `{e}`", ephemeral=True)
            return
        if not info:
            await interaction.followup.send(f"✅ RustBot is up to date ({(updater.local_sha() or '?')[:7]}).",
                                            ephemeral=True)
            return
        await interaction.followup.send(embed=update_embed(info, _repo(bot)[0]), view=UpdateView(bot),
                                        ephemeral=True)
