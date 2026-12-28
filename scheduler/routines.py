"""APScheduler routine runner.

Example jobs (Asia/Manila):
- daily morning check-in at MORNING_CHECKIN_TIME (default 07:30)
- weekly review on WEEKLY_REVIEW_DAY at WEEKLY_REVIEW_TIME (default Sunday 19:00)

Each job builds a short brief and hands it to registered notifiers (the Discord and
Telegram front ends register theirs so the brief is posted to #briefings or #main). Results are also
saved to data/memory/routines.md.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import Settings
from orchestrator.core import Orchestrator

log = logging.getLogger(__name__)

Notifier = Callable[[str, str], Awaitable[None]]  # (bot_key, text) -> None


def _hm(value: str, default: tuple[int, int]) -> tuple[int, int]:
    try:
        h, m = value.split(":")
        return int(h), int(m)
    except Exception:  # noqa: BLE001
        return default


class RoutineRunner:
    def __init__(self, settings: Settings, orchestrator: Orchestrator) -> None:
        self.s = settings
        self.orch = orchestrator
        self.tz = ZoneInfo(settings.tz)
        self.scheduler = AsyncIOScheduler(timezone=self.tz)
        self.notifiers: list[Notifier] = []

    def add_notifier(self, fn: Notifier) -> None:
        self.notifiers.append(fn)

    async def _deliver(self, bot: str, title: str, body: str) -> None:
        text = f"**{title}**\n{body}"
        path = self.s.memory_md_dir / "routines.md"
        stamp = datetime.now(self.tz).isoformat(timespec="minutes")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n## {title} — {stamp}\n\n{body}\n")
        for fn in list(self.notifiers):
            try:
                await fn(bot, text)
            except Exception as exc:  # noqa: BLE001
                log.warning("notifier failed: %s", exc)
        log.info("routine delivered: %s", title)

    async def morning_checkin(self) -> None:
        cal = await self.orch.tools["calendar"].run(days=1)
        today = datetime.now(self.tz).strftime("%A, %B %d, %Y")
        reply = await self.orch.ask_once(
            "sora",
            f"Write the owner's short morning check-in for {today}: today's priorities, classes, and "
            f"anything due soon. Calendar data:\n{cal}",
        )
        await self._deliver("sora", f"Morning check-in · {today}", reply.text)

    async def weekly_review(self) -> None:
        since = (datetime.now(self.tz) - timedelta(days=7)).isoformat(timespec="seconds")
        counts = self.orch.memory.count_messages(since=since)
        activity = ", ".join(f"{b}: {n} msgs" for b, n in sorted(counts.items())) or "no messages"
        reply = await self.orch.ask_once(
            "sora",
            "Write the owner's weekly review: what got done this week, open items, and next week's top 3 "
            f"priorities. Fleet activity over the last 7 days — {activity}.",
        )
        await self._deliver("sora", "Weekly review (Sunday 7 PM)", reply.text)

    def setup(self) -> None:
        mh, mm = _hm(self.s.morning_checkin_time, (7, 30))
        wh, wm = _hm(self.s.weekly_review_time, (19, 0))
        self.scheduler.add_job(
            self.morning_checkin, CronTrigger(hour=mh, minute=mm, timezone=self.tz),
            id="morning_checkin", replace_existing=True,
        )
        self.scheduler.add_job(
            self.weekly_review,
            CronTrigger(day_of_week=self.s.weekly_review_day, hour=wh, minute=wm, timezone=self.tz),
            id="weekly_review", replace_existing=True,
        )

    def start(self) -> None:
        self.setup()
        self.scheduler.start()
        for job in self.scheduler.get_jobs():
            log.info("scheduled %s next run %s", job.id, job.next_run_time)

    def describe(self) -> list[str]:
        self.setup()
        out = []
        for job in self.scheduler.get_jobs():
            out.append(f"{job.id}: {job.trigger}")
        return out

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
