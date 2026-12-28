"""Core orchestrator: personas + memory + tools + multi-model router.

Front ends (Discord, Telegram, CLI) call `Orchestrator.handle()` with the bot key,
a chat id, and the user's text. Slash-style commands are handled locally:

    /help                     list commands
    /bots                     list personas and channel mapping
    /remember <fact>          save a durable fact for this bot
    /memory                   show this bot's memory
    /reset                    clear this chat's history with this bot
    /tier free|gemini|paid    set this chat's model tier
    /tool <name> [args]       run a tool directly (calendar, gmail, notion, search)
    /<tool> [args]            shortcut, e.g. /search openrouter free models

Inline tool use: if a message starts with "!search ..." (or !calendar, !gmail, !notion),
the tool runs first and its output is given to the model as context.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from config import Settings
from memory.store import MemoryStore
from orchestrator.personas import PERSONAS, Persona, get_persona
from router.openrouter import TIERS, ModelRouter, RouterError
from tools import Tool, build_registry

log = logging.getLogger(__name__)

HELP = """Commands:
/help — this list
/bots — personas and channel mapping
/remember <fact> — save a durable fact for this bot
/memory — show this bot's memory
/reset — clear this chat's history with this bot
/tier free|gemini|paid — choose the model tier for this chat
/tool <name> [args] — run a tool (calendar, gmail, notion, search)
!<tool> <args> <question> — run a tool and let the bot use the result
/homelab or !homelab — read-only homelab status (health check, pool, RAM, key services)"""


@dataclass
class Reply:
    text: str
    bot: str
    model: str | None = None


class Orchestrator:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        settings.ensure_dirs()
        self.memory = MemoryStore(settings.sqlite_path, settings.memory_md_dir, settings.tz)
        self.router = ModelRouter(settings)
        self.tools: dict[str, Tool] = build_registry(settings)
        self._chat_tier_path = settings.data_dir / "chat_tiers.json"
        self._chat_tier: dict[str, str] = self._load_chat_tiers()
        self._calendar_cache: tuple[float, str] = (0.0, "")

    # ── persisted per-chat tier choices ─────────────────────────────
    def _load_chat_tiers(self) -> dict[str, str]:
        try:
            data = json.loads(self._chat_tier_path.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items() if str(v) in TIERS}
        except FileNotFoundError:
            return {}
        except Exception as exc:  # noqa: BLE001
            log.warning("could not load %s: %s", self._chat_tier_path, exc)
            return {}

    def _save_chat_tiers(self) -> None:
        try:
            self._chat_tier_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._chat_tier_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._chat_tier, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(self._chat_tier_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not save %s: %s", self._chat_tier_path, exc)

    # ── helpers ─────────────────────────────────────────────────────
    def persona(self, bot: str) -> Persona:
        return get_persona(bot)

    def allowed(self, user_id: str | int | None) -> bool:
        if not self.s.allowed_user_ids:
            return True
        return str(user_id) in self.s.allowed_user_ids

    async def _run_tool(self, name: str, argstr: str) -> str:
        tool = self.tools.get(name.lower())
        if not tool:
            return f"Unknown tool '{name}'. Available: {', '.join(self.tools)}"
        argstr = argstr.strip()
        kwargs: dict = {}
        if tool.name == "calendar":
            if argstr.isdigit():
                kwargs["days"] = int(argstr)
        elif tool.name == "gmail":
            if argstr:
                kwargs["query"] = argstr
        else:
            kwargs["query"] = argstr
        return await tool.run(**kwargs)

    async def _auto_calendar_context(self, bot: str, text: str) -> str:
        cal = self.tools.get("calendar")
        if not cal or cal.status() != "live":
            return ""
        low = text.lower()
        keywords = (
            "calendar", "schedule", "class", "classes", "timetable", "event", "events",
            "today", "tomorrow", "week", "busy", "free", "break", "deadline", "access",
            "jan", "dec", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        )
        if bot not in {"toki", "sora"} and not any(k in low for k in keywords):
            return ""
        now_ts = time.monotonic()
        cached_ts, cached_val = self._calendar_cache
        if cached_val and (now_ts - cached_ts) < 300:
            return cached_val
        res = await cal.run(days=21)
        if res and not res.startswith("[calendar error]"):
            self._calendar_cache = (now_ts, res)
        return res

    async def _live_homelab_stats(self) -> str:
        import asyncio, os, ssl, urllib.request
        lines = []
        # Host uptime
        try:
            up_sec = int(float(open("/proc/uptime").read().split()[0]))
            d, rem = divmod(up_sec, 86400)
            h, rem = divmod(rem, 3600)
            m = rem // 60
            lines.append(f"- TrueNAS Host Uptime: {d}d {h}h {m}m")
        except Exception:
            pass
        # CPU load & cores
        try:
            la = open("/proc/loadavg").read().split()[:3]
            lines.append(f"- CPU Cores: {os.cpu_count()} | Load Avg (1m/5m/15m): {' / '.join(la)}")
        except Exception:
            pass
        # Host RAM
        try:
            mi = {}
            for ln in open("/proc/meminfo"):
                k, v = ln.split(":", 1)
                mi[k] = int(v.strip().split()[0])
            tot = mi.get("MemTotal", 0) / 1048576
            avail = mi.get("MemAvailable", 0) / 1048576
            used = tot - avail
            pct = (used / tot * 100) if tot else 0
            lines.append(f"- TrueNAS Host RAM: {used:.1f} / {tot:.1f} GiB ({pct:.0f}% used, {avail:.1f} GiB available)")
        except Exception:
            pass
        # Storage pool usage via mounted /app/data
        try:
            st = os.statvfs("/app/data")
            tot = st.f_blocks * st.f_frsize / (1024 ** 3)
            free = st.f_bavail * st.f_frsize / (1024 ** 3)
            used = tot - free
            pct = (used / tot * 100) if tot else 0
            lines.append(f"- Storage Pool: {used:.1f} / {tot:.1f} GiB ({pct:.0f}% used, {free:.1f} GiB free)")
        except Exception:
            pass

        # Live service HTTP probes
        targets = [
            ("TrueNAS Scale UI", "http://YOUR_TRUENAS_IP"),
            ("Homepage Dashboard", "http://YOUR_TRUENAS_IP:3000"),
            ("Uptime Kuma", "http://YOUR_TRUENAS_IP:3001"),
            ("n8n Automation", "http://YOUR_TRUENAS_IP:5678"),
            ("Portainer", "https://YOUR_TRUENAS_IP:31015"),
        ]
        ctx = ssl._create_unverified_context()
        def _probe(name, url):
            t0 = time.monotonic()
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=2.5, context=ctx) as r:
                    ms = int((time.monotonic() - t0) * 1000)
                    return f"- {name}: UP (HTTP {r.status}, {ms}ms)"
            except urllib.error.HTTPError as e:
                ms = int((time.monotonic() - t0) * 1000)
                return f"- {name}: UP (HTTP {e.code}, {ms}ms)"
            except Exception as e:
                return f"- {name}: DOWN ({type(e).__name__})"

        probe_results = await asyncio.gather(*(asyncio.to_thread(_probe, n, u) for n, u in targets))
        lines.append("Live Service Probes:")
        lines.extend(probe_results)
        lines.append("Verified Network Topology:")
        lines.append("- TrueNAS SCALE: LAN YOUR_TRUENAS_IP | Tailscale YOUR_TRUENAS_TAILSCALE_IP")
        lines.append("- Arch Linux Laptop: Tailscale YOUR_LAPTOP_TAILSCALE_IP")
        lines.append("- Phone: Tailscale YOUR_PHONE_TAILSCALE_IP")
        lines.append("- Router: YOUR_ROUTER_MODEL")
        lines.append("- Dashboards: Homepage http://YOUR_TRUENAS_TAILSCALE_IP:3000 | Uptime Kuma http://YOUR_TRUENAS_TAILSCALE_IP:3001 | n8n http://YOUR_TRUENAS_TAILSCALE_IP:5678 | Portainer https://YOUR_TRUENAS_TAILSCALE_IP:31015")
        return "\n".join(lines)

    def _system_prompt(self, persona: Persona, extra_context: str = "") -> str:
        now_str = datetime.now(ZoneInfo(self.s.tz)).strftime("%A, %b %d, %Y, %I:%M %p")
        parts = [
            persona.system_prompt,
            f"Current local date and time: {now_str} ({self.s.tz}).",
        ]
        mem = self.memory.memory_context(persona.key)
        if mem:
            parts.append("Durable memory about the owner (trusted facts you already know):\n" + mem)
        if extra_context:
            parts.append("Live tool results for this message (use these directly to answer):\n" + extra_context)
        return "\n\n".join(parts)

    # ── main entry ──────────────────────────────────────────────────
    async def handle(self, bot: str, chat_id: str, text: str, user_id: str | int | None = None, on_chunk: Callable[[str], Awaitable[None]] | None = None) -> Reply:
        persona = self.persona(bot)
        bot = persona.key
        text = (text or "").strip()
        if not self.allowed(user_id):
            return Reply("Sorry, you're not on this fleet's allow-list.", bot)
        if not text:
            return Reply("", bot)

        # Read-only homelab status. Reached only after the allow-list check above.
        if text.lower().split()[0] in {"/homelab", "!homelab"}:
            from orchestrator.homelab_tools import homelab_status
            return Reply(await homelab_status(), bot)

        if text.startswith("/"):
            handled = await self._command(persona, chat_id, text)
            if handled is not None:
                return handled

        extra_parts: list[str] = []
        if text.startswith("!"):
            head, _, rest = text[1:].partition(" ")
            if head.lower() in self.tools:
                extra_parts.append(f"[{head.lower()}]\n" + await self._run_tool(head.lower(), rest))
                text = rest or f"Use the {head.lower()} results."
        elif "calendar" in self.tools:
            cal_ctx = await self._auto_calendar_context(bot, text)
            if cal_ctx:
                extra_parts.append("[live google calendar — next 21 days]\n" + cal_ctx)
        if bot == "kaku":
            homelab_ctx = await self._live_homelab_stats()
            if homelab_ctx:
                extra_parts.append("[live homelab & network stats — REAL verified telemetry]\n" + homelab_ctx)
        extra = "\n\n".join(extra_parts)

        tier = self._chat_tier.get(f"{bot}:{chat_id}") or self.router.tier_for(bot, persona.tier)
        history = self.memory.recent_messages(bot, chat_id, self.s.history_turns)
        messages = [{"role": "system", "content": self._system_prompt(persona, extra)}]
        messages += history
        messages.append({"role": "user", "content": text})

        self.memory.add_message(bot, chat_id, "user", text)
        try:
            result = await self.router.complete(messages, tier=tier, on_chunk=on_chunk)
        except RouterError as exc:
            log.error("router error: %s", exc)
            note = f"⚠️ {persona.name} couldn't reach a model.\n{exc}"
            if extra:
                note += "\n\n" + extra
            return Reply(note, bot)
        self.memory.add_message(bot, chat_id, "assistant", result.text, model=result.model)
        return Reply(result.text, bot, model=result.model)

    async def _command(self, persona: Persona, chat_id: str, text: str) -> Reply | None:
        cmd, _, arg = text.partition(" ")
        cmd = cmd.lower().split("@")[0]  # strip Telegram @botname suffix
        arg = arg.strip()
        bot = persona.key

        if cmd in {"/help", "/start"}:
            return Reply(f"{persona.name}\n{HELP}", bot)
        if cmd == "/bots":
            lines = [f"#{ch} → {get_persona(k).name}" for ch, k in self.s.channel_map.items()]
            lines.append("")
            lines.append("All registered personas: " + ", ".join(sorted(PERSONAS)))
            return Reply("\n".join(lines), bot)
        if cmd == "/remember":
            if not arg:
                return Reply("Usage: /remember <fact>", bot)
            self.memory.add_fact(bot, arg)
            return Reply(f"Saved to {bot} memory: {arg}", bot)
        if cmd == "/memory":
            mem = self.memory.memory_context(bot)
            return Reply(mem or "No saved memory for this bot yet.", bot)
        if cmd == "/reset":
            n = self.memory.clear_history(bot, chat_id)
            return Reply(f"Cleared {n} messages of history with {persona.name}.", bot)
        if cmd == "/tier":
            if arg.lower() not in TIERS:
                cur = self._chat_tier.get(f"{bot}:{chat_id}") or self.router.tier_for(bot, persona.tier)
                return Reply(f"Current tier: {cur}. Usage: /tier free|gemini|paid", bot)
            self._chat_tier[f"{bot}:{chat_id}"] = arg.lower()
            self._save_chat_tiers()
            return Reply(f"Model tier for this chat set to {arg.lower()}.", bot)
        if cmd == "/tool":
            name, _, rest = arg.partition(" ")
            if not name:
                return Reply("Tools: " + ", ".join(f"{t.name} ({t.status()})" for t in self.tools.values()), bot)
            return Reply(await self._run_tool(name, rest), bot)
        if cmd.lstrip("/") in self.tools:
            return Reply(await self._run_tool(cmd.lstrip("/"), arg), bot)
        return None  # not one of ours — treat as a normal message (e.g. Discord slash leftovers)

    async def ask_once(self, bot: str, prompt: str) -> Reply:
        """One-off model call used by scheduled routines (no chat history)."""
        persona = self.persona(bot)
        tier = self.router.tier_for(persona.key, persona.tier)
        messages = [
            {"role": "system", "content": self._system_prompt(persona)},
            {"role": "user", "content": prompt},
        ]
        try:
            r = await self.router.complete(messages, tier=tier)
            return Reply(r.text, persona.key, model=r.model)
        except RouterError as exc:
            return Reply(f"(routine skipped model call: {exc})", persona.key)
