"""Portfolio P&L on the dates all assets share keeps every asset's P&L.

All synthetic: no filesystem data and no network access.
"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from src.backtesting.multi_asset import MultiAssetRunner
from src.core.config import Config
from src.performance.portfolio import PortfolioPerformanceEngine

CAPITAL = 1_000_000.0


def _series(values: list[float]) -> pd.Series:
    dates = pd.bdate_range(start="2018-01-02", periods=len(values), tz="UTC")
    return pd.Series(values, index=dates, dtype=float)


def _asset(pnl: pd.Series) -> SimpleNamespace:
    """The parts of a BacktestResult that aggregation reads."""
    return SimpleNamespace(pnl_series=pnl, equity_curve=CAPITAL + pnl.cumsum())


def _aggregate(assets: dict[str, SimpleNamespace]) -> tuple[pd.Series, pd.Series]:
    runner = MultiAssetRunner(Config.load("config/"))
    return runner._aggregate_portfolio(assets)  # type: ignore[arg-type]


def test_pnl_of_a_date_the_others_lack_is_in_the_next_shared_date() -> None:
    """A earns -500 on a date B does not have.

    Fails on dropping it, which gives a portfolio P&L of [0, 11, 6].
    """
    a = _series([0.0, 10.0, -500.0, 5.0])
    b = pd.Series([0.0, 1.0, 1.0], index=a.index[[0, 1, 3]])
    assets = {"gold": _asset(a), "silver": _asset(b)}

    equity, pnl = _aggregate(assets)

    assert list(pnl) == [0.0, 11.0, -494.0]
    assert list(equity.diff().iloc[1:]) == list(pnl.iloc[1:])
    shares = PortfolioPerformanceEngine()._compute_asset_contributions(assets, pnl)
    assert shares["gold"] == pytest.approx(-485.0 / -483.0)
    assert shares["silver"] == pytest.approx(2.0 / -483.0)


def test_pnl_before_the_first_shared_date_stays_out() -> None:
    """A starts two days before B.

    Fails on adding to the first shared date what its equity level already holds.
    """
    a = _series([7.0, 8.0, 1.0, 2.0])
    b = pd.Series([3.0, 4.0], index=a.index[2:])

    _, pnl = _aggregate({"gold": _asset(a), "silver": _asset(b)})

    assert list(pnl) == [4.0, 6.0]
