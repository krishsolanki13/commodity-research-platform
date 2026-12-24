"""The record a run keeps of its rule, its sizer, its inputs and its versions.

Every test works on generated data under tmp_path and never reads live data.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config

_EMA = {"fast_period": 10, "slow_period": 50}
_KEY_PACKAGES = {
    "pandas",
    "numpy",
    "yfinance",
    "mlflow",
    "clickhouse-connect",
    "pyarrow",
}


def _prices(n: int = 420, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100.0 + rng.normal(0.0, 0.8, size=n).cumsum()
    close = np.maximum(close, 5.0)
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
    for asset, seed in (("gold", 7), ("wti", 11)):
        _write(
            tmp_path / "processed" / "continuous" / f"{asset}.parquet",
            _prices(seed=seed),
        )
    return config


def _portfolio(env: Config, asset: str, strategy: str, parameters: dict, **window):
    from src.backtesting.multi_asset import MultiAssetRunner

    result = MultiAssetRunner(env).run([asset], strategy, parameters, **window)
    return result.asset_results[asset].metadata


def test_a_saved_run_records_rule_sizer_inputs_and_versions(env: Config) -> None:
    from api import state
    from api.models import BacktestLaunchRequest
    from api.routers.backtests import _run_backtest_task
    from src.backtesting.run_record import OHLCV_HASH_METHOD, frame_sha256
    from src.backtesting.sizing import VolatilityScaledSizer
    from src.data.loader import DataLoader

    request = BacktestLaunchRequest(
        asset="gold",
        strategy="ema_crossover",
        params=_EMA,
        sizing_method="volatility_scaled",
        target_annual_vol=0.1,
    )
    state.register("poll_record")
    _run_backtest_task("poll_record", request)
    assert state.get("poll_record")["status"] == "complete", state.get("poll_record")

    (run_dir,) = Path(env.paths["runs"]).glob("*_ema_crossover_gold")
    stored = json.loads((run_dir / "params.json").read_text(encoding="utf-8"))
    assert {"scipy", "scikit-learn"} <= set(stored["package_versions"])
    assert set(stored["key_package_versions"]) == _KEY_PACKAGES
    assert stored["sizing"] == VolatilityScaledSizer(target_annual_vol=0.1).describe()
    assert "vol_floor" in stored["sizing"]
    assert stored["sizing_model_params"] == stored["sizing"]
    assert stored["ic_gate_override"] is True
    assert stored["evaluation_error"] is None
    assert stored["data_available"] is True
    assert stored["degradation_reason"] is None
    assert stored["entry_rule"] == {
        "entry_long": 0.0,
        "entry_short": 0.0,
        "exit": 0.0,
        "source": "default",
    }
    ohlcv = DataLoader(env).load("gold")
    assert stored["ohlcv_sha256"] == frame_sha256(ohlcv)
    assert stored["ohlcv_hash_method"] == OHLCV_HASH_METHOD
    assert stored["first_bar_used"] == ohlcv.index[0].date().isoformat()
    assert stored["last_bar_used"] == ohlcv.index[-1].date().isoformat()


def test_a_failed_evaluation_is_recorded(
    env: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.signal.evaluation import SignalEvaluator

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("too few bars")

    monkeypatch.setattr(SignalEvaluator, "evaluate", fail)
    metadata = _portfolio(env, "gold", "ema_crossover", _EMA)

    assert metadata.evaluation_error == "ValueError: too few bars"
    assert metadata.ic_gate_override is False


def test_cot_without_data_in_the_window(env: Config, tmp_path: Path) -> None:
    missing = _portfolio(env, "gold", "cot_positioning", {})
    assert missing.data_available is False
    assert missing.degradation_reason == "cot_not_available"
    assert missing.input_hashes == {"cot_frame": "not_loaded"}

    reports = pd.date_range("2025-01-07", periods=30, freq="7D", tz="UTC")
    later = pd.DataFrame(
        {
            "percentile_rank": np.linspace(0.0, 100.0, 30),
            "effective_date": reports + pd.Timedelta(days=6),
        },
        index=reports,
    )
    _write(tmp_path / "cot" / "gold.parquet", later)
    after_the_window = _portfolio(env, "gold", "cot_positioning", {})

    assert after_the_window.data_available is False
    assert after_the_window.degradation_reason == "cot_not_available"
    assert after_the_window.input_hashes["cot_frame"] != "not_loaded"


def test_spread_with_a_missing_leg(env: Config) -> None:
    metadata = _portfolio(env, "wti", "wti_brent_spread", {})

    assert metadata.data_available is False
    assert metadata.degradation_reason == "spread_leg_not_available"
    assert metadata.input_hashes["price_brent"] == "not_loaded"
    assert metadata.input_hashes["price_wti"] != "not_loaded"


def test_spread_with_a_short_window(env: Config, tmp_path: Path) -> None:
    _write(tmp_path / "processed" / "continuous" / "brent.parquet", _prices(seed=3))
    first_bar = _prices().index[0].date()
    metadata = _portfolio(
        env,
        "wti",
        "wti_brent_spread",
        {},
        to_date=(first_bar + pd.Timedelta(days=60)),
    )

    assert metadata.data_available is True
    assert metadata.degradation_reason == "spread_window_too_short"


def test_eia_on_an_asset_without_a_series(env: Config) -> None:
    metadata = _portfolio(env, "gold", "eia_inventory", {})

    assert metadata.data_available is False
    assert metadata.degradation_reason == "eia_not_available"


def test_carry_leaves_data_available_unknown(env: Config) -> None:
    from src.backtesting.run_record import CONTRACT_STORE_METHOD

    metadata = _portfolio(env, "gold", "carry", {})

    assert metadata.data_available is False
    assert metadata.degradation_reason == "carry_no_valid_chain"
    assert metadata.carry_chain["n_valid_dates"] == 0
    assert metadata.carry_chain["n_dates"] > 0
    assert metadata.carry_chain["first_valid_date"] is None
    assert metadata.input_hashes == {"contract_store": hashlib.sha256(b"").hexdigest()}
    assert metadata.input_hash_methods == {"contract_store": CONTRACT_STORE_METHOD}


def test_a_reason_outside_the_list_is_refused(env: Config) -> None:
    from src.backtesting.run_record import build_run_record
    from src.signal.entry_rules import resolve_entry_rule

    class Signal:
        run_facts = {"degradation_reason": "something_else"}

    metadata = _portfolio(env, "gold", "ema_crossover", _EMA)
    with pytest.raises(ValueError, match="unknown degradation reason"):
        build_run_record(
            metadata,
            config=env,
            ohlcv=_prices(),
            rule=resolve_entry_rule("ema_crossover", _EMA),
            signal_gen=Signal(),
        )
