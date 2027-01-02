"""Statistics behind the screens, against values worked out in the test.

Every case names the input on which the earlier code gave another value.
"""

from __future__ import annotations

import datetime
import math
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config
from src.core.types import ContractMetadata, CurvePoint, FuturesCurve
from tests.synthetic_store import bars, random_walk, temporary_config, write_prices

CRASH = {"2020-04-17": 18.27, "2020-04-20": -37.63, "2020-04-21": 10.01}


def _through_the_negative_price(n: int = 600) -> pd.Series:
    """A daily series with the three oil prices of April 2020 in the middle."""
    days = pd.bdate_range("2019-01-02", periods=n, tz="UTC")
    close = pd.Series(random_walk(n, seed=3, start=55.0), index=days)
    for day, price in CRASH.items():
        close[pd.Timestamp(day, tz="UTC")] = price
    return close


# -- Return distribution -------------------------------------------------------


def test_the_distribution_holds_every_day_of_a_series_through_a_negative_price() -> (
    None
):
    """Failing input: closes through -37.63. The logarithm of a negative ratio is
    not a number, and the chart of WTI stayed empty."""
    from src.research.market_stats import return_distribution

    close = _through_the_negative_price()
    result = return_distribution(close)
    values = close.to_numpy()
    expected = [
        (now - before) / abs(before)
        for before, now in zip(values[:-1], values[1:], strict=True)
    ]
    assert result.n == len(close) - 1 == sum(result.counts)
    assert len(result.edges) == len(result.counts) + 1
    assert all(math.isfinite(edge) for edge in result.edges)
    assert result.edges == sorted(result.edges)
    assert result.edges[0] == pytest.approx(min(expected)) == pytest.approx(-3.05966)
    assert result.edges[-1] == pytest.approx(max(expected))
    assert result.mean == pytest.approx(sum(expected) / len(expected))
    assert result.median == pytest.approx(float(np.median(expected)))
    for low, high, count in zip(
        result.edges[:-2], result.edges[1:-1], result.counts[:-1], strict=True
    ):
        assert count == sum(low <= value < high for value in expected)


def test_the_distribution_of_a_short_or_constant_series() -> None:
    from src.research.market_stats import return_distribution

    empty = return_distribution(pd.Series(dtype=float))
    assert (empty.n, empty.counts, empty.mean, empty.median) == (0, [], None, None)
    flat = return_distribution(pd.Series([5.0] * 10))
    assert (flat.n, sum(flat.counts), flat.mean) == (9, 9, 0.0)


# -- Term structure slope ------------------------------------------------------


def _curve(points: list[tuple[int, float]]) -> FuturesCurve:
    day = datetime.date(2026, 12, 3)
    return FuturesCurve(
        asset="wti",
        observation_date=day,
        points=[
            CurvePoint(
                metadata=ContractMetadata(f"CL{i}", "wti", "CL", i + 1, 2027),
                close=close,
                volume=1.0,
                days_to_delivery=days,
                observation_date=day,
                data_date=day,
            )
            for i, (days, close) in enumerate(points)
        ],
    )


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        ([(30, 100.0), (60, 99.0), (90, 98.0)], -0.02 / (60 / 365)),
        ([(30, 100.0), (60, 99.0)], -0.01 / (30 / 365)),
        ([(0, 50.0), (365, 55.0)], 0.10),
        ([(200, 50.0), (565, 55.0)], 0.10),
    ],
)
def test_the_slope_runs_from_the_front_to_the_back_contract(
    points: list[tuple[int, float]], expected: float
) -> None:
    """Failing input: 100, 99, 98 at 30, 60 and 90 days. Divided by the 90 days to
    the last delivery the slope was -8.11% a year; the contracts are 60 days
    apart, which gives -12.17%. The last case moves both deliveries away by 200
    days, which must change nothing."""
    from src.commodity.term_structure import TermStructureAnalyzer

    slope = TermStructureAnalyzer().contango_slope_annualized(_curve(points))
    assert slope == pytest.approx(expected, rel=1e-12)


def test_with_two_contracts_the_slope_is_the_roll_yield_on_another_base() -> None:
    from src.commodity.term_structure import TermStructureAnalyzer

    analyzer = TermStructureAnalyzer()
    curve = _curve([(17, 63.10), (48, 62.31)])
    slope = analyzer.contango_slope_annualized(curve)
    assert slope * 63.10 == pytest.approx(
        -analyzer.roll_yield_annualized(curve) * 62.31
    )


# -- One severity rule ---------------------------------------------------------


def _gold(n: int = 400) -> pd.DataFrame:
    days = pd.bdate_range("2024-01-02", periods=n)
    return bars(random_walk(n, seed=5, start=2000.0), days)


def test_a_settlement_outside_the_range_is_a_note() -> None:
    """Failing input: one close above the high of its day. It made five of the six
    markets "Critical" in the data manager."""
    from src.data.acquisition_qc import compute_qc

    frame = _gold()
    frame.iloc[10, frame.columns.get_loc("high")] = frame["close"].iloc[10] - 0.05
    frame.iloc[11, frame.columns.get_loc("low")] = frame["close"].iloc[11] + 0.05
    report = compute_qc(frame, "gold")
    assert (report.data_health, report.flagged_anomalies) == ("ok", 0)
    assert report.close_outside_range == 2
    assert report.ohlc_violations == 0 and report.anomalies == []
    assert "2 closes outside" in report.notes[0]


def test_structural_faults_are_critical() -> None:
    from src.data.acquisition_qc import compute_qc

    inverted = _gold()
    inverted.iloc[20, inverted.columns.get_loc("high")] = 1.0
    report = compute_qc(inverted, "gold")
    assert (report.data_health, report.ohlc_violations) == ("crit", 1)
    assert [(f.date, f.violation_type) for f in report.flags] == [
        (inverted.index[20].date().isoformat(), "high_below_low")
    ]

    twice = pd.concat([_gold(), _gold().iloc[[7]]]).sort_index()
    report = compute_qc(twice, "gold")
    assert (report.data_health, report.duplicate_dates) == ("crit", 2)

    assert compute_qc(_gold(251), "gold").data_health == "crit"
    assert compute_qc(_gold(252), "gold").data_health == "ok"


def test_large_moves_are_flagged_with_their_date() -> None:
    from src.data.acquisition_qc import compute_qc

    close = _through_the_negative_price()
    report = compute_qc(bars(close.to_numpy(), close.index), "wti")
    days = {flag.date for flag in report.flags if flag.violation_type == "large_gap"}
    assert {"2020-04-20", "2020-04-21"} <= days
    assert report.flagged_anomalies == len(report.flags) == report.large_gap_flags
    assert report.data_health == "ok"


def test_the_report_is_kept_until_the_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.data import acquisition_qc as qc

    config = temporary_config(tmp_path, monkeypatch)
    write_prices(config, "gold", _gold())
    calls = MagicMock(side_effect=qc.compute_qc)
    monkeypatch.setattr(qc, "compute_qc", calls)
    first = qc.stored_qc("gold", config)
    assert qc.stored_qc("gold", config) is first
    assert calls.call_count == 1

    shorter = _gold().iloc[:300]
    write_prices(config, "gold", shorter)
    path = Path(config.paths["processed_data"]) / "continuous" / "gold.parquet"
    os.utime(path, (1_800_000_000, 1_800_000_000))
    assert qc.stored_qc("gold", config).bar_count == 300
    assert calls.call_count == 2
    written = qc.price_file_written_at("gold", config)
    assert written == datetime.datetime(2027, 1, 15, 8, 0, tzinfo=datetime.UTC)
    assert qc.stored_qc("silver", config).data_health == "missing"


# -- Evaluation ----------------------------------------------------------------


def _momentum_case(config: Config) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.research.pipeline import FeaturePipeline
    from src.signal.parameters import entry_rule_for
    from src.signal.position import PositionSignalConstructor

    days = pd.bdate_range("2019-01-02", periods=900)
    ohlcv = bars(random_walk(900, seed=11), days)
    indicators, generator = build_pipeline_components("momentum", {}, config)
    raw = generator.generate(FeaturePipeline(indicators).compute(ohlcv, asset="gold"))
    rule = entry_rule_for("momentum", {}, config.strategies)
    position = PositionSignalConstructor().build(
        raw, entry=rule.entry_long, exit=rule.exit, entry_short=rule.entry_short
    )
    return ohlcv, raw, position


def test_the_turnover_is_that_of_the_backtest(config: Config) -> None:
    """Failing input: momentum, which opens beyond 0.5 and closes at 0. Counting
    the changes of the sign of the signal gave about twice the turnover."""
    from src.backtesting.engine import VectorizedBacktester
    from src.performance.metrics import compute_scalar_metrics
    from src.signal.evaluation import SignalEvaluator

    ohlcv, raw, position = _momentum_case(config)
    result = VectorizedBacktester("gold", "momentum", "m", config).run(position, ohlcv)
    run_turnover = compute_scalar_metrics(result)["turnover"]
    evaluator = SignalEvaluator("gold")
    assert evaluator.evaluate(raw, ohlcv, position).turnover == pytest.approx(
        run_turnover, abs=1e-15
    )
    assert evaluator.evaluate(raw, ohlcv).turnover > 1.2 * run_turnover


def test_the_standard_error_counts_the_pairs(config: Config) -> None:
    """900 bars, 82 of warm-up and the last one without a next return."""
    from src.signal.evaluation import SignalEvaluator

    ohlcv, raw, position = _momentum_case(config)
    got = SignalEvaluator("gold").evaluate(raw, ohlcv, position)
    assert got.n_obs == 900 - 82 - 1
    assert got.ic_se == pytest.approx(1 / math.sqrt(817))


# -- Trades --------------------------------------------------------------------


def test_a_profit_factor_needs_a_losing_trade() -> None:
    """Failing input: two winning trades of 300 and 200 dollars. The factor was
    500, a sum of dollars."""
    from src.performance.metrics import _profit_factor

    def trades(*results: float) -> list[SimpleNamespace]:
        return [SimpleNamespace(net_pnl=value) for value in results]

    assert _profit_factor(trades(300.0, 200.0)) is None
    assert _profit_factor([]) is None
    assert _profit_factor(trades(300.0, -200.0)) == pytest.approx(1.5)
    assert _profit_factor(trades(-200.0)) == 0.0


# -- Regime attribution --------------------------------------------------------


def _labels(monkeypatch: pytest.MonkeyPatch, regimes: dict[str, list[str]]) -> None:
    from src.analytics.regime_attribution import RegimeAttributionEngine

    monkeypatch.setattr(
        RegimeAttributionEngine,
        "regime_labels",
        lambda self, asset, days, n: pd.Series(regimes[asset], index=days),
    )


def test_a_regime_drawdown_holds_only_the_days_of_the_regime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failing input: 30 contango days that earn 100 dollars each, with 30 days of
    backwardation between them that lose 1,000 each. The drawdown of contango was
    read from the equity curve and held the losses of the other regime."""
    from src.analytics.regime_attribution import RegimeAttributionEngine

    days = pd.bdate_range("2024-01-02", periods=60, tz="UTC")
    regimes = ["contango", "backwardation"] * 30
    pnl = pd.Series([100.0, -1000.0] * 30, index=days)
    pnl.iloc[4] = -50.0
    _labels(monkeypatch, {"gold": regimes})
    run = SimpleNamespace(
        run_id="r",
        strategy_name="s",
        pnl_series=pnl,
        equity_curve=100_000.0 + pnl.cumsum() - pnl.iloc[0],
        trades=[],
    )
    report = RegimeAttributionEngine(None).compute(run, "gold")
    contango = report.regime_metrics["contango"]
    # Two gains of 100, then the loss of 50 from a peak of 100,200.
    assert contango.max_drawdown == pytest.approx(-50.0 / 100_200.0)
    assert contango.total_return == pytest.approx((29 * 100 - 50) / 100_000)
    backwardation = report.regime_metrics["backwardation"]
    # The first loss already counts: the peak is the capital itself.
    assert backwardation.max_drawdown == pytest.approx(-30_000 / 100_000)


def test_the_regime_figures_of_a_portfolio_come_from_its_daily_pnl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: two assets with opposite P&L on the same contango days. The
    Sharpe ratio was a mean of the two ratios weighted by the size of the P&L, the
    drawdown that of the worse asset, and the days those of one asset."""
    import json

    from src.analytics.regime_attribution import RegimeAttributionEngine
    from src.backtesting.run_manager import RunManager

    config = temporary_config(tmp_path, monkeypatch)
    days = pd.bdate_range("2024-01-02", periods=80, tz="UTC")
    rng = np.random.default_rng(8)
    noise = rng.normal(0.0, 400.0, 80)
    pnl = {
        "gold": pd.Series(noise + 60.0, index=days),
        "silver": pd.Series(-noise + rng.normal(0.0, 50.0, 80), index=days),
    }
    # Gold is in contango on days 0 to 49, silver on days 30 to 79.
    regimes = {
        "gold": ["contango"] * 50 + ["flat"] * 30,
        "silver": ["insufficient"] * 30 + ["contango"] * 50,
    }
    _labels(monkeypatch, regimes)
    capital = 100_000.0
    monkeypatch.setattr(
        RunManager,
        "load_run",
        lambda self, name: {
            "params": {"strategy_name": "s"},
            "pnl_series": pnl[name],
            "equity_curve": capital + pnl[name].cumsum() - pnl[name].iloc[0],
            "trades": None,
        },
    )
    folder = Path(config.paths["runs"]) / "p"
    folder.mkdir(parents=True)
    summary = {
        "asset_run_ids": {"gold": "gold", "silver": "silver"},
        "initial_capital_total": 2 * capital,
    }
    (folder / "portfolio_summary.json").write_text(json.dumps(summary))

    report = RegimeAttributionEngine(config).compute_portfolio("p")
    got = report.portfolio_regime_metrics["contango"]
    book = np.array(
        [
            (pnl["gold"].iloc[i] if i < 50 else 0.0)
            + (pnl["silver"].iloc[i] if i >= 30 else 0.0)
            for i in range(80)
        ]
    )
    returns = book / (2 * capital)
    assert got.n_days == 80
    assert got.sharpe == pytest.approx(
        returns.mean() / returns.std(ddof=1) * math.sqrt(252)
    )
    assert got.total_return == pytest.approx(returns.sum())
    level = np.concatenate([[2 * capital], 2 * capital + book.cumsum()])
    worst = (level / np.maximum.accumulate(level) - 1.0).min()
    assert got.max_drawdown == pytest.approx(worst)
    assert report.portfolio_regime_metrics["flat"].n_days == 30
    assert report.regime_coverage == pytest.approx(
        {
            "contango": 0.625,
            "backwardation": 0.0,
            "flat": 0.1875,
            "insufficient": 0.1875,
        }
    )


# -- Optional store ------------------------------------------------------------


def test_every_clickhouse_read_merges_the_versions_of_a_row(config: Config) -> None:
    """Failing input: a table written twice. Until the store merges the two
    versions, a read without FINAL returns both."""
    from src.data.clickhouse_store import ClickHouseStore

    store = ClickHouseStore(config)
    client = MagicMock()
    client.query.return_value.first_row = [3]
    client.query.return_value.result_rows = [["gold"]]
    client.query_df.return_value = pd.DataFrame(
        {"date": pd.to_datetime(["2024-01-02"]), "close": [1.0]}
    )
    store._client = client
    store.read("gold")
    store.list_assets()
    texts = [call.args[0] for call in client.query.call_args_list]
    texts += [call.args[0] for call in client.query_df.call_args_list]
    assert len(texts) == 3
    table = config.clickhouse_table_ohlcv
    assert all(f"FROM {table} FINAL " in text for text in texts)
