"""Tests for Optuna optimizer."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from loguru import logger

from medusa.backtest.optimizer import OptunaOptimizer
from medusa.backtest.vectorbt_engine import VectorBTEngine

if TYPE_CHECKING:
    import optuna

    HAS_OPTUNA: bool = True
else:
    try:
        import optuna

        HAS_OPTUNA = True
    except ImportError:
        HAS_OPTUNA = False


@pytest.fixture
def sample_price_series() -> pd.Series:
    """Generate sample price series."""
    np.random.seed(42)
    n = 200
    dates = pd.date_range("2023-01-01", periods=n, freq="1h")

    # Trending price with noise
    t = np.arange(n)
    trend = 0.1 * t
    noise = np.random.normal(0, 2, n)
    price = 100 + trend + noise

    return pd.Series(price, index=dates)


@pytest.fixture
def mock_signal_func() -> Any:
    """Create a mock signal function for testing."""

    def signal_func(
        price: pd.Series, fast_period: int = 10, slow_period: int = 20
    ) -> tuple[pd.Series, pd.Series]:
        """Simple SMA crossover signal function."""
        fast_sma = price.rolling(fast_period).mean()
        slow_sma = price.rolling(slow_period).mean()

        # Entry: fast crosses above slow
        entries = (fast_sma > slow_sma) & (fast_sma.shift(1) <= slow_sma.shift(1))
        # Exit: fast crosses below slow
        exits = (fast_sma < slow_sma) & (fast_sma.shift(1) >= slow_sma.shift(1))

        return entries.fillna(False), exits.fillna(False)

    return signal_func


@pytest.mark.skipif(not HAS_OPTUNA, reason="Optuna not installed")
class TestOptunaOptimizer:
    """Test suite for OptunaOptimizer."""

    def test_init(self) -> None:
        """Test optimizer initialization."""
        engine = VectorBTEngine()
        optimizer = OptunaOptimizer(
            engine=engine,
            n_trials=5,
            study_name="test_study",
            sampler="tpe",
            pruner="median",
        )

        assert optimizer.n_trials == 5
        assert optimizer.study_name == "test_study"
        assert isinstance(optimizer.sampler, optuna.samplers.TPESampler)
        assert isinstance(optimizer.pruner, optuna.pruners.MedianPruner)

    def test_init_cmaes_sampler(self) -> None:
        """Test initialization with CMA-ES sampler."""
        engine = VectorBTEngine()
        optimizer = OptunaOptimizer(engine=engine, n_trials=5, sampler="cmaes")

        assert isinstance(optimizer.sampler, optuna.samplers.CmaEsSampler)

    def test_init_invalid_sampler(self) -> None:
        """Test that invalid sampler raises error."""
        engine = VectorBTEngine()

        with pytest.raises(ValueError, match="Unknown sampler"):
            OptunaOptimizer(engine=engine, sampler="invalid")

    def test_init_invalid_pruner(self) -> None:
        """Test that invalid pruner raises error."""
        engine = VectorBTEngine()

        with pytest.raises(ValueError, match="Unknown pruner"):
            OptunaOptimizer(engine=engine, pruner="invalid")

    def test_optimize_strategy(self, sample_price_series: pd.Series, mock_signal_func: Any) -> None:
        """Test strategy parameter optimization."""
        import uuid

        engine = VectorBTEngine()
        # Use unique study name for test isolation
        unique_name = f"test_strategy_{uuid.uuid4().hex[:8]}"
        optimizer = OptunaOptimizer(
            engine=engine,
            n_trials=5,  # Small number for fast test
            study_name=unique_name,
            seed=42,
        )

        param_space = {
            "fast_period": {"type": "int", "low": 5, "high": 20},
            "slow_period": {"type": "int", "low": 15, "high": 40},
        }

        best_params = optimizer.optimize_strategy(
            price=sample_price_series,
            signal_func=mock_signal_func,
            param_space=param_space,
            metric="sharpe_ratio",
            direction="maximize",
        )

        # Verify results
        assert isinstance(best_params, dict)
        assert "fast_period" in best_params
        assert "slow_period" in best_params
        assert 5 <= best_params["fast_period"] <= 20
        assert 15 <= best_params["slow_period"] <= 40
        assert optimizer.study is not None
        assert len(optimizer.study.trials) == 5

    def test_seed_reproduces_identical_trials_and_best_params(
        self, sample_price_series: pd.Series, mock_signal_func: Any
    ) -> None:
        """Passing seed makes TPE and CMA-ES sampling deterministic across runs."""
        engine = VectorBTEngine()
        param_space = {
            "fast_period": {"type": "int", "low": 5, "high": 20},
            "slow_period": {"type": "int", "low": 15, "high": 40},
        }

        opt_a = OptunaOptimizer(engine=engine, n_trials=5, study_name="det_a", seed=42)
        opt_b = OptunaOptimizer(engine=engine, n_trials=5, study_name="det_b", seed=42)

        best_a = opt_a.optimize_strategy(sample_price_series, mock_signal_func, param_space)
        best_b = opt_b.optimize_strategy(sample_price_series, mock_signal_func, param_space)

        assert best_a == best_b
        assert opt_a.study is not None and opt_b.study is not None
        assert [t.params for t in opt_a.study.trials] == [t.params for t in opt_b.study.trials]

        with patch(
            "medusa.backtest.optimizer.CmaEsSampler",
            wraps=optuna.samplers.CmaEsSampler,
        ) as mock_cmaes:
            cmaes_opt = OptunaOptimizer(engine=engine, n_trials=3, sampler="cmaes", seed=42)
        mock_cmaes.assert_called_once_with(seed=42)
        assert isinstance(cmaes_opt.sampler, optuna.samplers.CmaEsSampler)

    def test_pruned_nonfinite_trial_not_logged_as_failure(
        self, sample_price_series: pd.Series
    ) -> None:
        """Non-finite metrics prune cleanly without logging an unexpected trial failure."""
        values = iter([float("inf"), 1.5])
        pf = MagicMock()
        pf.sharpe_ratio.side_effect = lambda: next(values)
        mock_engine = MagicMock()
        mock_engine.run_signals.return_value = pf

        def signal_func(price: pd.Series, fast_period: int) -> tuple[pd.Series, pd.Series]:
            return price > 0, price < 0

        optimizer = OptunaOptimizer(
            engine=mock_engine, n_trials=2, study_name="prune_log_test", seed=42
        )
        messages: list[str] = []
        sink_id = logger.add(messages.append, level="WARNING")
        try:
            best_params = optimizer.optimize_strategy(
                sample_price_series,
                signal_func,
                {"fast_period": {"type": "int", "low": 5, "high": 20}},
            )
        finally:
            logger.remove(sink_id)

        assert "fast_period" in best_params
        assert optimizer.study is not None
        assert [t.state for t in optimizer.study.trials] == [
            optuna.trial.TrialState.PRUNED,
            optuna.trial.TrialState.COMPLETE,
        ]
        assert optimizer.study.best_value == pytest.approx(1.5)
        assert not any("Trial failed" in msg for msg in messages)

    def test_optimize_model_pruned_trial_not_logged_as_failure(self) -> None:
        """Model pruning records PRUNED then COMPLETE without logging a trial failure."""
        call_count = 0

        class FakeTrainer:
            def __init__(self, **kwargs: Any) -> None:
                self.callback_metrics: dict[str, float] = {}

            def fit(self, model: Any, train_loader: Any, val_loader: Any) -> None:
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise optuna.TrialPruned()
                self.callback_metrics = {"val_loss": 1.5}

        fake_lightning = SimpleNamespace(Trainer=FakeTrainer)
        fake_torch_data = SimpleNamespace(
            TensorDataset=lambda *args: args,
            DataLoader=lambda dataset, **kwargs: dataset,
        )
        fake_torch_utils = SimpleNamespace(data=fake_torch_data)
        fake_torch = SimpleNamespace(utils=fake_torch_utils)

        optimizer = OptunaOptimizer(
            engine=MagicMock(),
            n_trials=2,
            study_name="model_prune_log_test",
            seed=42,
        )
        data: Any = {"x_train": [], "y_train": [], "x_val": [], "y_val": []}
        messages: list[str] = []
        sink_id = logger.add(messages.append, level="WARNING")
        try:
            with patch.dict(
                sys.modules,
                {
                    "lightning": fake_lightning,
                    "torch": fake_torch,
                    "torch.utils": fake_torch_utils,
                    "torch.utils.data": fake_torch_data,
                },
            ):
                best_params = optimizer.optimize_model(
                    model_class=MagicMock(),
                    param_space={"hidden_size": {"type": "int", "low": 8, "high": 32}},
                    data=data,
                    metric="val_loss",
                    direction="minimize",
                    max_epochs=2,
                )
        finally:
            logger.remove(sink_id)

        assert "hidden_size" in best_params
        assert optimizer.study is not None
        assert [t.state for t in optimizer.study.trials] == [
            optuna.trial.TrialState.PRUNED,
            optuna.trial.TrialState.COMPLETE,
        ]
        assert optimizer.study.best_value == pytest.approx(1.5)
        assert not any("Trial failed" in msg for msg in messages)

    def test_all_pruned_trials_raise_without_inventing_value(
        self, sample_price_series: pd.Series
    ) -> None:
        """When every trial is pruned (e.g., zero trades -> inf Sharpe), raise ValueError."""
        engine = VectorBTEngine()

        def no_trade_signal(price: pd.Series, fast_period: int) -> tuple[pd.Series, pd.Series]:
            false_series = pd.Series(False, index=price.index)
            return false_series, false_series

        optimizer = OptunaOptimizer(
            engine=engine, n_trials=3, study_name="all_pruned_test", seed=42
        )
        with pytest.raises(ValueError, match="No trials are completed yet"):
            optimizer.optimize_strategy(
                sample_price_series,
                no_trade_signal,
                {"fast_period": {"type": "int", "low": 5, "high": 20}},
                metric="sharpe_ratio",
            )

    def test_optimize_with_different_metrics(
        self, sample_price_series: pd.Series, mock_signal_func: Any
    ) -> None:
        """Test optimization with different metrics."""
        engine = VectorBTEngine()
        optimizer = OptunaOptimizer(engine=engine, n_trials=3, seed=42)

        param_space = {
            "fast_period": {"type": "int", "low": 5, "high": 15},
            "slow_period": {"type": "int", "low": 10, "high": 30},
        }

        for metric in ["total_return", "sortino_ratio", "calmar_ratio"]:
            best_params = optimizer.optimize_strategy(
                price=sample_price_series,
                signal_func=mock_signal_func,
                param_space=param_space,
                metric=metric,
                direction="maximize",
            )

            assert isinstance(best_params, dict)
            assert optimizer.study is not None

    def test_get_trials_dataframe(
        self, sample_price_series: pd.Series, mock_signal_func: Any
    ) -> None:
        """Test retrieving trials as DataFrame."""
        import uuid

        engine = VectorBTEngine()
        # Use unique study name to avoid persistence issues
        unique_name = f"test_trials_{uuid.uuid4().hex[:8]}"
        optimizer = OptunaOptimizer(engine=engine, n_trials=5, study_name=unique_name, seed=42)

        param_space = {
            "fast_period": {"type": "int", "low": 5, "high": 15},
            "slow_period": {"type": "int", "low": 10, "high": 30},
        }

        optimizer.optimize_strategy(
            price=sample_price_series,
            signal_func=mock_signal_func,
            param_space=param_space,
        )

        trials_df = optimizer.get_trials_dataframe()

        assert isinstance(trials_df, pd.DataFrame)
        assert len(trials_df) >= 5  # At least 5 trials
        assert "number" in trials_df.columns
        assert "value" in trials_df.columns
        assert "state" in trials_df.columns

    def test_no_study_error(self) -> None:
        """Test that methods raise error when no study exists."""
        engine = VectorBTEngine()
        optimizer = OptunaOptimizer(engine=engine, n_trials=5)

        with pytest.raises(ValueError, match="No study available"):
            optimizer.plot_optimization_history()

        with pytest.raises(ValueError, match="No study available"):
            optimizer.plot_param_importances()

        with pytest.raises(ValueError, match="No study available"):
            optimizer.get_trials_dataframe()


def test_optimizer_import_error() -> None:
    """Test that ImportError is raised when Optuna not installed."""
    if HAS_OPTUNA:
        pytest.skip("Optuna is installed")

    # This would fail at import, so we can't test it directly
    # Just verify the constant is set correctly
    assert not HAS_OPTUNA
