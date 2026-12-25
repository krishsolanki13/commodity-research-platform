"""A run folder is written once, and a position is never sized from nothing.

Every test runs on synthetic prices in a temporary folder.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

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

from src.backtesting.costs import CostModel
from src.backtesting.engine import VectorizedBacktester
from src.backtesting.run_manager import RunManager
from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer
from src.backtesting.sweep_runner import SweepRunner
from src.backtesting.trade_log import TradeLog
from src.core import ids
from src.core.config import Config

_DAYS = pd.bdate_range("2024-01-02", "2025-12-31")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    config = temporary_config(tmp_path, monkeypatch)
    for seed, asset in enumerate(("gold", "silver")):
        write_prices(config, asset, bars(random_walk(len(_DAYS), seed), _DAYS))
    return config


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every id is made in the same second."""
    moment = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.UTC)
    clock = SimpleNamespace(now=lambda tz=None: moment)
    monkeypatch.setattr(
        ids, "datetime", SimpleNamespace(datetime=clock, UTC=datetime.UTC)
    )


def _contents(folder: Path) -> dict[str, bytes]:
    files = [path for path in folder.rglob("*") if path.is_file()]
    return {str(path.relative_to(folder)): path.read_bytes() for path in files}


def _result(config: Config) -> Any:
    frame = bars(random_walk(len(_DAYS), 0), _DAYS)
    signal = pd.Series(1, index=frame.index)
    return VectorizedBacktester("gold", "ema_crossover", "test", config).run(
        signal, frame
    )


def test_two_runs_of_one_second_have_two_folders(
    env: Config, frozen_clock: None
) -> None:
    """Failing input: two saves of one strategy and asset with a frozen clock."""
    folders = [RunManager(env).save(_result(env)) for _ in range(2)]
    assert folders[0] != folders[1]
    assert all(folder.name.startswith("20261225_120000-") for folder in folders)
    assert sorted(Path(env.paths["runs"]).iterdir()) == sorted(folders)


def test_an_existing_folder_is_never_written(
    env: Config, frozen_clock: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: a second run whose id is the id of a saved run."""
    monkeypatch.setattr(ids.secrets, "token_hex", lambda size: "0" * (2 * size))
    folder = RunManager(env).save(_result(env))
    before = _contents(folder)
    assert folder.name == "20261225_120000-000000_ema_crossover_gold"
    with pytest.raises(FileExistsError):
        RunManager(env).save(_result(env))
    assert _contents(folder) == before


def test_the_other_stores_refuse_an_existing_folder(
    env: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api import state
    from api.models import PortfolioLaunchRequest
    from api.routers import portfolio, sweeps

    monkeypatch.setattr(sweeps, "_SWEEPS_DIR", tmp_path / "sweeps")
    grid = {"fast_period": [10], "slow_period": [50]}
    result = SweepRunner(env).run_sweep("gold", "ema_crossover", grid, "sweep_x")
    sweeps._save_sweep_result("sweep_x", result)
    before = _contents(tmp_path / "sweeps")
    with pytest.raises(FileExistsError):
        sweeps._save_sweep_result("sweep_x", result)
    assert _contents(tmp_path / "sweeps") == before

    taken = Path(env.paths["runs"]) / "20260101_000000-abcdef_portfolio_ema_crossover"
    taken.mkdir(parents=True)
    (taken / "portfolio_summary.json").write_text("{}", encoding="utf-8")
    poll = f"poll_{taken.name}"
    state.register(poll)
    request = PortfolioLaunchRequest(
        strategy="ema_crossover",
        params={"fast_period": 10, "slow_period": 50},
        assets=["gold", "silver"],
    )
    portfolio._run_portfolio_task(poll, request)
    assert state.get(poll)["status"] == "failed"
    assert "FileExistsError" in state.get(poll)["error"]
    assert _contents(taken) == {"portfolio_summary.json": b"{}"}


def test_a_sweep_gives_every_combination_its_own_run(
    env: Config, frozen_clock: None
) -> None:
    """Failing input: four combinations that finish in one second.

    The record of each run also says that no evaluation came before it.
    """
    grid = {"fast_period": [5, 10], "slow_period": [50, 100]}
    sweep = SweepRunner(env).run_sweep("gold", "ema_crossover", grid, "sweep_y")
    run_ids = {run.run_id for run in sweep.runs}
    assert [run.status for run in sweep.runs] == ["complete"] * 4
    assert len(run_ids) == 4
    for run in sweep.runs:
        path = Path(env.paths["runs"]) / run.run_id / "params.json"
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored["parameters"] == run.parameters
        assert stored["ic_gate_override"] is True


def test_a_portfolio_run_keeps_the_id_of_its_launch_and_is_not_rewritten(
    env: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: regime attribution on a finished portfolio run.

    The summary file of the run must keep every byte.
    """
    from api import state
    from api.models import PortfolioLaunchRequest, PortfolioRegimeJobRequest
    from api.routers import portfolio, regime_attribution

    days = pd.bdate_range("2025-06-02", "2025-12-31")
    level = dict(zip(_DAYS, random_walk(len(_DAYS), 0), strict=True))
    for asset in ("gold", "silver"):
        write_contracts(
            env,
            asset,
            days,
            lambda month, traded: np.array([level[day] for day in traded])
            * (1.0 + 0.002 * (month - 24300)),
        )
    monkeypatch.chdir(tmp_path)  # the store of the run is also ./data/runs
    name = "20260101_000000-abcdef_portfolio_ema_crossover"
    state.register(f"poll_{name}")
    portfolio._run_portfolio_task(
        f"poll_{name}",
        PortfolioLaunchRequest(
            strategy="ema_crossover",
            params={"fast_period": 10, "slow_period": 50},
            assets=["gold", "silver"],
        ),
    )
    assert state.get(f"poll_{name}")["status"] == "complete"
    folder = Path(env.paths["runs"]) / name
    before = _contents(folder)
    assert "portfolio_summary.json" in before
    assert b"has_regime_attribution" not in before["portfolio_summary.json"]

    job = "job_regime_immutable"
    regime_attribution._regime_tasks[job] = {"status": "queued"}
    request = PortfolioRegimeJobRequest(portfolio_run_id=name, n_contracts=2)
    regime_attribution._run_portfolio_regime_task(job, request)
    assert regime_attribution._regime_tasks[job]["status"] == "complete"
    assert _contents(folder) == before


def test_a_date_outside_the_price_series_has_no_volatility() -> None:
    """Failing input: a Saturday. The latest estimate is from the future."""
    frame = bars(random_walk(len(_DAYS), 3), _DAYS)
    sizer = VolatilityScaledSizer()
    sizer.configure(frame)
    with pytest.raises(ValueError, match="gold.*2025-03-08"):
        sizer.compute_size(1.0, "gold", 1e6, pd.Timestamp("2025-03-08", tz="UTC"))
    known = sizer.compute_size(1.0, "gold", 1e6, frame.index[100])
    latest = sizer.compute_size(1.0, "gold", 1e6)
    assert known > 0.0 and latest > 0.0 and known != latest


def test_the_first_21_bars_have_size_zero() -> None:
    frame = bars(random_walk(len(_DAYS), 3), _DAYS)
    sizer = VolatilityScaledSizer()
    sizer.configure(frame)
    sizes = [sizer.compute_size(1.0, "gold", 1e6, day) for day in frame.index[:22]]
    assert sizes[:21] == [0.0] * 21 and sizes[21] > 0.0


@pytest.mark.parametrize("equity", [-50_000.0, 0.0])
def test_an_account_without_equity_takes_no_position(equity: float) -> None:
    """Failing input: an equity of -50,000, which gave a long for either signal."""
    sizer = VolatilityScaledSizer(min_notional=10_000.0)
    sizer.configure(bars(random_walk(len(_DAYS), 3), _DAYS))
    assert sizer.compute_size(1.0, "gold", equity) == 0.0
    assert sizer.compute_size(-1.0, "gold", equity) == 0.0


def test_an_entry_price_of_zero_is_refused() -> None:
    """Failing input: an open of 0.0 on the entry day."""
    frame = bars(random_walk(30, 5), _DAYS[:30])
    frame.iloc[11, frame.columns.get_loc("open")] = 0.0
    signal = pd.Series(0, index=frame.index)
    signal.iloc[10:20] = 1
    log = TradeLog(
        run_id="zero",
        asset="wti",
        cost_model=CostModel(commission_per_trade=5.0, slippage_ticks=1),
        position_sizer=FixedNotionalSizer(100_000.0),
        contract_multiplier=1000.0,
        tick_value=10.0,
        initial_capital_usd=1e6,
    )
    with pytest.raises(ValueError, match=f"wti on {frame.index[11].date()} is 0"):
        log.build(signal, frame)
    # A negative price is a price: the notional is taken from its size.
    frame.iloc[11, frame.columns.get_loc("open")] = -30.0
    assert len(log.build(signal, frame)) == 1
