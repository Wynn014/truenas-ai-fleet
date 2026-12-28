"""Discord front end (discord.py) — one text channel per bot.

Messages in mapped channels such as #main, #coding (see CHANNEL_MAP) are routed to that bot.
Unmapped channels are ignored unless they @mention the bot, in which case DEFAULT_BOT answers.
Scheduled routine briefs are posted to the channel mapped to "sora".
"""
from __future__ import annotations

import unicodedata

import logging
import time

import discord

from config import Settings
from orchestrator.core import Orchestrator
from orchestrator.personas import resolve_channel

def _norm_channel(name: str | None) -> str:
    return unicodedata.normalize("NFKC", name or "").strip().lower()

from scheduler.routines import RoutineRunner

log = logging.getLogger(__name__)

MAX_LEN = 1900
KNOWN_CHANNELS = {"main", "briefings", "reminders", "academics", "coding", "infra", "network-stats", "japanese", "mandarin", "roadmap"}
BRIEFING_CHANNELS = ("briefings", "main")


def _chunks(text: str, size: int = MAX_LEN) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


class FleetDiscordClient(discord.Client):
    def __init__(self, settings: Settings, orchestrator: Orchestrator) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.s = settings
        self.orch = orchestrator

    async def on_ready(self) -> None:
        log.info("Discord connected as %s", self.user)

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

        async with message.channel.typing():
            reply = await self.orch.handle(
                bot, f"discord:{message.channel.id}", content, message.author.id, on_chunk=_on_chunk
            )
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
                # Legacy fallback: a channel mapped to the given bot.
                legacy = {ch for ch, key in self.s.channel_map.items() if key == bot} or {bot}
                target = next((ch for ch in guild.text_channels if _norm_channel(ch.name) in legacy), None)
            if target is None:
                log.warning("no #briefings or #main channel found in guild %s; brief not posted", guild.name)
                continue
            for chunk in _chunks(text):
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
