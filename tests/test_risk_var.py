"""Tests for the VaR estimator, its backtest, contributions and reporting basis.

Each test names, in its docstring, the behaviour it fails on. All synthetic: no
filesystem data and no network access.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from src.backtesting.multi_asset import MultiAssetRunner
from src.core.config import Config
from src.risk.historical_var import (
    christoffersen_test,
    kupiec_test,
    rolling_var,
    var_backtest,
)
from src.risk.risk_engine import RiskEngine

CAPITAL = 1_000_000.0


def _series(values: Any, start: str = "2018-01-02") -> pd.Series:
    dates = pd.bdate_range(start=start, periods=len(values), tz="UTC")
    return pd.Series(np.asarray(values, dtype=float), index=dates)


def _asset(pnl: pd.Series, positions: pd.Series | None = None) -> SimpleNamespace:
    """The parts of a BacktestResult that aggregation and risk read."""
    if positions is None:
        positions = pd.Series(100_000.0, index=pnl.index)
    return SimpleNamespace(
        pnl_series=pnl,
        equity_curve=CAPITAL + pnl.cumsum(),
        positions=positions,
        metadata=SimpleNamespace(initial_capital_usd=CAPITAL),
    )


def _multi(assets: dict[str, SimpleNamespace]) -> Any:
    """A multi-asset result aggregated by the code under test."""
    runner = MultiAssetRunner(Config.load("config/"))
    equity, pnl = runner._aggregate_portfolio(assets)  # type: ignore[arg-type]
    return SimpleNamespace(
        strategy_name="synthetic",
        run_id="synthetic_portfolio",
        assets=list(assets),
        asset_results=assets,
        portfolio_equity_curve=equity,
        portfolio_pnl_series=pnl,
    )


def _normal(seed: int, n: int, sd: float = 1.0) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, sd, n)


# -- Estimator ----------------------------------------------------------------


def test_var_and_es_use_the_plotting_position_p_n_plus_1() -> None:
    """P&L -1 ... -252: VaR99 250.47, VaR95 240.35, ES99 251.5.

    Fails on the linear default, which gives 249.49 and 239.45.
    """
    engine = RiskEngine()
    pnl = _series(-np.arange(1, 253))

    assert engine._compute_var(pnl, 0.99, 252) == pytest.approx(250.47)
    assert engine._compute_var(pnl, 0.95, 252) == pytest.approx(240.35)
    assert engine._compute_es(pnl, 0.99, 252) == pytest.approx(251.5)


def test_var_of_a_window_of_gains_is_zero() -> None:
    """A window with no loss has VaR 0 and ES 0.

    Fails on abs() of the quantile, which reports a gain as a loss.
    """
    engine = RiskEngine()
    pnl = _series(np.arange(1, 253))

    assert engine._compute_var(pnl, 0.99, 252) == 0.0
    assert engine._compute_es(pnl, 0.99, 252) == 0.0


# -- Backtest -----------------------------------------------------------------


def test_rolling_var99_is_exceeded_about_one_day_in_a_hundred() -> None:
    """200 normal series, 252 + 1,000 days.

    Fails on the linear quantile (exceeded 1.37% of the time).
    """
    rates, rejections = [], 0
    for seed in range(200):
        block = var_backtest(_series(_normal(seed, 1252))).levels["99"]
        rates.append(block.exceptions / block.n)
        rejections += block.kupiec_p < 0.05

    assert 0.008 <= float(np.mean(rates)) <= 0.012
    assert rejections / 200 <= 0.09


@pytest.mark.parametrize("probability", [0.01, 0.05])
def test_kupiec_rejects_a_correct_rate_about_5_percent_of_the_time(
    probability: float,
) -> None:
    """500 sets of 1,000 Bernoulli draws at the tested rate.

    Fails on a wrong likelihood ratio or a wrong p-value.
    """
    rng = np.random.default_rng(20)
    counts = rng.binomial(1, probability, size=(500, 1000)).sum(axis=1)
    rejected = sum(kupiec_test(int(x), 1000, probability)[1] < 0.05 for x in counts)

    assert 0.02 <= rejected / 500 <= 0.09


def test_kupiec_rejects_a_volatility_jump_the_window_has_not_seen() -> None:
    """252 days N(0, 1), then 100 days N(0, 3).

    Fails on a VaR estimated from the days it is tested on.
    """
    rejected = 0
    for seed in range(500):
        values = np.concatenate([_normal(seed, 252), _normal(seed + 1000, 100, 3.0)])
        rejected += var_backtest(_series(values)).levels["99"].kupiec_p < 0.05

    assert rejected / 500 > 0.90


def test_christoffersen_rejects_clustered_exceptions_only() -> None:
    """Ten exceptions in two runs of five, then ten spread evenly.

    Fails when there is no independence test: both have the same count.
    """
    clustered = np.zeros(1000)
    clustered[100:105] = 1
    clustered[600:605] = 1
    spread = np.zeros(1000)
    spread[50::100] = 1

    lr_clustered, p_clustered = christoffersen_test(clustered)
    lr_spread, p_spread = christoffersen_test(spread)

    assert lr_clustered == pytest.approx(73.16, abs=0.01)
    assert p_clustered < 0.001
    assert lr_spread == pytest.approx(0.202, abs=0.001)
    assert p_spread == pytest.approx(0.653, abs=0.001)


def test_backtest_statistics_are_finite_at_the_boundaries() -> None:
    """No exception at all, and an exception every day.

    Fails on NaN or a log of zero at x = 0 and x = n.
    """
    lr_none, p_none = kupiec_test(0, 252, 0.01)
    lr_all, p_all = kupiec_test(252, 252, 0.01)

    assert (lr_none, p_none) == pytest.approx((5.065, 0.0244), abs=1e-3)
    assert np.isfinite(lr_all) and np.isfinite(p_all)
    assert christoffersen_test(np.zeros(252)) == (0.0, 1.0)


def test_backtest_needs_30_days_that_have_a_full_window() -> None:
    """252 + 29 days, then 252 + 30.

    Fails when a handful of days is reported as a backtest.
    """
    short = var_backtest(_series(_normal(1, 281)))
    enough = var_backtest(_series(_normal(1, 282)))

    assert short.status == "not_applicable"
    assert short.reason and "29" in short.reason
    assert short.levels == {}
    assert enough.status == "ok"
    assert enough.levels["99"].n == 30
    assert enough.levels["99"].traffic_light is None


@pytest.mark.parametrize(
    ("losses", "zone"), [(4, "green"), (5, "yellow"), (9, "yellow"), (10, "red")]
)
def test_traffic_light_counts_the_last_250_days(losses: int, zone: str) -> None:
    """A calm window, then 250 days with growing losses; one more before them.

    Fails on a zone taken from all exceptions instead of the last 250.
    """
    calm = np.tile([1.0, -1.0], 126)
    tested = np.zeros(251)
    tested[0] = -5.0
    tested[1 : losses + 1] = -10.0 * np.arange(1, losses + 1)

    block = var_backtest(_series(np.concatenate([calm, tested]))).levels["99"]

    assert block.exceptions == losses + 1
    assert block.traffic_light_exceptions == losses
    assert block.traffic_light == zone


def test_var_of_a_day_ignores_that_day_and_later_ones() -> None:
    """Every P&L from day t on is changed.

    Fails on a look-ahead: the VaR up to and including day t must not move.
    """
    values = _normal(7, 600)
    changed = values.copy()
    changed[400:] = -50.0

    before = rolling_var(_series(values), 252, 0.99)
    after = rolling_var(_series(changed), 252, 0.99)
    day_t = _series(values).index[400]

    pd.testing.assert_series_equal(before.loc[:day_t], after.loc[:day_t])
    assert not np.allclose(before.loc[day_t:].iloc[5:], after.loc[day_t:].iloc[5:])


def test_exception_counts_differ_between_series() -> None:
    """500 random series.

    Fails on a count fixed by construction (the in-sample test always gave 3).
    """
    counts = {
        var_backtest(_series(_normal(seed, 502)), levels=(0.99,))
        .levels["99"]
        .exceptions
        for seed in range(500)
    }

    assert len(counts) > 1


# -- Contributions, diversification and exclusions ----------------------------


def _hedged_assets(scale: float = 1.0) -> dict[str, SimpleNamespace]:
    common = _normal(11, 400, 1000.0)
    return {
        "gold": _asset(_series(scale * (common + _normal(12, 400, 300.0)))),
        "silver": _asset(_series(scale * (common + _normal(13, 400, 600.0)))),
        "wti": _asset(_series(scale * (-0.5 * common + _normal(14, 400, 100.0)))),
    }


def test_contributions_sum_to_the_volatility_and_a_hedge_is_negative() -> None:
    """Three assets, the third short the common factor; then all doubled.

    Fails on notional weights (equal here, so the hedge would be positive) and
    on a contribution that does not scale with the P&L.
    """
    multi = _multi(_hedged_assets())
    report = RiskEngine().compute(multi)
    doubled = RiskEngine().compute(_multi(_hedged_assets(2.0)))
    usd = report.asset_contribution_to_vol_usd

    window = multi.portfolio_pnl_series.iloc[-252:]
    assert report.portfolio_pnl_vol_usd == pytest.approx(window.std(ddof=1))
    assert sum(usd.values()) == pytest.approx(report.portfolio_pnl_vol_usd, abs=1e-9)
    assert usd["wti"] < 0 < usd["gold"]
    for asset, value in doubled.asset_contribution_to_vol_usd.items():
        assert value == pytest.approx(2.0 * usd[asset])


def test_an_asset_without_pnl_in_the_window_is_listed_and_left_out() -> None:
    """One asset traded before the window and is flat inside it.

    Fails when it is carried as a zero contribution or a zero VaR.
    """
    assets = _hedged_assets()
    idle = assets["wti"].pnl_series.copy()
    idle.iloc[-252:] = 0.0
    assets["wti"] = _asset(idle)

    report = RiskEngine().compute(_multi(assets))

    assert report.ctr_excluded == ["wti"]
    assert report.diversification_excluded == ["wti"]
    assert set(report.asset_contribution_to_vol_usd) == {"gold", "silver"}
    assert set(report.asset_contribution_to_vol_pct) == {"gold", "silver"}
    together = assets["gold"].pnl_series + assets["silver"].pnl_series
    expected = (
        report.asset_var_99["gold"] + report.asset_var_99["silver"]
    ) / RiskEngine()._compute_var(together, 0.99, 252)
    assert report.portfolio_diversification_benefit == pytest.approx(expected)
    assert report.asset_var_backtest["wti"].status == "not_applicable"
    assert report.asset_var_backtest["gold"].status == "ok"


# -- P&L on the shared calendar -----------------------------------------------


def test_risk_figures_use_the_pnl_of_a_date_the_others_lack() -> None:
    """A earns -500 on a date B does not have.

    Fails on asset P&L reindexed to the shared dates, which gives [0, 11, 6]
    and an asset VaR without the loss.
    """
    a = _series([0.0, 10.0, -500.0, 5.0] * 8)
    b = pd.Series(1.0, index=a.index.delete(range(2, 32, 4)))
    multi = _multi({"gold": _asset(a), "silver": _asset(b)})

    report = RiskEngine().compute(multi, lookback_days=20)

    window = multi.portfolio_pnl_series.iloc[-20:]
    assert window.min() == -494.0
    assert report.portfolio_pnl_vol_usd == pytest.approx(window.std(ddof=1))
    assert report.asset_var_99["gold"] == pytest.approx(495.0)


# -- Reporting basis ----------------------------------------------------------


def test_report_states_its_basis_and_uses_window_positions() -> None:
    """Positions before the VaR window are ten times those inside it.

    Fails on a gross figure taken over the whole run or over active days only.
    """
    first = _series(_normal(21, 400, 500.0))
    second = _series(_normal(22, 400, 500.0))
    held = pd.Series(100_000.0, index=first.index)
    held.iloc[:-252] = 1_000_000.0
    half = pd.Series(np.tile([-50_000.0, 0.0], 200), index=first.index)

    report = RiskEngine().compute(
        _multi({"gold": _asset(first, held), "silver": _asset(second, half)})
    )

    assert report.as_of_date == first.index[-1].date()
    assert isinstance(report.as_of_date, date)
    assert report.n_obs == 252
    assert report.avg_gross_notional_window == pytest.approx(125_000.0)
    for name in ("var_95", "var_99", "es_95", "es_99"):
        amount = getattr(report, f"portfolio_{name}")
        assert getattr(report, f"portfolio_{name}_pct") == pytest.approx(
            amount / 2_000_000.0
        )
        assert getattr(report, f"portfolio_{name}_pct_gross") == pytest.approx(
            amount / 125_000.0
        )
