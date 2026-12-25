"""Returns through a non-positive price, unknown regimes, dates outside the
calendar, and pages that must not write.

Every test runs on synthetic data in a temporary folder.
"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
from types import ModuleType

import numpy as np
import pandas as pd
import pytest
from synthetic_store import (
    bars,
    random_walk,
    temporary_config,
    write_contracts,
    write_prices,
)

from src.core.config import Config
from src.core.types import RegimeAttributionReport, RegimeMetrics

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    return temporary_config(tmp_path, monkeypatch)


# -- Portfolio Sortino ---------------------------------------------------------


def _portfolio_metrics(pnl: list[float]) -> dict[str, float]:
    from src.performance.portfolio import PortfolioPerformanceEngine

    series = pd.Series(pnl, index=pd.bdate_range("2026-01-01", periods=len(pnl)))
    return PortfolioPerformanceEngine()._compute_portfolio_metrics(
        1e6 + series.cumsum(), series, 1e6
    )


def test_the_portfolio_sortino_is_the_single_run_function() -> None:
    """Failing input: a portfolio without a losing day, whose Sortino was NaN."""
    from src.performance.metrics import _sortino

    gains = [100.0, 250.0, 0.0, 80.0]
    assert _portfolio_metrics(gains)["sortino"] == 0.0
    mixed = [100.0, -250.0, 40.0, 80.0, -10.0]
    expected = _sortino(pd.Series(mixed) / 1e6)
    assert _portfolio_metrics(mixed)["sortino"] == expected != 0.0
    assert math.isnan(_portfolio_metrics([100.0])["sortino"])


# -- Returns through a non-positive price --------------------------------------


def _closes(values: list[float]) -> pd.DataFrame:
    return bars(np.array(values), pd.bdate_range("2020-04-17", periods=len(values)))


def test_a_rise_from_a_negative_price_is_a_positive_return() -> None:
    """Failing input: closes 10.0, -37.63, 10.0. The last day is a rise."""
    from api.routers.assets import _compute_summary

    summary = _compute_summary("wti", _closes([10.0, -37.63, 10.0]))
    assert summary.return_1d == pytest.approx(47.63 / 37.63)
    week = _compute_summary("wti", _closes([-10.0, 1.0, 2.0, 3.0, 4.0, 5.0]))
    assert week.return_1w == pytest.approx(1.5)
    month = _compute_summary("wti", _closes([-10.0, *[1.0] * 20, 5.0]))
    assert month.return_1m == pytest.approx(1.5)
    returns = np.array([-47.63 / 10.0, 47.63 / 37.63])
    assert summary.realized_vol_63d == pytest.approx(returns.std(ddof=1) * 252**0.5)


def test_the_two_checks_measure_the_move_the_same_way() -> None:
    """Failing input: a close of 0.0, after which no return is defined."""
    from src.data.acquisition_qc import compute_qc
    from src.data.validator import OHLCVValidator

    def flagged(values: list[float]) -> tuple[int, int]:
        frame = _closes(values)
        warnings = OHLCVValidator("wti")._check_anomalies(frame)
        extreme = [text for text in warnings if "daily return" in text]
        assert not any("inf" in text for text in extreme)
        return len(extreme), compute_qc(frame, "wti").large_gap_flags

    assert flagged([10.0, -37.63, 10.0]) == (2, 2)
    assert flagged([10.0, 0.0, 10.0]) == (1, 1)
    # A move across a missing close is still seen.
    assert flagged([10.0, math.nan, 20.0]) == (1, 1)


# -- Dominant regime of a portfolio --------------------------------------------


def _regime_report(asset: str, coverage: dict[str, float]) -> RegimeAttributionReport:
    known = {key: share for key, share in coverage.items() if key != "insufficient"}
    return RegimeAttributionReport(
        run_id=asset,
        asset=asset,
        strategy_name="x",
        n_contracts=2,
        computation_date=pd.Timestamp("2026-01-01").date(),
        regime_metrics={
            key: RegimeMetrics(regime=key, coverage=share)
            for key, share in known.items()
        },
        regime_coverage=coverage,
        total_days_in_run=100,
    )


def test_a_portfolio_without_known_regimes_says_insufficient(
    env: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: a portfolio with a valid chain on 5 percent of its days."""
    from api import state
    from api.models import PortfolioLaunchRequest
    from api.routers import portfolio
    from src.analytics.regime_attribution import RegimeAttributionEngine

    days = pd.bdate_range(end="2025-12-31", periods=600)
    for seed, asset in enumerate(("gold", "silver")):
        closes = pd.Series(random_walk(len(days), seed), index=days)
        write_prices(env, asset, bars(closes.to_numpy(), days))
        write_contracts(
            env,
            asset,
            days[-30:],
            lambda month, traded, closes=closes: (
                closes[traded].to_numpy() * (1.0 + 0.004 * (month - 24300))
            ),
        )
    name = "20260101_000000-abcdef_portfolio_momentum"
    state.register(f"poll_{name}")
    request = PortfolioLaunchRequest(
        strategy="momentum", params={}, assets=["gold", "silver"]
    )
    portfolio._run_portfolio_task(f"poll_{name}", request)
    assert state.get(f"poll_{name}")["status"] == "complete"

    monkeypatch.chdir(tmp_path)  # the store of the run is also ./data/runs
    engine = RegimeAttributionEngine(env)
    report = engine.compute_portfolio(name, n_contracts=2)
    share = report.portfolio_regime_metrics["contango"].coverage
    assert share == pytest.approx(0.05)
    assert report.dominant_regime == "insufficient"


def test_a_tie_between_regimes_has_a_fixed_answer() -> None:
    from src.analytics.regime_attribution import INSUFFICIENT, RegimeAttributionEngine

    order = [*RegimeAttributionEngine(None)._get_regime_values(), INSUFFICIENT]
    tie = {"flat": 0.5, "backwardation": 0.5, "contango": 0.0, "insufficient": 0.0}
    pick = RegimeAttributionEngine._dominant_regime
    assert pick({"gold": _regime_report("gold", tie)}, order) == "backwardation"
    # An asset without contract data has no known regime on any day.
    bare = _regime_report("silver", {})
    known = _regime_report("gold", {"contango": 0.9, "insufficient": 0.1})
    assert pick({"gold": known, "silver": bare}, order) == "insufficient"
    assert pick({"gold": known}, order) == "contango"
    assert pick({}, order) == ""


# -- Curve dates outside the calendar ------------------------------------------


@pytest.mark.parametrize("day", ["2004-06-01", "2036-01-02"])
def test_a_curve_date_outside_the_calendar_is_a_422(env: Config, day: str) -> None:
    """Failing input: 2004-06-01 and 2036-01-02, which answered 500."""
    from fastapi.testclient import TestClient

    from api.curve_coverage import invalidate_curve_coverage_cache
    from api.main import create_app

    days = pd.bdate_range("2025-10-01", "2025-12-31")
    level = random_walk(len(days), 1)
    write_prices(env, "gold", bars(level, days))
    write_contracts(env, "gold", days, lambda month, traded: level[: len(traded)])
    invalidate_curve_coverage_cache()
    client = TestClient(create_app())
    snapshot = client.get(f"/api/curves/gold/snapshot?observation_date={day}")
    year = int(day[:4])
    history = client.get(
        "/api/curves/gold/history"
        f"?from_date={min(year, 2025)}-06-01&to_date={max(year, 2025)}-12-31"
    )
    inside = client.get("/api/curves/gold/snapshot?observation_date=2025-12-31")
    invalidate_curve_coverage_cache()
    assert snapshot.status_code == history.status_code == 422
    assert "2005 to 2035" in snapshot.json()["detail"]
    assert "2005 to 2035" in history.json()["detail"]
    assert inside.status_code == 200 and inside.json()["chain_status"] == "valid"


# -- Significance without a valid fold -----------------------------------------


@pytest.mark.parametrize("mode", ["fixed", "optimise"])
def test_no_valid_fold_is_never_significant(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Failing input: a long that is held for 20 days in every test window.

    The price rises almost without noise, so the deflated Sharpe ratio of what
    was traded passes the threshold although no fold holds enough days.
    """
    import src.validation.trials as trials_mod
    from src.data.loader import DataLoader
    from src.validation import wfo
    from src.validation.walk_forward import WalkForwardValidator, walk_forward_split

    n = 3000
    noise = np.random.default_rng(5).normal(0.001, 0.0005, size=n)
    index = pd.bdate_range("2012-01-02", periods=n)
    frame = bars(100.0 * np.exp(noise.cumsum()), index)
    floor = wfo.MIN_TRAIN_BARS if mode == "optimise" else None
    arguments = [frame.index, 5, 10] + ([floor] if floor else [])
    splits = walk_forward_split(*arguments)
    held = pd.Series(1, index=frame.index, dtype="int8")
    for split in splits:
        start = frame.index.searchsorted(pd.Timestamp(split.test_start, tz="UTC"))
        end = frame.index.searchsorted(pd.Timestamp(split.test_end, tz="UTC"))
        held.iloc[start + 20 : end + 1] = 0
    monkeypatch.setattr(DataLoader, "load", lambda self, *a, **k: frame.copy())
    monkeypatch.setattr(
        trials_mod, "position_signal", lambda *a, **k: ("held", held.copy())
    )
    params = {"fast_period": 10, "slow_period": 200}
    grid = [{"fast_period": 10}, {"fast_period": 20}] if mode == "optimise" else None
    report = WalkForwardValidator(Config.load("config/")).validate(
        "gold", "ema_crossover", params, mode=mode, grid=grid
    )
    assert report.n_folds_valid == 0
    assert report.dsr >= report.dsr_threshold
    assert report.is_significant is False


# -- Text parameters -----------------------------------------------------------


def test_the_catalog_names_every_value_of_a_text_parameter() -> None:
    """Failing input: the gate of the spread, whose values were only in prose."""
    from api.parameter_validation import validate_strategy_params
    from api.routers.signals import STRATEGY_CATALOG

    text = {
        spec.name: spec.choices
        for strategy in STRATEGY_CATALOG
        for spec in strategy.params_schema
        if spec.kind == "str"
    }
    assert text == {"gate": ["expanding", "none"]}
    for value in text["gate"]:
        validate_strategy_params("wti_brent_spread", {"gate": value})


# -- Streamlit pages -----------------------------------------------------------


def _page(name: str) -> ModuleType:
    path = ROOT / "dashboard" / "pages" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"page_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_strategy_page_saves_no_run(env: Config) -> None:
    """Failing input: one run of the page, which added a run folder."""
    days = pd.bdate_range("2022-01-03", periods=700)
    write_prices(env, "gold", bars(random_walk(len(days), 2), days))
    page = _page("3_strategy_builder")
    params = {"fast_period": 10, "slow_period": 50, "signal_threshold": 0.0}
    result, report = page._run_full_pipeline("gold", "ema_crossover", params, env)
    assert result.trades and "sharpe" in report.scalar_metrics
    assert not Path(env.paths["runs"]).exists()


def test_the_curve_page_uses_the_close_of_each_date(env: Config) -> None:
    """Failing input: two dates whose continuous closes differ."""
    today = pd.Timestamp.now().normalize()
    days = pd.bdate_range(end=today, periods=60)
    level = pd.Series(np.linspace(100.0, 159.0, len(days)), index=days)
    write_prices(env, "gold", bars(level.to_numpy(), days))
    write_contracts(env, "gold", days, lambda month, traded: np.full(len(traded), 90.0))
    page = _page("6_futures_curve")
    snapshots = page._build_historical_snapshots("gold", 30, 2)
    assert len(snapshots) == 6
    for snapshot in snapshots:
        close = level[pd.Timestamp(snapshot.observation_date)]
        assert abs(snapshot.basis) == pytest.approx(close - 90.0)
