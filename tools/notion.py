"""Notion hook (read-only search).

Stub mode when NOTION_TOKEN is empty. Live mode searches pages/databases shared with the
integration. It never creates or edits Notion content.
"""
from __future__ import annotations

import httpx

from config import Settings


class NotionTool:
    name = "notion"
    description = "Search Notion pages/databases (read-only). args: query (str)"

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def status(self) -> str:
        return "live" if self.s.notion_token else "stub"

    async def run(self, query: str = "", **_) -> str:
        if self.status() == "stub":
            return "[notion stub] NOTION_TOKEN not set — no Notion data. (read-only hook)"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.post(
                    "https://api.notion.com/v1/search",
                    json={"query": query, "page_size": 10},
                    headers={
                        "Authorization": f"Bearer {self.s.notion_token}",
                        "Notion-Version": "2022-06-28",
                    },
                )
                r.raise_for_status()
                results = r.json().get("results", [])
        except Exception as exc:  # noqa: BLE001
            return f"[notion error] {type(exc).__name__}: {exc}"
        lines = []
        for item in results:
            title = "(untitled)"
            if item.get("object") == "database":
                title = "".join(t.get("plain_text", "") for t in item.get("title", [])) or title
            else:
                for prop in item.get("properties", {}).values():
                    if prop.get("type") == "title":
                        title = "".join(t.get("plain_text", "") for t in prop.get("title", [])) or title
                        break
            lines.append(f"- [{item.get('object')}] {title} — {item.get('url', '')}")
        return "\n".join(lines) if lines else "No Notion results."
