"""Resolve the active model suite from models.json or the in-code fallback."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from llm_connections.applog import event
from llm_connections.telemetry import (
    capture_models_config_failure,
    capture_suite_budget_warning,
)

MODELS_FILE = "models.json"
DAILY_BUDGET_USD = 0.25
MAX_SUITE_SIZE = 15


def models_path() -> Path:
    from llm_connections import log as game_log

    data_dir = os.environ.get("DATA_DIR")
    if data_dir:
        return Path(data_dir) / MODELS_FILE
    return Path(game_log.DATA_DIR) / MODELS_FILE


def games_log_path() -> Path:
    from llm_connections import log as game_log

    data_dir = os.environ.get("DATA_DIR")
    if data_dir:
        return Path(data_dir) / "games.json"
    return Path(game_log.LOG_FILE)


def resolve_suite(explicit: list[str] | None = None) -> list[str]:
    """Return the active suite: CLI override, models.json, or MODELS."""
    from llm_connections.backfill import MODELS

    if explicit is not None:
        return list(explicit)

    if not os.environ.get("DATA_BUCKET", "").strip():
        return list(MODELS)

    path = models_path()
    try:
        data = json.loads(path.read_text())
        return _parse_models_file(data)
    except FileNotFoundError:
        _report_config_failure(f"{MODELS_FILE} missing at {path}")
        return list(MODELS)
    except json.JSONDecodeError as exc:
        _report_config_failure(f"{MODELS_FILE} is not valid JSON: {exc}")
        return list(MODELS)
    except (TypeError, ValueError) as exc:
        _report_config_failure(str(exc))
        return list(MODELS)
    except OSError as exc:
        _report_config_failure(f"unable to read {MODELS_FILE}: {exc}")
        return list(MODELS)


def log_suite_estimate(suite: list[str], *, stage: str) -> None:
    """Log active model ids and estimated daily cost; warn if over budget."""
    averages = average_cost_by_model()
    known_total = 0.0
    unknown: list[str] = []
    parts: list[str] = []
    for model in suite:
        avg = averages.get(model)
        if avg is None:
            unknown.append(model)
            parts.append(f"{model}=unknown")
        else:
            known_total += avg
            parts.append(f"{model}=${avg:.4f}")

    over_budget = known_total > DAILY_BUDGET_USD
    over_length = len(suite) > MAX_SUITE_SIZE
    level = logging.WARNING if over_budget or over_length else logging.INFO
    message = (
        f"suite estimate models={len(suite)} "
        f"known_daily=${known_total:.4f} "
        f"unknown={len(unknown)} "
        f"[{', '.join(parts)}]"
    )
    if over_budget or over_length:
        triggers: list[str] = []
        if over_budget:
            triggers.append(f"over ${DAILY_BUDGET_USD:.2f}/day")
        if over_length:
            triggers.append(f"over {MAX_SUITE_SIZE} models")
        message = f"suite budget warning ({', '.join(triggers)}): {message}"
        capture_suite_budget_warning(
            model_count=len(suite),
            estimated_daily=known_total,
            over_budget=over_budget,
            over_length=over_length,
        )

    event(message, stage=stage, status="running", level=level)


def average_cost_by_model(log_path: Path | None = None) -> dict[str, float]:
    """Average total_cost per model over completed runs in games.json."""
    path = log_path or games_log_path()
    if not path.exists() or path.stat().st_size == 0:
        return {}

    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}

    if not isinstance(data, dict):
        return {}

    totals: dict[str, list[float]] = {}
    for day in data.values():
        if not isinstance(day, dict):
            continue
        for model, run in day.items():
            if not isinstance(run, dict):
                continue
            if run.get("status") != "completed":
                continue
            cost = run.get("total_cost")
            if not isinstance(cost, (int, float)):
                continue
            totals.setdefault(model, []).append(float(cost))

    return {
        model: sum(costs) / len(costs)
        for model, costs in totals.items()
        if costs
    }


def _parse_models_file(data: Any) -> list[str]:
    if not isinstance(data, dict):
        raise TypeError(f"{MODELS_FILE} root must be an object")
    models = data.get("models")
    if not isinstance(models, list):
        raise TypeError(f"{MODELS_FILE} models must be an array")
    if not models:
        raise ValueError(f"{MODELS_FILE} must have a non-empty models array")

    ids: list[str] = []
    seen: set[str] = set()
    for i, entry in enumerate(models):
        if not isinstance(entry, dict):
            raise TypeError(f"{MODELS_FILE} models[{i}] must be an object")
        model_id = entry.get("id")
        if not isinstance(model_id, str):
            raise TypeError(f"{MODELS_FILE} models[{i}].id must be a string")
        if not model_id.strip():
            raise ValueError(f"{MODELS_FILE} models[{i}].id must be a non-empty string")
        model_id = model_id.strip()
        if "/" not in model_id:
            raise ValueError(
                f"{MODELS_FILE} models[{i}].id must be vendor/name, got {model_id!r}"
            )
        note = entry.get("note")
        if note is not None and not isinstance(note, str):
            raise TypeError(f"{MODELS_FILE} models[{i}].note must be a string when set")
        if model_id in seen:
            raise ValueError(f"{MODELS_FILE} has duplicate id {model_id!r}")
        seen.add(model_id)
        ids.append(model_id)
    return ids


def _report_config_failure(reason: str) -> None:
    event(
        f"models.json unusable — falling back to MODELS: {reason}",
        stage="suite",
        level=logging.WARNING,
        status="failed",
    )
    capture_models_config_failure(reason)
