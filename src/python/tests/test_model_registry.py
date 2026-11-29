"""Tests for MLflow model registry."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pytest

try:
    import mlflow

    from medusa.models.registry import ModelRegistry

    HAS_MLFLOW = True
except ImportError:
    HAS_MLFLOW = False


@pytest.fixture
def temp_mlruns() -> str:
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

        with mlflow.start_run():
            registry.log_artifact_from_dict(data, "config.json")
            run_id = mlflow.active_run().info.run_id

        # Verify artifact was logged
        client = mlflow.tracking.MlflowClient(tracking_uri=registry.tracking_uri)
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
        client = mlflow.tracking.MlflowClient(tracking_uri=registry.tracking_uri)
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
        with mlflow.start_run():
            registry.log_artifact_from_dict({"ok": True}, "meta.json")
            run_id = mlflow.active_run().info.run_id

        client = mlflow.tracking.MlflowClient(tracking_uri=explicit_uri)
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
            def __init__(self, tracking_uri: str) -> None:
                seen["client_uri"] = tracking_uri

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
        assert seen["artifact_location"] is None

    def test_existing_file_store_stops_with_migration_instruction(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legacy_dir = tmp_path / "legacy_mlruns"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "alpha", "0.5")
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.7)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="mlflow migrate-filestore"):
            ModelRegistry(experiment_name="legacy_exp", tracking_uri=str(legacy_dir))

        assert not (legacy_dir / "mlflow.db").exists()

    def test_existing_file_store_preserves_history_when_opt_in_enabled(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legacy_dir = tmp_path / "legacy_mlruns_opt_in"
        legacy_dir.mkdir()
        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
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
            def __init__(self, tracking_uri: str) -> None:
                self.tracking_uri = tracking_uri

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
            def __init__(self, tracking_uri: str) -> None:
                self.tracking_uri = tracking_uri

            def get_experiment_by_name(self, name: str) -> SimpleNamespace | None:
                nonlocal lookups
                lookups += 1
                if lookups == 1:
                    return None
                return SimpleNamespace(experiment_id="winning-42")

            def create_experiment(self, name: str, artifact_location: str | None = None) -> str:
                raise MlflowException("Experiment already exists", error_code=RESOURCE_ALREADY_EXISTS)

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
            def __init__(self, tracking_uri: str) -> None:
                self.tracking_uri = tracking_uri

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

        expected_uri = f"sqlite:///{quote((store_dir.resolve() / 'mlflow.db').as_posix(), safe='/:')}"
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
    def _extract_migration_command(exc_message: str) -> str:
        return exc_message.split("Migrate it with: ", 1)[1].split(" or set ", 1)[0]

    @staticmethod
    def _run_shell_migration(cmd_str: str) -> object:
        import os
        import subprocess
        import sys

        env = {k: v for k, v in os.environ.items() if k != "MLFLOW_ALLOW_FILE_STORE"}
        env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
        return subprocess.run(
            ["/bin/sh", "-c", cmd_str],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_default_init_stops_on_legacy_cwd_mlruns_and_migrates_cleanly(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        legacy_dir = tmp_path / "mlruns"
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("default_legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "beta", "0.25")
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.9)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="mlflow migrate-filestore") as exc_info:
            ModelRegistry(experiment_name="default_legacy_exp")

        assert not (tmp_path / "mlflow.db").exists()

        cmd_str = self._extract_migration_command(str(exc_info.value))
        result = self._run_shell_migration(cmd_str)
        assert result.returncode == 0, result.stderr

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
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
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

    def test_migration_command_for_space_path_runs_real_mlflow_cli(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        legacy_dir = tmp_path / "my legacy mlruns"
        legacy_dir.mkdir()

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("space_legacy_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_param(run.info.run_id, "window", "20")
        legacy_client.log_metric(run.info.run_id, "sharpe", 2.4)

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="mlflow migrate-filestore") as exc_info:
            ModelRegistry(experiment_name="space_legacy_exp", tracking_uri=str(legacy_dir))

        assert not (legacy_dir / "mlflow.db").exists()

        cmd_str = self._extract_migration_command(str(exc_info.value))
        assert "mlflow.db.migrating" in cmd_str
        assert "&& mv " in cmd_str

        result = self._run_shell_migration(cmd_str)
        assert result.returncode == 0, result.stderr
        assert (legacy_dir / "mlflow.db").exists()
        assert not (legacy_dir / "mlflow.db.migrating").exists()

        migrated = ModelRegistry(experiment_name="space_legacy_exp", tracking_uri=str(legacy_dir))
        runs = migrated.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.window"] == "20"
        assert runs.iloc[0]["metrics.sharpe"] == 2.4

    @pytest.mark.parametrize("use_default", [True, False])
    def test_failed_staged_migration_preserves_fail_closed_guard(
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
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
        exp_id = legacy_client.create_experiment("broken_migration_exp")
        run = legacy_client.create_run(exp_id)
        legacy_client.log_metric(run.info.run_id, "sharpe", 1.5)

        bad_run = legacy_dir / exp_id / "corrupt_run"
        bad_run.mkdir()
        (bad_run / "meta.yaml").write_text(":::[broken yaml", encoding="utf-8")

        monkeypatch.delenv("MLFLOW_ALLOW_FILE_STORE", raising=False)
        with pytest.raises(ValueError, match="mlflow migrate-filestore") as exc_info:
            ModelRegistry(experiment_name="broken_migration_exp", tracking_uri=tracking_uri)

        cmd_str = self._extract_migration_command(str(exc_info.value))
        failed = self._run_shell_migration(cmd_str)
        assert failed.returncode != 0
        assert not final_db.exists()

        with pytest.raises(ValueError, match="mlflow migrate-filestore"):
            ModelRegistry(experiment_name="broken_migration_exp", tracking_uri=tracking_uri)

        shutil.rmtree(bad_run)
        retried = self._run_shell_migration(cmd_str)
        assert retried.returncode == 0, retried.stderr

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
        legacy_client = mlflow.tracking.MlflowClient(tracking_uri=str(legacy_dir))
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
        with pytest.raises(ValueError, match="mlflow migrate-filestore"):
            ModelRegistry(experiment_name="schema_only_exp", tracking_uri=tracking_uri)

        monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
        registry = ModelRegistry(experiment_name="schema_only_exp", tracking_uri=tracking_uri)
        runs = registry.compare_runs(metric="sharpe")
        assert len(runs) == 1
        assert runs.iloc[0]["params.alpha"] == "0.5"
        assert runs.iloc[0]["metrics.sharpe"] == 1.8


def test_registry_import_error() -> None:
    """Test that ImportError is raised when MLflow not installed."""
    if HAS_MLFLOW:
        pytest.skip("MLflow is installed")

    # This would fail at import, so we can't test it directly
    assert not HAS_MLFLOW
