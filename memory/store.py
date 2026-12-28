"""Hybrid SQLite + Markdown persistent memory.

- SQLite (data/memory.db): conversation history per bot and per chat, plus a facts table.
- Markdown (data/memory/*.md): human-readable durable facts/notes, one file per bot
  (e.g. data/memory/sora.md) plus data/memory/shared.md. Easy to read, edit, back up,
  and paste into Gemini later.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    model TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_bot_chat ON messages (bot, chat_id, id);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class MemoryStore:
    def __init__(self, sqlite_path: Path, md_dir: Path, tz: str = "Asia/Manila") -> None:
        self.sqlite_path = Path(sqlite_path)
        self.md_dir = Path(md_dir)
        self.tz = ZoneInfo(tz)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self.md_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def _now(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    # ── conversation history ──────────────────────────────────────────
    def add_message(self, bot: str, chat_id: str, role: str, content: str, model: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages (bot, chat_id, role, content, model, created_at) VALUES (?,?,?,?,?,?)",
                (bot, str(chat_id), role, content, model, self._now()),
            )
            self._conn.commit()

    def recent_messages(self, bot: str, chat_id: str, limit: int = 12) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content FROM messages WHERE bot=? AND chat_id=? ORDER BY id DESC LIMIT ?",
                (bot, str(chat_id), limit),
            ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def clear_history(self, bot: str, chat_id: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM messages WHERE bot=? AND chat_id=?", (bot, str(chat_id))
            )
            self._conn.commit()
            return cur.rowcount

    def count_messages(self, since: str | None = None) -> dict[str, int]:
        q = "SELECT bot, COUNT(*) AS n FROM messages"
        args: tuple = ()
        if since:
            q += " WHERE created_at >= ?"
            args = (since,)
        q += " GROUP BY bot"
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return {r["bot"]: r["n"] for r in rows}

    # ── durable facts (SQLite + Markdown mirror) ───────────────────────
    def add_fact(self, bot: str, content: str) -> None:
        content = content.strip()
        if not content:
            return
        now = self._now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO facts (bot, content, created_at) VALUES (?,?,?)", (bot, content, now)
            )
            self._conn.commit()
        path = self.md_dir / f"{bot}.md"
        header = "" if path.exists() else f"# Memory · {bot}\n\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{header}- ({now[:10]}) {content}\n")

    def facts(self, bot: str | None = None, limit: int = 50) -> list[str]:
        with self._lock:
            if bot:
                rows = self._conn.execute(
                    "SELECT bot, content FROM facts WHERE bot IN (?, 'shared') ORDER BY id DESC LIMIT ?",
                    (bot, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT bot, content FROM facts ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [f"[{r['bot']}] {r['content']}" for r in reversed(rows)]

    def markdown_notes(self, bot: str, max_chars: int = 4000) -> str:
        """Read the Markdown memory files (shared + bot) — picks up manual edits too."""
        chunks: list[str] = []
        for name in ("shared", bot):
            path = self.md_dir / f"{name}.md"
            if path.exists():
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    chunks.append(text)
        joined = "\n\n".join(chunks)
        return joined[-max_chars:]

    def memory_context(self, bot: str) -> str:
        parts: list[str] = []
        md = self.markdown_notes(bot)
        if md:
            parts.append(md)
        db_facts = self.facts(bot)
        if db_facts and not md:
            parts.append("\n".join(f"- {f}" for f in db_facts))
        return "\n\n".join(parts)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
