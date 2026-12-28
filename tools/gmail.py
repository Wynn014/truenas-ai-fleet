"""Gmail hook (read-only).

Stub mode when GOOGLE_ACCESS_TOKEN is empty. Live mode lists recent message subjects via
the Gmail API. It never sends, deletes, labels, or unsubscribes.
"""
from __future__ import annotations

import httpx

from config import Settings


class GmailTool:
    name = "gmail"
    description = "List recent Gmail messages (read-only). args: query (str), limit (int, default 10)"

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def status(self) -> str:
        return "live" if self.s.google_access_token else "stub"

    async def run(self, query: str = "in:inbox", limit: int = 10, **_) -> str:
        if self.status() == "stub":
            return "[gmail stub] GOOGLE_ACCESS_TOKEN not set — no mail data. (read-only hook)"
        headers = {"Authorization": f"Bearer {self.s.google_access_token}"}
        base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.get(base, params={"q": query, "maxResults": int(limit)}, headers=headers)
                r.raise_for_status()
                ids = [m["id"] for m in r.json().get("messages", [])]
                lines = []
                for mid in ids:
                    d = await client.get(
                        f"{base}/{mid}",
                        params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                        headers=headers,
                    )
                    d.raise_for_status()
                    hs = {h["name"]: h["value"] for h in d.json().get("payload", {}).get("headers", [])}
                    lines.append(f"- {hs.get('Date', '?')} | {hs.get('From', '?')} | {hs.get('Subject', '(no subject)')}")
        except Exception as exc:  # noqa: BLE001
            return f"[gmail error] {type(exc).__name__}: {exc}"
        return "\n".join(lines) if lines else "No matching messages."
