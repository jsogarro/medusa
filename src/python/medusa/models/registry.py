"""MLflow experiment tracking and model registry for ML training runs."""

from __future__ import annotations

import contextlib
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, quote, unquote, urlsplit, urlunsplit
from urllib.request import url2pathname

import pandas as pd
from loguru import logger

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    yaml = None  # type: ignore[assignment]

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

_INIT_THREAD_LOCKS_GUARD = threading.Lock()
_INIT_THREAD_LOCKS: dict[Path, threading.Lock] = {}
_RUN_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_RUN_DATA_DIRS = frozenset({"metrics", "params", "tags"})


def _redact_tracking_uri(uri: str) -> str:
    """Strip userinfo, query parameters, and fragments before logging a URI."""
    parsed = urlsplit(uri)
    if not parsed.scheme or not parsed.netloc:
        return uri.split("?", 1)[0].split("#", 1)[0]
    safe_netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, safe_netloc, parsed.path, "", ""))


def _sqlite_uri_for_path(db_path: Path) -> str:
    return f"sqlite:///{quote(db_path.as_posix(), safe='/:')}"


def _raw_local_sqlite_db_path(tracking_uri: str) -> Path | None:
    if tracking_uri[:10].lower() != "sqlite:///":
        return None
    raw_path = tracking_uri[10:].split("?", 1)[0]
    if not raw_path or raw_path == ":memory:":
        return None
    return Path(unquote(raw_path)).expanduser()


def _local_sqlite_db_path(tracking_uri: str) -> Path | None:
    raw_path = _raw_local_sqlite_db_path(tracking_uri)
    return raw_path.resolve() if raw_path is not None else None


def _find_stale_staging_files(db_path: Path) -> list[Path]:
    candidates = [db_path]
    resolved = db_path.resolve()
    if resolved != db_path:
        candidates.append(resolved)
    found: set[Path] = set()
    for candidate in candidates:
        parent = candidate.parent
        if not parent.is_dir():
            continue
        prefix = f"{candidate.name}.migrating"
        for entry in parent.iterdir():
            if entry.name.startswith(prefix):
                found.add(entry)
    return sorted(found)


def _raise_stale_staging_error(db_path: Path, staging_files: list[Path]) -> None:
    staging_list = ", ".join(str(path) for path in staging_files)
    raise ValueError(
        f"Stale MLflow migration staging file detected ({staging_list}) alongside '{db_path}'. "
        "Manual recovery is required before opening SQLite; refusing to open or overwrite "
        "the database automatically. Inspect and back up both files manually, then remove "
        "the stale staging files once verified."
    )


def _ensure_no_stale_staging(db_path: Path) -> None:
    staging_files = _find_stale_staging_files(db_path)
    if staging_files:
        _raise_stale_staging_error(db_path, staging_files)
    if db_path.is_symlink():
        raise ValueError(
            f"Symlinked SQLite database '{db_path}' is not supported; "
            "pass the target database path or directory directly."
        )


def _is_run_uuid(name: str) -> bool:
    return bool(_RUN_ID_RE.fullmatch(name))


def _is_allowed_sqlite_store_entry(entry: os.DirEntry[str], db_name: str) -> bool:
    name = entry.name
    if name == "artifacts":
        return entry.is_dir(follow_symlinks=False)
    if entry.is_dir():
        return False
    if name == db_name:
        return True
    if entry.is_symlink():
        return False
    return (
        name
        in {
            f"{db_name}-wal",
            f"{db_name}-shm",
            f"{db_name}-journal",
            f".{db_name}.init.lock",
        }
        or name.startswith(f"{db_name}.migrating")
    )


def _read_meta_yaml(meta_path: Path) -> dict[str, Any] | None:
    if yaml is None or not meta_path.is_file():
        return None
    try:
        loaded = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _is_logged_model_dir(model_dir: Path) -> bool:
    meta = _read_meta_yaml(model_dir / "meta.yaml")
    return meta is not None and ("model_id" in meta or "experiment_id" in meta)


def _is_valid_experiment_meta(exp_dir: Path, *, expected_stage: str | None = None) -> bool:
    if not exp_dir.name.isdigit():
        return False
    meta = _read_meta_yaml(exp_dir / "meta.yaml")
    if meta is None:
        return False
    stage = meta.get("lifecycle_stage")
    valid_stage = (
        stage == expected_stage if expected_stage is not None else stage in {"active", "deleted"}
    )
    return (
        str(meta.get("experiment_id")) == exp_dir.name
        and isinstance(meta.get("name"), str)
        and bool(meta["name"])
        and valid_stage
    )


def _is_valid_registered_model_meta(model_dir: Path) -> bool:
    meta = _read_meta_yaml(model_dir / "meta.yaml")
    if meta is None:
        return False
    creation_ts = meta.get("creation_timestamp")
    return (
        meta.get("name") == model_dir.name
        and isinstance(creation_ts, int)
        and not isinstance(creation_ts, bool)
        and "model_id" not in meta
        and "experiment_id" not in meta
    )


def _is_legacy_entity_subdir(local_dir: Path) -> bool:
    if (local_dir / "meta.yaml").is_file() or local_dir.name == ".trash":
        return True
    with os.scandir(local_dir) as entries:
        child_dirs = [Path(entry.path) for entry in entries if entry.is_dir()]
    child_names = {child.name for child in child_dirs}
    if _RUN_DATA_DIRS.issubset(child_names) or (
        _is_run_uuid(local_dir.name) and bool(_RUN_DATA_DIRS.intersection(child_names))
    ):
        return True
    for child in child_dirs:
        name = child.name
        if _is_run_uuid(name) or (
            name.startswith("version-") and name.removeprefix("version-").isdigit()
        ):
            return True
        if name == "models":
            with os.scandir(child) as model_entries:
                model_dirs = [Path(entry.path) for entry in model_entries if entry.is_dir()]
            if (local_dir.name.isdigit() and model_dirs) or any(
                _is_logged_model_dir(model_dir) for model_dir in model_dirs
            ):
                return True
    return False


def _is_proven_legacy_file_store_root(local_dir: Path) -> bool:
    with os.scandir(local_dir) as entries:
        child_dirs = [Path(entry.path) for entry in entries if entry.is_dir()]
    for child in child_dirs:
        if _is_valid_experiment_meta(child):
            return True
        if child.name == ".trash":
            with os.scandir(child) as trashed:
                if any(
                    entry.is_dir()
                    and _is_valid_experiment_meta(Path(entry.path), expected_stage="deleted")
                    for entry in trashed
                ):
                    return True
        if child.name == "models" and not local_dir.name.isdigit():
            with os.scandir(child) as model_entries:
                if any(
                    entry.is_dir() and _is_valid_registered_model_meta(Path(entry.path))
                    for entry in model_entries
                ):
                    return True
    return False


def _has_existing_file_store(local_dir: Path, db_name: str | None = None) -> bool:
    if not local_dir.is_dir():
        return False
    with os.scandir(local_dir) as entries:
        for entry in entries:
            if db_name is None or not _is_allowed_sqlite_store_entry(entry, db_name):
                return True
    return False


def _handle_existing_file_store(source_dir: Path, db_path: Path) -> tuple[str, str | None]:
    if _is_legacy_entity_subdir(source_dir):
        raise ValueError(
            f"'{source_dir}' appears to be an MLflow experiment or entity subdirectory "
            "rather than a tracking store root. Manual migration is required on the parent "
            "legacy MLflow store instead; refusing to open SQLite or direct file-store "
            "access on a subdirectory."
        )
    is_proven_legacy = _is_proven_legacy_file_store_root(source_dir)
    if is_proven_legacy and os.environ.get("MLFLOW_ALLOW_FILE_STORE", "").lower() in {"true", "1"}:
        return source_dir.as_uri(), None
    details: list[str] = []
    if db_path.is_file():
        details.append(
            f"An existing SQLite database at '{db_path}' also exists; "
            "do not overwrite it if it contains newer runs."
        )
    staging_files = _find_stale_staging_files(db_path)
    if staging_files:
        staging_list = ", ".join(str(path) for path in staging_files)
        details.append(f"Stale migration staging file(s) also exist ({staging_list}).")
    detail_text = f" {' '.join(details)}" if details else ""
    if not is_proven_legacy:
        raise ValueError(
            f"Unexpected non-SQLite entries detected in '{source_dir}'.{detail_text} "
            f"Manual migration is required before opening SQLite at '{db_path}'; "
            "refusing to open SQLite or switch to the legacy file store automatically. "
            "Inspect the directory and pass an explicit SQLite tracking URI (keeping any "
            "legacy directory in place to preserve existing run artifact paths)."
        )
    raise ValueError(
        f"Legacy MLflow file store detected at '{source_dir}'.{detail_text} "
        f"Manual migration is required before opening SQLite at '{db_path}'. "
        "Migrate the legacy store manually into a separate SQLite database and pass its "
        "explicit SQLite tracking URI (keeping the legacy directory in place to preserve "
        "existing run artifact paths), or set MLFLOW_ALLOW_FILE_STORE=true to use the "
        "legacy file store directly."
    )


def _resolve_file_uri_dir(tracking_uri: str, parsed: SplitResult) -> Path:
    if "?" in tracking_uri or "#" in tracking_uri:
        raise ValueError(
            "Query parameters and fragments are not supported in file tracking URIs; "
            "percent-encode literal '?' or '#' characters or pass a local filesystem path."
        )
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
    if not parsed.path:
        raise ValueError("File tracking URI must specify a local path.")
    return Path(url2pathname(parsed.path)).expanduser().resolve()


def _normalize_sqlite_uri(tracking_uri: str) -> tuple[str, str | None]:
    if "#" in tracking_uri:
        raise ValueError(
            "Fragments and unencoded '#' characters are not supported in SQLite tracking URIs; "
            "percent-encode literal '#' characters as '%23'."
        )
    raw_db_path = _raw_local_sqlite_db_path(tracking_uri)
    if raw_db_path is not None:
        _ensure_no_stale_staging(raw_db_path)
        db_path = raw_db_path.resolve()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return tracking_uri, (db_path.parent / "artifacts").as_uri()
    return tracking_uri, None


def _normalize_default_tracking_uri() -> tuple[str, str | None]:
    default_db = Path.cwd().resolve() / "mlflow.db"
    legacy_dir = Path("mlruns").resolve()
    if _has_existing_file_store(legacy_dir):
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

    parsed = urlsplit(tracking_uri)
    scheme = parsed.scheme.lower()

    if scheme == "sqlite":
        return _normalize_sqlite_uri(tracking_uri)
    if scheme == "file":
        local_dir = _resolve_file_uri_dir(tracking_uri, parsed)
    elif scheme == "" or len(scheme) == 1:
        local_dir = Path(tracking_uri).expanduser().resolve()
    else:
        return tracking_uri, None

    db_path = local_dir / "mlflow.db"
    if _has_existing_file_store(local_dir, db_name=db_path.name):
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
        with lock_path.open("a+", encoding="utf-8") as lock_file:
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
