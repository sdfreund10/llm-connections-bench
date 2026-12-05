"""Resolve the active model suite from models.json or the in-code fallback."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from llm_connections import log as game_log
from llm_connections.applog import event
from llm_connections.telemetry import capture_models_config_failure

MODELS_FILE = "models.json"


def models_path() -> Path:
    data_dir = os.environ.get("DATA_DIR")
    if data_dir:
        return Path(data_dir) / MODELS_FILE
    return Path(game_log.DATA_DIR) / MODELS_FILE


def resolve_suite(explicit: list[str] | None = None) -> list[str]:
    """Return the active suite: CLI override, models.json, or MODELS."""
    # Deferred: backfill imports this module.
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
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError(f"{MODELS_FILE} models[{i}].id must be a non-empty string")
        model_id = model_id.strip()
        if "/" not in model_id:
            raise ValueError(
                f"{MODELS_FILE} models[{i}].id must be vendor/name, got {model_id!r}"
            )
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
