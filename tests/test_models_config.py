import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from llm_connections import applog, telemetry
from llm_connections.backfill import MODELS
from llm_connections.models_config import resolve_suite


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


class TestExampleFile:
    def test_example_ids_match_models(self):
        root = Path(__file__).resolve().parents[1]
        example = json.loads((root / "scripts" / "models.example.json").read_text())
        ids = [entry["id"] for entry in example["models"]]
        assert ids == list(MODELS)


class TestTelemetryHelpers:
    def test_capture_models_config_failure(self, monkeypatch):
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
