"""Telegram front end (python-telegram-bot v21+).

Routing, in priority order:
1. Command prefix names the bot:  /sora <msg>, /shoki <msg>, /ronri <msg>  (any persona key works)
2. Forum topic name (groups with Topics enabled), remembered from the topic-created message
3. Chat title matches a mapped channel name (e.g. a group called "shoki")
4. DEFAULT_BOT

So "one channel per bot" works as: one Telegram group per bot, or one group with a topic per
bot, or plain /sora /shoki /ronri commands in a private chat.
"""
from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from config import Settings
from orchestrator.core import Orchestrator
from orchestrator.personas import PERSONAS, resolve_channel
from scheduler.routines import RoutineRunner

log = logging.getLogger(__name__)

MAX_LEN = 4000


class FleetTelegram:
    def __init__(self, settings: Settings, orchestrator: Orchestrator) -> None:
        self.s = settings
        self.orch = orchestrator
        self.app: Application = Application.builder().token(settings.telegram_token).build()
        self.app.add_handler(MessageHandler(filters.ALL, self.on_any))
        self._topic_names: dict[tuple[int, int], str] = {}
        self._notify_chat_id: int | None = None

    def _route(self, update: Update, text: str) -> tuple[str, str]:
        msg = update.effective_message
        chat = update.effective_chat
        if text.startswith("/"):
            cmd, _, rest = text.partition(" ")
            key = cmd[1:].split("@")[0].lower()
            if key in PERSONAS or key in self.s.channel_map.values():
                return self.s.channel_map.get(key, key), (rest.strip() or "/help")
        thread_id = getattr(msg, "message_thread_id", None)
        if thread_id and chat:
            name = self._topic_names.get((chat.id, thread_id))
            if name:
                return resolve_channel(name, self.s.channel_map, self.s.default_bot), text
        if chat and chat.title:
            title = chat.title.strip().lstrip("#").lower()
            if title in self.s.channel_map or title in PERSONAS:
                return resolve_channel(title, self.s.channel_map, self.s.default_bot), text
        return self.s.default_bot, text

    async def on_any(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        chat = update.effective_chat
        if not msg or not chat:
            return
        thread_id = getattr(msg, "message_thread_id", None)
        created = getattr(msg, "forum_topic_created", None)
        if created is not None and thread_id:
            self._topic_names[(chat.id, thread_id)] = created.name
        reply_to = getattr(msg, "reply_to_message", None)
        if reply_to is not None and thread_id and getattr(reply_to, "forum_topic_created", None):
            self._topic_names[(chat.id, thread_id)] = reply_to.forum_topic_created.name
        edited = getattr(msg, "forum_topic_edited", None)
        if edited is not None and getattr(edited, "name", None) and thread_id:
            self._topic_names[(chat.id, thread_id)] = edited.name
        if not msg.text:
            return
        if self._notify_chat_id is None and chat.type == "private":
            self._notify_chat_id = chat.id

        bot, text = self._route(update, msg.text)
        user_id = update.effective_user.id if update.effective_user else None
        reply = await self.orch.handle(bot, f"telegram:{chat.id}:{thread_id or 0}", text, user_id)
        out = reply.text
        for i in range(0, len(out), MAX_LEN):
            await msg.reply_text(out[i : i + MAX_LEN])

    async def notify(self, bot: str, text: str) -> None:
        if self._notify_chat_id is None:
            log.info("telegram notify skipped: no private chat seen yet")
            return
        await self.app.bot.send_message(chat_id=self._notify_chat_id, text=text[:MAX_LEN])

    async def start(self) -> None:
        await self.app.initialize()
        await self.app.start()
        assert self.app.updater is not None
        await self.app.updater.start_polling(drop_pending_updates=True)
        log.info("Telegram polling started")

    async def stop(self) -> None:
        if self.app.updater is not None and self.app.updater.running:
            await self.app.updater.stop()
        if self.app.running:
            await self.app.stop()
        await self.app.shutdown()


async def start_telegram(
    settings: Settings, orchestrator: Orchestrator, routines: RoutineRunner | None
) -> None:
    tg = FleetTelegram(settings, orchestrator)
    if routines is not None:
        routines.add_notifier(tg.notify)
    await tg.start()
    try:
        await asyncio.Event().wait()
    finally:
        await tg.stop()
