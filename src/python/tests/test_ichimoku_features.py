from types import SimpleNamespace

import pandas as pd
import pytest

from medusa.features import technical_indicators_extended as indicators


@pytest.mark.parametrize("pandas_ta", [False, True])
def test_future_close_does_not_change_earlier_features(monkeypatch, pandas_ta):
    close = pd.Series(range(120), dtype=float)
    bars = pd.DataFrame({"high": close + 1, "low": close - 1, "close": close})
    monkeypatch.setattr(indicators, "HAS_TALIB", True)
    monkeypatch.setattr(indicators, "HAS_PANDAS_TA", pandas_ta)
    for name in ("adx", "stochastic"):
        monkeypatch.setattr(indicators, name, lambda df: pd.DataFrame(index=df.index))
    for name in ("williams_r", "cci", "mfi", "obv"):
        monkeypatch.setattr(indicators, name, lambda df: df["close"])

    def cloud(high, low, close):
        frame = pd.DataFrame({key: high for key in ("ITS_9", "IKS_26", "ISA_9", "ISB_26")})
        frame["ICS_26"] = close.shift(-26)
        return frame, None

    if pandas_ta:
        monkeypatch.setattr(indicators, "ta", SimpleNamespace(ichimoku=cloud), raising=False)

    original = indicators.all_extended_indicators(bars)
    bars.loc[106, "close"] += 100
    changed = indicators.all_extended_indicators(bars)
    assert {"tenkan", "kijun", "senkou_a", "senkou_b"} <= set(original)
    pd.testing.assert_frame_equal(original.iloc[:106], changed.iloc[:106])
