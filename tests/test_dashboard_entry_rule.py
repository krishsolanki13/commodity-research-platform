"""Pages 2 and 3 of the Streamlit dashboard use the entry rule of the platform."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.backtesting.multi_asset import MultiAssetRunner
from src.core.config import Config
from src.performance.metrics import compute_scalar_metrics
from tests.synthetic_store import bars, random_walk, temporary_config, write_prices

PAGES = Path(__file__).resolve().parents[1] / "dashboard" / "pages"


@pytest.fixture
def expected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """One market in a temporary folder, seen by the pages."""
    import streamlit as st

    st.cache_data.clear()
    st.cache_resource.clear()
    config = temporary_config(tmp_path, monkeypatch)
    days = pd.bdate_range("2019-01-02", periods=900, tz="UTC")
    write_prices(config, "gold", bars(random_walk(900, seed=21), days))
    return config


def _run(config: Config):
    """The run that the application would store."""
    result = MultiAssetRunner(config).run(["gold"], "momentum", {})
    return result.asset_results["gold"]


def test_the_workbench_page_holds_the_position_of_a_backtest(expected: Config) -> None:
    """Failing input: momentum, which opens beyond 0.5 and closes at 0. The page
    used a flat zone of its own, 0 by default."""
    page = AppTest.from_file(str(PAGES / "2_research_workbench.py"), default_timeout=60)
    page.run()
    page.sidebar.selectbox[1].set_value("Momentum (20)").run()
    assert not page.exception
    shown = {metric.label: metric.value for metric in page.metric}
    run = _run(expected)
    turnover = compute_scalar_metrics(run)["turnover"]
    assert shown["Turnover (signal)"] == f"{turnover:.6f}"
    assert shown["IC (1-bar forward)"] == f"{run.signal_evaluation.ic:.6f}"


def test_the_builder_page_runs_the_same_backtest(expected: Config) -> None:
    """Failing input: momentum with its defaults. One level for entry and exit
    gave other trades than the same strategy in the application."""
    page = AppTest.from_file(str(PAGES / "3_strategy_builder.py"), default_timeout=60)
    page.run()
    page.sidebar.selectbox[1].set_value("momentum").run()
    page.sidebar.button[0].click().run()
    assert not page.exception and not page.error
    got = page.session_state["backtest_result"]
    run = _run(expected)
    assert len(got.trades) == len(run.trades) > 20
    np.testing.assert_array_equal(got.equity_curve, run.equity_curve)
