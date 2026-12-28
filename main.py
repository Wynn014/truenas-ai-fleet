#!/usr/bin/env python3
"""AI Fleet v1 — entrypoint.

    python main.py --check                 # sanity check: config, modules, memory, router plan
    python main.py --dry-run               # same as --check, plus simulated commands (no network)
    python main.py                         # run front ends from FRONTENDS in .env + scheduler
    python main.py --frontend discord      # discord | telegram | both | none
    python main.py --cli                   # chat in the terminal (defaults to --bot sora)
    python main.py --run-routine weekly_review   # run a scheduled routine once, now
"""
from __future__ import annotations

import argparse
import asyncio
import os
import importlib
import logging
import signal
import sys
import time
from pathlib import Path

HEARTBEAT_FILE = Path(os.getenv("HEARTBEAT_FILE", "/tmp/heartbeat"))


def _beat() -> None:
    try:
        HEARTBEAT_FILE.touch()
    except OSError:
        pass


async def heartbeat_loop(interval: float = 30.0) -> None:
    """Touch the heartbeat file periodically so the Docker HEALTHCHECK can detect hangs."""
    while True:
        _beat()
        await asyncio.sleep(interval)

from config import load_settings

MODULES = [
    "config",
    "orchestrator.personas",
    "orchestrator.core",
    "memory.store",
    "scheduler.routines",
    "router.openrouter",
    "tools",
    "tools.google_calendar",
    "tools.gmail",
    "tools.notion",
    "tools.web_search",
    "frontends.discord_bot",
    "frontends.telegram_bot",
]
PACKAGES = ["openai", "httpx", "apscheduler", "discord", "telegram", "dotenv", "pydantic"]


def check(dry_run: bool = False) -> int:
    ok = True
    print(f"Python {sys.version.split()[0]}")
    for pkg in PACKAGES:
        try:
            mod = importlib.import_module(pkg)
            print(f"  [ok] dependency {pkg} {getattr(mod, '__version__', '')}".rstrip())
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  [FAIL] dependency {pkg}: {exc}")
    for name in MODULES:
        try:
            importlib.import_module(name)
            print(f"  [ok] module {name}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  [FAIL] module {name}: {exc}")
    if not ok:
        print("CHECK FAILED")
        return 1

    from orchestrator.core import Orchestrator
    from orchestrator.personas import PERSONAS, resolve_channel
    from scheduler.routines import RoutineRunner

    s = load_settings()
    orch = Orchestrator(s)
    print("\nSettings (secrets hidden):")
    for k, v in s.summary().items():
        print(f"  {k}: {v}")
    print(f"\nPersonas registered: {len(PERSONAS)}")
    for ch, key in s.channel_map.items():
        print(f"  #{ch} -> {orch.persona(key).name}")
    print("  resolve('#ronri') ->", resolve_channel("#ronri", s.channel_map, s.default_bot))
    print("\nTools:")
    for t in orch.tools.values():
        print(f"  {t.name}: {t.status()}")
    print("\nRouter configured:", orch.router.configured)
    for bot in sorted(set(s.channel_map.values())):
        tier = orch.router.tier_for(bot, orch.persona(bot).tier)
        print(f"  {bot}: tier={tier} plan={orch.router.plan(tier) or '(no API key yet)'}")
    runner = RoutineRunner(s, orch)
    print("\nScheduled routines:")
    for line in runner.describe():
        print("  " + line)

    orch.memory.add_message("_check", "check", "user", "ping")
    got = orch.memory.recent_messages("_check", "check", 1)
    orch.memory.clear_history("_check", "check")
    mem_ok = bool(got) and got[0]["content"] == "ping"
    print("\nMemory round-trip:", "ok" if mem_ok else "FAIL")
    ok = ok and mem_ok

    if dry_run:
        print("\nDry-run: simulating commands through the orchestrator (no network)...")
        for bot, text in [("sora", "/bots"), ("shoki", "/tool"), ("ronri", "/tier"), ("sora", "/help")]:
            reply = asyncio.run(orch.handle(bot, "dry-run", text))
            first = reply.text.splitlines()[0] if reply.text else ""
            print(f"  [{bot}] {text} -> {first}")
    orch.memory.close()
    print("\nCHECK PASSED" if ok else "\nCHECK FAILED")
    return 0 if ok else 1


async def run_cli(bot: str) -> None:
    from orchestrator.core import Orchestrator

    s = load_settings()
    orch = Orchestrator(s)
    print(f"Chatting with {orch.persona(bot).name}. Type /help for commands, Ctrl+D to quit.")
    loop = asyncio.get_running_loop()
    while True:
        try:
            text = await loop.run_in_executor(None, input, f"{bot}> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        reply = await orch.handle(bot, "cli", text, None)
        if reply.text:
            print(reply.text)


async def run_service(frontend: str, run_routine: str | None) -> None:
    from orchestrator.core import Orchestrator
    from scheduler.routines import RoutineRunner

    s = load_settings()
    orch = Orchestrator(s)
    routines = RoutineRunner(s, orch)

    if run_routine:
        routines.setup()
        job = getattr(routines, run_routine, None)
        if run_routine.startswith("_") or job is None or not asyncio.iscoroutinefunction(job):
            raise SystemExit(f"Unknown routine '{run_routine}' (morning_checkin, weekly_review)")
        await job()
        return

    tasks: list[asyncio.Task] = []
    if s.enable_scheduler:
        routines.start()
    if frontend in {"discord", "both"}:
        if s.has_discord():
            from frontends.discord_bot import start_discord

            tasks.append(asyncio.create_task(start_discord(s, orch, routines), name="discord"))
        else:
            logging.warning("Discord requested but DISCORD_BOT_TOKEN is not set; skipping.")
    if frontend in {"telegram", "both"} and not s.enable_telegram:
        logging.info("Telegram disabled by ENABLE_TELEGRAM=false; running without Telegram.")
    elif frontend in {"telegram", "both"}:
        if s.has_telegram():
            from frontends.telegram_bot import start_telegram

            tasks.append(asyncio.create_task(start_telegram(s, orch, routines), name="telegram"))
        else:
            logging.warning("Telegram requested but TELEGRAM_BOT_TOKEN is not set; skipping.")
    if not tasks:
        logging.warning("No front end started. Use --cli, or set tokens in .env.")
        routines.shutdown()
        return

    tasks.append(asyncio.create_task(heartbeat_loop(), name="heartbeat"))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    done_wait = asyncio.create_task(stop.wait())
    finished, _ = await asyncio.wait([done_wait, *tasks], return_when=asyncio.FIRST_COMPLETED)
    for t in finished:
        if t is not done_wait and t.exception():
            logging.error("front end %s crashed: %s", t.get_name(), t.exception())
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    routines.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description="Self-hosted AI fleet v1")
    parser.add_argument("--check", action="store_true", help="verify config, deps, and modules")
    parser.add_argument("--dry-run", action="store_true", help="check + simulate local commands")
    parser.add_argument("--frontend", choices=["discord", "telegram", "both", "none"], default=None)
    parser.add_argument("--cli", action="store_true", help="terminal chat")
    parser.add_argument("--bot", default="sora", help="bot for --cli (sora, shoki, ronri, ...)")
    parser.add_argument("--run-routine", default=None, help="run morning_checkin or weekly_review once")
    args = parser.parse_args()

    s = load_settings()
    logging.basicConfig(
        level=getattr(logging, s.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    if args.check or args.dry_run:
        return check(dry_run=args.dry_run)
    if args.cli or args.frontend == "none":
        asyncio.run(run_cli(args.bot))
        return 0
    frontend = args.frontend or (
        s.frontends if s.frontends in {"discord", "telegram", "both", "none"} else "both"
    )
    asyncio.run(run_service(frontend, args.run_routine))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
