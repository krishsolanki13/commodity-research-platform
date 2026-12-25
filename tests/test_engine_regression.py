"""Engine golden-master regression tests.

Creates a fixture on first run; guards against silent regressions on subsequent runs.
Any change to VectorizedBacktester, FeaturePipeline, SignalGenerator, or CostModel
that silently changes trade outputs will fail these tests.

These tests are the safety net for EM2 (engine correctness fixes):
  - Run EM1 first → fixture created with current (pre-fix) values
  - Run EM2 (TD-B + TD-C fixes) → fixture intentionally changes
  - Update fixture after EM2 is verified → re-locked for future safety

Fixture file: tests/fixtures/engine_golden_master.json
To recreate: delete the fixture file and run pytest — it will be recreated.

The input is pinned: Gold through GOLDEN_END, with a known hash of its closes. A
data refresh appends bars after that day and changes nothing here. If the hash
differs, the stored prices were revised, and the message says so before any engine
result is compared. tests/test_engine_synthetic.py guards the engine without data.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

FIXTURE_PATH = Path("tests/fixtures/engine_golden_master.json")
FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)

ASSET = "gold"
STRATEGY = "ema_crossover"
PARAMETERS = {"fast_period": 50, "slow_period": 200}

DATA_PATH = Path("data/processed/continuous/gold.parquet")
GOLDEN_END = datetime.date(2026, 12, 3)
# SHA-256 of the closes through GOLDEN_END as little-endian 64-bit floats
GOLDEN_CLOSE_SHA256 = "d56cec5962ba88854d6c5fc55c49bd5c90856ab7bf7f519cce5bdf3bad6f90d3"


def _require_data() -> None:
    if not DATA_PATH.exists():
        pytest.skip(
            f"Gold Parquet not available at {DATA_PATH}. "
            "Golden-master tests require local data files — skipped in CI."
        )


def _golden_input(config) -> pd.DataFrame:
    """Load Gold through GOLDEN_END and check that it is the pinned input."""
    from src.data.loader import DataLoader

    ohlcv = DataLoader(config).load(ASSET, end=GOLDEN_END)
    closes = ohlcv["close"].to_numpy(dtype="<f8")
    digest = hashlib.sha256(closes.tobytes()).hexdigest()
    assert digest == GOLDEN_CLOSE_SHA256, (
        f"input changed: the {ASSET} closes through {GOLDEN_END} have the hash "
        f"{digest}, not {GOLDEN_CLOSE_SHA256}. The stored prices were revised; the "
        "engine was not compared."
    )
    return ohlcv


@pytest.fixture(scope="module")
def golden_result():
    """Run the canonical EMA 50/200 on Gold and return the BacktestResult."""
    _require_data()

    from src.core.config import Config

    return _run_golden(Config.load("config/"))


def _run_golden(config):
    """Backtest the pinned input with the canonical configuration."""
    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.research.pipeline import FeaturePipeline
    from src.signal.position import PositionSignalConstructor

    ohlcv = _golden_input(config)

    indicators, signal_generator = build_pipeline_components(
        strategy_name=STRATEGY,
        parameters=PARAMETERS,
        config=config,
    )

    feature_frame = FeaturePipeline(indicators).compute(ohlcv, asset=ASSET)
    raw_signal = signal_generator.generate(feature_frame)
    position_signal = PositionSignalConstructor().build(raw_signal, threshold=0.0)

    backtester = VectorizedBacktester(
        asset=ASSET,
        strategy_name=STRATEGY,
        signal_name=signal_generator.name,
        config=config,
        parameters=PARAMETERS,
    )
    return backtester.run(position_signal, ohlcv)


def _equity_checksum(result) -> str:
    """SHA256 of the rounded equity curve (2dp) for exact comparison."""
    rounded = [round(v, 2) for v in result.equity_curve.values.tolist()]
    return hashlib.sha256(json.dumps(rounded).encode()).hexdigest()[:16]


def test_golden_master_fixture_created_or_matches(golden_result) -> None:
    """On first run: create fixture. On subsequent runs: assert exact match.

    Fixture captures: trade count, final equity, first 5 trade net_pnls,
    equity curve checksum. Any silent engine regression changes at least one.
    """
    result = golden_result
    trades = result.trades if hasattr(result, "trades") else []

    actual = {
        "n_trades": len(trades),
        "final_equity": round(float(result.equity_curve.iloc[-1]), 2),
        "first_5_trade_pnls": [round(float(t.net_pnl), 4) for t in trades[:5]]
        if trades
        else [],
        "equity_checksum": _equity_checksum(result),
        "asset": ASSET,
        "strategy": STRATEGY,
        "parameters": PARAMETERS,
    }

    if not FIXTURE_PATH.exists():
        FIXTURE_PATH.write_text(json.dumps(actual, indent=2), encoding="utf-8")
        pytest.skip(
            f"Golden-master fixture created at {FIXTURE_PATH}. "
            "Run pytest again to activate the regression guard."
        )

    expected = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    assert actual["n_trades"] == expected["n_trades"], (
        f"Trade count changed: {expected['n_trades']} → {actual['n_trades']}. "
        "If this is an intentional engine fix, delete the fixture file and re-run."
    )
    assert (
        actual["final_equity"] == expected["final_equity"]
    ), f"Final equity changed: {expected['final_equity']} → {actual['final_equity']}"
    assert actual["equity_checksum"] == expected["equity_checksum"], (
        "Equity curve checksum changed. "
        "Engine output has changed — intended or regression? "
        "Delete fixture and re-run if intentional."
    )


def test_golden_master_first_5_trades_stable(golden_result) -> None:
    """First 5 trade PnLs must match the fixture exactly (4dp tolerance)."""
    if not FIXTURE_PATH.exists():
        pytest.skip(
            "Fixture not yet created — run test_golden_master_fixture_created_or_matches first."
        )

    expected = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    trades = golden_result.trades if hasattr(golden_result, "trades") else []
    actual_pnls = [round(float(t.net_pnl), 4) for t in trades[:5]]

    assert actual_pnls == expected["first_5_trade_pnls"], (
        f"First 5 trade PnLs changed:\n"
        f"  expected: {expected['first_5_trade_pnls']}\n"
        f"  actual:   {actual_pnls}"
    )


# -- The pin -------------------------------------------------------------------


def _config_with_gold(frame: pd.DataFrame, folder: Path):
    """A config whose only stored series is the given Gold frame."""
    from src.core.config import Config

    config = Config.load("config/")
    config.paths = {**config.paths, "processed_data": str(folder)}
    target = folder / "continuous" / "gold.parquet"
    target.parent.mkdir(parents=True)
    frame.to_parquet(target)
    return config


def test_a_bar_after_the_end_changes_nothing(golden_result, tmp_path: Path) -> None:
    """Failing input: a later bar with another close, which moved the last mark."""
    frame = pd.read_parquet(DATA_PATH)
    later = frame.iloc[[-1]] * 1.5
    later.index = frame.index[[-1]] + pd.Timedelta(days=30)
    assert later.index[0].date() > GOLDEN_END
    config = _config_with_gold(pd.concat([frame, later]), tmp_path)
    assert _equity_checksum(_run_golden(config)) == _equity_checksum(golden_result)


def test_a_revised_close_is_reported_as_the_input(golden_result, tmp_path) -> None:
    """Failing input: one close before the end moved by a cent."""
    frame = pd.read_parquet(DATA_PATH)
    frame.iloc[1000, frame.columns.get_loc("close")] += 0.01
    with pytest.raises(AssertionError, match="input changed"):
        _run_golden(_config_with_gold(frame, tmp_path))
