"""Web search hook.

Default provider "duckduckgo" needs no API key (uses DuckDuckGo's Instant Answer API, so
results are lightweight). "brave" and "tavily" use WEB_SEARCH_API_KEY. Falls back to a
stub message on error.
"""
from __future__ import annotations

import httpx

from config import Settings


class WebSearchTool:
    name = "search"
    description = "Search the web. args: query (str)"

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def status(self) -> str:
        p = self.s.web_search_provider
        if p == "duckduckgo":
            return "live"
        if p in {"brave", "tavily"} and self.s.web_search_api_key:
            return "live"
        return "stub"

    async def run(self, query: str = "", **_) -> str:
        query = query.strip()
        if not query:
            return "Usage: /tool search <query>"
        if self.status() == "stub":
            return f"[search stub] provider '{self.s.web_search_provider}' not configured."
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                p = self.s.web_search_provider
                if p == "brave":
                    r = await client.get(
                        "https://api.search.brave.com/res/v1/web/search",
                        params={"q": query, "count": 5},
                        headers={"X-Subscription-Token": self.s.web_search_api_key, "Accept": "application/json"},
                    )
                    r.raise_for_status()
                    res = r.json().get("web", {}).get("results", [])
                    return "\n".join(f"- {x.get('title')}: {x.get('url')}\n  {x.get('description', '')}" for x in res[:5]) or "No results."
                if p == "tavily":
                    r = await client.post(
                        "https://api.tavily.com/search",
                        json={"api_key": self.s.web_search_api_key, "query": query, "max_results": 5},
                    )
                    r.raise_for_status()
                    res = r.json().get("results", [])
                    return "\n".join(f"- {x.get('title')}: {x.get('url')}\n  {x.get('content', '')[:300]}" for x in res) or "No results."
                r = await client.get(
                    "https://api.duckduckgo.com/",
                    params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
                    headers={"User-Agent": "truenas-ai-fleet/1.0"},
                )
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            return f"[search error] {type(exc).__name__}: {exc or repr(exc)}"
        lines = []
        if data.get("AbstractText"):
            lines.append(f"- {data['AbstractText']} ({data.get('AbstractURL', '')})")
        for t in data.get("RelatedTopics", []):
            if "Topics" in t:
                for sub in t["Topics"]:
                    if sub.get("Text"):
                        lines.append(f"- {sub['Text']} ({sub.get('FirstURL', '')})")
            elif t.get("Text"):
                lines.append(f"- {t['Text']} ({t.get('FirstURL', '')})")
            if len(lines) >= 6:
                break
        return "\n".join(lines) if lines else "No instant results (try a more specific query)."
