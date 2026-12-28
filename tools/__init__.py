"""Tool registry.

Each tool exposes:
    name, description
    async def run(**kwargs) -> str
    def status() -> str          # "live" or "stub"
Tools are READ-ONLY / draft-only by design: nothing here sends, deletes, or posts.
"""
from __future__ import annotations

from typing import Protocol

from config import Settings

from .gmail import GmailTool
from .google_calendar import GoogleCalendarTool
from .notion import NotionTool
from .web_search import WebSearchTool


class Tool(Protocol):
    name: str
    description: str

    async def run(self, **kwargs) -> str: ...
    def status(self) -> str: ...


def build_registry(settings: Settings) -> dict[str, Tool]:
    tools: list[Tool] = [
        GoogleCalendarTool(settings),
        GmailTool(settings),
        NotionTool(settings),
        WebSearchTool(settings),
    ]
    return {t.name: t for t in tools}


__all__ = ["Tool", "build_registry", "GoogleCalendarTool", "GmailTool", "NotionTool", "WebSearchTool"]
