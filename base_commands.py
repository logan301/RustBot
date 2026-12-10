"""Discord /base commands for the base builder.

/base design <what you want>    3 brand-new bases designed for you, inspired by the database
/base import <youtube link>     read a base video with Gemini, answer its questions, add it to the database
/base list                      what's in the database
/base view <base>               one base: picture, stats, 3D viewer file and build steps
/base verify <base>             mark an imported base as checked by a person
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import re
import tempfile
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from basebuilder import rustdata as R
from basebuilder.analyze import analyze
from basebuilder.model import Base, build_steps, costs
from basebuilder.preview import render
from basebuilder.generator import design
from basebuilder.recommend import DB
from basebuilder.viewer import write as write_viewer

if TYPE_CHECKING:
    from bot import Bot

log = logging.getLogger("base")
COLOR = 0xCE422B
TMP = os.path.join(tempfile.gettempdir(), "rustbot_bases")
_import_lock = asyncio.Lock()


# ====================================================================== helpers
def _res(d: dict, keys=("stones", "metal_fragments", "hqm", "wood")) -> str:
    return " · ".join(f"{d[k]:,} {R.RESOURCE_NAMES.get(k, k)}" for k in keys if d.get(k)) or "-"


def _db_files() -> list[str]:
    return sorted(glob.glob(os.path.join(DB, "*.json")))


def _stats_fields(e: discord.Embed, base: Base) -> None:
    c, a = costs(base), analyze(base)
    e.add_field(name="💰 Cost", value=_res(c["total"]), inline=False)
    e.add_field(name="🕒 Upkeep / day", value=_res(c["upkeep_day"]), inline=True)
    if a["raid_rockets"] is not None:
        e.add_field(name="🛡️ Defence", value=f"{a['doors_to_tc'] if a['doors_to_tc'] is not None else '?'} doors to TC\n"
                                            f"~{a['raid_rockets']} rockets / {a['raid_c4']} C4 from outside",
                    inline=True)
    e.add_field(name="👥 Size", value=f"{a['group']} · {a['storeys']} floor(s)", inline=True)


async def _picture(base_path: str, name: str) -> discord.File | None:
    """PNG preview of a base file (None if no browser is available)."""
    os.makedirs(TMP, exist_ok=True)
    html = write_viewer(base_path, os.path.join(TMP, name + ".html"))
    png = await render(html, os.path.join(TMP, name + ".png"), "?clean=1", "1000,700")
    return discord.File(png, name + ".png") if png else None


def _viewer_file(base_path: str) -> discord.File:
    os.makedirs(TMP, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", os.path.basename(base_path).lower())[:40]
    html = write_viewer(base_path, os.path.join(TMP, slug + "_viewer.html"))
    return discord.File(html, "base_3d_viewer.html")


def steps_embed(base: Base) -> discord.Embed:
    steps = build_steps(base)
    lines = [f"**{n}.** {s['text']}" for n, s in enumerate(steps, 1)]
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    e = discord.Embed(title=f"📋 How to build: {base.name}"[:256], description=text, color=COLOR)
    e.set_footer(text="Place everything in twig first, then upgrade. The 3D viewer's build mode shows each step.")
    return e


class BaseButtons(discord.ui.View):
    """3D viewer + build steps buttons for one or more base files."""

    def __init__(self, paths: list[str], labels: list[str] | None = None):
        super().__init__(timeout=3600)
        for n, path in enumerate(paths[:5]):
            tag = f" {labels[n]}" if labels else ""
            b3 = discord.ui.Button(label=f"3D view{tag}", emoji="🧊", style=discord.ButtonStyle.primary, row=n)
            bs = discord.ui.Button(label=f"Build steps{tag}", emoji="📋", style=discord.ButtonStyle.secondary, row=n)
            b3.callback, bs.callback = self._viewer(path), self._steps(path)
            self.add_item(b3)
            self.add_item(bs)

    @staticmethod
    def _viewer(path: str):
        async def cb(i: discord.Interaction) -> None:
            await i.response.send_message(
                "Open this file in your browser (on a phone: download it, then open). Drag to rotate, "
                "tap **Start build mode** to go step by step.", file=_viewer_file(path), ephemeral=True)
        return cb

    @staticmethod
    def _steps(path: str):
        async def cb(i: discord.Interaction) -> None:
            await i.response.send_message(embed=steps_embed(Base.load(path)), ephemeral=True)
        return cb


# ====================================================================== import flow
class ImportView(discord.ui.View):
    """Answer the AI's questions, then add the base to the database."""

    def __init__(self, bot: "Bot", owner: int, res: dict, url: str, creator: str, draft_path: str):
        super().__init__(timeout=3600)
        self.bot, self.owner, self.res, self.url, self.creator, self.draft = bot, owner, res, url, creator, draft_path
        self.answers: dict[int, str] = {}
        for n, q in enumerate(res["questions"][:3]):
            opts = [str(o)[:100] for o in (q.get("options") or [])][:24] + ["can't tell"]
            sel = discord.ui.Select(placeholder=f"Q{n + 1}: {q.get('question', '')}"[:150], row=n,
                                    options=[discord.SelectOption(label=o.replace("_", " "), value=o) for o in opts])
            sel.callback = self._answer(n, sel)
            self.add_item(sel)

    def _answer(self, n: int, sel: discord.ui.Select):
        async def cb(i: discord.Interaction) -> None:
            self.answers[n] = sel.values[0]
            await i.response.send_message(f"Q{n + 1}: **{sel.values[0].replace('_', ' ')}** - noted. Tap "
                                          "**Add to database** when you're done.", ephemeral=True)
        return cb

    async def interaction_check(self, i: discord.Interaction) -> bool:
        if i.user.id != self.owner and isinstance(i.data, dict) and i.data.get("component_type") == 3:
            await i.response.send_message("Only the person who imported this can answer its questions.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Add to database", emoji="✅", style=discord.ButtonStyle.success, row=3)
    async def add(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        if i.user.id != self.owner:
            await i.response.send_message("Only the person who imported this can add it.", ephemeral=True)
            return
        await i.response.defer(thinking=True)
        res = self.res
        if self.answers:
            from basebuilder.video import VideoError, apply_answers
            qs = res["questions"]
            answers = [{"question": qs[n].get("question"), "about": qs[n].get("about"), "answer": a,
                        "confident": a != "can't tell", "why": "answered by the player"}
                       for n, a in self.answers.items()]
            try:
                res = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: apply_answers(res["layout"], answers, self.creator, self.url, log=log.info))
            except VideoError as e:
                await i.followup.send(f"Couldn't apply your answers ({e}). Adding it as it was.")
                res = self.res
        base = res["base"]
        base.name = self.res["base"].name if base.name in ("", "Imported base") else base.name
        slug = re.sub(r"[^a-z0-9]+", "_", f"{self.creator}_{base.name}".lower()).strip("_")[:60] or "imported"
        path = os.path.join(DB, slug + ".json")
        base.save(path)
        e = discord.Embed(title=f"✅ Added: {base.name}"[:256], color=0x3BA55D,
                          description="It's in the database as **unverified** - `/base design` will learn from it, "
                                      "with a note to compare against the video. Once you've checked it, use "
                                      "`/base verify`.")
        _stats_fields(e, base)
        await i.followup.send(embed=e, view=BaseButtons([path]))
        self.stop()

    @discord.ui.button(label="3D view", emoji="🧊", style=discord.ButtonStyle.primary, row=3)
    async def view3d(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await i.response.send_message("Open this file in your browser to check the base against the video.",
                                      file=_viewer_file(self.draft), ephemeral=True)

    @discord.ui.button(label="Discard", emoji="🗑️", style=discord.ButtonStyle.secondary, row=3)
    async def discard(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        if i.user.id != self.owner:
            await i.response.send_message("Only the person who imported this can discard it.", ephemeral=True)
            return
        await i.response.send_message("Discarded - nothing was added.", ephemeral=True)
        self.stop()


# ====================================================================== commands
def register(bot: "Bot", tree: app_commands.CommandTree) -> None:
    group = app_commands.Group(name="base", description="(Experimental) Base builder: design new bases, import and view designs")

    @group.command(name="design", description="Design a brand-new base for you, inspired by the base database")
    @app_commands.describe(wants="e.g. 'me and a friend, cheap, want a shooting floor' or '4 of us, tanky, honeycomb'")
    async def design_cmd(interaction: discord.Interaction, wants: str):
        await interaction.response.defer(thinking=True)
        res = await asyncio.get_running_loop().run_in_executor(None, design, wants)
        opts = res["options"]
        if not opts:
            await interaction.followup.send("I couldn't design a base for that - try fewer must-haves.")
            return
        embeds, files, paths = [], [], []
        pics = await asyncio.gather(*[_picture(o["file"], f"design{n}") for n, o in enumerate(opts, 1)])
        for n, (o, pic) in enumerate(zip(opts, pics), 1):
            e = discord.Embed(title=f"{n}. {o['title']}"[:256], color=COLOR, description=o["changes"][0][:4000])
            _stats_fields(e, o["base"])
            if o["inspired"]:
                e.add_field(name="✨ Inspired by", value="\n".join(o["inspired"])[:1024], inline=False)
            for t in o["missing"][:2]:
                e.add_field(name="💡 Note", value=t[:1024], inline=False)
            if pic:
                e.set_image(url=f"attachment://design{n}.png")
                files.append(pic)
            embeds.append(e)
            paths.append(o["file"])
        st = res["style"]
        head = (f"🏗️ **New bases for:** {res['understood']}\n-# Learned from {st['count']} base(s) in the database "
                f"· tried {res['tried']} layouts, {res['valid']} passed the building rules")
        await interaction.followup.send(content=head, embeds=embeds, files=files,
                                        view=BaseButtons(paths, [str(n) for n in range(1, len(paths) + 1)]))

    @group.command(name="import", description="Read a Rust base from a YouTube video into the database (uses Gemini)")
    @app_commands.describe(url="YouTube link to a base showcase / tutorial video",
                           creator="Who made the base (for credit) - leave empty to use the channel name")
    async def import_(interaction: discord.Interaction, url: str, creator: str | None = None):
        from basebuilder.video import VideoError, read_video, save_draft
        if _import_lock.locked():
            await interaction.response.send_message("Another video is being read right now - try again in a few "
                                                    "minutes.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        loop = asyncio.get_running_loop()
        lines: list[str] = []
        if not creator:
            creator = await loop.run_in_executor(None, _channel_name, url)

        def progress(msg: str) -> None:
            lines.append(msg.strip())
            text = "📼 Reading the video (this takes 1-3 minutes)...\n```\n" + "\n".join(lines[-8:])[-1800:] + "\n```"
            asyncio.run_coroutine_threadsafe(interaction.edit_original_response(content=text), loop)

        async with _import_lock:
            try:
                res = await loop.run_in_executor(None, lambda: read_video(url, creator or "", log=progress))
            except VideoError as e:
                await interaction.edit_original_response(content=f"📼 Couldn't read that video: {e}")
                return
            except Exception as e:
                log.exception("import failed")
                await interaction.edit_original_response(content=f"📼 Something went wrong: {e}")
                return
            out = await loop.run_in_executor(None, save_draft, res)
        base = res["base"]
        e = discord.Embed(title=f"📼 Draft: {base.name}"[:256], url=url, color=0xF0B35A,
                          description=(base.notes or "")[:1500])
        _stats_fields(e, base)
        if res["problems"]:
            e.add_field(name="⚠️ Problems", value="\n".join(res["problems"][:5])[:1024], inline=False)
        if res["questions"]:
            e.add_field(name="❓ Questions for you", inline=False,
                        value="\n".join(f"**Q{n}** ({q.get('time_s', '?')}s): {q.get('question')}"
                                        for n, q in enumerate(res["questions"][:3], 1))[:1024])
        if base.guessed:
            e.add_field(name="🟠 Guessed", value=f"{len(base.guessed)} part(s) the video didn't show clearly are "
                                                "orange in the 3D view.", inline=False)
        e.set_footer(text=f"Read by {res['model']} · design by {creator or 'unknown'} · check it against the video "
                          "before adding")
        pic = await _picture(out["base"], "import")
        if pic:
            e.set_image(url="attachment://import.png")
        await interaction.edit_original_response(content=None, embed=e, attachments=[pic] if pic else [],
                                                 view=ImportView(bot, interaction.user.id, res, url, creator or "",
                                                                 out["base"]))

    @group.command(name="list", description="Show the bases in the database")
    async def list_(interaction: discord.Interaction):
        rows = []
        for p in _db_files():
            b = Base.load(p)
            a = analyze(b)
            mark = "🔍" if "unverified" in b.tags else "✅"
            by = f" · {b.author}" if b.author and b.author != "RustBot" else ""
            rows.append(f"{mark} **{b.name}**{by} · {a['group']} · {a['storeys']} fl")
        e = discord.Embed(title=f"🏠 Base database ({len(rows)})", color=COLOR,
                          description="\n".join(rows)[:4000] or "Empty - add one with `/base import`.")
        e.set_footer(text="✅ checked by a person · 🔍 read from a video, not checked yet · /base view <name>")
        await interaction.response.send_message(embed=e, ephemeral=True)

    async def base_autocomplete(_: discord.Interaction, current: str):
        out = []
        for p in _db_files():
            name = Base.load(p).name
            if current.lower() in name.lower():
                out.append(app_commands.Choice(name=name[:100], value=os.path.basename(p)))
        return out[:25]

    @group.command(name="view", description="Show one base from the database")
    @app_commands.describe(base="Start typing a base name")
    @app_commands.autocomplete(base=base_autocomplete)
    async def view(interaction: discord.Interaction, base: str):
        path = os.path.join(DB, os.path.basename(base))
        if not os.path.exists(path):
            await interaction.response.send_message("No base by that name - pick one from the list.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        b = Base.load(path)
        e = discord.Embed(title=b.name[:256], url=b.source or None, color=COLOR, description=(b.notes or "")[:1500])
        _stats_fields(e, b)
        if b.tags:
            e.add_field(name="Tags", value=", ".join(b.tags)[:1024], inline=False)
        if b.author:
            e.set_footer(text=f"Design by {b.author}" + (" · not checked yet" if "unverified" in b.tags else ""))
        pic = await _picture(path, "view")
        if pic:
            e.set_image(url="attachment://view.png")
        await interaction.followup.send(embed=e, files=[pic] if pic else [], view=BaseButtons([path]))

    @group.command(name="verify", description="Mark an imported base as checked (it then ranks higher)")
    @app_commands.describe(base="Start typing a base name")
    @app_commands.autocomplete(base=base_autocomplete)
    async def verify(interaction: discord.Interaction, base: str):
        path = os.path.join(DB, os.path.basename(base))
        if not os.path.exists(path):
            await interaction.response.send_message("No base by that name.", ephemeral=True)
            return
        b = Base.load(path)
        b.tags = [t for t in b.tags if t != "unverified"] + ["verified"]
        b.save(path)
        await interaction.response.send_message(f"✅ **{b.name}** is marked as checked.", ephemeral=True)

    tree.add_command(group)


def _channel_name(url: str) -> str:
    import json
    import urllib.parse
    import urllib.request
    try:
        q = urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(f"https://www.youtube.com/oembed?url={q}&format=json", timeout=15) as r:
            return json.loads(r.read()).get("author_name", "")
    except Exception:
        return ""


__all__ = ["register", "steps_embed", "BaseButtons", "ImportView"]
