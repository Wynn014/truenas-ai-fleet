"""OpenRouter multi-model router with tiers and fallback.

Tiers
- free   : OpenRouter ":free" models (or the "openrouter/free" router)
- gemini : Gemini via OpenRouter; if OPENROUTER_API_KEY is missing but GEMINI_API_KEY is
           set, calls Google's OpenAI-compatible Gemini endpoint directly
- paid   : optional paid Claude / DeepSeek / Grok models on OpenRouter

Fallback: try each model in the chosen tier, then walk FALLBACK_TIERS.
Per-bot tier: BOT_TIER_OVERRIDES (env) > persona.tier > DEFAULT_TIER.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

import logging
import time
from dataclasses import dataclass

from openai import AsyncOpenAI

from config import Settings

log = logging.getLogger(__name__)

TIERS = ("free", "gemini", "paid")
FREE_TIERS = ("free", "gemini")  # tiers allowed as automatic fallbacks (strict $0)
COOLDOWN_SECONDS = 300.0


class RouterError(RuntimeError):
    pass


@dataclass
class RouteResult:
    text: str
    model: str
    tier: str
    provider: str


class ModelRouter:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self._openrouter: AsyncOpenAI | None = None
        self._gemini: AsyncOpenAI | None = None
        if settings.has_openrouter():
            self._openrouter = AsyncOpenAI(
                api_key=settings.openrouter_api_key,
                base_url=settings.openrouter_base_url,
                default_headers={"X-Title": settings.openrouter_app_name},
                timeout=90.0,
                max_retries=1,
            )
        self._cooldown_until: dict[str, float] = {}
        if settings.has_gemini():
            self._gemini = AsyncOpenAI(
                api_key=settings.gemini_api_key,
                base_url=settings.gemini_base_url,
                timeout=90.0,
                max_retries=1,
            )

    @property
    def configured(self) -> bool:
        return bool(self._openrouter or self._gemini)

    def tier_for(self, bot: str, persona_tier: str | None = None, override: str | None = None) -> str:
        for cand in (override, self.s.bot_tier_overrides.get(bot), persona_tier, self.s.default_tier):
            if cand and cand.lower() in TIERS:
                return cand.lower()
        return "free"

    def _candidates(self, tier: str) -> list[tuple[str, str, AsyncOpenAI]]:
        """Return (provider, model, client) candidates for a tier."""
        out: list[tuple[str, str, AsyncOpenAI]] = []
        if tier == "gemini":
            if self._openrouter:
                out += [("openrouter", m, self._openrouter) for m in self.s.gemini_models]
            if self._gemini:
                out += [("gemini", m, self._gemini) for m in self.s.gemini_direct_models]
            return out
        models = self.s.free_models if tier == "free" else self.s.paid_models
        if self._openrouter:
            out += [("openrouter", m, self._openrouter) for m in models]
        return out

    def plan(self, tier: str) -> list[str]:
        """Ordered list of 'tier:provider:model' the router would try (for --check)."""
        order = [tier] + [t for t in self.s.fallback_tiers if t != tier and (tier == "paid" or t in FREE_TIERS)]
        seen: set[str] = set()
        plan: list[str] = []
        for t in order:
            for provider, model, _ in self._candidates(t):
                key = f"{t}:{provider}:{model}"
                if key not in seen:
                    seen.add(key)
                    plan.append(key)
        return plan

    async def complete(
        self,
        messages: list[dict[str, str]],
        tier: str = "free",
        temperature: float = 0.6,
        max_tokens: int = 1500,
        on_chunk: Callable[[str], Awaitable[None]] | None = None,
    ) -> RouteResult:
        if not self.configured:
            raise RouterError(
                "No model API key configured. Set OPENROUTER_API_KEY (or GEMINI_API_KEY) in .env."
            )
        order = [tier] + [t for t in self.s.fallback_tiers if t != tier and (tier == "paid" or t in FREE_TIERS)]
        errors: list[str] = []
        candidates = [(t, provider, model, client) for t in order for provider, model, client in self._candidates(t)]
        now = time.monotonic()
        ready = [c for c in candidates if self._cooldown_until.get(f"{c[1]}:{c[2]}", 0.0) <= now]
        if candidates and not ready:
            # Everything is cooling down: ignore cooldowns rather than fail outright.
            ready = candidates
        skipped = len(candidates) - len(ready)
        if skipped:
            log.info("skipping %d model(s) in failure cooldown", skipped)
        started = time.monotonic()
        for t, provider, model, client in ready:
                key = f"{provider}:{model}"
                try:
                    extra = {"reasoning": {"effort": "none"}} if provider == "openrouter" and "nemotron" in model else None
                    if on_chunk is not None:
                        stream = await client.chat.completions.create(
                            model=model,
                            messages=messages,  # type: ignore[arg-type]
                            temperature=temperature,
                            max_tokens=max_tokens,
                            stream=True,
                            **({"extra_body": extra} if extra else {}),
                        )
                        parts: list[str] = []
                        async for chunk in stream:
                            delta = chunk.choices[0].delta.content if chunk.choices and chunk.choices[0].delta else None
                            if delta:
                                parts.append(delta)
                                await on_chunk("".join(parts))
                        text = "".join(parts).strip()
                    else:
                        resp = await client.chat.completions.create(
                            model=model,
                            messages=messages,  # type: ignore[arg-type]
                            temperature=temperature,
                            max_tokens=max_tokens,
                            **({"extra_body": extra} if extra else {}),
                        )
                        text = (resp.choices[0].message.content or "").strip() if resp.choices else ""
                    if not text:
                        raise RouterError("empty response")
                    self._cooldown_until.pop(key, None)
                    log.info(
                        "model answered: %s (tier=%s, provider=%s, %.1fs)",
                        model, t, provider, time.monotonic() - started,
                    )
                    return RouteResult(text=text, model=model, tier=t, provider=provider)
                except Exception as exc:  # noqa: BLE001 — fall through to the next model
                    self._cooldown_until[key] = time.monotonic() + COOLDOWN_SECONDS
                    log.warning("model %s (%s/%s) failed: %s (cooling down %.0fs)", model, t, provider, exc, COOLDOWN_SECONDS)
                    errors.append(f"{t}/{model}: {type(exc).__name__}: {exc}")
        raise RouterError("All models failed. " + " | ".join(errors[-4:]))
