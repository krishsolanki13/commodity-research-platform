"""Tests for price returns, sign-correct trade P&L, realised equity at entry and
point-in-time volatility sizing.

The price path of the first block runs through the negative WTI settle of April
2020. A short trade entered at -14.00 and closed at 14.20 loses money, and a long
trade entered at -14.00 and closed at 13.12 earns money.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.backtesting.costs import CostModel
from src.backtesting.engine import VectorizedBacktester
from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer
from src.backtesting.trade_log import TradeLog
from src.core.registry import PositionSizer


def _frame(opens: list[float], closes: list[float]) -> pd.DataFrame:
    n = len(closes)
    index = pd.DatetimeIndex(pd.bdate_range("2023-01-02", periods=n), tz="UTC")
    frame = pd.DataFrame(
        {
            "open": opens,
            "high": [max(o, c) for o, c in zip(opens, closes, strict=True)],
            "low": [min(o, c) for o, c in zip(opens, closes, strict=True)],
            "close": closes,
            "volume": [1000.0] * n,
            "open_interest": [float("nan")] * n,
        },
        index=index,
    )
    frame.attrs["source"] = "synthetic"
    return frame


def _stub_config(commission: float = 0.0, slippage_ticks: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        assets={"gold": {"contract_multiplier": 100.0, "tick_value": 10.0}},
        costs={
            "default_commission_usd": commission,
            "default_slippage_ticks": slippage_ticks,
        },
        sizing={
            "method": "fixed_notional",
            "fixed_notional_usd": 100_000.0,
            "target_annual_vol": 0.01,
        },
    )


def _walk(n: int, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    closes = 50.0 * np.exp(np.cumsum(0.01 * rng.standard_normal(n)))
    return _frame(list(closes), list(closes))


# Opens and closes of a path that crosses zero: the entry bar opens at -14.00.
_NEG_OPENS = [20.0, 19.0, 18.0, -14.0, 10.0, 11.0, 14.2, 15.0]
_NEG_CLOSES = [19.5, 18.5, -37.63, 10.01, 12.0, 13.0, 14.5, 15.5]


def test_price_return_equals_pct_change_on_positive_prices() -> None:
    from src.core.returns import price_return

    prices = _walk(300).close
    for periods in (1, 5):
        expected = prices.pct_change(periods)
        assert price_return(prices, periods).equals(expected) or np.allclose(
            price_return(prices, periods).dropna(),
            expected.dropna(),
            rtol=0.0,
            atol=1e-12,
        )


def test_price_return_through_the_negative_settle_and_at_zero() -> None:
    from src.core.returns import price_return

    through = price_return(pd.Series([18.27, -37.63, 10.01]))
    assert np.isnan(through.iloc[0])
    assert through.iloc[1] == pytest.approx(-3.0597, abs=1e-4)
    assert through.iloc[2] == pytest.approx(1.2660, abs=1e-4)
    at_zero = price_return(pd.Series([1.0, 0.0, 2.0]))
    assert at_zero.iloc[1] == pytest.approx(-1.0)
    assert np.isnan(at_zero.iloc[2])


def test_short_entered_at_negative_price_loses() -> None:
    ohlcv = _frame(_NEG_OPENS[:6] + [14.2, 15.0], _NEG_CLOSES)
    position = pd.Series([0, 0, -1, -1, -1, 0, 0, 0], index=ohlcv.index, dtype="int8")
    log = TradeLog(
        run_id="t",
        asset="gold",
        cost_model=CostModel(commission_per_trade=0.0, slippage_ticks=0),
        position_sizer=FixedNotionalSizer(100_000.0),
        contract_multiplier=100.0,
        tick_value=10.0,
        initial_capital_usd=1_000_000.0,
    )
    trades = log.build(position, ohlcv)
    assert len(trades) == 1
    trade = trades[0]
    assert (trade.entry_price, trade.exit_price) == (-14.0, 14.2)
    assert trade.gross_pnl == pytest.approx(-100_000.0 * 28.2 / 14.0, abs=1e-6)
    assert trade.net_pnl < 0.0
    assert trade.size_contracts == pytest.approx(100_000.0 / (14.0 * 100.0))


def test_long_entered_at_negative_price_wins() -> None:
    opens = _NEG_OPENS[:6] + [13.12, 15.0]
    ohlcv = _frame(opens, _NEG_CLOSES)
    position = pd.Series([0, 0, 1, 1, 1, 0, 0, 0], index=ohlcv.index, dtype="int8")
    log = TradeLog(
        run_id="t",
        asset="gold",
        cost_model=CostModel(commission_per_trade=0.0, slippage_ticks=0),
        position_sizer=FixedNotionalSizer(100_000.0),
        contract_multiplier=100.0,
        tick_value=10.0,
        initial_capital_usd=1_000_000.0,
    )
    trades = log.build(position, ohlcv)
    assert len(trades) == 1
    assert trades[0].gross_pnl == pytest.approx(100_000.0 * 27.12 / 14.0, abs=1e-6)
    assert trades[0].net_pnl > 0.0


@pytest.mark.parametrize("direction", [-1, 1])
def test_daily_marks_agree_with_trade_pnl_through_a_negative_entry(
    direction: int,
) -> None:
    exit_open = 14.2 if direction == -1 else 13.12
    ohlcv = _frame(_NEG_OPENS[:6] + [exit_open, 15.0], _NEG_CLOSES)
    position = pd.Series(
        [0, 0, direction, direction, direction, 0, 0, 0],
        index=ohlcv.index,
        dtype="int8",
    )
    backtester = VectorizedBacktester(
        asset="gold",
        strategy_name="t",
        signal_name="t",
        config=_stub_config(),
        sizer=FixedNotionalSizer(100_000.0),
    )
    result = backtester.run(position, ohlcv)
    expected = direction * 100_000.0 * (exit_open - (-14.0)) / 14.0
    assert len(result.trades) == 1
    assert result.trades[0].net_pnl == pytest.approx(expected, abs=1e-9)
    assert float(result.pnl_series.sum()) == pytest.approx(expected, abs=1e-9)
    assert float(result.equity_curve.iloc[-1]) == pytest.approx(
        1_000_000.0 + expected, abs=1e-9
    )


class _RecordingSizer(PositionSizer):
    def __init__(self) -> None:
        self.equities: list[float] = []

    def compute_size(
        self,
        signal: float,
        asset: str,
        equity: float,
        bar_date: object = None,
    ) -> float:
        self.equities.append(float(equity))
        return 100_000.0 * signal


def test_sizer_receives_realised_equity_at_each_entry() -> None:
    closes = [100.0, 101.0, 103.0, 102.0, 99.0, 98.0, 101.0, 105.0, 104.0, 103.0]
    opens = [closes[0], *closes[:-1]]
    ohlcv = _frame(opens, closes)
    position = pd.Series(
        [1, 1, 0, 0, 1, 1, 0, 0, 0, 0], index=ohlcv.index, dtype="int8"
    )
    sizer = _RecordingSizer()
    backtester = VectorizedBacktester(
        asset="gold",
        strategy_name="t",
        signal_name="t",
        config=_stub_config(commission=5.0, slippage_ticks=1),
        sizer=sizer,
    )
    result = backtester.run(position, ohlcv)
    assert len(result.trades) == 2
    assert sizer.equities[0] == pytest.approx(1_000_000.0, abs=1e-9)
    assert sizer.equities[1] == pytest.approx(
        1_000_000.0 + result.trades[0].net_pnl, abs=1e-9
    )


def test_sizer_size_at_entry_does_not_see_the_entry_bar() -> None:
    ohlcv = _walk(400)
    bar = 250
    perturbed = ohlcv.copy()
    perturbed.loc[ohlcv.index[bar] :, "close"] *= 1.37
    first = VolatilityScaledSizer()
    second = VolatilityScaledSizer()
    first.configure(ohlcv)
    second.configure(perturbed)
    at_entry = ohlcv.index[bar]
    assert first.compute_size(
        1.0, "gold", 1_000_000.0, at_entry
    ) == second.compute_size(1.0, "gold", 1_000_000.0, at_entry)
    after = ohlcv.index[bar + 1]
    assert first.compute_size(1.0, "gold", 1_000_000.0, after) != second.compute_size(
        1.0, "gold", 1_000_000.0, after
    )


def test_sizer_sizes_leading_bars_at_zero_and_does_not_fill_backwards() -> None:
    ohlcv = _walk(120)
    sizer = VolatilityScaledSizer()
    sizer.configure(ohlcv)
    sizes = [
        sizer.compute_size(1.0, "gold", 1_000_000.0, ohlcv.index[i]) for i in range(120)
    ]
    assert all(size == 0.0 for size in sizes[:21])
    assert sizes[21] > 0.0


def test_sizer_volatility_floor_binds_and_is_a_parameter() -> None:
    closes = [100.0 * (1.0001 if k % 2 == 0 else 1.0) for k in range(120)]
    ohlcv = _frame(closes, closes)
    bar = ohlcv.index[80]
    floored = VolatilityScaledSizer(target_annual_vol=0.01)
    floored.configure(ohlcv)
    assert floored.compute_size(1.0, "gold", 1_000_000.0, bar) == pytest.approx(
        0.01 * 1_000_000.0 / 0.05, abs=1e-6
    )
    free = VolatilityScaledSizer(target_annual_vol=0.01, vol_floor=0.001)
    free.configure(ohlcv)
    assert free.compute_size(1.0, "gold", 1_000_000.0, bar) > 10 * 200_000.0


def test_sizer_volatility_matches_an_independent_calculation_through_zero() -> None:
    rng = np.random.default_rng(11)
    closes = list(30.0 + np.cumsum(rng.standard_normal(130)) * 0.3)
    closes[60:63] = [18.27, -37.63, 10.01]
    closes[63:] = [10.0 + 0.1 * k for k in range(len(closes) - 63)]
    ohlcv = _frame(closes, closes)
    values = np.array(closes)
    returns = np.full(len(values), np.nan)
    returns[1:] = (values[1:] - values[:-1]) / np.abs(values[:-1])
    bar = 100
    sigma = float(np.nanstd(returns[bar - 63 : bar], ddof=1) * np.sqrt(252))
    sizer = VolatilityScaledSizer(target_annual_vol=0.02)
    sizer.configure(ohlcv)
    got = sizer.compute_size(1.0, "gold", 1_000_000.0, ohlcv.index[bar])
    assert got == pytest.approx(0.02 * 1_000_000.0 / max(sigma, 0.05), rel=1e-9)


def test_sizer_max_notional_still_caps_the_size() -> None:
    ohlcv = _walk(200)
    sizer = VolatilityScaledSizer(target_annual_vol=0.5, max_notional=50_000.0)
    sizer.configure(ohlcv)
    assert sizer.compute_size(1.0, "gold", 1_000_000.0, ohlcv.index[150]) == 50_000.0
    assert sizer.compute_size(-1.0, "gold", 1_000_000.0, ohlcv.index[150]) == -50_000.0


def test_describe_round_trips_for_both_sizers() -> None:
    fixed = FixedNotionalSizer(250_000.0)
    volatility = VolatilityScaledSizer(
        target_annual_vol=0.02,
        lookback_days=40,
        vol_floor=0.07,
        min_notional=1_000.0,
        max_notional=900_000.0,
    )
    for sizer in (fixed, volatility, VolatilityScaledSizer()):
        described = sizer.describe()
        kind = described.pop("sizer")
        assert kind in ("fixed_notional", "volatility_scaled")
        rebuilt = type(sizer)(**described)
        again = rebuilt.describe()
        again.pop("sizer")
        assert again == described


def test_target_annual_vol_defaults_to_one_percent_everywhere() -> None:
    from api.models import PortfolioLaunchRequest

    assert VolatilityScaledSizer().describe()["target_annual_vol"] == 0.01
    request = PortfolioLaunchRequest(strategy="ema_crossover", params={})
    assert request.target_annual_vol == 0.01
