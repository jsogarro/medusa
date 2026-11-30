"""MLflow experiment tracking and model registry for ML training runs."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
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
    from mlflow.entities import Metric, Param, RunTag
    from mlflow.exceptions import MlflowException
    from mlflow.models import Model
    from mlflow.store.artifact.artifact_repository_registry import get_artifact_repository
    from mlflow.tracking import MlflowClient

    try:
        from mlflow.utils.uri import add_databricks_profile_info_to_artifact_uri
    except ImportError:
        add_databricks_profile_info_to_artifact_uri = None  # type: ignore[assignment]

    HAS_MLFLOW = True
except ImportError:
    add_databricks_profile_info_to_artifact_uri = None  # type: ignore[assignment]
    HAS_MLFLOW = False

_INIT_THREAD_LOCKS_GUARD = threading.Lock()
_INIT_THREAD_LOCKS: dict[Path, threading.Lock] = {}
_MLFLOW_GLOBAL_STATE_LOCK = threading.Lock()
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


def _join_artifact_uri(base_uri: str, artifact_path: str) -> str:
    cleaned = artifact_path.strip("/")
    if not cleaned:
        return base_uri
    parsed = urlsplit(base_uri)
    scheme = parsed.scheme.lower()
    if scheme == "file":
        encoded = quote(cleaned, safe="/")
        joined_path = f"{parsed.path.rstrip('/')}/{encoded}"
        return urlunsplit((parsed.scheme, parsed.netloc, joined_path, parsed.query, parsed.fragment))
    if parsed.scheme:
        joined_path = f"{parsed.path.rstrip('/')}/{cleaned}"
        return urlunsplit((parsed.scheme, parsed.netloc, joined_path, parsed.query, parsed.fragment))
    return f"{base_uri.rstrip('/')}/{cleaned}"


def _validate_artifact_filename(filename: str) -> str:
    if (
        not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or Path(filename).is_absolute()
        or Path(filename).parts != (filename,)
    ):
        raise ValueError(
            f"Invalid artifact filename '{filename}': must be a plain basename without path separators."
        )
    return filename


def _resolve_mlflow_artifacts_uri(artifact_uri: str, tracking_uri: str) -> str:
    parsed_uri = urlsplit(artifact_uri)
    parsed_tracking = urlsplit(tracking_uri)
    if parsed_tracking.scheme.lower() not in {"http", "https"}:
        raise ValueError(
            f"Tracking URI '{_redact_tracking_uri(tracking_uri)}' must use http or https "
            "to download mlflow-artifacts URIs."
        )
    if parsed_uri.port is not None and not parsed_uri.hostname:
        raise ValueError(f"Invalid mlflow-artifacts URI without hostname: '{artifact_uri}'")
    artifacts_root = "/api/2.0/mlflow-artifacts/artifacts"
    if parsed_uri.path == "/":
        resolved_path = f"{artifacts_root}/"
    elif parsed_uri.path == artifacts_root:
        resolved_path = artifacts_root
    else:
        resolved_path = f"{parsed_tracking.path}/{artifacts_root}/{parsed_uri.path}"
    resolved_path = re.sub(r"//+", "/", resolved_path).rstrip("/") or "/"
    return urlunsplit(
        (
            parsed_tracking.scheme,
            parsed_uri.netloc or parsed_tracking.netloc,
            resolved_path,
            "",
            "",
        )
    )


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
    if not isinstance(stage, str):
        return False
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
            self.client = MlflowClient(tracking_uri=resolved_uri, registry_uri=resolved_uri)
            self.experiment, self.experiment_id = self._ensure_experiment(
                experiment_name,
                artifact_location,
            )

        with _MLFLOW_GLOBAL_STATE_LOCK:
            mlflow.set_tracking_uri(resolved_uri)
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

    def _search_runs(
        self,
        *,
        order_by: list[str] | None = None,
        max_results: int = 20,
    ) -> list[Any]:
        runs: list[Any] = []
        page_token: str | None = None
        while len(runs) < max_results:
            remaining = max_results - len(runs)
            page = self.client.search_runs(
                experiment_ids=[self.experiment_id],
                order_by=order_by,
                max_results=remaining,
                page_token=page_token,
            )
            runs.extend(page)
            page_token = page.token
            if not page_token or not page:
                break
        return runs[:max_results]

    def _run_artifact_repo(self, run: Any) -> Any:
        bound_root = self._bind_artifact_uri(run.info.artifact_uri)
        return get_artifact_repository(bound_root)

    def _log_run_model(
        self,
        model: Any,
        model_name: str,
        artifact_repo: Any,
    ) -> None:
        with TemporaryDirectory() as tmpdir:
            pytorch_dir = Path(tmpdir) / "pytorch"
            sklearn_dir = Path(tmpdir) / "sklearn"
            try:
                mlflow.pytorch.save_model(model, str(pytorch_dir))
                model_dir = pytorch_dir
            except (MlflowException, TypeError, ValueError, RuntimeError):
                mlflow.sklearn.save_model(model, str(sklearn_dir))
                model_dir = sklearn_dir
            artifact_repo.log_artifacts(str(model_dir), artifact_path=model_name)

    def _find_logged_model_for_run(self, run: Any, model_name: str) -> Any | None:
        outputs = getattr(run, "outputs", None)
        model_outputs = getattr(outputs, "model_outputs", None) or []
        matches: list[tuple[int, Any]] = []
        for output in model_outputs:
            logged_model = self.client.get_logged_model(output.model_id)
            if logged_model.name == model_name:
                matches.append((getattr(output, "step", 0), logged_model))
        if not matches:
            return None
        return max(matches, key=lambda item: item[0])[1]

    def _resolve_run_model_source(self, run_id: str, model_name: str) -> tuple[str, str | None]:
        run = self.client.get_run(run_id)
        logged_model = self._find_logged_model_for_run(run, model_name)
        if logged_model is not None:
            return logged_model.artifact_location, logged_model.model_id
        artifact_repo = self._run_artifact_repo(run)
        if artifact_repo.list_artifacts(model_name):
            return _join_artifact_uri(run.info.artifact_uri, model_name), None
        raise MlflowException(f"Unable to find model '{model_name}' under run '{run_id}'")

    @staticmethod
    def _load_model_from_local_path(local_model_path: str) -> Any:
        flavors = Model.load(local_model_path).flavors
        if "pytorch" in flavors:
            return mlflow.pytorch.load_model(local_model_path)
        return mlflow.sklearn.load_model(local_model_path)

    def _bind_artifact_uri(self, artifact_uri: str) -> str:
        parsed = urlsplit(artifact_uri)
        scheme = parsed.scheme.lower()
        if scheme == "mlflow-artifacts":
            return _resolve_mlflow_artifacts_uri(artifact_uri, self.tracking_uri)
        if scheme in {"runs", "models"}:
            raise ValueError(
                f"Refusing to download unresolved MLflow URI '{artifact_uri}' via global state."
            )
        if scheme == "dbfs" and not parsed.netloc:
            if add_databricks_profile_info_to_artifact_uri is None:
                raise ValueError(
                    "Cannot qualify DBFS artifact URI with Databricks profile because "
                    "add_databricks_profile_info_to_artifact_uri is unavailable."
                )
            qualified = add_databricks_profile_info_to_artifact_uri(
                artifact_uri,
                self.tracking_uri,
            )
            is_databricks_tracking = (
                self.tracking_uri == "databricks"
                or urlsplit(self.tracking_uri).scheme.lower() == "databricks"
            )
            if is_databricks_tracking and not urlsplit(qualified).netloc:
                raise ValueError(
                    f"Failed to qualify DBFS artifact URI '{artifact_uri}' for Databricks tracking."
                )
            return qualified
        return artifact_uri

    def _download_uri_and_load_model(self, artifact_uri: str) -> Any:
        bound_uri = self._bind_artifact_uri(artifact_uri)
        parsed = urlsplit(bound_uri)
        with TemporaryDirectory() as tmpdir:
            if parsed.scheme.lower() == "file":
                src_dir = Path(url2pathname(parsed.path))
                local_model_path = str(Path(tmpdir) / "model")
                shutil.copytree(src_dir, local_model_path)
            else:
                local_model_path = mlflow.artifacts.download_artifacts(
                    artifact_uri=bound_uri,
                    dst_path=tmpdir,
                    tracking_uri=self.tracking_uri,
                )
            return self._load_model_from_local_path(local_model_path)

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
        run = self.client.create_run(experiment_id=self.experiment_id)
        run_id = run.info.run_id
        status = "FAILED"
        try:
            timestamp_ms = int(time.time() * 1000)
            param_entities = [Param(key, str(value)) for key, value in params.items()]
            metric_entities = [
                Metric(key, float(value), timestamp_ms, 0) for key, value in metrics.items()
            ]
            tag_entities = (
                [RunTag(key, str(value)) for key, value in tags.items()] if tags else []
            )
            if param_entities or metric_entities or tag_entities:
                self.client.log_batch(
                    run_id=run_id,
                    metrics=metric_entities,
                    params=param_entities,
                    tags=tag_entities,
                )

            existing_artifacts: list[Path] = []
            if artifacts:
                for artifact_path in artifacts:
                    candidate = Path(artifact_path)
                    if candidate.exists():
                        existing_artifacts.append(candidate)
                    else:
                        logger.warning(f"Artifact not found: {artifact_path}")

            if model_name or existing_artifacts:
                artifact_repo = self._run_artifact_repo(run)
                if model_name:
                    self._log_run_model(model, model_name, artifact_repo)
                for candidate in existing_artifacts:
                    if candidate.is_dir():
                        artifact_repo.log_artifacts(str(candidate), artifact_path=candidate.name)
                    else:
                        artifact_repo.log_artifact(str(candidate))
            status = "FINISHED"
        finally:
            self.client.set_terminated(run_id, status=status)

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
        runs = self._search_runs(
            order_by=[f"metrics.{metric} DESC"],
            max_results=max_results,
        )

        if not runs:
            logger.warning("No runs found in experiment")
            return pd.DataFrame()

        param_keys = sorted({key for run in runs for key in run.data.params})
        metric_keys = sorted({key for run in runs for key in run.data.metrics})

        data: dict[str, list[Any]] = {
            "run_id": [run.info.run_id for run in runs],
            "start_time": [
                pd.to_datetime(run.info.start_time, unit="ms", utc=True) for run in runs
            ],
            "status": [run.info.status for run in runs],
        }
        for key in param_keys:
            data[f"params.{key}"] = [run.data.params.get(key) for run in runs]
        for key in metric_keys:
            data[f"metrics.{key}"] = [run.data.metrics.get(key, float("nan")) for run in runs]

        result = pd.DataFrame(data)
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
        runs = self._search_runs(
            order_by=[f"metrics.{metric} DESC"],
            max_results=1,
        )

        if not runs:
            raise ValueError("No runs found in experiment")

        best_run = runs[0]
        best_run_id = best_run.info.run_id
        best_metric_value = best_run.data.metrics.get(metric, float("nan"))
        logger.info(f"Best run: {best_run_id} ({metric}={best_metric_value:.4f})")

        logged_model = self._find_logged_model_for_run(best_run, model_name)
        if logged_model is not None:
            return self._download_uri_and_load_model(logged_model.artifact_location)

        artifact_repo = self._run_artifact_repo(best_run)
        if artifact_repo.list_artifacts(model_name):
            if urlsplit(best_run.info.artifact_uri).scheme.lower() == "file":
                return self._download_uri_and_load_model(
                    _join_artifact_uri(best_run.info.artifact_uri, model_name)
                )
            with TemporaryDirectory() as tmpdir:
                local_model_path = artifact_repo.download_artifacts(model_name, dst_path=tmpdir)
                return self._load_model_from_local_path(local_model_path)

        raise ValueError(f"Model '{model_name}' not found in best run '{best_run_id}'")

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

        source, model_id = self._resolve_run_model_source(run_id, model_name)

        try:
            self.client.create_registered_model(registered_model_name)
        except MlflowException as exc:
            if exc.error_code not in {"RESOURCE_ALREADY_EXISTS", "ALREADY_EXISTS"}:
                raise

        create_kwargs: dict[str, Any] = {
            "name": registered_model_name,
            "source": source,
            "run_id": run_id,
        }
        if model_id is not None:
            create_kwargs["model_id"] = model_id
        registered_model = self.client.create_model_version(**create_kwargs)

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
        versions = self.client.get_latest_versions(model_name, stages=["Production"])
        if not versions:
            raise ValueError(f"No production version found for model '{model_name}'")

        download_uri = self.client.get_model_version_download_uri(
            model_name,
            versions[0].version,
        )
        if download_uri.startswith("models:/"):
            model_id = download_uri.removeprefix("models:/").split("/", 1)[0]
            download_uri = self.client.get_logged_model(model_id).artifact_location

        model = self._download_uri_and_load_model(download_uri)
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

    def log_artifact_from_dict(
        self,
        data: dict[str, Any],
        filename: str,
        *,
        run_id: str | None = None,
    ) -> None:
        """Log a dictionary as a JSON artifact on an explicit run in this registry.

        Args:
            data: Dictionary to log.
            filename: Plain basename for the artifact (e.g., "config.json").
            run_id: Required MLflow run ID belonging to this registry's experiment.
        """
        safe_filename = _validate_artifact_filename(filename)

        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError(
                "log_artifact_from_dict() requires an explicit keyword argument 'run_id' "
                "belonging to this ModelRegistry instance; implicit active MLflow runs are "
                "not supported."
            )

        try:
            existing = self.client.get_run(run_id)
        except MlflowException as exc:
            raise ValueError(
                f"MLflow run '{run_id}' does not belong to this ModelRegistry store."
            ) from exc
        if existing.info.experiment_id != self.experiment_id:
            raise ValueError(
                f"MLflow run '{run_id}' belongs to experiment "
                f"'{existing.info.experiment_id}', not '{self.experiment_id}'."
            )

        artifact_repo = self._run_artifact_repo(existing)
        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / safe_filename
            with path.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)

            artifact_repo.log_artifact(str(path))
