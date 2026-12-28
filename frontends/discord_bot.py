"""Discord front end (discord.py) for a self-hosted AI Fleet.

Message routing: a message in a mapped channel (CHANNEL_MAP) goes to that channel's
specialist bot. Other channels reply only when the bot is @mentioned, and DMs go to
DEFAULT_BOT. Only users in ALLOWED_USER_IDS can use the fleet.

Slash commands (owner-only, synced to the guild):
    /homelab  rich homelab status embed (30s cache, Refresh button)
    /brief    homelab + calendar + study + notes snapshot
    /study    one flashcard with Reveal / Easy / Hard / Next buttons
    /note     add, list, or search quick notes stored on TrueNAS
    /fleet    specialist bots and every command
    /help     same as /fleet
"""
from __future__ import annotations

import json
import logging
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

from config import Settings
from orchestrator.core import Orchestrator
from orchestrator.homelab_tools import homelab_status_data
from orchestrator.personas import PERSONAS, resolve_channel
from orchestrator.study_notes_tools import (
    add_note,
    list_notes,
    notes_count,
    pick_card,
    record_review,
    search_notes,
    study_summary,
)
from scheduler.routines import RoutineRunner

log = logging.getLogger(__name__)

MAX_LEN = 1900
KNOWN_CHANNELS = {
    "main", "briefings", "reminders", "academics", "coding", "infra", "network-stats",
    "japanese", "mandarin", "roadmap", "quick-inbox", "incidents-security",
    "maintenance-logs", "event-notes", "reading-library", "certs-shipping", "expenses-deals",
}
BRIEFING_CHANNELS = ("briefings", "main")
TZ = ZoneInfo("Asia/Manila")
COLOR_OK = 0x2ECC71
COLOR_WARN = 0xE67E22
COLOR_DOWN = 0xE74C3C
COLOR_INFO = 0x5865F2
FENCE = chr(96) * 3


def _norm_channel(name: str | None) -> str:
    return unicodedata.normalize("NFKC", name or "").strip().lower()


def _chunks(text: str, size: int = MAX_LEN) -> list[str]:
    """Split long text under Discord's 2000-char limit, keeping code fences balanced."""
    text = text or ""
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    buf = ""
    in_code = False

    def flush() -> None:
        nonlocal buf
        piece = buf.rstrip()
        if in_code and piece:
            piece += "\n" + FENCE
        if piece:
            chunks.append(piece)
        buf = (FENCE + "\n") if in_code else ""

    for line in text.splitlines(keepends=True):
        while len(line) > size - 8:
            buf += line[: size - 8]
            line = line[size - 8 :]
            flush()
        if len(buf) + len(line) > size - 4:
            flush()
        buf += line
        if line.lstrip().startswith(FENCE):
            in_code = not in_code
    tail = buf.rstrip()
    if tail and tail != FENCE:
        chunks.append(tail)
    return chunks or [""]


def _homelab_embed(data: dict) -> discord.Embed:
    up, total = data["up"], data["total"]
    color = COLOR_OK if up == total else (COLOR_WARN if up >= total - 2 else COLOR_DOWN)
    arch = data["arch"]
    arch_txt = (
        f"Online via {arch['via']} ({arch['ms']} ms)" if arch["online"] else "Offline / asleep"
    )
    prom = data["prometheus"]
    embed = discord.Embed(
        title="Homelab Status",
        description=(
            f"**{up}/{total} services up** · TrueNAS " + chr(96) + data["nas_ip"] + chr(96) + "\n"
            f"Arch laptop: **{arch_txt}**\n"
            f"Checked {data['checked_at']}" + (" · cached" if data.get("cached") else "")
        ),
        color=color,
    )
    health_bits = []
    if prom.get("ok"):
        if prom.get("pool_free_gib") is not None:
            health_bits.append(f"Storage pool free: **{prom['pool_free_gib']:,.1f} GiB**")
        if prom.get("ram_avail_mib") is not None:
            health_bits.append(f"Available RAM: **{prom['ram_avail_mib']:,} MiB**")
        if prom.get("targets_total"):
            health_bits.append(f"Prometheus targets: **{prom['targets_up']}/{prom['targets_total']}**")
        if prom.get("blackbox"):
            bb = " · ".join(f"{k} {v}" for k, v in prom["blackbox"].items())
            health_bits.append(f"Blackbox probes: **{bb}**")
    elif prom.get("error"):
        health_bits.append(f"Prometheus unreachable ({prom['error']})")
    if data.get("latest_health"):
        health_bits.append(f"Last health log: {str(data['latest_health'])[:180]}")
    if health_bits:
        embed.add_field(name="TrueNAS health", value="\n".join(health_bits), inline=False)

    lines = []
    tick = chr(96)
    for s in data["services"]:
        mark = "🟢" if s["up"] else "🔴"
        detail = f"HTTP {s['code']} · {s['ms']} ms" if s["up"] else (s.get("err") or "down")
        lines.append(f"{mark} **{s['name']}** {tick}:{s['port']}{tick} · {detail}")
    mid = (len(lines) + 1) // 2
    embed.add_field(name="Services", value="\n".join(lines[:mid]) or "—", inline=True)
    embed.add_field(name="\u200b", value="\n".join(lines[mid:]) or "—", inline=True)
    embed.set_footer(text="Kaku · read-only · repeated checks are cached for 30s")
    return embed


class HomelabRefreshView(discord.ui.View):
    def __init__(self, owner_check) -> None:
        super().__init__(timeout=300)
        self.owner_check = owner_check

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.owner_check(interaction.user.id):
            await interaction.response.send_message("This fleet is owner-only.", ephemeral=True)
            return
        await interaction.response.defer()
        data = await homelab_status_data(force=True)
        await interaction.edit_original_response(embed=_homelab_embed(data), view=self)


class StudyCardView(discord.ui.View):
    def __init__(self, owner_check, subject: str, card: dict[str, str]) -> None:
        super().__init__(timeout=600)
        self.owner_check = owner_check
        self.subject = subject
        self.card = card
        self.revealed = False

    def embed(self) -> discord.Embed:
        summary = study_summary()
        embed = discord.Embed(
            title=f"Study · {self.subject.title()}",
            description=f"**{self.card['q']}**",
            color=COLOR_INFO,
        )
        if self.revealed:
            embed.add_field(name="Answer", value=self.card["a"], inline=False)
        else:
            embed.add_field(name="Answer", value="Hidden — tap **Reveal Answer**", inline=False)
        embed.set_footer(
            text=(
                f"Reviewed {summary['reviewed']} · streak {summary['streak']} day(s) · "
                f"hard pile {summary['hard_due']}"
            )
        )
        return embed

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if self.owner_check(interaction.user.id):
            return True
        await interaction.response.send_message("This fleet is owner-only.", ephemeral=True)
        return False

    @discord.ui.button(label="Reveal Answer", style=discord.ButtonStyle.primary)
    async def reveal(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        self.revealed = True
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Easy", style=discord.ButtonStyle.success)
    async def easy(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        record_review(self.card["id"], easy=True)
        self.subject, self.card, _ = pick_card(self.subject)
        self.revealed = False
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Hard", style=discord.ButtonStyle.danger)
    async def hard(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        record_review(self.card["id"], easy=False)
        self.subject, self.card, _ = pick_card(self.subject)
        self.revealed = False
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def nxt(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        self.subject, self.card, _ = pick_card(self.subject)
        self.revealed = False
        await interaction.response.edit_message(embed=self.embed(), view=self)


def fleet_embed() -> discord.Embed:
    tick = chr(96)
    embed = discord.Embed(
        title="AI Fleet · Commands & Specialists",
        description="Slash commands work in any channel. Chat in a specialist channel to talk to that bot, or @mention the bot anywhere.",
        color=COLOR_INFO,
    )
    embed.add_field(
        name="Slash commands",
        value=(
            f"{tick}/homelab{tick} — live TrueNAS, Blackbox, and service status\n"
            f"{tick}/brief{tick} — homelab + calendar + study + notes snapshot\n"
            f"{tick}/study{tick} — one flashcard with Reveal / Easy / Hard\n"
            f"{tick}/note add|list|search{tick} — quick notes saved on TrueNAS\n"
            f"{tick}/fleet{tick} or {tick}/help{tick} — this menu"
        ),
        inline=False,
    )
    embed.add_field(
        name="Chat commands",
        value=(
            f"{tick}/remember <fact>{tick} · {tick}/memory{tick} · {tick}/reset{tick}\n"
            f"{tick}/tier free|gemini|paid{tick} · {tick}/tool calendar|gmail|notion|search{tick}\n"
            f"{tick}!homelab{tick} · {tick}!search ...{tick} · {tick}!calendar{tick}"
        ),
        inline=False,
    )
    groups = [
        ("A · Main & Personal", "A"),
        ("B · Management", "B"),
        ("C · Tech & Career", "C"),
    ]
    ordered = sorted(PERSONAS.values(), key=lambda p: p.code)
    for title, prefix in groups:
        lines = []
        for p in ordered:
            if not p.code.startswith(prefix):
                continue
            label = p.name.split("·")[-1].strip() if "·" in p.name else p.name
            lines.append(f"**{p.code} {label}** — {p.role}")
        embed.add_field(name=title, value="\n".join(lines) or "—", inline=False)
    embed.set_footer(text="Self-hosted on TrueNAS · owner-only")
    return embed


class FleetDiscordClient(discord.Client):
    def __init__(self, settings: Settings, orchestrator: Orchestrator) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.s = settings
        self.orch = orchestrator
        self.tree = app_commands.CommandTree(self)
        self._synced = False
        self._register_commands()

    def _owner(self, user_id: int | str | None) -> bool:
        return self.orch.allowed(user_id)

    async def _deny(self, interaction: discord.Interaction) -> bool:
        if self._owner(interaction.user.id):
            return False
        if interaction.response.is_done():
            await interaction.followup.send("This fleet is owner-only.", ephemeral=True)
        else:
            await interaction.response.send_message("This fleet is owner-only.", ephemeral=True)
        return True

    def _register_commands(self) -> None:
        tree = self.tree

        @tree.command(name="homelab", description="Live TrueNAS, Blackbox, and service status")
        async def homelab_cmd(interaction: discord.Interaction) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True)
            data = await homelab_status_data()
            await interaction.followup.send(embed=_homelab_embed(data), view=HomelabRefreshView(self._owner))

        @tree.command(name="brief", description="Instant brief: homelab, calendar, study, and notes")
        async def brief_cmd(interaction: discord.Interaction) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True)
            data = await homelab_status_data()
            study = study_summary()
            cal_text = "Calendar is not configured."
            cal = self.orch.tools.get("calendar")
            if cal is not None:
                try:
                    cal_text = await cal.run(days=2)
                except Exception as exc:  # noqa: BLE001
                    cal_text = f"Calendar unavailable ({type(exc).__name__})."
            cal_text = (cal_text or "No calendar items.").strip()
            if len(cal_text) > 900:
                cal_text = cal_text[:880].rstrip() + "\n…"
            recent = list_notes(5)
            arch = data["arch"]
            embed = discord.Embed(
                title="Daily Brief",
                description=datetime.now(TZ).strftime("%A, %b %d · %I:%M %p PHT"),
                color=COLOR_INFO,
            )
            embed.add_field(
                name="Homelab",
                value=(
                    f"**{data['up']}/{data['total']}** services up\n"
                    f"Arch laptop: {'online via ' + str(arch['via']) if arch['online'] else 'offline'}"
                ),
                inline=True,
            )
            prom = data["prometheus"]
            bb = " · ".join(f"{k} {v}" for k, v in (prom.get("blackbox") or {}).items()) or "n/a"
            embed.add_field(name="Blackbox", value=bb, inline=True)
            embed.add_field(
                name="Study",
                value=(
                    f"{study['total_cards']} cards · reviewed {study['reviewed']}\n"
                    f"Hard pile {study['hard_due']} · streak {study['streak']}"
                ),
                inline=True,
            )
            embed.add_field(name="Calendar (next 2 days)", value=cal_text[:1024], inline=False)
            embed.add_field(
                name=f"Quick notes ({notes_count()})",
                value="\n".join(recent)[:1024] if recent else "No quick notes yet. Use /note add.",
                inline=False,
            )
            down = [s["name"] for s in data["services"] if not s["up"]]
            if down:
                embed.add_field(name="Needs a look", value=", ".join(down), inline=False)
            embed.set_footer(text="Study cards live on TrueNAS so /study works even when the laptop is asleep.")
            await interaction.followup.send(embed=embed)

        @tree.command(name="study", description="One flashcard with Reveal, Easy, and Hard buttons")
        @app_commands.describe(subject="Deck to study")
        @app_commands.choices(subject=[
            app_commands.Choice(name="Japanese", value="japanese"),
            app_commands.Choice(name="Mandarin", value="mandarin"),
            app_commands.Choice(name="Python", value="python"),
            app_commands.Choice(name="Networking", value="networking"),
            app_commands.Choice(name="Cloud", value="cloud"),
            app_commands.Choice(name="Random", value="random"),
        ])
        async def study_cmd(
            interaction: discord.Interaction, subject: app_commands.Choice[str] | None = None
        ) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True)
            chosen = subject.value if subject else "japanese"
            subj, card, _ = pick_card(chosen)
            view = StudyCardView(self._owner, subj, card)
            await interaction.followup.send(embed=view.embed(), view=view)

        note_group = app_commands.Group(name="note", description="Quick notes saved on TrueNAS")

        @note_group.command(name="add", description="Append a quick note")
        @app_commands.describe(text="Note text", tag="Optional tag, e.g. school or homelab")
        async def note_add(interaction: discord.Interaction, text: str, tag: str = "general") -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True, ephemeral=True)
            entry = add_note(text, tag)
            await interaction.followup.send(f"Saved note:\n{entry}", ephemeral=True)

        @note_group.command(name="list", description="Show recent quick notes")
        async def note_list(interaction: discord.Interaction) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True, ephemeral=True)
            rows = list_notes(10)
            body = "\n".join(rows) if rows else "No quick notes yet."
            await interaction.followup.send(body[:1900], ephemeral=True)

        @note_group.command(name="search", description="Search quick notes")
        @app_commands.describe(query="Text to find")
        async def note_search(interaction: discord.Interaction, query: str) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True, ephemeral=True)
            rows = search_notes(query, 10)
            body = "\n".join(rows) if rows else f"No notes matched {query}."
            await interaction.followup.send(body[:1900], ephemeral=True)

        tree.add_command(note_group)

        @tree.command(name="fleet", description="Specialist bots and every command")
        async def fleet_cmd(interaction: discord.Interaction) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True)
            await interaction.followup.send(embed=fleet_embed())

        @tree.command(name="help", description="Specialist bots and every command")
        async def help_cmd(interaction: discord.Interaction) -> None:
            if await self._deny(interaction):
                return
            await interaction.response.defer(thinking=True)
            await interaction.followup.send(embed=fleet_embed())

        @tree.error
        async def on_app_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
            log.exception("slash command failed: %s", error)
            msg = "That command hit an error. Try again in a moment."
            try:
                if interaction.response.is_done():
                    await interaction.followup.send(msg, ephemeral=True)
                else:
                    await interaction.response.send_message(msg, ephemeral=True)
            except discord.HTTPException:
                pass

    async def setup_hook(self) -> None:
        guild_id = (self.s.discord_guild_id or "").strip()
        try:
            if guild_id.isdigit():
                guild = discord.Object(id=int(guild_id))
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
            else:
                synced = await self.tree.sync()
            self._synced = True
            log.info("slash commands synced: %s", ", ".join(sorted(c.name for c in synced)))
        except Exception:
            log.exception("slash command sync failed")

    async def on_ready(self) -> None:
        log.info("Discord connected as %s (slash synced=%s)", self.user, self._synced)
        try:
            marker = Path("/app/data/discord-ready.json")
            marker.write_text(
                json.dumps({
                    "connected_as": str(self.user),
                    "slash_synced": self._synced,
                    "at": datetime.now(TZ).isoformat(timespec="seconds"),
                }),
                encoding="utf-8",
            )
        except OSError:
            log.exception("could not write discord-ready marker")

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.content:
            return
        channel_name = getattr(message.channel, "name", None)
        cname = _norm_channel(channel_name)
        mapped = bool(cname) and (cname in self.s.channel_map or cname in KNOWN_CHANNELS)
        is_dm = isinstance(message.channel, discord.DMChannel)
        mentioned = self.user is not None and self.user in message.mentions
        if not (mapped or is_dm or mentioned):
            return
        bot = resolve_channel(cname, self.s.channel_map, self.s.default_bot) if mapped else self.s.default_bot
        content = message.content
        if self.user is not None:
            content = content.replace(f"<@{self.user.id}>", "").replace(f"<@!{self.user.id}>", "").strip()

        if content.lower().split()[:1] == ["/homelab"]:
            if not self._owner(message.author.id):
                return
            async with message.channel.typing():
                data = await homelab_status_data()
            await message.channel.send(embed=_homelab_embed(data), view=HomelabRefreshView(self._owner))
            return

        sent_msg: discord.Message | None = None
        last_edit = 0.0
        last_shown = ""

        async def _on_chunk(partial: str) -> None:
            nonlocal sent_msg, last_edit, last_shown
            preview = partial[: MAX_LEN - 2].strip()
            if not preview:
                return
            now = time.monotonic()
            if sent_msg is None:
                if len(preview) < 16 and "\n" not in preview:
                    return
                try:
                    sent_msg = await message.channel.send(preview + " ▍")
                    last_edit = now
                    last_shown = preview
                except discord.HTTPException:
                    pass
            elif now - last_edit >= 0.85 and preview != last_shown:
                try:
                    await sent_msg.edit(content=preview + " ▍")
                    last_edit = now
                    last_shown = preview
                except discord.HTTPException:
                    pass

        try:
            async with message.channel.typing():
                reply = await self.orch.handle(
                    bot, f"discord:{message.channel.id}", content, message.author.id, on_chunk=_on_chunk
                )
        except Exception:
            log.exception("message handling failed")
            await message.channel.send("Something went wrong while answering. Try again in a moment.")
            return

        chunks = _chunks(reply.text)
        if sent_msg is not None:
            if chunks and chunks[0]:
                try:
                    await sent_msg.edit(content=chunks[0])
                except discord.HTTPException:
                    await message.channel.send(chunks[0])
            for chunk in chunks[1:]:
                if chunk:
                    await message.channel.send(chunk)
        else:
            for chunk in chunks:
                if chunk:
                    await message.channel.send(chunk)

    async def notify(self, bot: str, text: str) -> None:
        """Post a routine brief to #briefings, falling back to #main (first match per guild)."""
        for guild in self.guilds:
            by_name = {_norm_channel(ch.name): ch for ch in guild.text_channels}
            target = next((by_name[n] for n in BRIEFING_CHANNELS if n in by_name), None)
            if target is None:
                legacy = {ch for ch, key in self.s.channel_map.items() if key == bot} or {bot}
                target = next((ch for ch in guild.text_channels if _norm_channel(ch.name) in legacy), None)
            if target is None:
                log.warning("no #briefings or #main channel found in guild %s; brief not posted", guild.name)
                continue
            for chunk in _chunks(text):
                if chunk:
                    await target.send(chunk)


def build_discord(
    settings: Settings, orchestrator: Orchestrator, routines: RoutineRunner | None
) -> FleetDiscordClient:
    client = FleetDiscordClient(settings, orchestrator)
    if routines is not None:
        routines.add_notifier(client.notify)
    return client


async def start_discord(
    settings: Settings, orchestrator: Orchestrator, routines: RoutineRunner | None
) -> None:
    client = build_discord(settings, orchestrator, routines)
    async with client:
        await client.start(settings.discord_token)
