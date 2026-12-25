"""Golden master of the engine on made-up prices, for machines without data.

The prices are whole cents from a seeded integer generator, so every machine
builds the same series. The expected values are committed in
tests/fixtures/engine_synthetic.json. A difference means that the features, the
signal, the position rule, the sizer, the costs or the engine changed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from src.backtesting.engine import VectorizedBacktester
from src.backtesting.pipeline_builder import build_pipeline_components
from src.backtesting.sizing import FixedNotionalSizer
from src.core.config import Config
from src.core.types import BacktestResult
from src.research.pipeline import FeaturePipeline
from src.signal.entry_rules import resolve_entry_rule
from src.signal.position import PositionSignalConstructor

FIXTURE = Path(__file__).parent / "fixtures" / "engine_synthetic.json"
STRATEGY = "ema_crossover"
PARAMETERS = {"fast_period": 50, "slow_period": 200}
N_BARS, GAP_BAR, GAP_CENTS = 1500, 900, 9_000


def _prices() -> pd.DataFrame:
    """Positive prices near 1,500 with one overnight gap of 90."""
    rng = np.random.default_rng(20261203)
    steps = rng.integers(-1_500, 1_501, size=N_BARS)
    steps[GAP_BAR] += GAP_CENTS
    close = 150_000 + np.cumsum(steps)
    # Each bar opens near the last close; the gap is between a close and an open.
    opens = np.r_[close[0], close[:-1]] + rng.integers(-200, 201, size=N_BARS)
    opens[GAP_BAR] += GAP_CENTS
    frame = pd.DataFrame(
        {
            "open": opens / 100.0,
            "high": (np.maximum(opens, close) + 300) / 100.0,
            "low": (np.minimum(opens, close) - 300) / 100.0,
            "close": close / 100.0,
            "volume": 25_000.0,
            "open_interest": np.nan,
        },
        index=pd.bdate_range("2018-01-02", periods=N_BARS, tz="UTC"),
    )
    assert frame["low"].min() > 0.0
    return frame


def _run(commission: float = 5.0) -> BacktestResult:
    config = Config.load("config/")
    config.costs = {"default_commission_usd": commission, "default_slippage_ticks": 1}
    ohlcv = _prices()
    indicators, generator = build_pipeline_components(STRATEGY, PARAMETERS, config)
    frame = FeaturePipeline(indicators).compute(ohlcv, asset="gold")
    rule = resolve_entry_rule(STRATEGY, PARAMETERS)
    positions = PositionSignalConstructor().build(
        generator.generate(frame),
        entry=rule.entry_long,
        exit=rule.exit,
        entry_short=rule.entry_short,
    )
    return VectorizedBacktester(
        asset="gold",
        strategy_name=STRATEGY,
        signal_name=generator.name,
        config=config,
        parameters=PARAMETERS,
        sizer=FixedNotionalSizer(100_000.0),
    ).run(positions, ohlcv)


def _summary(result: BacktestResult) -> dict[str, Any]:
    rounded = [round(value, 2) for value in result.equity_curve.tolist()]
    return {
        "n_trades": len(result.trades),
        "final_equity": round(float(result.equity_curve.iloc[-1]), 2),
        "trade_pnls": [round(trade.net_pnl, 4) for trade in result.trades],
        "entry_dates": [str(trade.entry_date) for trade in result.trades],
        "equity_sha256": hashlib.sha256(json.dumps(rounded).encode()).hexdigest(),
    }


def _input_sha256() -> str:
    values = _prices()[["open", "high", "low", "close"]].to_numpy(dtype="<f8")
    return hashlib.sha256(values.tobytes()).hexdigest()


def _expected() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_synthetic_input_is_the_same_on_every_machine() -> None:
    assert _input_sha256() == _expected()["input_sha256"], "input changed"


def test_the_engine_reproduces_the_committed_values() -> None:
    expected = _expected()
    actual = _summary(_run())
    assert actual == {key: expected[key] for key in actual}


@pytest.mark.parametrize("commission", [0.0, 5.01])
def test_a_changed_cost_is_noticed(commission: float) -> None:
    """Failing input: a commission of 5.01 in place of 5.00."""
    expected = _expected()
    actual = _summary(_run(commission))
    assert actual["n_trades"] == expected["n_trades"]
    assert actual["final_equity"] != expected["final_equity"]
    assert actual["equity_sha256"] != expected["equity_sha256"]


def test_the_trades_cover_both_directions_and_the_gap() -> None:
    """The committed case has to exercise more than one side of the engine."""
    result = _run()
    gap = _prices().index[GAP_BAR].date()
    assert {trade.direction for trade in result.trades} == {-1, 1}
    assert any(trade.entry_date < gap <= trade.exit_date for trade in result.trades)
    assert result.trades[-1].force_closed
