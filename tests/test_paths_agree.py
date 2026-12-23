"""One configuration gives the same positions on every path that builds them."""

from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reproduce_run.py"

# Parameters chosen so that the entry rule is not a threshold of 0.
_CASES = {
    "ema_crossover": {"fast_period": 10, "slow_period": 50},
    "momentum": {"lookback_period": 20, "entry_threshold": 0.8},
    "rsi_reversion": {"period": 14, "oversold_threshold": 35.0},
    "donchian_breakout": {"channel_period": 20},
    "wti_brent_spread": {"lookback": 63, "gate": "none"},
}


def _prices(n: int = 500, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = np.maximum(100.0 + rng.normal(0.0, 0.8, size=n).cumsum(), 5.0)
    return pd.DataFrame(
        {
            "open": np.r_[close[0], close[:-1]],
            "high": close * 1.001,
            "low": close * 0.999,
            "close": close,
            "volume": 25000.0,
            "open_interest": np.nan,
        },
        index=pd.bdate_range("2019-01-02", periods=n, tz="UTC"),
    )


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    config = Config.load("config/")
    config.paths = {
        **config.paths,
        "raw_data": str(tmp_path / "raw"),
        "processed_data": str(tmp_path / "processed"),
        "runs": str(tmp_path / "runs"),
    }
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(config))
    folder = tmp_path / "processed" / "continuous"
    folder.mkdir(parents=True)
    _prices().to_parquet(folder / "gold.parquet")
    wti = _prices(seed=11)
    noise = np.random.default_rng(3).normal(0.0, 0.6, size=len(wti))
    brent = wti.copy()
    brent["close"] = brent["close"] + 2.0 + noise
    wti.to_parquet(folder / "wti.parquet")
    brent.to_parquet(folder / "brent.parquet")
    return config


def _direction(positions: pd.Series) -> list[int]:
    return [int(value) for value in np.sign(positions.to_numpy(dtype=float))]


def _stored(config: Config, run_id: str) -> list[int]:
    path = Path(config.paths["runs"]) / run_id / "positions.parquet"
    return _direction(pd.read_parquet(path)["position"])


def _replay_code(run_id: str, runs_dir: str, monkeypatch: pytest.MonkeyPatch) -> int:
    spec = importlib.util.spec_from_file_location("reproduce_run_paths", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    argv = ["reproduce_run.py", "--run-id", run_id, "--runs-dir", runs_dir]
    monkeypatch.setattr(sys, "argv", argv)
    return module.main()


@pytest.mark.parametrize("strategy", sorted(_CASES))
def test_every_path_holds_the_same_positions(
    env: Config, monkeypatch: pytest.MonkeyPatch, strategy: str
) -> None:
    from api import state
    from api.models import BacktestLaunchRequest
    from api.routers.backtests import _run_backtest_task
    from api.routers.signals import _run_signal_pipeline
    from src.backtesting.multi_asset import MultiAssetRunner
    from src.backtesting.sweep_runner import SweepRunner
    from src.data.loader import DataLoader
    from src.validation.trials import backtest_returns

    params = _CASES[strategy]
    asset = "wti" if strategy == "wti_brent_spread" else "gold"
    poll = f"poll_paths_{strategy}"
    state.register(poll)
    # A cost that is not the configured one: the replay must take it from the run.
    costs = {"commission_per_trade": 12.5} if strategy == "ema_crossover" else {}
    request = BacktestLaunchRequest(
        asset=asset, strategy=strategy, params=params, **costs
    )
    _run_backtest_task(poll, request)
    assert state.get(poll)["status"] == "complete", state.get(poll)
    (run_dir,) = Path(env.paths["runs"]).glob(f"*_{strategy}_{asset}")
    single = _stored(env, run_dir.name)
    assert any(single), "the case must trade"
    # Exit 0 is the replay rebuilding the same inputs and the same equity curve.
    assert _replay_code(run_dir.name, env.paths["runs"], monkeypatch) == 0

    portfolio = MultiAssetRunner(env).run([asset], strategy, params)
    assert _direction(portfolio.asset_results[asset].positions) == single

    grid = {name: [value] for name, value in params.items()}
    sweep = SweepRunner(env).run_sweep(asset, strategy, grid, f"paths_{strategy}")
    assert sweep.runs[0].status == "complete"
    assert _stored(env, sweep.runs[0].run_id) == single

    ohlcv = DataLoader(env).load(asset)
    _, validation = backtest_returns(asset, strategy, params, ohlcv, env)
    # The validation path returns the signal; the stored series trades it at the
    # next open, one bar later.
    assert [0, *_direction(validation)[:-1]] == single

    _, _, preview = _run_signal_pipeline(asset, strategy, params, None, None)
    assert _direction(preview) == _direction(validation)
