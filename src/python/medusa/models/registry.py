"""MLflow experiment tracking and model registry for ML training runs."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, quote, unquote, urlparse, urlsplit, urlunsplit
from urllib.request import url2pathname

import pandas as pd
import yaml  # type: ignore[import-untyped]
from loguru import logger

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

try:
    import mlflow
    import mlflow.pytorch
    from mlflow.exceptions import MlflowException
    from mlflow.tracking import MlflowClient

    HAS_MLFLOW = True
except ImportError:
    HAS_MLFLOW = False

_RESERVED_EXPERIMENT_SUBDIRS = frozenset({"tags", "datasets", "traces", "models", ".trash", "artifacts"})
_INIT_THREAD_LOCKS_GUARD = threading.Lock()
_INIT_THREAD_LOCKS: dict[Path, threading.Lock] = {}


@dataclass(frozen=True)
class _LegacyIdentities:
    experiment_ids: frozenset[int]
    deleted_experiment_ids: frozenset[int]
    default_experiment_name: str | None
    runs: frozenset[tuple[str, int]]
    registered_models: frozenset[str]
    model_versions: frozenset[tuple[str, int]]


def _redact_tracking_uri(uri: str) -> str:
    """Strip userinfo, query parameters, and fragments before logging a URI."""
    parsed = urlsplit(uri)
    if not parsed.scheme or not parsed.netloc:
        return uri.split("?", 1)[0].split("#", 1)[0]
    safe_netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, safe_netloc, parsed.path, "", ""))


def _sqlite_uri_for_path(db_path: Path) -> str:
    return f"sqlite:///{quote(db_path.as_posix(), safe='/:')}"


def _local_sqlite_db_path(tracking_uri: str) -> Path | None:
    if tracking_uri[:10].lower() != "sqlite:///":
        return None
    raw_path = tracking_uri[10:].split("?", 1)[0]
    if not raw_path or raw_path == ":memory:":
        return None
    return Path(unquote(raw_path)).expanduser().resolve()


def _find_stale_staging_files(db_path: Path) -> list[Path]:
    parent = db_path.parent
    if not parent.is_dir():
        return []
    prefix = f"{db_path.name}.migrating"
    return sorted(entry for entry in parent.iterdir() if entry.name.startswith(prefix))


def _raise_stale_staging_error(db_path: Path, staging_files: list[Path]) -> None:
    staging_list = ", ".join(str(path) for path in staging_files)
    raise ValueError(
        f"Stale MLflow migration staging file detected ({staging_list}) alongside '{db_path}'. "
        "Refusing to open or overwrite the SQLite database automatically. "
        "Inspect and back up both files manually (do not overwrite an existing database that may "
        "contain newer SQLite-only runs), remove stale staging files once verified, or run "
        "`mlflow migrate-filestore` into a new empty SQLite target outside startup."
    )


def _ensure_no_stale_staging(db_path: Path) -> None:
    staging_files = _find_stale_staging_files(db_path)
    if staging_files:
        _raise_stale_staging_error(db_path, staging_files)


def _has_existing_file_store(local_dir: Path) -> bool:
    if not local_dir.is_dir():
        return False
    for child in local_dir.iterdir():
        if not child.is_dir() or child.name == "artifacts":
            continue
        if (child / "meta.yaml").is_file():
            return True
        if child.name in {".trash", "models"} and any(
            (nested / "meta.yaml").is_file() for nested in child.iterdir() if nested.is_dir()
        ):
            return True
    return False


def _load_meta_yaml(path: Path) -> dict[str, Any] | None:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _iter_legacy_experiment_dirs(source_dir: Path) -> Iterator[tuple[Path, bool]]:
    for child in source_dir.iterdir():
        if not child.is_dir() or child.name in {".trash", "models", "artifacts"}:
            continue
        if (child / "meta.yaml").is_file():
            yield child, False

    trash_dir = source_dir / ".trash"
    if trash_dir.is_dir():
        for child in trash_dir.iterdir():
            if child.is_dir() and (child / "meta.yaml").is_file():
                yield child, True


def _collect_legacy_models(
    source_dir: Path,
) -> tuple[frozenset[str], frozenset[tuple[str, int]]] | None:
    models_dir = source_dir / "models"
    if not models_dir.is_dir():
        return frozenset(), frozenset()

    registered_models: set[str] = set()
    model_versions: set[tuple[str, int]] = set()
    for model_dir in models_dir.iterdir():
        if not model_dir.is_dir() or not (model_dir / "meta.yaml").is_file():
            continue
        model_meta = _load_meta_yaml(model_dir / "meta.yaml")
        if model_meta is None:
            return None
        model_name = model_meta.get("name") or model_dir.name
        if not isinstance(model_name, str) or not model_name:
            return None
        registered_models.add(model_name)

        for ver_dir in model_dir.iterdir():
            if (
                not ver_dir.is_dir()
                or not ver_dir.name.startswith("version-")
                or not (ver_dir / "meta.yaml").is_file()
            ):
                continue
            ver_meta = _load_meta_yaml(ver_dir / "meta.yaml")
            if ver_meta is None:
                return None
            raw_ver = ver_meta.get("version", ver_dir.name.removeprefix("version-"))
            try:
                model_versions.add((model_name, int(raw_ver)))
            except (TypeError, ValueError):
                return None

    return frozenset(registered_models), frozenset(model_versions)


def _collect_legacy_identities(source_dir: Path) -> _LegacyIdentities | None:
    experiment_ids: set[int] = set()
    deleted_experiment_ids: set[int] = set()
    default_experiment_name: str | None = None
    runs: set[tuple[str, int]] = set()

    for exp_dir, in_trash in _iter_legacy_experiment_dirs(source_dir):
        exp_meta = _load_meta_yaml(exp_dir / "meta.yaml")
        if exp_meta is None:
            return None
        try:
            exp_id = int(str(exp_meta.get("experiment_id", exp_dir.name)))
        except ValueError:
            return None
        experiment_ids.add(exp_id)
        if in_trash or exp_meta.get("lifecycle_stage") == "deleted":
            deleted_experiment_ids.add(exp_id)
        if exp_id == 0 and isinstance(exp_meta.get("name"), str):
            default_experiment_name = exp_meta["name"]

        for sub in exp_dir.iterdir():
            if (
                not sub.is_dir()
                or sub.name in _RESERVED_EXPERIMENT_SUBDIRS
                or not (sub / "meta.yaml").is_file()
            ):
                continue
            run_meta = _load_meta_yaml(sub / "meta.yaml")
            if run_meta is None:
                return None
            run_uuid = run_meta.get("run_uuid") or run_meta.get("run_id")
            if not isinstance(run_uuid, str) or not run_uuid:
                return None
            runs.add((run_uuid, exp_id))

    models_result = _collect_legacy_models(source_dir)
    if models_result is None:
        return None
    registered_models, model_versions = models_result

    return _LegacyIdentities(
        experiment_ids=frozenset(experiment_ids),
        deleted_experiment_ids=frozenset(deleted_experiment_ids),
        default_experiment_name=default_experiment_name,
        runs=frozenset(runs),
        registered_models=registered_models,
        model_versions=model_versions,
    )


def _sqlite_missing_legacy_data(source_dir: Path, db_path: Path) -> bool:
    identities = _collect_legacy_identities(source_dir)
    if identities is None:
        return True

    ro_uri = f"file:{quote(db_path.as_posix(), safe='/:')}?mode=ro"
    try:
        with contextlib.closing(sqlite3.connect(ro_uri, uri=True)) as conn:
            db_exps = {
                int(row[0]): (row[1], row[2])
                for row in conn.execute(
                    "SELECT experiment_id, name, lifecycle_stage FROM experiments"
                ).fetchall()
            }
            db_runs = {
                (row[0], int(row[1]))
                for row in conn.execute("SELECT run_uuid, experiment_id FROM runs").fetchall()
            }
            db_models = (
                {
                    row[0]
                    for row in conn.execute("SELECT name FROM registered_models").fetchall()
                }
                if identities.registered_models
                else set()
            )
            db_versions = (
                {
                    (row[0], int(row[1]))
                    for row in conn.execute("SELECT name, version FROM model_versions").fetchall()
                }
                if identities.model_versions
                else set()
            )
    except (sqlite3.Error, TypeError, ValueError):
        return True

    if not identities.experiment_ids.issubset(db_exps):
        return True
    if any(db_exps[exp_id][1] != "deleted" for exp_id in identities.deleted_experiment_ids):
        return True
    if (
        identities.default_experiment_name is not None
        and db_exps[0][0] != identities.default_experiment_name
    ):
        return True
    if not identities.runs.issubset(db_runs):
        return True
    if not identities.registered_models.issubset(db_models):
        return True
    return not identities.model_versions.issubset(db_versions)


def _needs_file_store_migration(source_dir: Path, db_path: Path) -> bool:
    if not _has_existing_file_store(source_dir):
        return False
    if not db_path.is_file() or _find_stale_staging_files(db_path):
        return True
    return _sqlite_missing_legacy_data(source_dir, db_path)


def _handle_existing_file_store(source_dir: Path, db_path: Path) -> tuple[str, str | None]:
    if os.environ.get("MLFLOW_ALLOW_FILE_STORE", "").lower() in {"true", "1"}:
        return source_dir.as_uri(), None
    staging_files = _find_stale_staging_files(db_path)
    if staging_files:
        _raise_stale_staging_error(db_path, staging_files)
    conflict_note = (
        f" An existing SQLite database at '{db_path}' is missing one or more legacy entities; "
        "do not overwrite it if it contains newer SQLite-only runs."
        if db_path.is_file()
        else ""
    )
    raise ValueError(
        f"Existing MLflow file store detected at '{source_dir}'.{conflict_note} "
        "Migrate it manually outside startup with `mlflow migrate-filestore` into a new empty "
        "SQLite database before moving it into place, or set MLFLOW_ALLOW_FILE_STORE=true to "
        "keep using the file store."
    )


def _resolve_file_uri_dir(parsed: ParseResult) -> Path:
    if parsed.netloc:
        if "@" in parsed.netloc:
            raise ValueError(
                "Credentials are not supported in file tracking URIs; "
                "use a local file:/// URI or a remote tracking server URI."
            )
        if parsed.netloc.lower() != "localhost":
            raise ValueError(
                f"Unsupported remote host '{parsed.netloc}' in file tracking URI; "
                "use a local file:/// URI or a remote tracking server URI."
            )
    if parsed.query or parsed.fragment:
        raise ValueError(
            "Query parameters and fragments are not supported in file tracking URIs; "
            "percent-encode literal '?' or '#' characters or pass a local filesystem path."
        )
    return Path(url2pathname(parsed.path)).expanduser().resolve()


def _normalize_sqlite_uri(tracking_uri: str) -> tuple[str, str | None]:
    db_path = _local_sqlite_db_path(tracking_uri)
    if db_path is not None:
        _ensure_no_stale_staging(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return tracking_uri, (db_path.parent / "artifacts").as_uri()
    return tracking_uri, None


def _normalize_default_tracking_uri() -> tuple[str, str | None]:
    default_db = Path("mlflow.db").resolve()
    legacy_dir = Path("mlruns").resolve()
    if _needs_file_store_migration(legacy_dir, default_db):
        return _handle_existing_file_store(legacy_dir, default_db)
    _ensure_no_stale_staging(default_db)
    return (
        _sqlite_uri_for_path(default_db),
        (default_db.parent / "artifacts").as_uri(),
    )


def _normalize_tracking_uri(tracking_uri: str | None) -> tuple[str, str | None]:
    """Normalize local tracking paths to SQLite URIs compatible with MLflow 2.x and 3.x."""
    if tracking_uri is None:
        return _normalize_default_tracking_uri()
    if tracking_uri == "databricks":
        return tracking_uri, None

    parsed = urlparse(tracking_uri)
    scheme = parsed.scheme.lower()

    if scheme == "sqlite":
        return _normalize_sqlite_uri(tracking_uri)
    if scheme == "file":
        local_dir = _resolve_file_uri_dir(parsed)
    elif scheme == "" or len(scheme) == 1:
        local_dir = Path(tracking_uri).expanduser().resolve()
    else:
        return tracking_uri, None

    db_path = local_dir / "mlflow.db"
    if _needs_file_store_migration(local_dir, db_path):
        return _handle_existing_file_store(local_dir, db_path)
    _ensure_no_stale_staging(db_path)

    local_dir.mkdir(parents=True, exist_ok=True)
    return _sqlite_uri_for_path(db_path), (local_dir / "artifacts").as_uri()


def _get_thread_lock(db_path: Path) -> threading.Lock:
    with _INIT_THREAD_LOCKS_GUARD:
        lock = _INIT_THREAD_LOCKS.get(db_path)
        if lock is None:
            lock = threading.Lock()
            _INIT_THREAD_LOCKS[db_path] = lock
        return lock


@contextlib.contextmanager
def _sqlite_init_lock(db_path: Path | None) -> Iterator[None]:
    if db_path is None:
        yield
        return
    thread_lock = _get_thread_lock(db_path)
    lock_path = db_path.with_name(f".{db_path.name}.init.lock")
    with thread_lock:
        if fcntl is None:
            yield
            return
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


class ModelRegistry:
    """MLflow experiment tracking and model registry for Medusa ML models.

    Features:
    - Auto-log training params, metrics, and artifacts
    - Compare experiments across runs
    - Retrieve best model by metric
    - Register and stage models (staging → production)
    """

    def __init__(
        self,
        experiment_name: str = "medusa",
        tracking_uri: str | None = None,
    ) -> None:
        """Initialize MLflow registry.

        Args:
            experiment_name: Name of the MLflow experiment.
            tracking_uri: MLflow tracking URI or local directory path. Defaults to
                'sqlite:///mlflow.db' unless an unmigrated './mlruns' file store exists.

        Raises:
            ImportError: If mlflow is not installed.
        """
        if not HAS_MLFLOW:
            raise ImportError("MLflow not installed. Install with: pip install mlflow>=2.10.0")

        resolved_uri, artifact_location = _normalize_tracking_uri(tracking_uri)

        self.experiment_name = experiment_name
        self.tracking_uri = resolved_uri

        with _sqlite_init_lock(_local_sqlite_db_path(resolved_uri)):
            mlflow.set_tracking_uri(resolved_uri)
            self.client = MlflowClient(tracking_uri=resolved_uri)
            self.experiment, self.experiment_id = self._ensure_experiment(
                experiment_name,
                artifact_location,
            )
            mlflow.set_experiment(experiment_name)

        logger.info(
            f"MLflow registry initialized: experiment={experiment_name}, "
            f"tracking_uri={_redact_tracking_uri(resolved_uri)}"
        )

    def _ensure_experiment(
        self,
        experiment_name: str,
        artifact_location: str | None,
    ) -> tuple[Any, str]:
        experiment = self.client.get_experiment_by_name(experiment_name)
        if experiment is not None:
            return experiment, experiment.experiment_id

        try:
            experiment_id = self.client.create_experiment(
                experiment_name,
                artifact_location=artifact_location,
            )
        except MlflowException as exc:
            if exc.error_code != "RESOURCE_ALREADY_EXISTS":
                raise
            experiment = self.client.get_experiment_by_name(experiment_name)
            if experiment is None:
                raise
            return experiment, experiment.experiment_id

        return self.client.get_experiment(experiment_id), experiment_id

    def log_training_run(
        self,
        model: Any,
        params: dict[str, Any],
        metrics: dict[str, float],
        artifacts: list[str] | None = None,
        tags: dict[str, str] | None = None,
        model_name: str | None = None,
    ) -> str:
        """Log a training run with params, metrics, and model artifacts.

        Args:
            model: Trained model object (PyTorch, sklearn, etc).
            params: Hyperparameters dictionary.
            metrics: Metrics dictionary (e.g., {"train_loss": 0.5, "val_sharpe": 1.2}).
            artifacts: List of file paths to log as artifacts.
            tags: Optional tags for the run (e.g., {"strategy": "sma_crossover"}).
            model_name: Optional model name for logging.

        Returns:
            MLflow run ID.
        """
        with mlflow.start_run() as run:
            # Log parameters
            mlflow.log_params(params)

            # Log metrics
            mlflow.log_metrics(metrics)

            # Log tags
            if tags:
                mlflow.set_tags(tags)

            # Log model
            if model_name:
                try:
                    mlflow.pytorch.log_model(model, model_name)
                except Exception:
                    # Fallback for non-PyTorch models
                    mlflow.sklearn.log_model(model, model_name)

            # Log artifacts
            if artifacts:
                for artifact_path in artifacts:
                    if Path(artifact_path).exists():
                        mlflow.log_artifact(artifact_path)
                    else:
                        logger.warning(f"Artifact not found: {artifact_path}")

            run_id = run.info.run_id
            logger.info(f"Logged MLflow run: {run_id}")

            return run_id

    def compare_runs(
        self,
        metric: str = "sharpe_ratio",
        max_results: int = 20,
    ) -> pd.DataFrame:
        """Compare all runs in current experiment by a metric.

        Args:
            metric: Metric name to sort by (e.g., "sharpe_ratio", "val_loss").
            max_results: Maximum number of runs to return.

        Returns:
            DataFrame with columns: run_id, params, metrics, tags.
        """
        runs = mlflow.search_runs(
            experiment_ids=[self.experiment_id],
            order_by=[f"metrics.{metric} DESC"],
            max_results=max_results,
        )

        if runs.empty:
            logger.warning("No runs found in experiment")
            return pd.DataFrame()

        # Select relevant columns
        cols = ["run_id", "start_time", "status"]
        param_cols = [c for c in runs.columns if c.startswith("params.")]
        metric_cols = [c for c in runs.columns if c.startswith("metrics.")]

        result = runs[cols + param_cols + metric_cols].copy()

        logger.info(f"Retrieved {len(result)} runs for comparison")
        return result

    def get_best_model(
        self,
        metric: str = "sharpe_ratio",
        model_name: str = "model",
    ) -> Any:
        """Load the best model by a metric from the registry.

        Args:
            metric: Metric to optimize (e.g., "sharpe_ratio", "val_loss").
            model_name: Name of the logged model artifact.

        Returns:
            Model object — may be PyTorch nn.Module, sklearn estimator, or custom model.
            Type depends on what was logged during training.

        Raises:
            ValueError: If no runs found or model not logged.
        """
        # Find best run
        runs = mlflow.search_runs(
            experiment_ids=[self.experiment_id],
            order_by=[f"metrics.{metric} DESC"],
            max_results=1,
        )

        if runs.empty:
            raise ValueError("No runs found in experiment")

        best_run_id = runs.iloc[0]["run_id"]
        best_metric_value = runs.iloc[0][f"metrics.{metric}"]

        logger.info(f"Best run: {best_run_id} ({metric}={best_metric_value:.4f})")

        # Load model
        try:
            model_uri = f"runs:/{best_run_id}/{model_name}"
            model = mlflow.pytorch.load_model(model_uri)
        except Exception:
            # Fallback for sklearn models
            model = mlflow.sklearn.load_model(model_uri)

        return model

    def register_model(
        self,
        run_id: str,
        model_name: str,
        registered_model_name: str,
        stage: str = "staging",
    ) -> None:
        """Promote a model to the registry with a stage.

        Args:
            run_id: MLflow run ID.
            model_name: Name of the model artifact in the run.
            registered_model_name: Name for the registered model.
            stage: Model stage ("staging", "production", "archived").

        Raises:
            ValueError: If invalid stage specified.
        """
        valid_stages = {"staging", "production", "archived", "none"}
        if stage.lower() not in valid_stages:
            raise ValueError(f"Invalid stage: {stage}. Must be one of {valid_stages}")

        # Register model
        model_uri = f"runs:/{run_id}/{model_name}"
        registered_model = mlflow.register_model(model_uri, registered_model_name)

        # Transition to stage
        self.client.transition_model_version_stage(
            name=registered_model_name,
            version=registered_model.version,
            stage=stage.capitalize(),
        )

        logger.info(
            f"Registered model '{registered_model_name}' "
            f"(version {registered_model.version}) to stage '{stage}'"
        )

    def get_production_model(self, model_name: str) -> Any:
        """Load the production version of a registered model.

        Args:
            model_name: Registered model name.

        Returns:
            Loaded production model.
        """
        model_uri = f"models:/{model_name}/production"
        try:
            model = mlflow.pytorch.load_model(model_uri)
        except Exception:
            model = mlflow.sklearn.load_model(model_uri)

        logger.info(f"Loaded production model: {model_name}")
        return model

    def delete_experiment(self, experiment_id: str | None = None) -> None:
        """Delete an experiment and all its runs.

        Args:
            experiment_id: Experiment ID to delete. If None, deletes current experiment.

        Warning:
            This is a destructive operation and cannot be undone.
        """
        exp_id = experiment_id or self.experiment_id
        self.client.delete_experiment(exp_id)
        logger.warning(f"Deleted experiment: {exp_id}")

    def list_registered_models(self) -> pd.DataFrame:
        """List all registered models in the registry.

        Returns:
            DataFrame with model names, versions, and stages.
        """
        models = self.client.search_registered_models()

        data = []
        for model in models:
            for version in model.latest_versions:
                data.append(
                    {
                        "name": model.name,
                        "version": version.version,
                        "stage": version.current_stage,
                        "run_id": version.run_id,
                    }
                )

        return pd.DataFrame(data)

    def log_artifact_from_dict(self, data: dict[str, Any], filename: str) -> None:
        """Log a dictionary as a JSON artifact.

        Args:
            data: Dictionary to log.
            filename: Filename for the artifact (e.g., "config.json").
        """
        import json
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / filename
            with open(path, "w") as f:
                json.dump(data, f, indent=2)

            mlflow.log_artifact(str(path))
