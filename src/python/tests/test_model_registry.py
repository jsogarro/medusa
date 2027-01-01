"""Tests for MLflow model registry."""

from __future__ import annotations

import json as _json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import parse_qs as _parse_qs
from urllib.parse import urlsplit as _urlsplit

import pandas as pd
import pytest

from medusa.models.registry import ModelRegistry

if TYPE_CHECKING:
    import mlflow
    import mlflow.sklearn as mlflow_sklearn
    from mlflow.tracking import MlflowClient

    HAS_MLFLOW: bool = True
else:
    try:
        import mlflow
        import mlflow.sklearn as mlflow_sklearn
        from mlflow.tracking import MlflowClient

        HAS_MLFLOW = True
    except ImportError:
        HAS_MLFLOW = False


@pytest.fixture
def temp_mlruns() -> Iterator[str]:
    """Create temporary MLflow tracking directory."""
    with TemporaryDirectory() as tmpdir:
        yield tmpdir


@pytest.fixture
def mock_model() -> dict:
    """Create a mock model (simple dict for testing)."""
    return {"model_type": "mock", "version": "1.0"}


@pytest.mark.skipif(not HAS_MLFLOW, reason="MLflow not installed")
class TestModelRegistry:
    """Test suite for ModelRegistry."""

    def test_init(self, temp_mlruns: str) -> None:
        """Test registry initialization."""
        registry = ModelRegistry(
            experiment_name="test_experiment",
            tracking_uri=temp_mlruns,
        )

        expected_uri = f"sqlite:///{(Path(temp_mlruns).resolve() / 'mlflow.db').as_posix()}"
        assert registry.experiment_name == "test_experiment"
        assert registry.tracking_uri == expected_uri
        assert registry.experiment_id is not None

    def test_log_training_run(self, temp_mlruns: str, mock_model: dict) -> None:
        """Test logging a training run."""
        registry = ModelRegistry(
            experiment_name="test_log_run",
            tracking_uri=temp_mlruns,
        )

        params = {"learning_rate": 0.001, "batch_size": 64}
        metrics = {"train_loss": 0.5, "val_sharpe": 1.2}
        tags = {"strategy": "sma_crossover"}

        run_id = registry.log_training_run(
            model=mock_model,
            params=params,
            metrics=metrics,
            tags=tags,
        )

        assert isinstance(run_id, str)
        assert len(run_id) > 0

        # Verify run was logged
        runs = mlflow.search_runs(experiment_ids=[registry.experiment_id])
        assert len(runs) == 1
        assert runs.iloc[0]["params.learning_rate"] == "0.001"
        assert runs.iloc[0]["metrics.train_loss"] == 0.5

    def test_log_artifact_from_dict(self, temp_mlruns: str) -> None:
        """Test logging dictionary as JSON artifact."""
        registry = ModelRegistry(
            experiment_name="test_artifact",
            tracking_uri=temp_mlruns,
        )

        data = {"config": "value", "nested": {"key": 123}}

        with mlflow.start_run() as active:
            run_id = active.info.run_id
            registry.log_artifact_from_dict(data, "config.json", run_id=run_id)

        # Verify artifact was logged
        client = MlflowClient(tracking_uri=registry.tracking_uri)
        artifacts = client.list_artifacts(run_id)
        assert len(artifacts) > 0
        assert any(a.path == "config.json" for a in artifacts)

    def test_compare_runs_empty(self, temp_mlruns: str) -> None:
        """Test comparing runs when no runs exist."""
        registry = ModelRegistry(
            experiment_name="test_empty_compare",
            tracking_uri=temp_mlruns,
        )

        result = registry.compare_runs()

        assert isinstance(result, pd.DataFrame)
        assert len(result) == 0

    def test_compare_runs_with_data(self, temp_mlruns: str, mock_model: dict) -> None:
        """Test comparing multiple runs."""
        registry = ModelRegistry(
            experiment_name="test_compare",
            tracking_uri=temp_mlruns,
        )

        # Log multiple runs
        for i in range(3):
            registry.log_training_run(
                model=mock_model,
                params={"lr": 0.001 * (i + 1)},
                metrics={"sharpe_ratio": 1.0 + i * 0.1},
            )

        result = registry.compare_runs(metric="sharpe_ratio")

        assert isinstance(result, pd.DataFrame)
        assert len(result) == 3
        assert "run_id" in result.columns
        assert "metrics.sharpe_ratio" in result.columns
        # Should be sorted descending by sharpe_ratio
        assert result["metrics.sharpe_ratio"].iloc[0] >= result["metrics.sharpe_ratio"].iloc[1]

    def test_list_registered_models_empty(self, temp_mlruns: str) -> None:
        """Test listing registered models when none exist."""
        registry = ModelRegistry(
            experiment_name="test_list_empty",
            tracking_uri=temp_mlruns,
        )

        result = registry.list_registered_models()

        assert isinstance(result, pd.DataFrame)
        # May have columns even if empty
        if not result.empty:
            assert "name" in result.columns

    def test_delete_experiment(self, temp_mlruns: str) -> None:
        """Test deleting an experiment."""
        registry = ModelRegistry(
            experiment_name="test_delete",
            tracking_uri=temp_mlruns,
        )

        exp_id = registry.experiment_id

        # Delete experiment
        registry.delete_experiment(exp_id)

        # Verify experiment was deleted
        client = MlflowClient(tracking_uri=registry.tracking_uri)
        exp = client.get_experiment(exp_id)
        assert exp.lifecycle_stage == "deleted"

    def test_init_default_tracking_uri_works(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)

        registry = ModelRegistry(experiment_name="test_default_uri")

        assert registry.tracking_uri.startswith("sqlite:///")
        assert registry.experiment_id is not None
        assert (tmp_path / "mlflow.db").exists()

    def test_init_file_uri_normalized_to_sqlite(self, tmp_path: Path, mock_model: dict) -> None:
        store_dir = tmp_path / "file_store"
        registry = ModelRegistry(
            experiment_name="test_file_uri",
            tracking_uri=store_dir.as_uri(),
        )

        expected_uri = f"sqlite:///{(store_dir.resolve() / 'mlflow.db').as_posix()}"
        assert registry.tracking_uri == expected_uri

        run_id = registry.log_training_run(
            model=mock_model,
            params={"lr": 0.01},
            metrics={"sharpe": 1.5},
        )
        assert isinstance(run_id, str)
        assert len(run_id) > 0

    def test_init_explicit_sqlite_uri_colocates_artifacts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cwd_dir = tmp_path / "cwd"
        cwd_dir.mkdir()
        monkeypatch.chdir(cwd_dir)

        store_dir = tmp_path / "store"
        explicit_uri = f"sqlite:///{(store_dir / 'custom.db').resolve().as_posix()}"
        registry = ModelRegistry(
            experiment_name="test_explicit_sqlite",
            tracking_uri=explicit_uri,
        )

        assert registry.tracking_uri == explicit_uri
        with mlflow.start_run() as active:
            run_id = active.info.run_id
            registry.log_artifact_from_dict({"ok": True}, "meta.json", run_id=run_id)

        client = MlflowClient(tracking_uri=explicit_uri)
        assert any(a.path == "meta.json" for a in client.list_artifacts(run_id))
        assert not (cwd_dir / "mlruns").exists()

    @pytest.mark.parametrize(
        "remote_uri",
        [
            "http://127.0.0.1:5000",
            "https://mlflow.example.com",
            "postgresql://user:pass@localhost:5432/mlflow",
            "databricks",
            "databricks://prod",
            "sqlite:///:memory:",
        ],
    )
    def test_remote_and_memory_uris_preserved(
        self,
        remote_uri: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        import medusa.models.registry as registry_mod

        seen: dict[str, object] = {}

        class _FakeClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                seen["client_uri"] = tracking_uri
                seen["registry_uri"] = registry_uri

            def get_experiment_by_name(self, name: str) -> None:
                return None

            def create_experiment(self, name: str, artifact_location: str | None = None) -> str:
                seen["artifact_location"] = artifact_location
                return "exp-1"

            def get_experiment(self, exp_id: str) -> SimpleNamespace:
                return SimpleNamespace(experiment_id=exp_id)

        monkeypatch.setattr(
            registry_mod.mlflow,
            "set_tracking_uri",
            lambda uri: seen.setdefault("tracking_uri", uri),
        )
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        monkeypatch.setattr(registry_mod, "MlflowClient", _FakeClient)

        registry = ModelRegistry(experiment_name="remote_exp", tracking_uri=remote_uri)

        assert registry.tracking_uri == remote_uri
        assert seen["tracking_uri"] == remote_uri
        assert seen["client_uri"] == remote_uri
        assert seen["registry_uri"] == remote_uri
        assert seen["artifact_location"] is None

    def test_existing_file_store_stops_with_migration_instruction(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legacy_dir = tmp_path / "legacy_mlruns"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "alpha", "0.5")
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.7)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="legacy_exp", tracking_uri=str(legacy_dir))

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not (legacy_dir / "mlflow.db").exists()

    def test_existing_file_store_preserves_history_when_opt_in_enabled(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legacy_dir = tmp_path / "legacy_mlruns_opt_in"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "alpha", "0.5")
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.7)

        registry = ModelRegistry(experiment_name="legacy_exp", tracking_uri=str(legacy_dir))

        assert not (legacy_dir / "mlflow.db").exists()
        runs = registry.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.alpha"] == "0.5"
        assert runs.iloc[0]["metrics.sharpe"] == 1.7

    def test_init_redacts_credentials_and_query_params_in_logs(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        from loguru import logger

        import medusa.models.registry as registry_mod

        class _FakeClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri
                self.registry_uri = registry_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace:
                return SimpleNamespace(experiment_id="exp-1")

        monkeypatch.setattr(registry_mod.mlflow, "set_tracking_uri", lambda _uri: None)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        monkeypatch.setattr(registry_mod, "MlflowClient", _FakeClient)

        secret_uri = (
            "postgresql://dbuser:s3cr3t_pw@mlflow.internal:5432/tracking"
            "?token=tok_999&sslmode=require"
        )
        messages: list[str] = []
        sink_id = logger.add(messages.append)
        try:
            registry = ModelRegistry(experiment_name="secure_exp", tracking_uri=secret_uri)
        finally:
            logger.remove(sink_id)

        logged = "\n".join(messages)
        assert registry.tracking_uri == secret_uri
        assert "postgresql://mlflow.internal:5432/tracking" in logged
        assert "dbuser" not in logged
        assert "s3cr3t_pw" not in logged
        assert "tok_999" not in logged
        assert "token=" not in logged

    def test_create_experiment_race_recovers_winning_id(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        from mlflow.exceptions import MlflowException
        from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS

        import medusa.models.registry as registry_mod

        lookups = 0

        class _RacingClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri
                self.registry_uri = registry_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace | None:
                nonlocal lookups
                lookups += 1
                if lookups == 1:
                    return None
                return SimpleNamespace(experiment_id="winning-42")

            def create_experiment(self, name: str, artifact_location: str | None = None) -> str:
                raise MlflowException(
                    "Experiment already exists", error_code=RESOURCE_ALREADY_EXISTS
                )

        monkeypatch.setattr(registry_mod.mlflow, "set_tracking_uri", lambda _uri: None)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        monkeypatch.setattr(registry_mod, "MlflowClient", _RacingClient)

        registry = ModelRegistry(experiment_name="raced_exp", tracking_uri="http://127.0.0.1:5000")

        assert registry.experiment_id == "winning-42"
        assert lookups == 2

    def test_create_experiment_non_conflict_mlflow_error_propagates(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from mlflow.exceptions import MlflowException
        from mlflow.protos.databricks_pb2 import PERMISSION_DENIED

        import medusa.models.registry as registry_mod

        class _DeniedClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri
                self.registry_uri = registry_uri

            def get_experiment_by_name(self, name: str) -> None:
                return None

            def create_experiment(self, name: str, artifact_location: str | None = None) -> str:
                raise MlflowException("Permission denied", error_code=PERMISSION_DENIED)

        monkeypatch.setattr(registry_mod.mlflow, "set_tracking_uri", lambda _uri: None)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        monkeypatch.setattr(registry_mod, "MlflowClient", _DeniedClient)

        with pytest.raises(MlflowException, match="Permission denied"):
            ModelRegistry(experiment_name="denied_exp", tracking_uri="http://127.0.0.1:5000")

    def test_file_uri_single_decodes_literal_percent_encoding(self, tmp_path: Path) -> None:
        from urllib.parse import quote

        store_dir = tmp_path / "literal%20dir"
        registry = ModelRegistry(
            experiment_name="test_percent_uri",
            tracking_uri=store_dir.as_uri(),
        )

        expected_uri = (
            f"sqlite:///{quote((store_dir.resolve() / 'mlflow.db').as_posix(), safe='/:')}"
        )
        assert registry.tracking_uri == expected_uri
        assert (store_dir / "mlflow.db").exists()
        assert not (tmp_path / "literal dir").exists()

    def test_file_uri_with_localhost_authority_accepted(self, tmp_path: Path) -> None:
        store_dir = (tmp_path / "localhost_store").resolve()
        registry = ModelRegistry(
            experiment_name="test_localhost_file_uri",
            tracking_uri=f"file://localhost{store_dir.as_posix()}",
        )

        expected_uri = f"sqlite:///{(store_dir / 'mlflow.db').as_posix()}"
        assert registry.tracking_uri == expected_uri
        assert registry.experiment_id is not None

    def test_file_uri_with_remote_host_authority_rejected(self) -> None:
        with pytest.raises(ValueError, match="remote-host"):
            ModelRegistry(
                experiment_name="test_remote_file_uri",
                tracking_uri="file://remote-host/share/mlruns",
            )

    @pytest.mark.parametrize(
        "uri_with_creds",
        [
            "file://alice:s3cr3t_pw@remote-host/share/mlruns",
            "file://alice:s3cr3t_pw@localhost/tmp/mlruns",
            "file://alice@remote-host/share/mlruns",
        ],
    )
    def test_file_uri_with_credentials_rejected_without_leaking_secrets(
        self,
        uri_with_creds: str,
    ) -> None:
        with pytest.raises(ValueError) as exc_info:
            ModelRegistry(
                experiment_name="test_cred_file_uri",
                tracking_uri=uri_with_creds,
            )

        message = str(exc_info.value)
        assert "alice" not in message
        assert "s3cr3t_pw" not in message

    @staticmethod
    def _migrate_filestore_manually(source_dir: Path, db_path: Path) -> None:
        from urllib.parse import quote

        from mlflow.store.fs2db import migrate

        target_uri = f"sqlite:///{quote(db_path.resolve().as_posix(), safe='/:')}"
        migrate(source_dir, target_uri, progress=False)

    @staticmethod
    def _assert_no_unsafe_shell_migration_command(message: str) -> None:
        assert "rm -f" not in message
        assert "mv -f" not in message
        assert "&&" not in message
        assert "mlflow migrate-filestore" not in message
        assert "`" not in message

    def test_default_init_stops_on_legacy_cwd_mlruns_and_migrates_cleanly(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        legacy_dir = tmp_path / "mlruns"
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("default_legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "beta", "0.25")
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.9)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="default_legacy_exp")

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not (tmp_path / "mlflow.db").exists()

        self._migrate_filestore_manually(legacy_dir, tmp_path / "mlflow.db")

        with pytest.raises(ValueError, match="Manual migration is required") as mixed_exc:
            ModelRegistry(experiment_name="default_legacy_exp")
        self._assert_no_unsafe_shell_migration_command(str(mixed_exc.value))

        self._remove_legacy_store_entries(legacy_dir, is_default_cwd=True)

        migrated = ModelRegistry(experiment_name="default_legacy_exp")
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.beta"] == "0.25"
        assert runs.iloc[0]["metrics.sharpe"] == 1.9

    def test_default_init_preserves_legacy_cwd_mlruns_when_opt_in_enabled(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        legacy_dir = tmp_path / "mlruns"
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("default_opt_in_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "gamma", "0.75")
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.1)

        registry = ModelRegistry(experiment_name="default_opt_in_exp")

        assert not (tmp_path / "mlflow.db").exists()
        runs = registry.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.gamma"] == "0.75"
        assert runs.iloc[0]["metrics.sharpe"] == 2.1

    def test_explicit_space_path_fails_closed_and_opens_after_manual_migration(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legacy_dir = tmp_path / "my legacy mlruns"
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("space_legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "window", "20")
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.4)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="space_legacy_exp", tracking_uri=str(legacy_dir))

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not (legacy_dir / "mlflow.db").exists()

        self._migrate_filestore_manually(legacy_dir, legacy_dir / "mlflow.db")
        assert (legacy_dir / "mlflow.db").exists()

        with pytest.raises(ValueError, match="Manual migration is required") as mixed_exc:
            ModelRegistry(experiment_name="space_legacy_exp", tracking_uri=str(legacy_dir))
        self._assert_no_unsafe_shell_migration_command(str(mixed_exc.value))

        self._remove_legacy_store_entries(legacy_dir, is_default_cwd=False)

        migrated = ModelRegistry(experiment_name="space_legacy_exp", tracking_uri=str(legacy_dir))
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.window"] == "20"
        assert runs.iloc[0]["metrics.sharpe"] == 2.4

    @pytest.mark.parametrize("use_default", [True, False])
    def test_corrupt_legacy_run_fails_closed_until_fixed_and_migrated(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        use_default: bool,
    ) -> None:
        import shutil

        if use_default:
            monkeypatch.chdir(tmp_path)
            legacy_dir = tmp_path / "mlruns"
            final_db = tmp_path / "mlflow.db"
            tracking_uri: str | None = None
        else:
            legacy_dir = tmp_path / "my broken runs"
            final_db = legacy_dir / "mlflow.db"
            tracking_uri = str(legacy_dir)

        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("broken_migration_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.5)

        self._migrate_filestore_manually(legacy_dir, final_db)

        bad_run = legacy_dir / exp_id / "corrupt_run"
        bad_run.mkdir()
        (bad_run / "meta.yaml").write_text(":::[broken yaml", encoding="utf-8")

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="broken_migration_exp", tracking_uri=tracking_uri)
        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        shutil.rmtree(bad_run)

        with pytest.raises(ValueError, match="Manual migration is required") as mixed_exc:
            ModelRegistry(experiment_name="broken_migration_exp", tracking_uri=tracking_uri)
        self._assert_no_unsafe_shell_migration_command(str(mixed_exc.value))

        self._remove_legacy_store_entries(legacy_dir, is_default_cwd=use_default)

        migrated = ModelRegistry(experiment_name="broken_migration_exp", tracking_uri=tracking_uri)
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["metrics.sharpe"] == 1.5

    @pytest.mark.parametrize("use_default", [True, False])
    def test_failed_direct_migration_schema_only_db_still_fails_closed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        use_default: bool,
    ) -> None:
        from mlflow.store.tracking.sqlalchemy_store import SqlAlchemyStore

        if use_default:
            monkeypatch.chdir(tmp_path)
            legacy_dir = tmp_path / "mlruns"
            final_db = tmp_path / "mlflow.db"
            tracking_uri: str | None = None
        else:
            legacy_dir = tmp_path / "explicit legacy"
            final_db = legacy_dir / "mlflow.db"
            tracking_uri = str(legacy_dir)

        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("schema_only_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "alpha", "0.5")
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.8)

        SqlAlchemyStore(
            f"sqlite:///{final_db.resolve().as_posix()}",
            (final_db.parent / "artifacts").resolve().as_uri(),
        )
        assert final_db.exists()

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="schema_only_exp", tracking_uri=tracking_uri)
        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        registry = ModelRegistry(experiment_name="schema_only_exp", tracking_uri=tracking_uri)
        runs = registry.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.alpha"] == "0.5"
        assert runs.iloc[0]["metrics.sharpe"] == 1.8

    @pytest.mark.parametrize("use_default", [True, False])
    def test_stale_staging_with_sqlite_only_run_fails_closed_without_overwrite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        use_default: bool,
        mock_model: dict,
    ) -> None:
        if use_default:
            monkeypatch.chdir(tmp_path)
            legacy_dir = tmp_path / "mlruns"
            final_db = tmp_path / "mlflow.db"
            tracking_uri: str | None = None
        else:
            legacy_dir = tmp_path / "explicit_stale"
            final_db = legacy_dir / "mlflow.db"
            tracking_uri = str(legacy_dir)

        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("stale_staging_exp")
        legacy_run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(legacy_run.info.run_id, "sharpe", 1.2)

        self._migrate_filestore_manually(legacy_dir, final_db)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        sqlite_uri = f"sqlite:///{final_db.resolve().as_posix()}"
        migrated = ModelRegistry(experiment_name="stale_staging_exp", tracking_uri=sqlite_uri)
        sqlite_only_run_id = migrated.log_training_run(
            model=mock_model,
            params={"source": "sqlite_only"},
            metrics={"sharpe": 2.9},
        )

        staging_db = final_db.with_name(f"{final_db.name}.migrating")
        staging_db.write_bytes(b"stale-staging-artifact")

        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="stale_staging_exp", tracking_uri=tracking_uri)

        msg = str(exc_info.value)
        self._assert_no_unsafe_shell_migration_command(msg)
        assert "migrating" in msg
        assert "overwrite" in msg.lower()
        assert staging_db.read_bytes() == b"stale-staging-artifact"

        client = MlflowClient(tracking_uri=migrated.tracking_uri)
        preserved = client.get_run(sqlite_only_run_id)
        assert preserved.data.params["source"] == "sqlite_only"
        assert preserved.data.metrics["sharpe"] == 2.9
        assert client.get_run(legacy_run.info.run_id).data.metrics["sharpe"] == 1.2

    def test_stale_staging_without_legacy_dir_still_fails_closed(
        self,
        tmp_path: Path,
        mock_model: dict,
    ) -> None:
        store_dir = tmp_path / "sqlite_only_store"
        reg = ModelRegistry(experiment_name="sqlite_only_exp", tracking_uri=str(store_dir))
        run_id = reg.log_training_run(
            model=mock_model,
            params={"only": "sqlite"},
            metrics={"sharpe": 3.1},
        )

        staging_db = store_dir / "mlflow.db.migrating"
        staging_db.write_bytes(b"leftover")

        with pytest.raises(ValueError, match="migrating") as exc_info:
            ModelRegistry(experiment_name="sqlite_only_exp", tracking_uri=str(store_dir))

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert staging_db.read_bytes() == b"leftover"
        client = MlflowClient(tracking_uri=reg.tracking_uri)
        assert client.get_run(run_id).data.metrics["sharpe"] == 3.1

    @pytest.mark.parametrize("use_default", [True, False])
    def test_substituted_run_uuid_with_equal_counts_fails_closed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        use_default: bool,
    ) -> None:
        import sqlite3

        if use_default:
            monkeypatch.chdir(tmp_path)
            legacy_dir = tmp_path / "mlruns"
            final_db = tmp_path / "mlflow.db"
            tracking_uri: str | None = None
        else:
            legacy_dir = tmp_path / "equal_count_legacy"
            final_db = legacy_dir / "mlflow.db"
            tracking_uri = str(legacy_dir)

        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("equal_count_exp")
        legacy_run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(legacy_run.info.run_id, "sharpe", 1.6)

        self._migrate_filestore_manually(legacy_dir, final_db)

        substituted_uuid = "a" * 32
        assert substituted_uuid != legacy_run.info.run_id
        with sqlite3.connect(final_db) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(
                "UPDATE runs SET run_uuid = ? WHERE run_uuid = ?",
                (substituted_uuid, legacy_run.info.run_id),
            )
            conn.execute(
                "UPDATE metrics SET run_uuid = ? WHERE run_uuid = ?",
                (substituted_uuid, legacy_run.info.run_id),
            )
            conn.execute(
                "UPDATE latest_metrics SET run_uuid = ? WHERE run_uuid = ?",
                (substituted_uuid, legacy_run.info.run_id),
            )
            conn.execute(
                "UPDATE tags SET run_uuid = ? WHERE run_uuid = ?",
                (substituted_uuid, legacy_run.info.run_id),
            )
            conn.commit()
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="equal_count_exp", tracking_uri=tracking_uri)
        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        with sqlite3.connect(final_db) as conn:
            db_uuids = {row[0] for row in conn.execute("SELECT run_uuid FROM runs").fetchall()}
        assert db_uuids == {substituted_uuid}

    @pytest.mark.parametrize("use_default", [True, False])
    @pytest.mark.parametrize("with_run", [True, False])
    def test_deleted_legacy_experiment_in_trash_fails_closed_until_migrated(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        use_default: bool,
        with_run: bool,
    ) -> None:
        import sqlite3

        if use_default:
            monkeypatch.chdir(tmp_path)
            legacy_dir = tmp_path / "mlruns"
            final_db = tmp_path / "mlflow.db"
            tracking_uri: str | None = None
        else:
            legacy_dir = tmp_path / "trash_legacy"
            final_db = legacy_dir / "mlflow.db"
            tracking_uri = str(legacy_dir)

        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        active_exp_id = legacy_client.create_experiment("active_exp")
        active_run = legacy_client.create_run(active_exp_id)
        legacy_client.log_metric(active_run.info.run_id, "sharpe", 1.4)

        deleted_exp_id = legacy_client.create_experiment("deleted_exp")
        deleted_run_id: str | None = None
        if with_run:
            deleted_run = legacy_client.create_run(deleted_exp_id)
            deleted_run_id = deleted_run.info.run_id
            legacy_client.log_metric(deleted_run_id, "sharpe", 0.8)
        legacy_client.delete_experiment(deleted_exp_id)

        assert (legacy_dir / ".trash" / deleted_exp_id / "meta.yaml").is_file()

        self._migrate_filestore_manually(legacy_dir, final_db)

        # Remove the deleted experiment (and its run) from SQLite to simulate an incomplete DB
        with sqlite3.connect(final_db) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            if deleted_run_id is not None:
                conn.execute("DELETE FROM metrics WHERE run_uuid = ?", (deleted_run_id,))
                conn.execute("DELETE FROM latest_metrics WHERE run_uuid = ?", (deleted_run_id,))
                conn.execute("DELETE FROM tags WHERE run_uuid = ?", (deleted_run_id,))
                conn.execute("DELETE FROM runs WHERE run_uuid = ?", (deleted_run_id,))
            conn.execute("DELETE FROM experiments WHERE experiment_id = ?", (int(deleted_exp_id),))
            conn.commit()

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="active_exp", tracking_uri=tracking_uri)
        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        final_db.unlink()
        self._migrate_filestore_manually(legacy_dir, final_db)

        with pytest.raises(ValueError, match="Manual migration is required") as mixed_exc:
            ModelRegistry(experiment_name="active_exp", tracking_uri=tracking_uri)
        self._assert_no_unsafe_shell_migration_command(str(mixed_exc.value))

        self._remove_legacy_store_entries(legacy_dir, is_default_cwd=use_default)

        migrated = ModelRegistry(experiment_name="active_exp", tracking_uri=tracking_uri)
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["metrics.sharpe"] == 1.4

        client = MlflowClient(tracking_uri=migrated.tracking_uri)
        deleted_exp = client.get_experiment(deleted_exp_id)
        assert deleted_exp.lifecycle_stage == "deleted"
        if deleted_run_id is not None:
            assert client.get_run(deleted_run_id).data.metrics["sharpe"] == 0.8

    def test_missing_legacy_registered_model_fails_closed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import sqlite3

        legacy_dir = tmp_path / "models_legacy"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("models_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.5)
        legacy_client.create_registered_model("legacy_alpha_model")

        final_db = legacy_dir / "mlflow.db"
        self._migrate_filestore_manually(legacy_dir, final_db)

        with sqlite3.connect(final_db) as conn:
            conn.execute("DELETE FROM registered_models WHERE name = ?", ("legacy_alpha_model",))
            conn.commit()

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="models_exp", tracking_uri=str(legacy_dir))
        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

    def test_concurrent_first_use_initializes_sqlite_cleanly(self, tmp_path: Path) -> None:
        import fcntl
        import subprocess
        import sys
        import time

        store_dir = tmp_path / "concurrent_first_use"
        store_dir.mkdir()
        ready_dir = tmp_path / "ready"
        ready_dir.mkdir()
        go_file = tmp_path / "go"
        lock_path = store_dir / ".mlflow.db.init.lock"

        script = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from medusa.models.registry import ModelRegistry\n"
            f"Path({str(ready_dir)!r}, sys.argv[1]).write_text('ready')\n"
            f"go = Path({str(go_file)!r})\n"
            "while not go.exists():\n"
            "    time.sleep(0.002)\n"
            f"reg = ModelRegistry(experiment_name='shared_first_use', tracking_uri={str(store_dir)!r})\n"
            "print(f'{time.monotonic():.6f} {reg.experiment_id}')\n"
        )
        worker_count = 3
        with lock_path.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                procs = [
                    subprocess.Popen(
                        [sys.executable, "-c", script, str(idx)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    for idx in range(worker_count)
                ]
                deadline = time.monotonic() + 90.0
                while len(list(ready_dir.iterdir())) < worker_count:
                    assert time.monotonic() < deadline, "Concurrent worker setup timed out"
                    time.sleep(0.02)
                go_file.write_text("go")
                time.sleep(0.25)
                for proc in procs:
                    assert proc.poll() is None, (
                        "Child initialized SQLite without waiting for the cross-process init lock"
                    )
                released_at = time.monotonic()
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

        exp_ids: list[str] = []
        for proc in procs:
            out, err = proc.communicate(timeout=90)
            assert proc.returncode == 0, f"Concurrent init failed:\n{err}"
            finished_at_str, exp_id = out.strip().splitlines()[-1].split()
            assert float(finished_at_str) >= released_at
            exp_ids.append(exp_id)

        assert len(set(exp_ids)) == 1
        assert (store_dir / "mlflow.db").is_file()

    def test_concurrent_startup_on_unmigrated_legacy_all_fail_closed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import concurrent.futures

        legacy_dir = tmp_path / "concurrent_legacy"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("concurrent_legacy_exp")
        legacy_client.create_run(exp_id)
        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)

        def _attempt() -> str:
            try:
                ModelRegistry(experiment_name="concurrent_legacy_exp", tracking_uri=str(legacy_dir))
            except ValueError as exc:
                return str(exc)
            raise AssertionError("Expected fail-closed ValueError")

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            errors = [fut.result() for fut in [pool.submit(_attempt) for _ in range(4)]]

        assert len(errors) == 4
        for msg in errors:
            assert "Manual migration is required" in msg
            self._assert_no_unsafe_shell_migration_command(msg)
        assert not (legacy_dir / "mlflow.db").exists()
        assert not list(legacy_dir.glob("*.migrating*"))

    def test_odd_path_with_question_mark_does_not_redirect_sqlite_uri(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mock_model: dict,
    ) -> None:
        odd_dir = tmp_path / "odd?dir"
        odd_dir.mkdir()

        # Raw local path with '?'
        reg = ModelRegistry(experiment_name="odd_raw_exp", tracking_uri=str(odd_dir))
        assert "%3F" in reg.tracking_uri
        assert (odd_dir / "mlflow.db").is_file()
        assert not (tmp_path / "odd").exists()
        run_id = reg.log_training_run(model=mock_model, params={"k": "v"}, metrics={"sharpe": 2.2})
        reg.log_artifact_from_dict({"ok": True}, "odd.json", run_id=run_id)
        assert len(reg.compare_runs(metric="sharpe")) == 1

        # Percent-encoded file:// URI with '?'
        reg_file_uri = ModelRegistry(
            experiment_name="odd_file_uri_exp", tracking_uri=odd_dir.as_uri()
        )
        assert reg_file_uri.tracking_uri == reg.tracking_uri
        assert not (tmp_path / "odd").exists()

        # Unencoded '?' in file:// URI must fail closed instead of silently truncating to 'odd'
        with pytest.raises(ValueError, match="Query"):
            ModelRegistry(
                experiment_name="odd_unencoded_file_uri",
                tracking_uri=f"file://{odd_dir.resolve().as_posix()}",
            )
        assert not (tmp_path / "odd").exists()

        # Default CWD inside a directory containing '?'
        cwd_odd = tmp_path / "cwd?odd"
        cwd_odd.mkdir()
        monkeypatch.chdir(cwd_odd)
        reg_default = ModelRegistry(experiment_name="odd_cwd_exp")
        assert "%3F" in reg_default.tracking_uri
        assert (cwd_odd / "mlflow.db").is_file()
        assert not (tmp_path / "cwd").exists()

    def test_odd_path_legacy_store_fails_closed_and_preserves_runs(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        odd_legacy = tmp_path / "legacy?dir"
        odd_legacy.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=odd_legacy.as_uri())
        exp_id = legacy_client.create_experiment("odd_legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.7)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="odd_legacy_exp", tracking_uri=str(odd_legacy))

        msg = str(exc_info.value)
        self._assert_no_unsafe_shell_migration_command(msg)
        assert "sqlite:///" not in msg or "legacy?dir" not in msg
        assert not (odd_legacy / "mlflow.db").exists()
        assert not (tmp_path / "legacy").exists()

        # Opt-in still reads legacy run cleanly
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        opt_in = ModelRegistry(experiment_name="odd_legacy_exp", tracking_uri=str(odd_legacy))
        assert opt_in.compare_runs(metric="sharpe").iloc[0]["metrics.sharpe"] == 2.7

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        self._migrate_filestore_manually(odd_legacy, odd_legacy / "mlflow.db")
        assert (odd_legacy / "mlflow.db").is_file()
        assert not (tmp_path / "legacy").exists()

        with pytest.raises(ValueError, match="Manual migration is required") as mixed_exc:
            ModelRegistry(experiment_name="odd_legacy_exp", tracking_uri=odd_legacy.as_uri())
        self._assert_no_unsafe_shell_migration_command(str(mixed_exc.value))

        self._remove_legacy_store_entries(odd_legacy, is_default_cwd=False)

        migrated = ModelRegistry(experiment_name="odd_legacy_exp", tracking_uri=str(odd_legacy))
        assert migrated.compare_runs(metric="sharpe").iloc[0]["metrics.sharpe"] == 2.7

    @staticmethod
    def _setup_legacy_target(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> tuple[Path, Path, str | None]:
        if mode == "default_cwd":
            monkeypatch.chdir(tmp_path)
            return tmp_path / "mlruns", tmp_path / "mlflow.db", None
        legacy_dir = tmp_path / f"legacy_{mode}"
        final_db = legacy_dir / "mlflow.db"
        tracking_uri = legacy_dir.as_uri() if mode == "explicit_file_uri" else str(legacy_dir)
        return legacy_dir, final_db, tracking_uri

    @staticmethod
    def _remove_legacy_store_entries(legacy_dir: Path, *, is_default_cwd: bool) -> None:
        import shutil

        if is_default_cwd:
            shutil.rmtree(legacy_dir)
            return
        for entry in list(legacy_dir.iterdir()):
            if entry.is_dir() and entry.name != "artifacts":
                shutil.rmtree(entry)
            elif entry.name == "meta.yaml":
                entry.unlink()

    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    def test_mixed_store_with_fully_migrated_sqlite_fails_closed_before_opening_sqlite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        legacy_dir, final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=legacy_dir.as_uri())
        exp_id = legacy_client.create_experiment("mixed_store_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "alpha", "0.3")
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.0)

        self._migrate_filestore_manually(legacy_dir, final_db)
        assert final_db.is_file()

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite/MLflow must not be opened while legacy store exists")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
                ModelRegistry(experiment_name="mixed_store_exp", tracking_uri=tracking_uri)

        msg = str(exc_info.value)
        self._assert_no_unsafe_shell_migration_command(msg)
        assert "overwrite" in msg.lower()

        self._remove_legacy_store_entries(legacy_dir, is_default_cwd=mode == "default_cwd")
        migrated = ModelRegistry(experiment_name="mixed_store_exp", tracking_uri=tracking_uri)
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.alpha"] == "0.3"
        assert runs.iloc[0]["metrics.sharpe"] == 2.0

    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    def test_deleted_only_legacy_store_fails_closed_before_opening_sqlite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> None:
        import shutil

        from mlflow.store.tracking.sqlalchemy_store import SqlAlchemyStore

        import medusa.models.registry as registry_mod

        legacy_dir, final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=legacy_dir.as_uri())
        exp_id = legacy_client.create_experiment("deleted_only_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(run.info.run_id, "sharpe", 0.9)
        legacy_client.delete_experiment(exp_id)
        if (legacy_dir / "0").exists():
            shutil.rmtree(legacy_dir / "0")
        assert (legacy_dir / ".trash" / exp_id / "meta.yaml").is_file()
        assert not (legacy_dir / "0").exists()
        assert not (legacy_dir / exp_id).exists()

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite/MLflow must not be opened for deleted legacy store")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
                ModelRegistry(experiment_name="deleted_only_exp", tracking_uri=tracking_uri)

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not final_db.exists()

        SqlAlchemyStore(
            f"sqlite:///{final_db.resolve().as_posix()}",
            (final_db.parent / "artifacts").resolve().as_uri(),
        )
        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Manual migration is required") as mixed_exc:
                ModelRegistry(experiment_name="deleted_only_exp", tracking_uri=tracking_uri)

        self._assert_no_unsafe_shell_migration_command(str(mixed_exc.value))

    def test_artifacts_meta_yaml_does_not_trigger_legacy_store_guard(
        self,
        tmp_path: Path,
    ) -> None:
        store_dir = tmp_path / "sqlite_with_artifact_meta"
        (store_dir / "artifacts" / "run1").mkdir(parents=True)
        for sub in ("metrics", "params", "tags"):
            (store_dir / "artifacts" / "run1" / sub).mkdir()
        (store_dir / "artifacts" / "meta.yaml").write_text(
            "user_artifact: true\n", encoding="utf-8"
        )
        (store_dir / "artifacts" / "run1" / "meta.yaml").write_text(
            "user_artifact: true\n", encoding="utf-8"
        )

        registry = ModelRegistry(experiment_name="artifact_meta_exp", tracking_uri=str(store_dir))

        assert (store_dir / "mlflow.db").is_file()
        assert registry.experiment_id is not None

    def test_root_meta_yaml_and_models_only_legacy_store_fail_closed(
        self,
        tmp_path: Path,
    ) -> None:
        root_meta_dir = tmp_path / "exp_dir_passed_directly"
        root_meta_dir.mkdir()
        (root_meta_dir / "meta.yaml").write_text("experiment_id: '1'\n", encoding="utf-8")
        with pytest.raises(ValueError, match="Manual migration is required") as root_exc:
            ModelRegistry(experiment_name="root_meta_exp", tracking_uri=str(root_meta_dir))
        self._assert_no_unsafe_shell_migration_command(str(root_exc.value))
        assert not (root_meta_dir / "mlflow.db").exists()

        models_only_dir = tmp_path / "models_only_store"
        (models_only_dir / "models" / "alpha_model").mkdir(parents=True)
        (models_only_dir / "models" / "alpha_model" / "meta.yaml").write_text(
            "name: alpha_model\n", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="Manual migration is required") as models_exc:
            ModelRegistry(experiment_name="models_only_exp", tracking_uri=models_only_dir.as_uri())
        self._assert_no_unsafe_shell_migration_command(str(models_exc.value))
        assert not (models_only_dir / "mlflow.db").exists()

    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    def test_stale_staging_with_legacy_store_raises_manual_migration_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        legacy_dir, final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=legacy_dir.as_uri())
        exp_id = legacy_client.create_experiment("legacy_and_staging_exp")
        legacy_run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(legacy_run.info.run_id, "sharpe", 1.3)

        self._migrate_filestore_manually(legacy_dir, final_db)
        staging_db = final_db.with_name(f"{final_db.name}.migrating")
        staging_db.write_bytes(b"stale-staging")

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError(
                "SQLite/MLflow must not be opened when legacy store and staging exist"
            )

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
                ModelRegistry(experiment_name="legacy_and_staging_exp", tracking_uri=tracking_uri)

        msg = str(exc_info.value)
        self._assert_no_unsafe_shell_migration_command(msg)
        assert "migrating" in msg
        assert "overwrite" in msg.lower()
        assert staging_db.read_bytes() == b"stale-staging"

    def test_explicit_sqlite_uri_with_stale_staging_fails_closed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import medusa.models.registry as registry_mod

        store_dir = tmp_path / "explicit_sqlite_staging"
        store_dir.mkdir()
        db_path = store_dir / "custom.db"
        staging_db = store_dir / "custom.db.migrating.tmp"
        staging_db.write_bytes(b"partial")
        sqlite_uri = f"sqlite:///{db_path.resolve().as_posix()}"

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite must not be opened while stale staging file exists")

        monkeypatch.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
        monkeypatch.setattr(registry_mod, "MlflowClient", _forbid_open)
        with pytest.raises(ValueError, match="migrating") as exc_info:
            ModelRegistry(experiment_name="sqlite_staging_exp", tracking_uri=sqlite_uri)

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert staging_db.read_bytes() == b"partial"
        assert not db_path.exists()

    def test_file_uri_distinguishes_raw_delimiters_from_encoded_question_and_hash(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from urllib.parse import quote

        monkeypatch.chdir(tmp_path)
        base = tmp_path.resolve().as_posix()
        raw_delimiter_uris = [
            f"file://{base}/odd?",
            f"file://{base}/odd#",
            f"file://{base}/odd?#",
            f"file://{base}/odd?dir",
            f"file://{base}/odd#dir",
            f"file://{base}/odd%3Fdir?extra=1",
            f"file://{base}/odd%23dir#frag",
            "file://alice:p?w@localhost/tmp/mlruns",
            "file://alice:p#w@localhost/tmp/mlruns",
            "file://",
            "file://localhost",
        ]
        for bad_uri in raw_delimiter_uris:
            with pytest.raises(ValueError) as exc_info:
                ModelRegistry(experiment_name="bad_file_uri", tracking_uri=bad_uri)
            msg = str(exc_info.value)
            assert "alice" not in msg
            assert "p?w" not in msg
            assert "p#w" not in msg

        assert not (tmp_path / "odd").exists()

        encoded_cases = [
            ("odd?", f"file://{base}/odd%3F", "%3F"),
            ("odd#", f"file://{base}/odd%23", "%23"),
            ("odd?dir", f"file://{base}/odd%3fdir", "%3F"),
            ("odd#dir", f"file://{base}/odd%23dir", "%23"),
            ("odd?dir#1", f"file://{base}/odd%3Fdir%231", "%3F"),
        ]
        for dirname, encoded_uri, expected_token in encoded_cases:
            target_dir = tmp_path / dirname
            target_dir.mkdir()
            reg = ModelRegistry(
                experiment_name=f"enc_{dirname}",
                tracking_uri=encoded_uri,
            )
            expected_uri = (
                f"sqlite:///{quote((target_dir.resolve() / 'mlflow.db').as_posix(), safe='/:')}"
            )
            assert reg.tracking_uri == expected_uri
            assert expected_token in reg.tracking_uri
            assert (target_dir / "mlflow.db").is_file()

        assert not (tmp_path / "odd").exists()

    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    def test_manual_migration_preserves_real_artifact_when_legacy_dir_kept_in_place(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> None:
        from urllib.parse import quote

        legacy_dir, _final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = MlflowClient(tracking_uri=legacy_dir.as_uri())
        exp_id = legacy_client.create_experiment("artifact_migration_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "window", "15")
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.3)
        source_artifact = tmp_path / "report.txt"
        source_artifact.write_text("alpha-report-42", encoding="utf-8")
        legacy_client.log_artifact(run.info.run_id, str(source_artifact))

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="artifact_migration_exp", tracking_uri=tracking_uri)

        msg = str(exc_info.value)
        self._assert_no_unsafe_shell_migration_command(msg)
        assert "artifact" in msg.lower()
        assert "move or remove" not in msg.lower()

        migrated_dir = tmp_path / "migrated_sqlite_store"
        migrated_dir.mkdir()
        migrated_db = migrated_dir / "mlflow.db"
        self._migrate_filestore_manually(legacy_dir, migrated_db)

        # Original legacy target remains blocked while legacy store stays in place.
        with pytest.raises(ValueError, match="Manual migration is required"):
            ModelRegistry(experiment_name="artifact_migration_exp", tracking_uri=tracking_uri)

        sqlite_uri = f"sqlite:///{quote(migrated_db.resolve().as_posix(), safe='/:')}"
        migrated = ModelRegistry(
            experiment_name="artifact_migration_exp",
            tracking_uri=sqlite_uri,
        )
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.window"] == "15"
        assert runs.iloc[0]["metrics.sharpe"] == 2.3

        client = MlflowClient(tracking_uri=migrated.tracking_uri)
        artifacts = client.list_artifacts(run.info.run_id)
        assert any(a.path == "report.txt" for a in artifacts)
        downloaded = Path(client.download_artifacts(run.info.run_id, "report.txt"))
        assert downloaded.read_text(encoding="utf-8") == "alpha-report-42"

    @pytest.mark.parametrize(
        "layout",
        [
            "trashed_run_missing_exp_meta",
            "model_version_missing_model_meta",
            "logged_model_missing_exp_meta",
            "trashed_logged_model_missing_exp_meta",
            "run_subdirs_without_any_meta_yaml",
        ],
    )
    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    def test_damaged_nested_legacy_layouts_fail_closed_before_opening_sqlite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        layout: str,
        mode: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        legacy_dir, final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        if layout == "trashed_run_missing_exp_meta":
            target = legacy_dir / ".trash" / "12" / "run_abc"
            target.mkdir(parents=True)
            (target / "meta.yaml").write_text("run_id: run_abc\n", encoding="utf-8")
        elif layout == "model_version_missing_model_meta":
            target = legacy_dir / "models" / "alpha_model" / "version-1"
            target.mkdir(parents=True)
            (target / "meta.yaml").write_text("version: 1\n", encoding="utf-8")
        elif layout == "logged_model_missing_exp_meta":
            target = legacy_dir / "12" / "models" / "m-123"
            target.mkdir(parents=True)
            (target / "meta.yaml").write_text("model_id: m-123\n", encoding="utf-8")
        elif layout == "trashed_logged_model_missing_exp_meta":
            target = legacy_dir / ".trash" / "12" / "models" / "m-123"
            target.mkdir(parents=True)
            (target / "meta.yaml").write_text("model_id: m-123\n", encoding="utf-8")
        else:
            run_dir = legacy_dir / "12" / "run_no_meta"
            for sub in ("metrics", "params", "tags"):
                (run_dir / sub).mkdir(parents=True)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError(f"SQLite/MLflow must not be opened for damaged layout: {layout}")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
                ModelRegistry(experiment_name="damaged_layout_exp", tracking_uri=tracking_uri)

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not final_db.exists()

    def test_sqlite_uri_rejects_raw_hash_and_accepts_encoded_hash(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from urllib.parse import quote

        import medusa.models.registry as registry_mod

        base = tmp_path.resolve().as_posix()
        raw_hash_uris = [
            f"sqlite:///{base}/odd#dir/mlflow.db",
            f"sqlite:///{base}/custom.db#frag",
            f"sqlite:///{base}/custom.db#",
            "sqlite:///:memory:#frag",
        ]

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite/MLflow must not be opened for raw '#' SQLite URI")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            for bad_uri in raw_hash_uris:
                with pytest.raises(ValueError, match="#"):
                    ModelRegistry(experiment_name="bad_sqlite_hash", tracking_uri=bad_uri)

        assert not (tmp_path / "odd").exists()
        assert not (tmp_path / "odd#dir").exists()

        hash_dir = tmp_path / "odd#dir"
        hash_dir.mkdir()
        db_path = hash_dir / "mlflow.db"
        encoded_uri = f"sqlite:///{quote(db_path.resolve().as_posix(), safe='/:')}"
        assert "%23" in encoded_uri

        reg = ModelRegistry(experiment_name="encoded_sqlite_hash", tracking_uri=encoded_uri)
        assert reg.tracking_uri == encoded_uri
        assert db_path.is_file()
        with mlflow.start_run() as active:
            run_id = active.info.run_id
            reg.log_artifact_from_dict({"ok": True}, "hash_meta.json", run_id=run_id)
        client = MlflowClient(tracking_uri=encoded_uri)
        assert any(a.path == "hash_meta.json" for a in client.list_artifacts(run_id))

        staging = db_path.with_name(f"{db_path.name}.migrating")
        staging.write_bytes(b"stale")
        with pytest.raises(ValueError, match="migrating"):
            ModelRegistry(experiment_name="encoded_sqlite_hash", tracking_uri=encoded_uri)

    @pytest.mark.parametrize("tracking_uri", ["sqlite:///~/store.db", "sqlite:///%7E/store.db"])
    def test_sqlite_uri_tilde_path_checks_and_opens_literal_cwd_target(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        tracking_uri: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        fake_home = tmp_path / "home"
        work_dir = tmp_path / "cwd"
        fake_home.mkdir()
        work_dir.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.chdir(work_dir)

        literal_tilde_dir = work_dir / "~"
        literal_tilde_dir.mkdir()
        actual_db = literal_tilde_dir / "store.db"
        actual_staging = literal_tilde_dir / "store.db.migrating"
        actual_staging.write_bytes(b"stale-at-target")

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite must not open while stale staging exists at actual target")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="migrating"):
                ModelRegistry(experiment_name="tilde_staging", tracking_uri=tracking_uri)

        assert actual_staging.read_bytes() == b"stale-at-target"
        assert not actual_db.exists()
        assert not (fake_home / "store.db").exists()

        # Removing the target staging marker while leaving an unrelated marker in HOME
        # proves SQLite URI checks target cwd/~/store.db rather than HOME/store.db.
        actual_staging.unlink()
        (fake_home / "store.db.migrating").write_bytes(b"unrelated-home-marker")

        reg = ModelRegistry(experiment_name="tilde_live", tracking_uri=tracking_uri)
        assert reg.tracking_uri == tracking_uri
        assert actual_db.is_file()
        assert not (fake_home / "store.db").exists()
        assert not (fake_home / "artifacts").exists()

        with mlflow.start_run() as active:
            run_id = active.info.run_id
            reg.log_artifact_from_dict({"ok": True}, "tilde_meta.json", run_id=run_id)
        client = MlflowClient(tracking_uri=tracking_uri)
        assert any(a.path == "tilde_meta.json" for a in client.list_artifacts(run_id))
        assert (literal_tilde_dir / "artifacts").is_dir()

    @pytest.mark.parametrize("opt_in_value", ["true", "1"])
    def test_opt_in_rejects_experiment_and_entity_subdirectories(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        opt_in_value: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        legacy_dir = tmp_path / "legacy_root"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", opt_in_value)
        legacy_client = MlflowClient(tracking_uri=legacy_dir.as_uri())
        exp_id = legacy_client.create_experiment("parent_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.8)
        legacy_client.create_registered_model("alpha_model")

        exp_subdir = legacy_dir / exp_id
        run_subdir = exp_subdir / run.info.run_id
        model_subdir = legacy_dir / "models" / "alpha_model"
        damaged_run_subdir = tmp_path / "damaged_run_subdir"
        for sub in ("metrics", "params", "tags"):
            (damaged_run_subdir / sub).mkdir(parents=True)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("Must not open FileStore or SQLite on an entity subdirectory")

        bad_targets = [
            str(exp_subdir),
            exp_subdir.as_uri(),
            str(run_subdir),
            str(model_subdir),
            str(damaged_run_subdir),
        ]
        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            for target in bad_targets:
                with pytest.raises(ValueError, match="subdirectory") as exc_info:
                    ModelRegistry(experiment_name="subdir_exp", tracking_uri=target)
                self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        assert not (exp_subdir / ".trash").exists()
        assert not (exp_subdir / "mlflow.db").exists()
        assert not (damaged_run_subdir / "mlflow.db").exists()

        # Parent legacy store root still works with opt-in enabled.
        parent_reg = ModelRegistry(experiment_name="parent_exp", tracking_uri=str(legacy_dir))
        assert parent_reg.compare_runs(metric="sharpe").iloc[0]["metrics.sharpe"] == 1.8

    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    @pytest.mark.parametrize(
        ("rel_dir", "filename"),
        [
            ("12/0123456789abcdef0123456789abcdef/metrics", "loss"),
            ("12/0123456789abcdef0123456789abcdef/params", "lr"),
            ("12/0123456789abcdef0123456789abcdef/tags", "mlflow.user"),
            (".trash/12/0123456789abcdef0123456789abcdef/metrics", "loss"),
        ],
    )
    def test_single_run_data_dir_damaged_run_fails_closed_before_opening_sqlite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
        rel_dir: str,
        filename: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        legacy_dir, final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        data_dir = legacy_dir / rel_dir
        data_dir.mkdir(parents=True)
        (data_dir / filename).write_text("0.42\n", encoding="utf-8")

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite/MLflow must not be opened for damaged single-dir run")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
                ModelRegistry(experiment_name="single_dir_damaged_exp", tracking_uri=tracking_uri)

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not final_db.exists()

    @pytest.mark.parametrize("opt_in_value", ["true", "1"])
    def test_opt_in_rejects_damaged_experiment_and_run_subdirs_without_meta_yaml(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        opt_in_value: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        run_uuid = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
        legacy_root = tmp_path / "damaged_legacy_root"

        # Experiment subdir '12' missing 12/meta.yaml, but run meta.yaml survives.
        exp_with_run_meta = legacy_root / "12"
        (exp_with_run_meta / run_uuid).mkdir(parents=True)
        (exp_with_run_meta / run_uuid / "meta.yaml").write_text(
            f"run_id: {run_uuid}\n", encoding="utf-8"
        )

        # Experiment subdir '13' missing all meta.yaml, only metrics/loss survives.
        exp_with_metrics_only = legacy_root / "13"
        metrics_only_run = exp_with_metrics_only / run_uuid
        (metrics_only_run / "metrics").mkdir(parents=True)
        (metrics_only_run / "metrics" / "loss").write_text("1700000000 0.1 1\n", encoding="utf-8")

        # Registered model subdir missing model meta.yaml, but version-1/meta.yaml survives.
        damaged_model_subdir = legacy_root / "models" / "alpha_model"
        (damaged_model_subdir / "version-1").mkdir(parents=True)
        (damaged_model_subdir / "version-1" / "meta.yaml").write_text(
            "version: 1\n", encoding="utf-8"
        )

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", opt_in_value)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("Must not open FileStore or SQLite on damaged entity subdir")

        bad_targets = [
            str(exp_with_run_meta),
            exp_with_run_meta.as_uri(),
            str(exp_with_metrics_only),
            str(metrics_only_run),
            str(damaged_model_subdir),
        ]
        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            for target in bad_targets:
                with pytest.raises(ValueError, match="subdirectory") as exc_info:
                    ModelRegistry(experiment_name="damaged_subdir_exp", tracking_uri=target)
                self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        assert not (exp_with_run_meta / ".trash").exists()
        assert not (exp_with_run_meta / "mlflow.db").exists()
        assert not (exp_with_metrics_only / "mlflow.db").exists()
        assert not (metrics_only_run / "mlflow.db").exists()

    @pytest.mark.parametrize("mode", ["default_cwd", "explicit_local", "explicit_file_uri"])
    def test_injected_scandir_permission_error_prevents_sqlite_init(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        legacy_dir, final_db, tracking_uri = self._setup_legacy_target(tmp_path, monkeypatch, mode)
        legacy_dir.mkdir()

        def _failing_scandir(_path: object) -> object:
            raise PermissionError("unreadable legacy directory")

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite/MLflow must not be opened after scan PermissionError")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.os, "scandir", _failing_scandir)
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(PermissionError, match="unreadable legacy directory"):
                ModelRegistry(experiment_name="unreadable_exp", tracking_uri=tracking_uri)

        assert not final_db.exists()

    def test_unreadable_filesystem_directory_prevents_sqlite_init(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import os

        import medusa.models.registry as registry_mod

        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("Root ignores chmod 000 directory permissions")

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("SQLite/MLflow must not be opened when directory is unreadable")

        # Unreadable tracking directory raises PermissionError via os.scandir.
        unreadable_root = tmp_path / "unreadable_root"
        unreadable_root.mkdir()
        unreadable_root.chmod(0o000)
        try:
            with monkeypatch.context() as spy:
                spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
                spy.setattr(registry_mod, "MlflowClient", _forbid_open)
                with pytest.raises(PermissionError):
                    ModelRegistry(
                        experiment_name="chmod_root_exp", tracking_uri=str(unreadable_root)
                    )
        finally:
            unreadable_root.chmod(0o700)
        assert not (unreadable_root / "mlflow.db").exists()

        # Unreadable child experiment subdir propagates PermissionError without opening SQLite.
        store_dir = tmp_path / "unreadable_child_store"
        blocked_exp = store_dir / "12"
        blocked_exp.mkdir(parents=True)
        (blocked_exp / "meta.yaml").write_text("experiment_id: '12'\n", encoding="utf-8")
        blocked_exp.chmod(0o000)
        try:
            with monkeypatch.context() as spy:
                spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
                spy.setattr(registry_mod, "MlflowClient", _forbid_open)
                with pytest.raises(PermissionError):
                    ModelRegistry(experiment_name="chmod_child_exp", tracking_uri=str(store_dir))
            assert not (store_dir / "mlflow.db").exists()
        finally:
            blocked_exp.chmod(0o700)

    @pytest.mark.parametrize("opt_in_value", ["true", "1"])
    def test_sqlite_store_with_ds_store_under_opt_in_never_selects_file_store(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mock_model: dict,
        opt_in_value: str,
    ) -> None:
        from urllib.parse import quote

        import medusa.models.registry as registry_mod

        store_dir = tmp_path / "sqlite_with_ds_store"
        reg = ModelRegistry(experiment_name="persisted_sqlite_exp", tracking_uri=str(store_dir))
        run_id = reg.log_training_run(
            model=mock_model,
            params={"source": "sqlite"},
            metrics={"sharpe": 3.4},
        )
        (store_dir / ".DS_Store").write_bytes(b"finder-metadata")

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", opt_in_value)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError(
                "Must not select FileStore or open client for SQLite DB + .DS_Store"
            )

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Unexpected non-SQLite entries") as exc_info:
                ModelRegistry(experiment_name="persisted_sqlite_exp", tracking_uri=str(store_dir))

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not (store_dir / "0").exists()
        assert not (store_dir / ".trash").exists()

        sqlite_uri = f"sqlite:///{quote((store_dir / 'mlflow.db').resolve().as_posix(), safe='/:')}"
        client = MlflowClient(tracking_uri=sqlite_uri)
        preserved = client.get_run(run_id)
        assert preserved.data.params["source"] == "sqlite"
        assert preserved.data.metrics["sharpe"] == 3.4

    @pytest.mark.parametrize("opt_in_value", ["true", "1"])
    @pytest.mark.parametrize(
        ("model_dirname", "meta_content"),
        [
            (
                "m-5344722f02c44b02a87f21bcb89f09e1",
                "experiment_id: '12'\nmodel_id: m-5344722f02c44b02a87f21bcb89f09e1\nname: alpha\n",
            ),
            (
                "custom-model-id",
                "name: custom\n",
            ),
        ],
    )
    def test_opt_in_rejects_damaged_experiment_with_logged_model_and_no_exp_meta(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        opt_in_value: str,
        model_dirname: str,
        meta_content: str,
    ) -> None:
        import medusa.models.registry as registry_mod

        exp_dir = tmp_path / "legacy_root" / "12"
        model_dir = exp_dir / "models" / model_dirname
        model_dir.mkdir(parents=True)
        (model_dir / "meta.yaml").write_text(meta_content, encoding="utf-8")

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", opt_in_value)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("Must not open FileStore or SQLite on damaged experiment 12")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            for target in (str(exp_dir), exp_dir.as_uri()):
                with pytest.raises(ValueError, match="subdirectory") as exc_info:
                    ModelRegistry(experiment_name="damaged_exp_models", tracking_uri=target)
                self._assert_no_unsafe_shell_migration_command(str(exc_info.value))

        assert not (exp_dir / ".trash").exists()
        assert not (exp_dir / "0").exists()
        assert not (exp_dir / "mlflow.db").exists()

    @pytest.mark.parametrize(
        "mode",
        ["default_cwd", "explicit_local", "explicit_file_uri", "explicit_sqlite_uri"],
    )
    def test_symlinked_mlflow_db_with_target_stale_staging_refuses_before_sqlite(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mock_model: dict,
        mode: str,
    ) -> None:
        from urllib.parse import quote

        import medusa.models.registry as registry_mod

        real_dir = tmp_path / "real"
        real_reg = ModelRegistry(experiment_name="real_sqlite_exp", tracking_uri=str(real_dir))
        run_id = real_reg.log_training_run(
            model=mock_model,
            params={"origin": "real_db"},
            metrics={"sharpe": 2.6},
        )
        real_db = real_dir / "mlflow.db"
        staging = real_dir / "mlflow.db.migrating"
        staging.write_bytes(b"real-stale-staging")

        alias_dir = tmp_path / "alias"
        alias_dir.mkdir()
        alias_db = alias_dir / "mlflow.db"
        alias_db.symlink_to(real_db)

        if mode == "default_cwd":
            monkeypatch.chdir(alias_dir)
            tracking_uri: str | None = None
        elif mode == "explicit_local":
            tracking_uri = str(alias_dir)
        elif mode == "explicit_file_uri":
            tracking_uri = alias_dir.as_uri()
        else:
            tracking_uri = f"sqlite:///{quote(alias_db.as_posix(), safe='/:')}"

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("Must not open SQLite when symlinked DB target has stale staging")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="migrating") as exc_info:
                ModelRegistry(experiment_name="real_sqlite_exp", tracking_uri=tracking_uri)

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert staging.read_bytes() == b"real-stale-staging"

        # Even without a staging file, a symlinked DB still refuses before opening SQLite.
        staging.unlink()
        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match=r"[Ss]ymlink"):
                ModelRegistry(experiment_name="real_sqlite_exp", tracking_uri=tracking_uri)

        real_uri = f"sqlite:///{quote(real_db.resolve().as_posix(), safe='/:')}"
        client = MlflowClient(tracking_uri=real_uri)
        preserved = client.get_run(run_id)
        assert preserved.data.params["origin"] == "real_db"
        assert preserved.data.metrics["sharpe"] == 2.6

    @pytest.mark.parametrize("opt_in_value", ["true", "1"])
    @pytest.mark.parametrize(
        "meta_case",
        [
            ("2026/meta.yaml", "report: quarterly\n"),
            (
                "2026/meta.yaml",
                "experiment_id: '9999'\nname: mismatched\nlifecycle_stage: active\n",
            ),
            (".trash/2026/meta.yaml", "report: quarterly\n"),
            ("models/report_model/meta.yaml", "report: quarterly\n"),
        ],
    )
    def test_sqlite_store_with_unrelated_meta_yaml_under_opt_in_never_switches_to_file_store(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        opt_in_value: str,
        meta_case: tuple[str, str],
    ) -> None:
        from urllib.parse import quote

        import medusa.models.registry as registry_mod

        rel_meta_path, meta_content = meta_case
        store_dir = tmp_path / "sqlite_unrelated_meta"
        reg = ModelRegistry(experiment_name="persisted_report_exp", tracking_uri=str(store_dir))
        run_id = reg.log_training_run(
            model={"model_type": "mock"},
            params={"source": "sqlite"},
            metrics={"sharpe": 3.7},
        )
        unrelated_meta = store_dir / rel_meta_path
        unrelated_meta.parent.mkdir(parents=True, exist_ok=True)
        unrelated_meta.write_text(meta_content, encoding="utf-8")

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", opt_in_value)

        def _forbid_open(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("Must not switch SQLite store to FileStore on unrelated meta.yaml")

        with monkeypatch.context() as spy:
            spy.setattr(registry_mod.mlflow, "set_tracking_uri", _forbid_open)
            spy.setattr(registry_mod, "MlflowClient", _forbid_open)
            with pytest.raises(ValueError, match="Unexpected non-SQLite entries") as exc_info:
                ModelRegistry(experiment_name="persisted_report_exp", tracking_uri=str(store_dir))

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not (store_dir / "0").exists()

        sqlite_uri = f"sqlite:///{quote((store_dir / 'mlflow.db').resolve().as_posix(), safe='/:')}"
        client = MlflowClient(tracking_uri=sqlite_uri)
        preserved = client.get_run(run_id)
        assert preserved.data.params["source"] == "sqlite"
        assert preserved.data.metrics["sharpe"] == 3.7

    @pytest.mark.parametrize("opt_in_value", ["true", "1"])
    def test_opt_in_legacy_root_with_m_prefixed_registered_model_reads_existing_run(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        opt_in_value: str,
    ) -> None:
        legacy_dir = tmp_path / "legacy_with_m_demand"
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", opt_in_value)
        legacy_client = MlflowClient(tracking_uri=legacy_dir.as_uri())
        exp_id = legacy_client.create_experiment("demand_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "horizon", "5")
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.5)
        legacy_client.create_registered_model("m-demand")

        assert (legacy_dir / exp_id / "meta.yaml").is_file()
        assert (legacy_dir / "models" / "m-demand" / "meta.yaml").is_file()

        registry = ModelRegistry(
            experiment_name="demand_exp",
            tracking_uri=str(legacy_dir),
        )

        assert not (legacy_dir / "mlflow.db").exists()
        runs = registry.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.horizon"] == "5"
        assert runs.iloc[0]["metrics.sharpe"] == 2.5
        registered = {m.name for m in registry.client.search_registered_models()}
        assert "m-demand" in registered

    @staticmethod
    def _start_proxy_server(
        stack: object,
        model_dir: Path | None,
        hits: list[str],
        rel_root: str,
    ) -> str:
        import threading
        from http.server import ThreadingHTTPServer

        server = ThreadingHTTPServer(("127.0.0.1", 0), _ArtifactProxyHandler)
        stack.callback(server.server_close)  # type: ignore[attr-defined]
        server.model_dir = model_dir  # type: ignore[attr-defined]
        server.hits = hits  # type: ignore[attr-defined]
        server.rel_root = rel_root  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 5.0)  # type: ignore[attr-defined]
        stack.callback(server.shutdown)  # type: ignore[attr-defined]
        return f"http://127.0.0.1:{server.server_address[1]}"

    @staticmethod
    def _disable_mlflow_telemetry_probes(monkeypatch: pytest.MonkeyPatch) -> None:
        import importlib

        try:
            telemetry_client = importlib.import_module("mlflow.telemetry.client")
        except ImportError:
            return
        if hasattr(telemetry_client, "_fetch_server_info"):
            monkeypatch.setattr(telemetry_client, "_fetch_server_info", lambda _uri: None)

    @staticmethod
    def _constant_model(value: float) -> object:
        import numpy as np
        from sklearn.dummy import DummyRegressor

        model = DummyRegressor(strategy="constant", constant=value)
        model.fit(np.array([[0.0], [1.0]]), np.array([value, value]))
        return model

    def test_two_sqlite_stores_isolated_across_global_tracking_switch(
        self,
        tmp_path: Path,
    ) -> None:
        import numpy as np

        store_a = tmp_path / "store_a"
        store_b = tmp_path / "store_b"
        store_c = tmp_path / "store_c"

        reg_a = ModelRegistry(experiment_name="exp_a", tracking_uri=str(store_a))
        reg_b = ModelRegistry(experiment_name="exp_b", tracking_uri=str(store_b))

        store_c.mkdir()
        distractor_uri = f"sqlite:///{(store_c / 'mlflow.db').resolve().as_posix()}"
        distractor_client = MlflowClient(tracking_uri=distractor_uri)
        distractor_client.create_experiment(
            "distractor_exp",
            artifact_location=(store_c / "artifacts").resolve().as_uri(),
        )
        mlflow.set_tracking_uri(distractor_uri)
        mlflow.set_experiment("distractor_exp")

        artifact_a = tmp_path / "notes_a.txt"
        artifact_a.write_text("from-store-a", encoding="utf-8")
        artifact_b = tmp_path / "notes_b.txt"
        artifact_b.write_text("from-store-b", encoding="utf-8")

        run_a_low = reg_a.log_training_run(
            model=self._constant_model(1.0),
            params={"store": "a", "tier": "low"},
            metrics={"sharpe_ratio": 1.2},
            artifacts=[str(artifact_a)],
            tags={"owner": "a"},
            model_name="strategy_model",
        )
        run_b_low = reg_b.log_training_run(
            model=self._constant_model(10.0),
            params={"store": "b", "tier": "low"},
            metrics={"sharpe_ratio": 0.5},
            artifacts=[str(artifact_b)],
            tags={"owner": "b"},
            model_name="strategy_model",
        )
        run_a_best = reg_a.log_training_run(
            model=self._constant_model(2.0),
            params={"store": "a", "tier": "best"},
            metrics={"sharpe_ratio": 2.5},
            tags={"owner": "a"},
            model_name="strategy_model",
        )
        run_b_best = reg_b.log_training_run(
            model=self._constant_model(20.0),
            params={"store": "b", "tier": "best"},
            metrics={"sharpe_ratio": 3.8},
            tags={"owner": "b"},
            model_name="strategy_model",
        )

        client_a = MlflowClient(tracking_uri=reg_a.tracking_uri)
        client_b = MlflowClient(tracking_uri=reg_b.tracking_uri)
        client_c = MlflowClient(tracking_uri=distractor_uri)

        runs_a = client_a.search_runs(experiment_ids=[reg_a.experiment_id])
        runs_b = client_b.search_runs(experiment_ids=[reg_b.experiment_id])
        assert {r.info.run_id for r in runs_a} == {run_a_low, run_a_best}
        assert {r.info.run_id for r in runs_b} == {run_b_low, run_b_best}
        assert any(a.path == "notes_a.txt" for a in client_a.list_artifacts(run_a_low))
        assert any(a.path == "notes_b.txt" for a in client_b.list_artifacts(run_b_low))
        assert client_c.get_experiment_by_name("exp_a") is None
        assert client_c.get_experiment_by_name("exp_b") is None
        distractor_exp = client_c.get_experiment_by_name("distractor_exp")
        assert distractor_exp is not None
        assert client_c.search_runs(experiment_ids=[distractor_exp.experiment_id]) == []

        mlflow.set_tracking_uri(reg_b.tracking_uri)
        df_a = reg_a.compare_runs(metric="sharpe_ratio")
        assert list(df_a["run_id"]) == [run_a_best, run_a_low]
        assert list(df_a["metrics.sharpe_ratio"]) == [2.5, 1.2]
        assert list(df_a.columns[:3]) == ["run_id", "start_time", "status"]
        assert str(df_a["start_time"].dt.tz) == "UTC"
        first_metric_idx = next(
            i for i, col in enumerate(df_a.columns) if col.startswith("metrics.")
        )
        last_param_idx = max(i for i, col in enumerate(df_a.columns) if col.startswith("params."))
        assert last_param_idx < first_metric_idx

        mlflow.set_tracking_uri(reg_a.tracking_uri)
        df_b = reg_b.compare_runs(metric="sharpe_ratio")
        assert list(df_b["run_id"]) == [run_b_best, run_b_low]
        assert list(df_b["metrics.sharpe_ratio"]) == [3.8, 0.5]

        probe = np.array([[0.0]])
        mlflow.set_tracking_uri(reg_b.tracking_uri)
        best_a = reg_a.get_best_model(metric="sharpe_ratio", model_name="strategy_model")
        assert float(best_a.predict(probe)[0]) == pytest.approx(2.0)

        mlflow.set_tracking_uri(reg_a.tracking_uri)
        best_b = reg_b.get_best_model(metric="sharpe_ratio", model_name="strategy_model")
        assert float(best_b.predict(probe)[0]) == pytest.approx(20.0)

        mlflow.set_tracking_uri(distractor_uri)
        reg_a.register_model(run_a_best, "strategy_model", "shared_model", stage="production")
        reg_b.register_model(run_b_best, "strategy_model", "shared_model", stage="production")

        listed_a = reg_a.list_registered_models()
        listed_b = reg_b.list_registered_models()
        assert list(listed_a["run_id"]) == [run_a_best]
        assert list(listed_b["run_id"]) == [run_b_best]
        assert client_c.search_registered_models() == []

        mlflow.set_tracking_uri(reg_b.tracking_uri)
        prod_a = reg_a.get_production_model("shared_model")
        assert float(prod_a.predict(probe)[0]) == pytest.approx(2.0)

        mlflow.set_tracking_uri(reg_a.tracking_uri)
        prod_b = reg_b.get_production_model("shared_model")
        assert float(prod_b.predict(probe)[0]) == pytest.approx(20.0)

    def test_logged_model_run_lookup_and_registration_isolated_across_stores(
        self,
        tmp_path: Path,
    ) -> None:
        import numpy as np

        store_a = tmp_path / "logged_model_a"
        store_b = tmp_path / "logged_model_b"

        reg_a = ModelRegistry(experiment_name="lm_exp_a", tracking_uri=str(store_a))
        with mlflow.start_run() as run_a:
            mlflow.log_metric("sharpe_ratio", 4.2)
            mlflow_sklearn.log_model(self._constant_model(42.0), name="legacy_lm")
            run_a_id = run_a.info.run_id

        reg_b = ModelRegistry(experiment_name="lm_exp_b", tracking_uri=str(store_b))
        run_b_id = reg_b.log_training_run(
            model=self._constant_model(99.0),
            params={"store": "b"},
            metrics={"sharpe_ratio": 9.9},
            model_name="legacy_lm",
        )
        reg_b.register_model(run_b_id, "legacy_lm", "shared_lm", stage="production")

        probe = np.array([[0.0]])
        # Global tracking URI currently points to store_b; reg_a must still use store_a.
        best_a = reg_a.get_best_model(metric="sharpe_ratio", model_name="legacy_lm")
        assert float(best_a.predict(probe)[0]) == pytest.approx(42.0)

        reg_a.register_model(run_a_id, "legacy_lm", "shared_lm", stage="production")
        prod_a = reg_a.get_production_model("shared_lm")
        assert float(prod_a.predict(probe)[0]) == pytest.approx(42.0)

    def test_log_artifact_from_dict_isolated_across_stores(
        self,
        tmp_path: Path,
    ) -> None:
        store_a = tmp_path / "artifact_store_a"
        store_b = tmp_path / "artifact_store_b"

        reg_a = ModelRegistry(experiment_name="art_exp_a", tracking_uri=str(store_a))
        reg_a_other_exp = ModelRegistry(experiment_name="art_exp_a2", tracking_uri=str(store_a))
        reg_b = ModelRegistry(experiment_name="art_exp_b", tracking_uri=str(store_b))

        client_a = MlflowClient(tracking_uri=reg_a.tracking_uri)
        client_b = MlflowClient(tracking_uri=reg_b.tracking_uri)

        # Legacy 2-arg call fails closed with migration guidance (no implicit active-run fallback).
        with pytest.raises(ValueError, match="explicit keyword argument 'run_id'"):
            reg_a.log_artifact_from_dict({"source": "no_run"}, "no_run.json")
        assert client_a.search_runs(experiment_ids=[reg_a.experiment_id]) == []
        assert client_b.search_runs(experiment_ids=[reg_b.experiment_id]) == []

        run_a_id = reg_a.log_training_run(model={"m": 1}, params={"s": "a"}, metrics={"m": 1.0})
        run_a2_id = reg_a_other_exp.log_training_run(
            model={"m": 2},
            params={"s": "a2"},
            metrics={"m": 2.0},
        )
        run_b_id = reg_b.log_training_run(model={"m": 3}, params={"s": "b"}, metrics={"m": 3.0})

        # Explicit run_id writes only to store_a even while global tracking URI & active run
        # belong to store_b.
        mlflow.set_tracking_uri(reg_b.tracking_uri)
        mlflow.set_experiment(reg_b.experiment_name)
        with mlflow.start_run() as active_b:
            reg_a.log_artifact_from_dict(
                {"source": "explicit_a"}, "explicit_a.json", run_id=run_a_id
            )
            active_b_id = active_b.info.run_id

        artifact_file = Path(client_a.download_artifacts(run_a_id, "explicit_a.json"))
        assert _json.loads(artifact_file.read_text(encoding="utf-8")) == {"source": "explicit_a"}
        assert client_b.list_artifacts(active_b_id) == []
        assert client_b.list_artifacts(run_b_id) == []

        # Run in the same store but a different experiment is rejected.
        with pytest.raises(ValueError, match="belongs to experiment"):
            reg_a.log_artifact_from_dict(
                {"source": "wrong_exp"}, "wrong_exp.json", run_id=run_a2_id
            )
        assert client_a.list_artifacts(run_a2_id) == []

        # Foreign-store run_id is rejected without contaminating store_b.
        with pytest.raises(ValueError, match="does not belong"):
            reg_a.log_artifact_from_dict(
                {"source": "wrong_store"}, "wrong_store.json", run_id=run_b_id
            )
        assert client_b.list_artifacts(run_b_id) == []

    def test_concurrent_two_store_init_and_logging_stay_isolated(
        self,
        tmp_path: Path,
    ) -> None:
        import concurrent.futures
        import threading

        import numpy as np

        store_a = tmp_path / "concurrent_a"
        store_b = tmp_path / "concurrent_b"
        barrier = threading.Barrier(2)

        def _worker(
            label: str,
            store_dir: Path,
            constant: float,
        ) -> tuple[ModelRegistry, list[str], float]:
            barrier.wait(timeout=15)
            reg = ModelRegistry(experiment_name=f"exp_{label}", tracking_uri=str(store_dir))
            barrier.wait(timeout=15)
            run_ids: list[str] = []
            for idx in range(3):
                art_file = tmp_path / f"{label}_{idx}.txt"
                art_file.write_text(f"{label}-{idx}", encoding="utf-8")
                run_id = reg.log_training_run(
                    model=self._constant_model(constant + idx),
                    params={"worker": label, "idx": idx},
                    metrics={"sharpe_ratio": float(idx + 1)},
                    artifacts=[str(art_file)],
                    tags={"worker": label},
                    model_name="model",
                )
                run_ids.append(run_id)
            reg.register_model(run_ids[-1], "model", "shared_concurrent", stage="production")
            prod = reg.get_production_model("shared_concurrent")
            pred = float(prod.predict(np.array([[0.0]]))[0])
            return reg, run_ids, pred

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(_worker, "a", store_a, 10.0)
            fut_b = pool.submit(_worker, "b", store_b, 100.0)
            reg_a, run_ids_a, pred_a = fut_a.result(timeout=60)
            reg_b, run_ids_b, pred_b = fut_b.result(timeout=60)

        assert pred_a == pytest.approx(12.0)
        assert pred_b == pytest.approx(102.0)

        client_a = MlflowClient(tracking_uri=reg_a.tracking_uri)
        client_b = MlflowClient(tracking_uri=reg_b.tracking_uri)
        assert client_a.get_experiment_by_name("exp_b") is None
        assert client_b.get_experiment_by_name("exp_a") is None
        assert set(reg_a.compare_runs(metric="sharpe_ratio")["run_id"]) == set(run_ids_a)
        assert set(reg_b.compare_runs(metric="sharpe_ratio")["run_id"]) == set(run_ids_b)

    @pytest.mark.parametrize("allow_file_store", [False, True])
    @pytest.mark.parametrize(
        ("rel_meta_path", "meta_content"),
        [
            (
                "0/meta.yaml",
                "experiment_id: '0'\nname: Default\nlifecycle_stage:\n  - active\n",
            ),
            (
                "0/meta.yaml",
                "experiment_id: '0'\nname: Default\nlifecycle_stage:\n  stage: active\n",
            ),
            (
                ".trash/0/meta.yaml",
                "experiment_id: '0'\nname: Deleted\nlifecycle_stage:\n  - deleted\n",
            ),
            (
                ".trash/0/meta.yaml",
                "experiment_id: '0'\nname: Deleted\nlifecycle_stage:\n  stage: deleted\n",
            ),
        ],
    )
    def test_malformed_lifecycle_stage_yaml_fails_closed_without_type_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        allow_file_store: bool,
        rel_meta_path: str,
        meta_content: str,
    ) -> None:
        store_dir = tmp_path / "malformed_lifecycle_store"
        meta_file = store_dir / rel_meta_path
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(meta_content, encoding="utf-8")

        if allow_file_store:
            monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        else:
            monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)

        with pytest.raises(ValueError, match="Manual migration is required") as exc_info:
            ModelRegistry(experiment_name="bad_stage_exp", tracking_uri=str(store_dir))

        self._assert_no_unsafe_shell_migration_command(str(exc_info.value))
        assert not (store_dir / "mlflow.db").exists()

    def test_global_registry_uri_does_not_override_instance_clients(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import numpy as np
        from mlflow.tracking._model_registry import utils as mr_utils

        store_a = tmp_path / "reg_iso_a"
        store_b = tmp_path / "reg_iso_b"
        store_c = tmp_path / "reg_iso_c"
        store_c.mkdir()
        uri_c = f"sqlite:///{(store_c / 'mlflow.db').resolve().as_posix()}"

        monkeypatch.setattr(mr_utils, "_registry_uri", None)
        monkeypatch.delenv("MLFLOW_REGISTRY_URI", raising=False)
        mlflow.set_registry_uri(uri_c)
        try:
            reg_a = ModelRegistry(experiment_name="reg_exp_a", tracking_uri=str(store_a))
            reg_b = ModelRegistry(experiment_name="reg_exp_b", tracking_uri=str(store_b))

            run_a = reg_a.log_training_run(
                model=self._constant_model(11.0),
                params={"store": "a"},
                metrics={"sharpe_ratio": 1.1},
                model_name="model",
            )
            run_b = reg_b.log_training_run(
                model=self._constant_model(22.0),
                params={"store": "b"},
                metrics={"sharpe_ratio": 2.2},
                model_name="model",
            )

            reg_a.register_model(run_a, "model", "shared_prod", stage="production")
            reg_b.register_model(run_b, "model", "shared_prod", stage="production")

            client_c = MlflowClient(tracking_uri=uri_c, registry_uri=uri_c)
            assert client_c.search_registered_models() == []
            assert list(reg_a.list_registered_models()["run_id"]) == [run_a]
            assert list(reg_b.list_registered_models()["run_id"]) == [run_b]

            probe = np.array([[0.0]])
            assert float(reg_a.get_production_model("shared_prod").predict(probe)[0]) == (
                pytest.approx(11.0)
            )
            assert float(reg_b.get_production_model("shared_prod").predict(probe)[0]) == (
                pytest.approx(22.0)
            )
        finally:
            monkeypatch.setattr(mr_utils, "_registry_uri", None)
            monkeypatch.delenv("MLFLOW_REGISTRY_URI", raising=False)

    def test_mlflow_artifacts_uri_bound_to_instance_under_mlflow_210_download_semantics(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        import numpy as np

        import medusa.models.registry as registry_mod

        saved_model_dir = tmp_path / "saved_sk"
        mlflow_sklearn.save_model(self._constant_model(77.0), str(saved_model_dir))
        downloaded_uris: list[str] = []

        class _RemoteClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri
                self.registry_uri = registry_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace:
                return SimpleNamespace(experiment_id="1")

            def get_latest_versions(
                self,
                name: str,
                stages: list[str] | None = None,
            ) -> list[SimpleNamespace]:
                return [SimpleNamespace(version="1")]

            def get_model_version_download_uri(self, name: str, version: str) -> str:
                return "mlflow-artifacts:/1/run_a/artifacts/model"

        def _mlflow_210_download_artifacts(
            *,
            artifact_uri: str | None = None,
            **_kwargs: object,
        ) -> str:
            # MLflow 2.10 ignores tracking_uri when artifact_uri is supplied and resolves
            # mlflow-artifacts:/ via the process-global tracking URI.
            assert artifact_uri is not None
            effective_uri = artifact_uri
            if effective_uri.startswith("mlflow-artifacts:"):
                effective_uri = registry_mod._resolve_mlflow_artifacts_uri(
                    effective_uri,
                    mlflow.get_tracking_uri(),
                )
            downloaded_uris.append(effective_uri)
            return str(saved_model_dir)

        prev_tracking = mlflow.get_tracking_uri()
        monkeypatch.setattr(registry_mod, "MlflowClient", _RemoteClient)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        monkeypatch.setattr(
            registry_mod.mlflow_artifacts,
            "download_artifacts",
            _mlflow_210_download_artifacts,
        )
        try:
            reg_a = ModelRegistry(
                experiment_name="remote_a",
                tracking_uri="http://server-a:5000",
            )
            mlflow.set_tracking_uri("http://server-b:5000")

            loaded = reg_a.get_production_model("prod_model")
            assert float(loaded.predict(np.array([[0.0]]))[0]) == pytest.approx(77.0)
            assert downloaded_uris == [
                "http://server-a:5000/api/2.0/mlflow-artifacts/artifacts/1/run_a/artifacts/model"
            ]

            with pytest.raises(ValueError, match="unresolved MLflow URI"):
                reg_a._download_uri_and_load_model("runs:/run_a/model")
        finally:
            mlflow.set_tracking_uri(prev_tracking)

    def test_mlflow_artifacts_proxy_downloads_from_bound_http_server_not_global(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import threading
        from http.server import ThreadingHTTPServer
        from types import SimpleNamespace

        import numpy as np

        import medusa.models.registry as registry_mod

        model_dir_a = tmp_path / "server_a_model"
        mlflow_sklearn.save_model(self._constant_model(55.0), str(model_dir_a))
        rel_root = "1/run_a/artifacts/model"
        hits_a: list[str] = []
        hits_b: list[str] = []

        server_a = ThreadingHTTPServer(("127.0.0.1", 0), _ArtifactProxyHandler)
        server_a.model_dir = model_dir_a  # type: ignore[attr-defined]
        server_a.hits = hits_a  # type: ignore[attr-defined]
        server_a.rel_root = rel_root  # type: ignore[attr-defined]

        server_b = ThreadingHTTPServer(("127.0.0.1", 0), _ArtifactProxyHandler)
        server_b.model_dir = None  # type: ignore[attr-defined]
        server_b.hits = hits_b  # type: ignore[attr-defined]
        server_b.rel_root = rel_root  # type: ignore[attr-defined]

        threading.Thread(target=server_a.serve_forever, daemon=True).start()
        threading.Thread(target=server_b.serve_forever, daemon=True).start()

        uri_a = f"http://127.0.0.1:{server_a.server_address[1]}"
        uri_b = f"http://127.0.0.1:{server_b.server_address[1]}"

        class _ProxyClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri
                self.registry_uri = registry_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace:
                return SimpleNamespace(experiment_id="1")

            def get_latest_versions(
                self,
                name: str,
                stages: list[str] | None = None,
            ) -> list[SimpleNamespace]:
                return [SimpleNamespace(version="1")]

            def get_model_version_download_uri(self, name: str, version: str) -> str:
                return f"mlflow-artifacts:/{rel_root}"

        prev_tracking = mlflow.get_tracking_uri()
        self._disable_mlflow_telemetry_probes(monkeypatch)
        monkeypatch.setattr(registry_mod, "MlflowClient", _ProxyClient)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        try:
            reg_a = ModelRegistry(experiment_name="proxy_a", tracking_uri=uri_a)
            mlflow.set_tracking_uri(uri_b)

            loaded = reg_a.get_production_model("prod_model")
            assert float(loaded.predict(np.array([[0.0]]))[0]) == pytest.approx(55.0)
            assert hits_a
            assert hits_b == []
        finally:
            mlflow.set_tracking_uri(prev_tracking)
            server_a.shutdown()
            server_b.shutdown()
            server_a.server_close()
            server_b.server_close()

    def test_log_artifact_from_dict_rejects_copied_uuid_across_stores(
        self,
        tmp_path: Path,
    ) -> None:
        import shutil

        store_a = tmp_path / "copied_a"
        store_b = tmp_path / "copied_b"

        reg_a = ModelRegistry(experiment_name="shared_exp", tracking_uri=str(store_a))
        finished_run_id = reg_a.log_training_run(
            model={"m": 1},
            params={"k": "v"},
            metrics={"sharpe_ratio": 1.0},
        )
        running_run_id = reg_a.client.create_run(experiment_id=reg_a.experiment_id).info.run_id

        store_b.mkdir()
        shutil.copy2(store_a / "mlflow.db", store_b / "mlflow.db")
        reg_b = ModelRegistry(experiment_name="shared_exp", tracking_uri=str(store_b))
        assert reg_b.experiment_id == reg_a.experiment_id

        # Case 1: copied RUNNING UUID active under global store_b must not write into store_a.
        mlflow.set_tracking_uri(reg_b.tracking_uri)
        with (
            mlflow.start_run(run_id=running_run_id),
            pytest.raises(ValueError, match="explicit keyword argument 'run_id'"),
        ):
            reg_a.log_artifact_from_dict({"leak": "running"}, "leak_running.json")
        assert reg_a.client.list_artifacts(running_run_id) == []

        # Case 2: copied RUNNING UUID active in store_b even after switching global URI to store_a
        # must still fail closed on legacy 2-arg call without implicit active-run fallback.
        mlflow.set_tracking_uri(reg_b.tracking_uri)
        with mlflow.start_run(run_id=running_run_id):
            mlflow.set_tracking_uri(reg_a.tracking_uri)
            try:
                with pytest.raises(ValueError, match="explicit keyword argument 'run_id'"):
                    reg_a.log_artifact_from_dict({"leak": "switched_a"}, "leak_switched_a.json")
            finally:
                mlflow.set_tracking_uri(reg_b.tracking_uri)
        assert reg_a.client.list_artifacts(running_run_id) == []

        # Case 3: copied FINISHED UUID resumed in store_b also fails closed on legacy 2-arg call.
        mlflow.set_tracking_uri(reg_b.tracking_uri)
        with mlflow.start_run(run_id=finished_run_id):
            mlflow.set_tracking_uri(reg_a.tracking_uri)
            try:
                with pytest.raises(ValueError, match="explicit keyword argument 'run_id'"):
                    reg_a.log_artifact_from_dict({"leak": "resumed"}, "leak_resumed.json")
            finally:
                mlflow.set_tracking_uri(reg_b.tracking_uri)
        assert reg_a.client.list_artifacts(finished_run_id) == []

    @pytest.mark.parametrize(
        "bad_filename",
        [
            "../sentinel.txt",
            "../../sentinel.txt",
            "sub/config.json",
            "sub\\config.json",
            "..",
            ".",
            "",
        ],
    )
    def test_log_artifact_from_dict_rejects_path_traversal_and_absolute_filename(
        self,
        tmp_path: Path,
        bad_filename: str,
    ) -> None:
        store_dir = tmp_path / "traversal_store"
        sentinel = tmp_path / "sentinel.txt"
        sentinel.write_text("do-not-truncate", encoding="utf-8")

        reg = ModelRegistry(experiment_name="traversal_exp", tracking_uri=str(store_dir))
        run_id = reg.log_training_run(model={"m": 1}, params={"k": "v"}, metrics={"m": 1.0})
        with pytest.raises(ValueError, match="Invalid artifact filename"):
            reg.log_artifact_from_dict({"bad": True}, bad_filename, run_id=run_id)
        with pytest.raises(ValueError, match="Invalid artifact filename"):
            reg.log_artifact_from_dict({"bad": True}, str(sentinel), run_id=run_id)

        assert sentinel.read_text(encoding="utf-8") == "do-not-truncate"
        assert reg.client.list_artifacts(run_id) == []

    def test_register_model_preserves_spaces_in_s3_object_key(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        import numpy as np

        import medusa.models.registry as registry_mod

        seen_sources: list[str] = []

        class _S3FakeClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace:
                return SimpleNamespace(experiment_id="1")

            def get_run(self, run_id: str) -> SimpleNamespace:
                return SimpleNamespace(
                    info=SimpleNamespace(artifact_uri="s3://medusa-bucket/exp/run1/artifacts"),
                    outputs=None,
                )

            def list_artifacts(self, *_args: object, **_kwargs: object) -> list[SimpleNamespace]:
                raise AssertionError("Must use instance-bound artifact repo, not client fallback")

            def create_registered_model(self, name: str) -> None:
                return None

            def create_model_version(
                self,
                *,
                name: str,
                source: str,
                run_id: str,
            ) -> SimpleNamespace:
                seen_sources.append(source)
                return SimpleNamespace(version="1")

            def transition_model_version_stage(
                self,
                *,
                name: str,
                version: str,
                stage: str,
            ) -> None:
                return None

        seen_repo_uris: list[str] = []

        class _S3FakeRepo:
            def list_artifacts(self, path: str | None = None) -> list[SimpleNamespace]:
                return [SimpleNamespace(path=f"{path}/MLmodel")]

        def _fake_get_repo(artifact_uri: str) -> _S3FakeRepo:
            seen_repo_uris.append(artifact_uri)
            return _S3FakeRepo()

        with monkeypatch.context() as mp:
            mp.setattr(registry_mod, "MlflowClient", _S3FakeClient)
            mp.setattr(registry_mod, "get_artifact_repository", _fake_get_repo)
            mp.setattr(registry_mod.mlflow, "set_tracking_uri", lambda _uri: None)
            mp.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
            s3_reg = ModelRegistry(experiment_name="s3_exp", tracking_uri="http://127.0.0.1:5000")
            s3_reg.register_model("run1", "my model", "s3_reg_model", stage="production")

        assert seen_repo_uris == ["s3://medusa-bucket/exp/run1/artifacts"]
        assert seen_sources == ["s3://medusa-bucket/exp/run1/artifacts/my model"]

        # End-to-end SQLite store with space in model_name also round-trips cleanly.
        local_reg = ModelRegistry(
            experiment_name="space_model_exp",
            tracking_uri=str(tmp_path / "space_model_store"),
        )
        run_id = local_reg.log_training_run(
            model=self._constant_model(33.0),
            params={"name": "space"},
            metrics={"sharpe_ratio": 3.3},
            model_name="my model",
        )
        probe = np.array([[0.0]])
        assert float(
            local_reg.get_best_model(metric="sharpe_ratio", model_name="my model").predict(probe)[0]
        ) == pytest.approx(33.0)
        local_reg.register_model(run_id, "my model", "space_prod", stage="production")
        assert float(local_reg.get_production_model("space_prod").predict(probe)[0]) == (
            pytest.approx(33.0)
        )

    def test_log_training_run_marks_failed_on_keyboard_interrupt(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import medusa.models.registry as registry_mod

        store_dir = tmp_path / "interrupt_store"
        reg = ModelRegistry(experiment_name="interrupt_exp", tracking_uri=str(store_dir))

        def _interrupt_save(*_args: object, **_kwargs: object) -> None:
            raise KeyboardInterrupt("simulated interrupt")

        monkeypatch.setattr(registry_mod.mlflow_sklearn, "save_model", _interrupt_save)

        with pytest.raises(KeyboardInterrupt, match="simulated interrupt"):
            reg.log_training_run(
                model=self._constant_model(1.0),
                params={"lr": 0.1},
                metrics={"sharpe_ratio": 1.0},
                model_name="model",
            )

        runs = reg.client.search_runs(experiment_ids=[reg.experiment_id])
        assert len(runs) == 1
        assert runs[0].info.status == "FAILED"

    @pytest.mark.parametrize("special_model_name", ["v#2", "v%20"])
    def test_local_model_names_with_hash_and_percent_round_trip(
        self,
        tmp_path: Path,
        special_model_name: str,
    ) -> None:
        import numpy as np

        reg = ModelRegistry(
            experiment_name="special_model_exp",
            tracking_uri=str(tmp_path / "special_model_store"),
        )
        run_id = reg.log_training_run(
            model=self._constant_model(44.0),
            params={"label": special_model_name},
            metrics={"sharpe_ratio": 4.4},
            model_name=special_model_name,
        )
        probe = np.array([[0.0]])
        best = reg.get_best_model(metric="sharpe_ratio", model_name=special_model_name)
        assert float(best.predict(probe)[0]) == pytest.approx(44.0)

        reg.register_model(run_id, special_model_name, "special_prod", stage="production")
        prod = reg.get_production_model("special_prod")
        assert float(prod.predict(probe)[0]) == pytest.approx(44.0)

    @pytest.mark.parametrize("artifact_uri_mode", ["mlflow-artifacts", "direct-http"])
    def test_proxied_server_ab_isolates_log_training_run_and_get_best_model(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        artifact_uri_mode: str,
    ) -> None:
        import contextlib
        from types import SimpleNamespace

        import numpy as np

        import medusa.models.registry as registry_mod

        storage_a = tmp_path / "proxy_storage_a"
        storage_a.mkdir()
        hits_a: list[str] = []
        hits_b: list[str] = []
        run_uuid = "a" * 32
        rel_root = f"1/{run_uuid}/artifacts"

        prev_tracking = mlflow.get_tracking_uri()
        self._disable_mlflow_telemetry_probes(monkeypatch)
        with contextlib.ExitStack() as stack:
            stack.callback(mlflow.set_tracking_uri, prev_tracking)
            uri_a = self._start_proxy_server(stack, storage_a, hits_a, rel_root)
            uri_b = self._start_proxy_server(stack, None, hits_b, rel_root)

            run_artifact_uri = (
                f"mlflow-artifacts:/{rel_root}"
                if artifact_uri_mode == "mlflow-artifacts"
                else f"{uri_a}/api/2.0/mlflow-artifacts/artifacts/{rel_root}"
            )
            run_obj = SimpleNamespace(
                info=SimpleNamespace(
                    run_id=run_uuid,
                    experiment_id="1",
                    status="FINISHED",
                    start_time=0,
                    artifact_uri=run_artifact_uri,
                ),
                data=SimpleNamespace(params={}, metrics={"sharpe_ratio": 8.8}, tags={}),
                outputs=None,
            )

            monkeypatch.setattr(
                registry_mod,
                "MlflowClient",
                lambda tracking_uri, registry_uri=None: _ProxiedRunClient(
                    tracking_uri,
                    registry_uri,
                    run_obj=run_obj,
                ),
            )
            monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)

            reg_a = ModelRegistry(experiment_name="proxied_a", tracking_uri=uri_a)
            mlflow.set_tracking_uri(uri_b)

            extra_file = tmp_path / "extra.txt"
            extra_file.write_text("hello-a", encoding="utf-8")

            logged_run_id = reg_a.log_training_run(
                model=self._constant_model(88.0),
                params={"store": "a"},
                metrics={"sharpe_ratio": 8.8},
                artifacts=[str(extra_file)],
                model_name="model",
            )
            assert logged_run_id == run_uuid

            reg_a.log_artifact_from_dict({"cfg": "a"}, "cfg.json", run_id=logged_run_id)
            loaded = reg_a.get_best_model(metric="sharpe_ratio", model_name="model")
            assert float(loaded.predict(np.array([[0.0]]))[0]) == pytest.approx(88.0)
            assert (storage_a / "extra.txt").read_text(encoding="utf-8") == "hello-a"
            assert _json.loads((storage_a / "cfg.json").read_text(encoding="utf-8")) == {"cfg": "a"}
            assert hits_a
            assert hits_b == []

    def test_log_training_run_repo_construction_error_marks_run_failed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reg = ModelRegistry(
            experiment_name="repo_err_exp",
            tracking_uri=str(tmp_path / "repo_err_store"),
        )

        def _broken_repo(_run: object) -> object:
            raise RuntimeError("artifact backend unavailable")

        monkeypatch.setattr(reg, "_run_artifact_repo", _broken_repo)

        with pytest.raises(RuntimeError, match="artifact backend unavailable"):
            reg.log_training_run(
                model=self._constant_model(1.0),
                params={"lr": 0.1},
                metrics={"sharpe_ratio": 1.0},
                model_name="model",
            )

        runs = reg.client.search_runs(experiment_ids=[reg.experiment_id])
        assert len(runs) == 1
        assert runs[0].info.status == "FAILED"

    def test_log_training_run_uploads_directory_artifacts_under_basename(
        self,
        tmp_path: Path,
    ) -> None:
        reg = ModelRegistry(
            experiment_name="dir_artifact_exp",
            tracking_uri=str(tmp_path / "dir_artifact_store"),
        )
        report_dir = tmp_path / "reports"
        nested_file = report_dir / "nested" / "summary.txt"
        nested_file.parent.mkdir(parents=True)
        nested_file.write_text("nested-report-content", encoding="utf-8")

        run_id = reg.log_training_run(
            model={"m": 1},
            params={"k": "v"},
            metrics={"sharpe_ratio": 1.5},
            artifacts=[str(report_dir)],
        )

        downloaded = Path(reg.client.download_artifacts(run_id, "reports/nested/summary.txt"))
        assert downloaded.read_text(encoding="utf-8") == "nested-report-content"

    def test_artifact_proxy_handler_rejects_outside_sentinel_paths(
        self,
        tmp_path: Path,
    ) -> None:
        import http.client
        import threading
        from http.server import ThreadingHTTPServer

        outside_sentinel = tmp_path / "outside_sentinel.txt"
        outside_sentinel.write_text("top-secret-sentinel", encoding="utf-8")
        model_dir = tmp_path / "fixture_model"
        model_dir.mkdir()
        (model_dir / "allowed.txt").write_text("ok", encoding="utf-8")
        rel_root = "1/run_a/artifacts/model"
        hits: list[str] = []

        server = ThreadingHTTPServer(("127.0.0.1", 0), _ArtifactProxyHandler)
        server.model_dir = model_dir  # type: ignore[attr-defined]
        server.hits = hits  # type: ignore[attr-defined]
        server.rel_root = rel_root  # type: ignore[attr-defined]
        threading.Thread(target=server.serve_forever, daemon=True).start()

        try:
            port = server.server_address[1]
            for bad_path in (
                f"/api/2.0/mlflow-artifacts/artifacts/{rel_root}/../outside_sentinel.txt",
                f"/api/2.0/mlflow-artifacts/artifacts/{rel_root}/%2e%2e/outside_sentinel.txt",
                f"/api/2.0/mlflow-artifacts/artifacts/{rel_root}//etc/passwd",
            ):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", bad_path)
                resp = conn.getresponse()
                body = resp.read().decode("utf-8", errors="replace")
                conn.close()
                assert resp.status == 404
                assert "top-secret-sentinel" not in body
        finally:
            server.shutdown()
            server.server_close()

    def test_get_artifact_repository_1arg_compatibility(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import inspect
        from types import SimpleNamespace

        from mlflow.store.artifact.artifact_repository_registry import get_artifact_repository

        import medusa.models.registry as registry_mod

        sig = inspect.signature(get_artifact_repository)
        bound_check = sig.bind("file:///tmp/example")
        assert bound_check.args == ("file:///tmp/example",)

        seen_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def _strict_1arg_get_repo(*args: object, **kwargs: object) -> object:
            # Simulates MLflow 2.10's 1-arg get_artifact_repository(artifact_uri) signature.
            assert len(args) == 1 and not kwargs
            seen_calls.append((args, kwargs))
            return get_artifact_repository(str(args[0]))

        reg = ModelRegistry(
            experiment_name="compat_repo_exp",
            tracking_uri=str(tmp_path / "compat_repo_store"),
        )
        run = SimpleNamespace(
            info=SimpleNamespace(
                artifact_uri=(tmp_path / "compat_repo_store" / "artifacts").as_uri()
            )
        )
        monkeypatch.setattr(registry_mod, "get_artifact_repository", _strict_1arg_get_repo)

        repo = reg._run_artifact_repo(run)
        assert repo is not None
        assert len(seen_calls) == 1
        assert seen_calls[0][1] == {}

    @staticmethod
    def _install_dbfs_transport_spies(
        monkeypatch: pytest.MonkeyPatch,
        forbid_fn: object,
    ) -> int:
        import importlib

        spy_targets = (
            (
                "mlflow.store.artifact.databricks_tracking_artifact_repo",
                ("DatabricksSdkArtifactRepository", "DatabricksArtifactRepository"),
            ),
            (
                "mlflow.store.artifact.dbfs_artifact_repo",
                ("DatabricksArtifactRepository", "DbfsRestArtifactRepository"),
            ),
            (
                "mlflow.store.artifact.databricks_artifact_repo",
                ("DatabricksArtifactRepository",),
            ),
            (
                "mlflow.store.artifact.databricks_sdk_artifact_repo",
                ("DatabricksSdkArtifactRepository",),
            ),
        )
        installed_spies = 0
        for module_name, attr_names in spy_targets:
            try:
                mod = importlib.import_module(module_name)
            except ImportError:
                continue
            for attr_name in attr_names:
                if hasattr(mod, attr_name):
                    monkeypatch.setattr(mod, attr_name, forbid_fn)
                    installed_spies += 1
        return installed_spies

    @pytest.mark.parametrize(
        "dbfs_root_template",
        [
            "dbfs:/databricks/mlflow-tracking/1/{run_uuid}/artifacts",
            "dbfs://profile-a@databricks/databricks/mlflow-tracking/1/{run_uuid}/artifacts",
        ],
    )
    def test_dbfs_artifact_io_fails_closed_before_repository_or_sdk_io(
        self,
        monkeypatch: pytest.MonkeyPatch,
        dbfs_root_template: str,
    ) -> None:
        from types import SimpleNamespace

        import medusa.models.registry as registry_mod

        run_uuid = "b" * 32
        dbfs_root = dbfs_root_template.format(run_uuid=run_uuid)

        run_obj = SimpleNamespace(
            info=SimpleNamespace(
                run_id=run_uuid,
                experiment_id="1",
                status="FINISHED",
                start_time=0,
                artifact_uri=dbfs_root,
            ),
            data=SimpleNamespace(params={}, metrics={"sharpe_ratio": 6.6}, tags={}),
            outputs=None,
        )

        sdk_or_transport_calls: list[str] = []
        registry_mutations: list[str] = []

        def _forbid_sdk_repo(*args: object, **_kwargs: object) -> object:
            sdk_or_transport_calls.append(f"sdk_repo:{args}")
            raise AssertionError("DBFS SDK transport must not be constructed or called")

        def _forbid_download(*args: object, **kwargs: object) -> str:
            sdk_or_transport_calls.append(f"download:{kwargs.get('artifact_uri', args)}")
            raise AssertionError("DBFS download must be refused before downloader I/O")

        class _DatabricksFakeClient(_ProxiedRunClient):
            def get_latest_versions(
                self,
                name: str,
                stages: list[str] | None = None,
            ) -> list[SimpleNamespace]:
                return [SimpleNamespace(version="1")]

            def get_model_version_download_uri(self, name: str, version: str) -> str:
                return f"{dbfs_root}/model"

            def create_registered_model(self, name: str) -> SimpleNamespace:
                registry_mutations.append(f"create_registered_model:{name}")
                return SimpleNamespace(name=name)

            def create_model_version(self, **kwargs: object) -> SimpleNamespace:
                registry_mutations.append(f"create_model_version:{kwargs.get('name')}")
                return SimpleNamespace(version="1")

            def transition_model_version_stage(self, **kwargs: object) -> SimpleNamespace:
                registry_mutations.append(f"transition:{kwargs.get('name')}")
                return SimpleNamespace(version="1")

        prev_tracking = mlflow.get_tracking_uri()
        monkeypatch.setattr(
            registry_mod,
            "MlflowClient",
            lambda tracking_uri, registry_uri=None: _DatabricksFakeClient(
                tracking_uri,
                registry_uri,
                run_obj=run_obj,
            ),
        )
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        assert self._install_dbfs_transport_spies(monkeypatch, _forbid_sdk_repo) > 0
        monkeypatch.setattr(
            registry_mod.mlflow_artifacts,
            "download_artifacts",
            _forbid_download,
        )
        try:
            reg_a = ModelRegistry(
                experiment_name="db_exp_a",
                tracking_uri="databricks://profile-a",
            )
            mlflow.set_tracking_uri("databricks://profile-b")

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.log_training_run(
                    model=self._constant_model(66.0),
                    params={"profile": "a"},
                    metrics={"sharpe_ratio": 6.6},
                    model_name="model",
                )
            assert run_obj.info.status == "FAILED"

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.log_artifact_from_dict({"profile": "a"}, "cfg.json", run_id=run_uuid)

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.get_best_model(metric="sharpe_ratio", model_name="model")

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.register_model(run_uuid, "model", "prod_model", stage="production")

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.get_production_model("prod_model")

            assert sdk_or_transport_calls == []
            assert registry_mutations == []
        finally:
            mlflow.set_tracking_uri(prev_tracking)

    @pytest.mark.parametrize(
        "dbfs_model_uri_template",
        [
            "dbfs:/databricks/mlflow-tracking/1/logged_models/{model_id}/artifacts",
            "dbfs://profile-a@databricks/databricks/mlflow-tracking/1/logged_models/{model_id}/artifacts",
        ],
    )
    def test_register_model_with_dbfs_logged_model_output_fails_closed_without_mutations(
        self,
        monkeypatch: pytest.MonkeyPatch,
        dbfs_model_uri_template: str,
    ) -> None:
        from types import SimpleNamespace

        import medusa.models.registry as registry_mod

        run_uuid = "c" * 32
        model_id = "m-dbfs-1"
        dbfs_model_uri = dbfs_model_uri_template.format(model_id=model_id)

        run_obj = SimpleNamespace(
            info=SimpleNamespace(
                run_id=run_uuid,
                experiment_id="1",
                status="FINISHED",
                start_time=0,
                artifact_uri=f"dbfs:/databricks/mlflow-tracking/1/{run_uuid}/artifacts",
            ),
            data=SimpleNamespace(params={}, metrics={"sharpe_ratio": 7.7}, tags={}),
            outputs=SimpleNamespace(
                model_outputs=[SimpleNamespace(model_id=model_id, step=1)],
            ),
        )

        sdk_or_transport_calls: list[str] = []
        registry_mutations: list[str] = []

        def _forbid_sdk_repo(*args: object, **_kwargs: object) -> object:
            sdk_or_transport_calls.append(f"sdk_repo:{args}")
            raise AssertionError("DBFS SDK transport must not be constructed or called")

        def _forbid_download(*args: object, **kwargs: object) -> str:
            sdk_or_transport_calls.append(f"download:{kwargs.get('artifact_uri', args)}")
            raise AssertionError("DBFS download must be refused before downloader I/O")

        class _DatabricksLoggedModelClient(_ProxiedRunClient):
            def get_logged_model(self, requested_id: str) -> SimpleNamespace:
                assert requested_id == model_id
                return SimpleNamespace(
                    model_id=model_id,
                    name="model",
                    artifact_location=dbfs_model_uri,
                )

            def create_registered_model(self, name: str) -> SimpleNamespace:
                registry_mutations.append(f"create_registered_model:{name}")
                return SimpleNamespace(name=name)

            def create_model_version(self, **kwargs: object) -> SimpleNamespace:
                registry_mutations.append(f"create_model_version:{kwargs.get('name')}")
                return SimpleNamespace(version="1")

            def transition_model_version_stage(self, **kwargs: object) -> SimpleNamespace:
                registry_mutations.append(f"transition:{kwargs.get('name')}")
                return SimpleNamespace(version="1")

        prev_tracking = mlflow.get_tracking_uri()
        monkeypatch.setattr(
            registry_mod,
            "MlflowClient",
            lambda tracking_uri, registry_uri=None: _DatabricksLoggedModelClient(
                tracking_uri,
                registry_uri,
                run_obj=run_obj,
            ),
        )
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)
        assert self._install_dbfs_transport_spies(monkeypatch, _forbid_sdk_repo) > 0
        monkeypatch.setattr(
            registry_mod.mlflow_artifacts,
            "download_artifacts",
            _forbid_download,
        )
        try:
            reg_a = ModelRegistry(
                experiment_name="db_exp_a",
                tracking_uri="databricks://profile-a",
            )
            mlflow.set_tracking_uri("databricks://profile-b")

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.register_model(run_uuid, "model", "prod_model", stage="production")

            with pytest.raises(ValueError, match="DBFS artifact I/O is refused"):
                reg_a.get_best_model(metric="sharpe_ratio", model_name="model")

            assert registry_mutations == []
            assert sdk_or_transport_calls == []
        finally:
            mlflow.set_tracking_uri(prev_tracking)

    def test_start_proxy_server_cleans_up_without_hanging_when_thread_start_fails(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import contextlib
        import threading
        import time
        from http.server import ThreadingHTTPServer

        events: list[str] = []
        orig_close = ThreadingHTTPServer.server_close
        orig_shutdown = ThreadingHTTPServer.shutdown

        def _spy_close(server: ThreadingHTTPServer) -> None:
            events.append("server_close")
            orig_close(server)

        def _spy_shutdown(server: ThreadingHTTPServer) -> None:
            events.append("shutdown")
            orig_shutdown(server)

        def _failing_start(_self: threading.Thread) -> None:
            raise RuntimeError("cannot start thread")

        monkeypatch.setattr(ThreadingHTTPServer, "server_close", _spy_close)
        monkeypatch.setattr(ThreadingHTTPServer, "shutdown", _spy_shutdown)
        monkeypatch.setattr(threading.Thread, "start", _failing_start)

        started = time.monotonic()
        with (
            pytest.raises(RuntimeError, match="cannot start thread"),
            contextlib.ExitStack() as stack,
        ):
            self._start_proxy_server(stack, tmp_path, [], "1/run/artifacts")
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
        assert events == ["server_close"]

    def test_register_model_raises_mlflow_exception_when_run_artifact_uri_missing(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        from mlflow.exceptions import MlflowException

        import medusa.models.registry as registry_mod

        run_uuid = "d" * 32
        run_obj = SimpleNamespace(
            info=SimpleNamespace(
                run_id=run_uuid,
                experiment_id="1",
                status="FINISHED",
                start_time=0,
                artifact_uri=None,
            ),
            data=SimpleNamespace(params={}, metrics={}, tags={}),
            outputs=None,
        )

        monkeypatch.setattr(
            registry_mod,
            "MlflowClient",
            lambda tracking_uri, registry_uri=None: _ProxiedRunClient(
                tracking_uri,
                registry_uri,
                run_obj=run_obj,
            ),
        )
        monkeypatch.setattr(registry_mod.mlflow, "set_tracking_uri", lambda _uri: None)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)

        reg = ModelRegistry(experiment_name="missing_uri_exp", tracking_uri="http://127.0.0.1:5000")

        with pytest.raises(MlflowException, match="Unable to find model 'model'"):
            reg.register_model(run_uuid, "model", "prod_model", stage="production")

    def test_list_registered_models_handles_none_latest_versions(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        import medusa.models.registry as registry_mod

        class _RegisteredModelsClient:
            def __init__(self, tracking_uri: str, registry_uri: str | None = None) -> None:
                self.tracking_uri = tracking_uri
                self.registry_uri = registry_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace:
                return SimpleNamespace(experiment_id="1", name=name)

            def search_registered_models(self) -> list[SimpleNamespace]:
                return [
                    SimpleNamespace(name="empty_model", latest_versions=None),
                    SimpleNamespace(
                        name="active_model",
                        latest_versions=[
                            SimpleNamespace(
                                version="2",
                                current_stage="Production",
                                run_id="run-2",
                            )
                        ],
                    ),
                ]

        monkeypatch.setattr(registry_mod, "MlflowClient", _RegisteredModelsClient)
        monkeypatch.setattr(registry_mod.mlflow, "set_tracking_uri", lambda _uri: None)
        monkeypatch.setattr(registry_mod.mlflow, "set_experiment", lambda _name: None)

        reg = ModelRegistry(experiment_name="reg_models_exp", tracking_uri="http://127.0.0.1:5000")

        df = reg.list_registered_models()

        assert len(df) == 1
        assert df.iloc[0]["name"] == "active_model"
        assert df.iloc[0]["version"] == "2"
        assert df.iloc[0]["stage"] == "Production"
        assert df.iloc[0]["run_id"] == "run-2"


def test_registry_import_error() -> None:
    """Test that ImportError is raised when MLflow not installed."""
    if HAS_MLFLOW:
        pytest.skip("MLflow is installed")

    # This would fail at import, so we can't test it directly
    assert not HAS_MLFLOW


class _ProxiedRunClient:
    def __init__(
        self,
        tracking_uri: str,
        registry_uri: str | None = None,
        *,
        run_obj: object,
    ) -> None:
        self.tracking_uri = tracking_uri
        self.registry_uri = registry_uri
        self._run_obj = run_obj

    def get_experiment_by_name(self, name: str) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(experiment_id="1", name=name)

    def create_run(self, experiment_id: str) -> object:
        assert experiment_id == "1"
        return self._run_obj

    def get_run(self, run_id: str) -> object:
        assert run_id == self._run_obj.info.run_id  # type: ignore[attr-defined]
        return self._run_obj

    def log_batch(self, **_kwargs: object) -> None:
        return None

    def set_terminated(self, run_id: str, status: str | None = None) -> None:
        assert run_id == self._run_obj.info.run_id  # type: ignore[attr-defined]
        self._run_obj.info.status = status  # type: ignore[attr-defined]

    def search_runs(self, **_kwargs: object) -> list[object]:
        class _Page(list):
            token = None

        return _Page([self._run_obj])

    def log_artifact(self, *_args: object, **_kwargs: object) -> None:
        raise AssertionError("Must use instance-bound artifact repo, not global cache")

    def log_artifacts(self, *_args: object, **_kwargs: object) -> None:
        raise AssertionError("Must use instance-bound artifact repo, not global cache")

    def list_artifacts(self, *_args: object, **_kwargs: object) -> list[object]:
        raise AssertionError("Must use instance-bound artifact repo, not global cache")

    def download_artifacts(self, *_args: object, **_kwargs: object) -> str:
        raise AssertionError("Must use instance-bound artifact repo, not global cache")


class _ArtifactProxyHandler(BaseHTTPRequestHandler):
    _prefix = "/api/2.0/mlflow-artifacts/artifacts"

    def log_message(self, *_args: object, **_kwargs: object) -> None:
        return None

    def _send_json(self, payload: dict[str, object]) -> None:
        body = _json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _safe_target(root_dir: Path, raw_rel_path: str, *, allow_root: bool = False) -> Path | None:
        from pathlib import PurePosixPath
        from urllib.parse import unquote

        decoded = unquote(raw_rel_path)
        if not decoded:
            return root_dir.resolve() if allow_root else None
        if decoded.startswith("/") or "\\" in decoded:
            return None
        parts = PurePosixPath(decoded).parts
        if not parts or any(part in {"", ".", ".."} for part in parts):
            return None
        resolved_root = root_dir.resolve()
        candidate = (resolved_root / Path(*parts)).resolve()
        if not candidate.is_relative_to(resolved_root):
            return None
        if candidate == resolved_root and not allow_root:
            return None
        return candidate

    def _serve_listing(self, req_path: str, root_dir: Path, rel_root: str) -> bool:
        if req_path == rel_root:
            rel_sub = ""
        elif req_path.startswith(f"{rel_root}/"):
            rel_sub = req_path.removeprefix(f"{rel_root}/")
        else:
            return False
        target = self._safe_target(root_dir, rel_sub, allow_root=True)
        if target is None or not target.exists():
            return False
        if target.is_file():
            self._send_json({"files": []})
            return True
        files = [
            {
                "path": entry.name,
                "is_dir": entry.is_dir(),
                "file_size": entry.stat().st_size if entry.is_file() else 0,
            }
            for entry in sorted(target.iterdir())
        ]
        self._send_json({"files": files})
        return True

    def do_GET(self) -> None:
        hits: list[str] = self.server.hits  # type: ignore[attr-defined]
        model_dir: Path | None = self.server.model_dir  # type: ignore[attr-defined]
        rel_root: str = self.server.rel_root  # type: ignore[attr-defined]
        hits.append(f"GET {self.path}")
        if model_dir is None:
            self.send_error(404)
            return
        parsed = _urlsplit(self.path)
        if parsed.path == self._prefix:
            req_path = _parse_qs(parsed.query).get("path", [""])[0]
            if self._serve_listing(req_path, model_dir, rel_root):
                return
        file_prefix = f"{self._prefix}/{rel_root}/"
        if parsed.path.startswith(file_prefix):
            target = self._safe_target(model_dir, parsed.path.removeprefix(file_prefix))
            if target is not None and target.is_file():
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        self.send_error(404)

    def do_PUT(self) -> None:
        hits: list[str] = self.server.hits  # type: ignore[attr-defined]
        model_dir: Path | None = self.server.model_dir  # type: ignore[attr-defined]
        rel_root: str = self.server.rel_root  # type: ignore[attr-defined]
        hits.append(f"PUT {self.path}")
        if model_dir is None:
            self.send_error(404)
            return
        parsed = _urlsplit(self.path)
        file_prefix = f"{self._prefix}/{rel_root}/"
        if not parsed.path.startswith(file_prefix):
            self.send_error(404)
            return
        target = self._safe_target(model_dir, parsed.path.removeprefix(file_prefix))
        if target is None:
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        self.send_response(200)
        self.end_headers()


def test_registry_imports_cleanly_when_mlflow_and_yaml_absent() -> None:
    import subprocess
    import sys

    script = (
        "import sys\n"
        "class _BlockOptional:\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        root = fullname.split('.', 1)[0]\n"
        "        if root in {'mlflow', 'yaml'}:\n"
        "            raise ModuleNotFoundError(f'No module named {fullname!r}', name=fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockOptional())\n"
        "import medusa.models.registry as reg\n"
        "assert reg.HAS_MLFLOW is False\n"
        "try:\n"
        "    reg.ModelRegistry()\n"
        "except ImportError as exc:\n"
        "    assert 'MLflow not installed' in str(exc)\n"
        "else:\n"
        "    raise AssertionError('Expected ImportError when MLflow is absent')\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"Subprocess failed:\n{res.stderr}"
