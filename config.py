"""Configuration for the AI fleet, loaded from .env via python-dotenv."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in _get(name, default).split(",") if x.strip()]


def _bool(name: str, default: bool) -> bool:
    raw = _get(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _path(name: str, default: str) -> Path:
    p = Path(_get(name, default) or default).expanduser()
    return p if p.is_absolute() else ROOT / p


def _pairs(name: str, default: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for item in _list(name, default):
        if ":" in item:
            k, v = item.split(":", 1)
        elif "=" in item:
            k, v = item.split("=", 1)
        else:
            continue
        out[k.strip().lstrip("#").lower()] = v.strip().lower()
    return out


@dataclass
class Settings:
    tz: str = field(default_factory=lambda: _get("TZ", "Asia/Manila") or "Asia/Manila")
    log_level: str = field(default_factory=lambda: _get("LOG_LEVEL", "INFO") or "INFO")
    owner_name: str = field(default_factory=lambda: _get("OWNER_NAME", "YOUR_NAME") or "YOUR_NAME")

    data_dir: Path = field(default_factory=lambda: _path("DATA_DIR", "data"))
    sqlite_path: Path = field(default_factory=lambda: _path("SQLITE_PATH", "data/memory.db"))
    memory_md_dir: Path = field(default_factory=lambda: _path("MEMORY_MD_DIR", "data/memory"))
    history_turns: int = field(default_factory=lambda: int(_get("HISTORY_TURNS", "12") or 12))

    enable_telegram: bool = field(default_factory=lambda: _bool("ENABLE_TELEGRAM", True))

    frontends: str = field(default_factory=lambda: (_get("FRONTENDS", "both") or "both").lower())
    allowed_user_ids: set[str] = field(default_factory=lambda: set(_list("ALLOWED_USER_IDS")))

    discord_token: str = field(default_factory=lambda: _get("DISCORD_BOT_TOKEN"))
    discord_guild_id: str = field(default_factory=lambda: _get("DISCORD_GUILD_ID"))
    telegram_token: str = field(default_factory=lambda: _get("TELEGRAM_BOT_TOKEN"))

    openrouter_api_key: str = field(default_factory=lambda: _get("OPENROUTER_API_KEY"))
    openrouter_base_url: str = field(
        default_factory=lambda: _get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    )
    openrouter_app_name: str = field(default_factory=lambda: _get("OPENROUTER_APP_NAME", "truenas-ai-fleet"))
    gemini_api_key: str = field(default_factory=lambda: _get("GEMINI_API_KEY"))
    gemini_base_url: str = field(
        default_factory=lambda: _get(
            "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"
        )
    )

    default_tier: str = field(default_factory=lambda: (_get("DEFAULT_TIER", "free") or "free").lower())
    free_models: list[str] = field(default_factory=lambda: _list("FREE_MODELS", "nvidia/nemotron-3.5-lightning:free,nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free,google/gemma-4-31b-it:free,openrouter/free"))
    gemini_models: list[str] = field(
        default_factory=lambda: _list("GEMINI_MODELS", "google/gemini-2.5-flash,google/gemini-2.0-flash-001")
    )
    gemini_direct_models: list[str] = field(
        default_factory=lambda: _list("GEMINI_DIRECT_MODELS", "gemini-2.5-flash,gemini-2.0-flash")
    )
    paid_models: list[str] = field(
        default_factory=lambda: _list(
            "PAID_MODELS", "anthropic/claude-sonnet-4.5,deepseek/deepseek-chat,x-ai/grok-4"
        )
    )
    fallback_tiers: list[str] = field(
        # Strict $0 by default: paid models are never used as an automatic fallback.
        default_factory=lambda: [t.lower() for t in _list("FALLBACK_TIERS", "free,gemini") if t.lower() != "paid"]
    )
    bot_tier_overrides: dict[str, str] = field(default_factory=lambda: _pairs("BOT_TIER_OVERRIDES"))

    channel_map: dict[str, str] = field(
        default_factory=lambda: _pairs("CHANNEL_MAP", "main:sora,briefings:keisuke,academics:gaku,coding:ronri,infra:kaku,languages:kenta,roadmap:mirai")
    )
    default_bot: str = field(default_factory=lambda: (_get("DEFAULT_BOT", "sora") or "sora").lower())

    enable_scheduler: bool = field(default_factory=lambda: _bool("ENABLE_SCHEDULER", True))
    morning_checkin_time: str = field(
        default_factory=lambda: _get("MORNING_CHECKIN_TIME", "07:30") or "07:30"
    )
    weekly_review_day: str = field(
        default_factory=lambda: (_get("WEEKLY_REVIEW_DAY", "sun") or "sun").lower()
    )
    weekly_review_time: str = field(
        default_factory=lambda: _get("WEEKLY_REVIEW_TIME", "19:00") or "19:00"
    )

    google_access_token: str = field(default_factory=lambda: _get("GOOGLE_ACCESS_TOKEN"))
    google_calendar_ics_url: str = field(default_factory=lambda: _get("GOOGLE_CALENDAR_ICS_URL"))
    google_calendar_id: str = field(
        default_factory=lambda: _get("GOOGLE_CALENDAR_ID", "primary") or "primary"
    )
    notion_token: str = field(default_factory=lambda: _get("NOTION_TOKEN"))
    web_search_provider: str = field(
        default_factory=lambda: (_get("WEB_SEARCH_PROVIDER", "duckduckgo") or "duckduckgo").lower()
    )
    web_search_api_key: str = field(default_factory=lambda: _get("WEB_SEARCH_API_KEY"))

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self.memory_md_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _is_placeholder(value: str) -> bool:
        return (not value) or value.startswith("your-") or value.endswith("-here")

    def has_discord(self) -> bool:
        return not self._is_placeholder(self.discord_token)

    def has_telegram(self) -> bool:
        return not self._is_placeholder(self.telegram_token)

    def has_openrouter(self) -> bool:
        return not self._is_placeholder(self.openrouter_api_key)

    def has_gemini(self) -> bool:
        return not self._is_placeholder(self.gemini_api_key)

    def summary(self) -> dict[str, object]:
        """Safe summary (never includes secret values)."""
        return {
            "tz": self.tz,
            "sqlite_path": str(self.sqlite_path),
            "memory_md_dir": str(self.memory_md_dir),
            "frontends": self.frontends,
            "discord_token_set": self.has_discord(),
            "telegram_token_set": self.has_telegram(),
            "openrouter_key_set": self.has_openrouter(),
            "gemini_key_set": self.has_gemini(),
            "default_tier": self.default_tier,
            "tiers": {
                "free": self.free_models,
                "gemini": self.gemini_models,
                "gemini_direct": self.gemini_direct_models,
                "paid": self.paid_models,
            },
            "fallback_tiers": self.fallback_tiers,
            "bot_tier_overrides": self.bot_tier_overrides,
            "channel_map": self.channel_map,
            "default_bot": self.default_bot,
            "scheduler": self.enable_scheduler,
        }


def load_settings() -> Settings:
    return Settings()
