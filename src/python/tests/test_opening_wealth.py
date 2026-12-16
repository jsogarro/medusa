import pandas as pd
import pytest

from medusa.analytics.risk import RiskAnalytics


def test_first_loss_counts_towards_drawdown_and_calmar():
    returns = pd.Series([-0.20, 0.10])
    assert RiskAnalytics.max_drawdown(returns) == pytest.approx(-0.20)
    assert RiskAnalytics.calmar_ratio(returns, periods=2) == pytest.approx(-0.60)


def test_later_peak_can_replace_opening_wealth():
    returns = pd.Series([-0.10, 0.50, -0.25])
    assert RiskAnalytics.max_drawdown(returns) == pytest.approx(-0.25)
