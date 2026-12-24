"""Replay of a saved run: what is rebuilt, and which exit code each change gives.

Every test works on generated data under tmp_path and never reads live data.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reproduce_run.py"
_EMA = {"fast_period": 10, "slow_period": 50}
_NEW_FIELDS = (
    "key_package_versions",
    "sizing",
    "first_bar_used",
    "last_bar_used",
    "entry_rule",
    "ic_gate_override",
    "evaluation_error",
    "data_available",
    "degradation_reason",
    "ohlcv_sha256",
    "ohlcv_hash_method",
    "input_hashes",
    "input_hash_methods",
)


def _prices(n: int = 420, seed: int = 7) -> pd.DataFrame:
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


def _write(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path)


def _alter(path: Path, column: str, row: int, factor: float = 1.01) -> None:
    frame = pd.read_parquet(path)
    frame.iloc[row, frame.columns.get_loc(column)] *= factor
    frame.to_parquet(path)


def _price_file(env: Config, asset: str) -> Path:
    return Path(env.paths["processed_data"]) / "continuous" / f"{asset}.parquet"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    config = Config.load("config/")
    config.paths = {
        **config.paths,
        "raw_data": str(tmp_path / "raw"),
        "processed_data": str(tmp_path / "processed"),
        "runs": str(tmp_path / "runs"),
        "contracts_raw": str(tmp_path / "contracts_raw"),
        "contracts_processed": str(tmp_path / "contracts"),
    }
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(config))
    monkeypatch.setattr("src.data.cot_loader._COT_DIR", tmp_path / "cot")
    monkeypatch.setattr("src.data.eia_loader._EIA_DIR", tmp_path / "eia")
    wti = _prices(seed=11)
    noise = np.random.default_rng(3).normal(0.0, 0.6, size=len(wti))
    brent = wti.copy()
    brent[["open", "high", "low", "close"]] = brent[
        ["open", "high", "low", "close"]
    ].add(2.0 + noise, axis=0)
    for asset, frame in (("gold", _prices()), ("wti", wti), ("brent", brent)):
        _write(tmp_path / "processed" / "continuous" / f"{asset}.parquet", frame)
    return config


def _save(env: Config, asset: str, strategy: str, params: dict, **options) -> str:
    from src.backtesting.multi_asset import MultiAssetRunner
    from src.backtesting.run_manager import RunManager

    result = MultiAssetRunner(env).run([asset], strategy, params, **options)
    single = result.asset_results[asset]
    RunManager(env).save(single)
    return single.run_id


def _save_legacy(
    env: Config, asset: str, strategy: str, params: dict, built_at: float
) -> str:
    """Save a run as the code before the run record did: a stateless threshold."""
    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.backtesting.run_manager import RunManager
    from src.data.loader import DataLoader
    from src.research.pipeline import FeaturePipeline
    from src.signal.position import PositionSignalConstructor

    ohlcv = DataLoader(env).load(asset)
    indicators, signal_gen = build_pipeline_components(strategy, params, env)
    frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    positions = PositionSignalConstructor().build(
        signal_gen.generate(frame), threshold=built_at
    )
    result = VectorizedBacktester(
        asset=asset,
        strategy_name=strategy,
        signal_name=signal_gen.name,
        config=env,
        parameters=params,
    ).run(positions, ohlcv)
    run_dir = RunManager(env).save(result)
    path = run_dir / "params.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    for name in _NEW_FIELDS:
        stored.pop(name, None)
    path.write_text(json.dumps(stored), encoding="utf-8")
    return result.run_id


@pytest.fixture
def replay(env: Config, monkeypatch: pytest.MonkeyPatch, capsys):
    spec = importlib.util.spec_from_file_location("reproduce_run_ut", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(run_id: str, runs_dir: str | None = None) -> tuple[int, str]:
        folder = runs_dir or env.paths["runs"]
        argv = ["reproduce_run.py", "--run-id", run_id, "--runs-dir", folder]
        monkeypatch.setattr(sys, "argv", argv)
        capsys.readouterr()
        code = module.main()
        return code, capsys.readouterr().out

    return run


def _dearer(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backtesting.costs import CostModel

    monkeypatch.setattr(CostModel, "compute", lambda self, tick_value: 900.0)


def _dated_sized_thresholded(env: Config) -> str:
    from src.backtesting.sizing import VolatilityScaledSizer

    days = _prices().index
    return _save(
        env,
        "gold",
        "momentum",
        {"lookback_period": 20, "entry_threshold": 0.8},
        sizer=VolatilityScaledSizer(target_annual_vol=0.1),
        from_date=days[60].date(),
        to_date=days[380].date(),
    )


def test_a_dated_sized_thresholded_run_is_reproduced(env: Config, replay) -> None:
    code, out = replay(_dated_sized_thresholded(env))

    assert code == 0, out
    assert "REPRODUCED: inputs and equity curve match" in out
    assert "input ohlcv: matches" in out


def test_every_artifact_is_read_from_the_runs_folder(
    env: Config, replay, tmp_path: Path
) -> None:
    run_id = _dated_sized_thresholded(env)
    other = tmp_path / "other"
    shutil.move(str(Path(env.paths["runs"]) / run_id), str(other / run_id))

    code, out = replay(run_id, str(other))

    assert code == 0, out


def test_an_altered_price_gives_3(env: Config, replay) -> None:
    run_id = _dated_sized_thresholded(env)
    _alter(_price_file(env, "gold"), "close", 200)

    code, out = replay(run_id)

    assert code == 3, out
    assert "input ohlcv: differs" in out


def test_an_altered_high_that_moves_nothing_gives_3(env: Config, replay) -> None:
    run_id = _save(env, "gold", "ema_crossover", _EMA)
    _alter(_price_file(env, "gold"), "high", 200)

    code, out = replay(run_id)

    hashes = [line.split()[-3] for line in out.splitlines() if "curve hash" in line]
    assert len(hashes) == 2 and hashes[0] == hashes[1], out
    assert code == 3, out
    assert "equity matches, inputs changed" in out


def test_an_altered_second_leg_gives_3(env: Config, replay) -> None:
    run_id = _save(env, "wti", "wti_brent_spread", {"lookback": 63})
    _alter(_price_file(env, "brent"), "close", 200)

    code, out = replay(run_id)

    assert code == 3, out
    assert "input price_brent: differs" in out
    assert "input price_wti: matches" in out


@pytest.mark.parametrize("leg", ["wti", "brent"])
def test_a_leg_altered_before_the_window_gives_3(env: Config, replay, leg: str) -> None:
    days = _prices().index
    run_id = _save(
        env,
        "wti",
        "wti_brent_spread",
        {"lookback": 63},
        from_date=days[300].date(),
    )
    _alter(_price_file(env, leg), "close", 50)

    code, out = replay(run_id)

    assert code == 3, out
    assert f"input price_{leg}: differs" in out
    assert "input ohlcv: matches" in out


def _weekly(column: str) -> pd.DataFrame:
    reports = pd.date_range("2019-01-01", periods=80, freq="7D", tz="UTC")
    values = np.random.default_rng(9).uniform(-2.0, 2.0, size=80)
    if column == "percentile_rank":
        values = (values + 2.0) * 25.0
    return pd.DataFrame(
        {column: values, "effective_date": reports + pd.Timedelta(days=6)},
        index=reports,
    )


_REPORTS = [
    ("cot", "percentile_rank", "gold", "cot_positioning"),
    ("eia", "surprise_zscore", "wti", "eia_inventory"),
]


@pytest.mark.parametrize(("folder", "column", "asset", "strategy"), _REPORTS)
def test_an_altered_report_value_gives_4(
    env: Config, replay, tmp_path: Path, folder, column, asset, strategy
) -> None:
    path = tmp_path / folder / f"{asset}.parquet"
    _write(path, _weekly(column))
    run_id = _save(env, asset, strategy, {})
    assert replay(run_id)[0] == 0
    _alter(path, column, 40)

    code, out = replay(run_id)

    assert code == 4, out
    assert f"input {folder}_frame: differs" in out


@pytest.mark.parametrize(("folder", "column", "asset", "strategy"), _REPORTS)
def test_a_moved_report_date_gives_4(
    env: Config, replay, tmp_path: Path, folder, column, asset, strategy
) -> None:
    path = tmp_path / folder / f"{asset}.parquet"
    _write(path, _weekly(column))
    run_id = _save(env, asset, strategy, {})
    frame = pd.read_parquet(path)
    frame.iloc[40, frame.columns.get_loc("effective_date")] += pd.Timedelta(days=7)
    frame.to_parquet(path)

    code, out = replay(run_id)

    assert code == 4, out
    assert f"input {folder}_frame: differs" in out


def test_a_report_file_that_appears_later_gives_4(
    env: Config, replay, tmp_path: Path
) -> None:
    run_id = _save(env, "gold", "cot_positioning", {})
    _write(tmp_path / "cot" / "gold.parquet", _weekly("percentile_rank"))

    code, out = replay(run_id)

    assert code == 4, out


def test_a_changed_cost_model_gives_1(
    env: Config, replay, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _save(env, "gold", "ema_crossover", _EMA)
    _dearer(monkeypatch)

    code, out = replay(run_id)

    assert code == 1, out
    assert "code changed" in out


def test_an_unknown_run_gives_2(env: Config, replay) -> None:
    assert replay("no_such_run")[0] == 2


@pytest.mark.parametrize(
    ("strategy", "params"),
    [("ema_crossover", _EMA), ("momentum", {"lookback_period": 20})],
)
def test_a_legacy_run_is_replayed_at_the_levels_that_made_it(
    env: Config, replay, strategy: str, params: dict
) -> None:
    run_id = _save_legacy(env, "gold", strategy, params, built_at=0.0)

    code, out = replay(run_id)

    assert code == 0, out
    assert "legacy run, partial replay: inputs not recorded" in out


def test_a_legacy_run_that_differs_gives_5(
    env: Config, replay, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = _save_legacy(env, "gold", "ema_crossover", _EMA, built_at=0.0)
    _dearer(monkeypatch)

    code, out = replay(run_id)

    assert code == 5, out
    assert "legacy run: cause not known" in out


@pytest.mark.parametrize(
    ("built_at", "label", "level"),
    [(0.0, "LABEL", 0.0), (20.0, "APPLIED", 20.0)],
)
def test_the_stored_class_decides_before_the_stored_threshold(
    env: Config, replay, built_at: float, label: str, level: float
) -> None:
    # Prices ten times larger, so that a level of 20 is inside the EMA spread.
    frame = pd.read_parquet(_price_file(env, "wti"))
    frame[["open", "high", "low", "close"]] *= 10.0
    _write(_price_file(env, "wti"), frame)
    params = {**_EMA, "signal_threshold": 20.0}
    run_id = _save_legacy(env, "wti", "ema_crossover", params, built_at=built_at)

    code, out = replay(run_id)

    assert code == 0, out
    assert f"legacy class: {label}" in out
    assert f"EntryRule(entry_long={level}, entry_short={level}, exit={level}" in out


def test_a_run_that_matches_neither_replay_is_replayed_by_the_stored_value(
    env: Config, replay
) -> None:
    # Built at 1.0: not the stored 20 and not 0, on an asset without a margin.
    params = {"lookback_period": 20, "signal_threshold": 20.0}
    run_id = _save_legacy(env, "wti", "momentum", params, built_at=1.0)

    code, out = replay(run_id)

    assert code == 5, out
    assert "legacy class: NEITHER" in out
    assert "EntryRule(entry_long=20.0, entry_short=20.0, exit=20.0" in out


def test_a_carry_run_checks_its_contract_files(
    env: Config, replay, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.signal.carry import CarrySignal

    def alternate(self, feature_frame) -> pd.Series:
        index = feature_frame.data.index
        values = np.where(np.arange(len(index)) // 40 % 2 == 0, 1.0, -1.0)
        return pd.Series(values, index=index, name="carry")

    monkeypatch.setattr(CarrySignal, "generate", alternate)
    contract = tmp_path / "contracts" / "gold" / "GCZ25.parquet"
    _write(contract, _prices(n=30))
    contract.with_name("GCZ25.meta.json").write_text("{}", encoding="utf-8")
    run_id = _save(env, "gold", "carry", {})
    assert replay(run_id)[0] == 0

    original = contract.read_bytes()
    _alter(contract, "close", 3)
    code, out = replay(run_id)
    assert code == 4, out
    assert "input contract_store: differs" in out

    contract.write_bytes(original)
    assert replay(run_id)[0] == 0
    _write(contract.with_name("GCG26.parquet"), _prices(n=30, seed=2))
    assert replay(run_id)[0] == 4


def test_a_carry_run_saved_without_its_chain_that_differs_gives_5(
    env: Config, replay, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.signal.carry import CarrySignal

    def alternate(self, feature_frame) -> pd.Series:
        index = feature_frame.data.index
        values = np.where(np.arange(len(index)) // 40 % 2 == 0, 1.0, -1.0)
        return pd.Series(values, index=index, name="carry")

    monkeypatch.setattr(CarrySignal, "generate", alternate)
    contract = tmp_path / "contracts" / "gold" / "GCZ25.parquet"
    _write(contract, _prices(n=30))
    contract.with_name("GCZ25.meta.json").write_text("{}", encoding="utf-8")
    run_id = _save(env, "gold", "carry", {})
    params = Path(env.paths["runs"]) / run_id / "params.json"
    stored = json.loads(params.read_text(encoding="utf-8"))
    del stored["carry_chain"]
    params.write_text(json.dumps(stored), encoding="utf-8")

    assert replay(run_id)[0] == 0

    _dearer(monkeypatch)
    code, out = replay(run_id)

    assert code == 5, out
    assert "the chain selection of that time is not reproduced" in out
