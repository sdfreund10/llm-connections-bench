"""Backfill Connections runs across a fixed model suite and date range."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from llm_connections.applog import event
from llm_connections.engine import run_game
from llm_connections.log import GameAlreadyCompletedError, has_completed_entry
from llm_connections.models_config import log_suite_estimate, resolve_suite
from llm_connections.telemetry import capture_run_failure

DEFAULT_START = date(2026, 8, 15)
DEFAULT_END = date(2026, 9, 4)

# Fallback suite when models.json is missing/invalid (or DATA_BUCKET unset).
# Live edits: gs://$DATA_BUCKET/models.json — see DEPLOY.md.
MODELS: list[str] = [
    # OpenAI
    # "openai/gpt-4.1-nano",
    "openai/gpt-4.1-mini",
    "openai/gpt-4.1",
    "openai/gpt-5.6-luna",
    "openai/gpt-5.6-sol",
    # Skip gpt-6.2-sol ($2/$10 per 1M) and gpt-6.2-astra until priced in-suite.

    # Anthropic — haiku/sonnet 5.5 passed 2026-12-02 cost probes (~$0.003 / ~$0.014).
    "anthropic/claude-haiku-5.5",
    "anthropic/claude-sonnet-5.5",
    # "anthropic/claude-opus-5.5",

    # Google — no Gemini 4 flash; gemini-flash-latest is still gemini-3.8-flash.
    "google/gemini-3.5-flash-lite",
    "google/gemini-3.7-flash",
    "google/gemini-3.8-flash",
    # Skip gemini-4-neon ($3/$15 per 1M) until priced in-suite.

    # Z.ai — glm-5.3 retired (expensive/slow); skip flashx (~2.5× flash token price).
    "z-ai/glm-5.3-flash",
    # "z-ai/glm-5.3",
    # "z-ai/glm-5.3-flashx",

    # DeepSeek — v4.1-flash-1017 passed probe (~$0.006, ~37s); old 0731 was ~335s.
    "deepseek/deepseek-v4.1-flash-1017",
    # "deepseek/deepseek-v4-flash-0731",

    # xAI — grok-4.7 passed probe (~$0.024).
    "x-ai/grok-4.7",
    # "x-ai/grok-4.3",

    # Qwen — qwen3.8-flash ~933s/game; qwen4-max too expensive ($1.425/$4.275 per 1M).
    # "qwen/qwen3.8-flash",
    # "qwen/qwen4-max",
]

# Promotion ladders (only if entry underperforms)
# OpenAI: gpt-4.1-mini → gpt-4.1 → gpt-5.6-luna → gpt-5.6-sol → gpt-6.2-sol → gpt-6.2-astra
# Anthropic: claude-haiku-5.5 → claude-sonnet-5.5 → claude-opus-5.5
# Google: gemini-3.5-flash-lite → gemini-3.8-flash → gemini-4-hydrogen → gemini-4-neon
# Z.ai: glm-5.3-flash → glm-5.3-flashx → glm-5.4 (glm-5.3 retired)
# DeepSeek: deepseek-v4.1-flash-1017 → deepseek-v4.1-flash → deepseek-v4-pro
# xAI: grok-4.3 → grok-4.7
# Qwen: out of suite (flash too slow; max too expensive)



def run_backfill(
    start: date = DEFAULT_START,
    end: date = DEFAULT_END,
    models: list[str] | None = None,
) -> None:
    if end < start:
        raise ValueError("end date must be on or after start date")

    suite = resolve_suite(models)
    log_suite_estimate(suite, stage="backfill")
    ran = skipped = failed = 0

    for model in suite:
        event(
            "backfill model",
            stage="backfill",
            model=model,
            status="running",
            start=start.isoformat(),
            end=end.isoformat(),
        )
        day = start
        while day <= end:
            if has_completed_entry(day, model):
                event(
                    "skip — entry exists",
                    stage="game",
                    model=model,
                    game_date=day,
                    status="skipped",
                )
                skipped += 1
                day += timedelta(days=1)
                continue

            try:
                event(
                    "running game",
                    stage="game",
                    model=model,
                    game_date=day,
                    status="running",
                )
                run_game(day, model=model, force=False)
                ran += 1
            except GameAlreadyCompletedError as exc:
                event(
                    str(exc),
                    stage="game",
                    model=model,
                    game_date=day,
                    status="skipped",
                )
                skipped += 1
            except Exception as exc: #noqa: BLE001
                failed += 1
                event(
                    f"ERROR for {model}: {exc}",
                    stage="game",
                    level=logging.ERROR,
                    model=model,
                    game_date=day,
                    status="failed",
                )
                capture_run_failure(exc, game_date=day, model=model)
            day += timedelta(days=1)

    event(
        "backfill done",
        stage="backfill",
        status="done" if failed == 0 else "failed",
        ran=ran,
        skipped=skipped,
        failed=failed,
    )
