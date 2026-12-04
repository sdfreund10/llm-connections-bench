import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from llm_connections import applog
from llm_connections.backfill import MODELS
from llm_connections.models_config import (
    average_cost_by_model,
    log_suite_estimate,
    resolve_suite,
)


@pytest.fixture(autouse=True)
def _text_logs(monkeypatch):
    monkeypatch.setenv("LOG_FORMAT", "text")
    monkeypatch.delenv("DATA_BUCKET", raising=False)


def _enable_text_logs() -> None:
    # Call inside the test body so StreamHandler attaches to capsys-wrapped stdout.
    applog.configure_logging(force=True)


def _write_models(path: Path, models: list[dict]) -> None:
    path.write_text(json.dumps({"models": models}))


class TestResolveSuite:
    def test_explicit_list_skips_file(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        _write_models(tmp_path / "models.json", [{"id": "vendor/from-file"}])
        assert resolve_suite(["vendor/cli"]) == ["vendor/cli"]

    def test_no_bucket_uses_models(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DATA_BUCKET", raising=False)
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        _write_models(tmp_path / "models.json", [{"id": "vendor/from-file"}])
        assert resolve_suite(None) == list(MODELS)

    def test_valid_file_wins(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        _write_models(
            tmp_path / "models.json",
            [
                {"id": "openai/gpt-5.6-sol", "note": "added"},
                {"id": "x-ai/grok-4.3"},
            ],
        )
        assert resolve_suite(None) == ["openai/gpt-5.6-sol", "x-ai/grok-4.3"]

    def test_missing_file_falls_back(self, tmp_path, monkeypatch, capsys):
        _enable_text_logs()
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        with patch(
            "llm_connections.models_config.capture_models_config_failure"
        ) as capture:
            assert resolve_suite(None) == list(MODELS)
        capture.assert_called_once()
        assert "falling back" in capsys.readouterr().out

    def test_malformed_json_falls_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        (tmp_path / "models.json").write_text("{not json")
        with patch(
            "llm_connections.models_config.capture_models_config_failure"
        ) as capture:
            assert resolve_suite(None) == list(MODELS)
        capture.assert_called_once()

    def test_empty_models_falls_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        (tmp_path / "models.json").write_text(json.dumps({"models": []}))
        with patch(
            "llm_connections.models_config.capture_models_config_failure"
        ) as capture:
            assert resolve_suite(None) == list(MODELS)
        capture.assert_called_once()

    def test_duplicate_ids_fall_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        _write_models(
            tmp_path / "models.json",
            [{"id": "vendor/a"}, {"id": "vendor/a"}],
        )
        with patch(
            "llm_connections.models_config.capture_models_config_failure"
        ) as capture:
            assert resolve_suite(None) == list(MODELS)
        capture.assert_called_once()

    def test_id_without_slash_falls_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_BUCKET", "bucket")
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        _write_models(tmp_path / "models.json", [{"id": "noslash"}])
        with patch(
            "llm_connections.models_config.capture_models_config_failure"
        ) as capture:
            assert resolve_suite(None) == list(MODELS)
        capture.assert_called_once()


class TestAverageCostAndEstimate:
    def test_averages_completed_costs(self, tmp_path):
        log = {
            "2026-09-01": {
                "vendor/a": {"status": "completed", "total_cost": 0.02},
                "vendor/b": {"status": "in_progress", "total_cost": 0.99},
            },
            "2026-09-02": {
                "vendor/a": {"status": "completed", "total_cost": 0.04},
                "vendor/c": {"status": "completed"},
            },
        }
        path = tmp_path / "games.json"
        path.write_text(json.dumps(log))
        assert average_cost_by_model(path) == {"vendor/a": pytest.approx(0.03)}

    def test_unknown_cost_does_not_block(self, tmp_path, monkeypatch, capsys):
        _enable_text_logs()
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        (tmp_path / "games.json").write_text("{}")
        with patch(
            "llm_connections.models_config.capture_suite_budget_warning"
        ) as capture:
            log_suite_estimate(["vendor/new"], stage="nightly")
        capture.assert_not_called()
        out = capsys.readouterr().out
        assert "vendor/new=unknown" in out
        assert "suite budget warning" not in out

    def test_over_budget_logs_and_sends_sentry(self, tmp_path, monkeypatch, capsys):
        _enable_text_logs()
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        log = {
            "2026-09-01": {
                "vendor/a": {"status": "completed", "total_cost": 0.20},
                "vendor/b": {"status": "completed", "total_cost": 0.10},
            }
        }
        (tmp_path / "games.json").write_text(json.dumps(log))
        with patch(
            "llm_connections.models_config.capture_suite_budget_warning"
        ) as capture:
            log_suite_estimate(["vendor/a", "vendor/b"], stage="nightly")
        capture.assert_called_once()
        kwargs = capture.call_args.kwargs
        assert kwargs["over_budget"] is True
        assert kwargs["over_length"] is False
        assert kwargs["model_count"] == 2
        assert kwargs["estimated_daily"] == pytest.approx(0.30)
        assert "suite budget warning" in capsys.readouterr().out

    def test_over_length_logs_and_sends_sentry(self, tmp_path, monkeypatch, capsys):
        _enable_text_logs()
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        (tmp_path / "games.json").write_text("{}")
        suite = [f"vendor/m{i}" for i in range(16)]
        with patch(
            "llm_connections.models_config.capture_suite_budget_warning"
        ) as capture:
            log_suite_estimate(suite, stage="backfill")
        capture.assert_called_once()
        assert capture.call_args.kwargs["over_length"] is True
        assert "over 15 models" in capsys.readouterr().out

    def test_inside_limits_skips_sentry(self, tmp_path, monkeypatch, capsys):
        _enable_text_logs()
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        log = {
            "2026-09-01": {
                "vendor/a": {"status": "completed", "total_cost": 0.01},
            }
        }
        (tmp_path / "games.json").write_text(json.dumps(log))
        with patch(
            "llm_connections.models_config.capture_suite_budget_warning"
        ) as capture:
            log_suite_estimate(["vendor/a"], stage="nightly")
        capture.assert_not_called()
        assert "suite budget warning" not in capsys.readouterr().out


class TestExampleFile:
    def test_example_ids_match_models(self):
        root = Path(__file__).resolve().parents[1]
        example = json.loads((root / "scripts" / "models.example.json").read_text())
        ids = [entry["id"] for entry in example["models"]]
        assert ids == list(MODELS)


class TestTelemetryHelpers:
    def test_capture_models_config_failure(self, monkeypatch):
        from llm_connections import telemetry

        monkeypatch.setenv("SENTRY_DSN", "https://key@example.com/1")
        scope = MagicMock()
        scope.__enter__ = MagicMock(return_value=scope)
        scope.__exit__ = MagicMock(return_value=False)
        with (
            patch("llm_connections.telemetry.sentry_sdk.new_scope", return_value=scope),
            patch("llm_connections.telemetry.sentry_sdk.capture_message") as capture,
        ):
            telemetry.capture_models_config_failure("bad json")
        scope.set_tag.assert_called_once_with("stage", "models_config")
        capture.assert_called_once_with(
            "models.json unusable: bad json",
            level="error",
        )

    def test_capture_suite_budget_warning(self, monkeypatch):
        from llm_connections import telemetry

        monkeypatch.setenv("SENTRY_DSN", "https://key@example.com/1")
        scope = MagicMock()
        scope.__enter__ = MagicMock(return_value=scope)
        scope.__exit__ = MagicMock(return_value=False)
        with (
            patch("llm_connections.telemetry.sentry_sdk.new_scope", return_value=scope),
            patch("llm_connections.telemetry.sentry_sdk.capture_message") as capture,
        ):
            telemetry.capture_suite_budget_warning(
                model_count=16,
                estimated_daily=0.3,
                over_budget=True,
                over_length=True,
            )
        scope.set_tag.assert_any_call("stage", "suite_budget")
        scope.set_tag.assert_any_call("suite_budget_trigger", "cost+length")
        capture.assert_called_once()
        assert capture.call_args.kwargs["level"] == "warning"
