"""Behaviour tests for the inputs recorded in the trial-set manifest."""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"


def _ohlcv(n: int = 520, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    walk = rng.normal(0.0, 0.8, size=n).cumsum()
    closes = [max(100.0 + float(step), 5.0) for step in walk]
    dates = pd.bdate_range(start="2019-01-02", periods=n, freq="B")
    opens = [closes[0]] + closes[:-1]
    df = pd.DataFrame(
        {
            "open": opens,
            "high": [c * 1.001 for c in closes],
            "low": [c * 0.999 for c in closes],
            "close": closes,
            "volume": [25000.0] * n,
            "open_interest": [float("nan")] * n,
        },
        index=pd.DatetimeIndex(dates, tz="UTC"),
    )
    df.attrs["source"] = "synthetic"
    df.attrs["continuous"] = True
    return df


def _patch_loader(monkeypatch: pytest.MonkeyPatch, ohlcv: pd.DataFrame) -> None:
    from src.data.loader import DataLoader

    monkeypatch.setattr(DataLoader, "load", lambda self, *a, **k: ohlcv.copy())


def _registry(tmp_path: Path):
    from mlflow.tracking import MlflowClient

    from src.validation.trials import TrialRegistry

    uri = (tmp_path / "mlruns").as_uri()
    client = MlflowClient(tracking_uri=uri)
    exp = client.create_experiment(f"{_PREFIX}_gold")
    for fast, slow in ((10, 50), (20, 100), (30, 150)):
        run_id = client.create_run(exp).info.run_id
        client.log_param(run_id, "strategy_name", "ema_crossover")
        client.log_param(run_id, "param_fast_period", fast)
        client.log_param(run_id, "param_slow_period", slow)
        client.set_terminated(run_id, status="FINISHED")
    return TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        tracking_uri=uri,
    )


def _validate(monkeypatch, registry=None):
    from src.core.config import Config
    from src.validation.walk_forward import WalkForwardValidator

    _patch_loader(monkeypatch, _ohlcv())
    cfg = Config.load("config/")
    validator = WalkForwardValidator(cfg, trial_registry=registry)
    report = validator.validate(
        "gold",
        "ema_crossover",
        {"fast_period": 10, "slow_period": 50},
        n_splits=2,
        embargo_bars=10,
        mode="fixed",
    )
    return cfg, report


def test_trial_costs_read_the_engine_values_per_asset() -> None:
    from src.core.config import Config
    from src.validation.trials import trial_costs

    cfg = Config.load("config/")
    for asset in ("gold", "silver"):
        costs = trial_costs(cfg, asset)
        assert costs == {
            "default_commission_usd": float(cfg.costs["default_commission_usd"]),
            "default_slippage_ticks": float(cfg.costs["default_slippage_ticks"]),
            "tick_value": float(cfg.assets[asset]["tick_value"]),
            "contract_multiplier": float(cfg.assets[asset]["contract_multiplier"]),
        }
    assert trial_costs(cfg, "gold") != trial_costs(cfg, "silver")


def _flat_one_trade():
    n = 120
    index = pd.DatetimeIndex(
        pd.bdate_range("2020-01-02", periods=n, freq="B"), tz="UTC"
    )
    flat = pd.DataFrame(
        {
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 1.0,
            "open_interest": np.nan,
        },
        index=index,
    )
    flat.attrs["source"] = "synthetic"
    flat.attrs["continuous"] = True
    signal = pd.Series(0, index=index, dtype="int8")
    signal.iloc[30:81] = 1
    return flat, signal


def _equity_drop(cfg) -> float:
    from src.backtesting.engine import VectorizedBacktester

    flat, signal = _flat_one_trade()
    result = VectorizedBacktester(
        asset="gold", strategy_name="x", signal_name="y", config=cfg, parameters={}
    ).run(signal, flat)
    assert len(result.trades) == 1
    return 1_000_000.0 - float(result.equity_curve.iloc[-1])


def _implied(costs: dict) -> float:
    return (
        costs["default_commission_usd"]
        + costs["default_slippage_ticks"] * costs["tick_value"]
    )


def test_recorded_costs_equal_the_cost_one_round_trip_charges() -> None:
    from src.core.config import Config
    from src.validation.trials import trial_costs

    cfg = Config.load("config/")
    assert _equity_drop(cfg) == pytest.approx(
        _implied(trial_costs(cfg, "gold")), abs=1e-9
    )


def test_a_changed_commission_changes_the_costs_and_the_manifest_hash() -> None:
    from src.core.config import Config
    from src.validation.trials import TrialSet, build_trial_manifest, trial_costs

    base = Config.load("config/")
    other = copy.deepcopy(base)
    other.costs = {
        **base.costs,
        "default_commission_usd": float(base.costs["default_commission_usd"]) + 12.0,
    }
    assert _equity_drop(other) - _equity_drop(base) == pytest.approx(12.0, abs=1e-9)
    assert _equity_drop(other) == pytest.approx(
        _implied(trial_costs(other, "gold")), abs=1e-9
    )
    assert trial_costs(base, "gold") != trial_costs(other, "gold")

    empty = TrialSet(
        asset="gold",
        strategy_name="x",
        tested_key="k",
        tested_in_registry=True,
        trials=[],
        invalid=[],
        n_trials_raw=0,
        n_trials_distinct=0,
        n_trials_unique=0,
        n_trials_effective=0,
        n_trials_invalid=0,
        n_trials_legacy=0,
        trial_sharpe_std=None,
        eigenvalues=[],
        returns=None,
    )

    def stamp(cfg) -> str:
        return build_trial_manifest(
            empty,
            window={},
            costs=trial_costs(cfg, "gold"),
            sizer="default",
            code_sha="abc",
            dirty=False,
            annual_factor=252.0,
            catalog_checked=False,
            dsr_method="null_approx",
            sr_benchmark=0.0,
        )["manifest_sha256"]

    assert stamp(base) != stamp(other)


def test_describe_sizer_names_the_default_and_the_argument() -> None:
    from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer
    from src.core.config import Config
    from src.validation.trials import describe_sizer

    cfg = Config.load("config/")
    assert describe_sizer(None, cfg) == {
        "class": "FixedNotionalSizer",
        "notional_usd": float(cfg.sizing["fixed_notional_usd"]),
        "source": "engine default",
    }
    fixed = describe_sizer(FixedNotionalSizer(250000.0), cfg)
    assert fixed["class"] == "FixedNotionalSizer"
    assert fixed["notional_usd"] == 250000.0
    assert fixed["source"] == "argument"
    vol = describe_sizer(
        VolatilityScaledSizer(target_annual_vol=0.02, lookback_days=40), cfg
    )
    assert vol["class"] == "VolatilityScaledSizer"
    assert vol["target_annual_vol"] == 0.02
    assert vol["lookback_days"] == 40
    assert vol["source"] == "argument"


def test_validate_manifest_carries_costs_and_sizer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.validation.trials import describe_sizer, trial_costs

    cfg, report = _validate(monkeypatch)
    manifest = report.trial_set_manifest
    assert manifest["costs"] == trial_costs(cfg, "gold")
    assert manifest["sizer"] == describe_sizer(None, cfg)
    assert manifest["costs"] != {}


def test_validate_uses_one_cost_and_sizer_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.backtesting.engine import VectorizedBacktester

    seen: list[tuple[int, object]] = []
    original = VectorizedBacktester.__init__

    def wrapped(self, *args, **kwargs):
        config = kwargs.get("config", args[3] if len(args) > 3 else None)
        seen.append((id(config), kwargs.get("sizer")))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(VectorizedBacktester, "__init__", wrapped)
    cfg, _report = _validate(monkeypatch, _registry(tmp_path))
    assert len(seen) >= 4
    assert {item[0] for item in seen} == {id(cfg)}
    assert all(item[1] is None for item in seen)


def test_manifest_tested_block_matches_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.validation.trials import backtest_returns

    cfg, report = _validate(monkeypatch)
    tested = report.trial_set_manifest["tested"]
    returns, _ = backtest_returns(
        "gold", "ema_crossover", {"fast_period": 10, "slow_period": 50}, _ohlcv(), cfg
    )
    assert set(tested) == {
        "n_returns",
        "sharpe",
        "skewness",
        "excess_kurtosis",
        "sharpe_se",
        "psr",
        "dsr",
    }
    assert tested["n_returns"] == len(returns.dropna())
    assert tested["sharpe"] == pytest.approx(
        math.sqrt(252.0) * returns.mean() / returns.std(ddof=1)
    )
    assert tested["sharpe_se"] == pytest.approx(report.sharpe_se)
    assert tested["psr"] == pytest.approx(report.psr)
    assert tested["dsr"] == pytest.approx(report.dsr)


def test_dsr_recomputes_from_the_two_files_with_json_and_math_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from api.routers.validation import _save_validation_report
    from src.validation.trials import write_trial_set

    _cfg, report = _validate(monkeypatch, _registry(tmp_path))
    out = tmp_path / "artifact"
    out.mkdir()
    write_trial_set(report.trial_set_manifest, out)
    _save_validation_report(report, out)

    trial_set = json.loads((out / "trial_set.json").read_text(encoding="utf-8"))
    saved = json.loads((out / "validation_report.json").read_text(encoding="utf-8"))
    tested = trial_set["tested"]
    factor = float(trial_set["annual_factor"])
    sr_p = tested["sharpe"] / math.sqrt(factor)
    g4 = tested["excess_kurtosis"] + 3.0
    bracket = 1.0 - tested["skewness"] * sr_p + (g4 - 1.0) / 4.0 * sr_p**2
    se_p = math.sqrt(bracket / (tested["n_returns"] - 1))
    z = (sr_p - trial_set["sr_benchmark"] / math.sqrt(factor)) / se_p
    dsr = 0.5 * math.erfc(-z / math.sqrt(2.0))
    assert abs(dsr - saved["dsr"]) <= 1e-9
    assert abs(math.sqrt(factor) * se_p - saved["sharpe_se"]) <= 1e-9
    assert abs(trial_set["sr_benchmark"] - saved["sr_benchmark"]) <= 1e-12


def _empty_trial_set():
    from src.validation.trials import TrialSet

    return TrialSet(
        asset="gold",
        strategy_name="x",
        tested_key="k",
        tested_in_registry=True,
        trials=[],
        invalid=[],
        n_trials_raw=0,
        n_trials_distinct=0,
        n_trials_unique=0,
        n_trials_effective=0,
        n_trials_invalid=0,
        n_trials_legacy=0,
        trial_sharpe_std=None,
        eigenvalues=[],
        returns=None,
    )


def _build_manifest(sizer):
    from src.validation.trials import build_trial_manifest

    return build_trial_manifest(
        _empty_trial_set(),
        window={},
        costs={},
        sizer=sizer,
        code_sha="abc",
        dirty=False,
        annual_factor=252.0,
        catalog_checked=False,
        dsr_method="null_approx",
        sr_benchmark=0.0,
    )


def test_manifest_keeps_a_sizer_mapping() -> None:
    assert _build_manifest({"class": "X"})["sizer"] == {"class": "X"}
    assert _build_manifest("default")["sizer"] == "default"


def test_manifest_schema_name_is_unchanged() -> None:
    assert _build_manifest("default")["schema"] == "trial_set/1"


def test_get_trial_count_docstring_says_distinct() -> None:
    from src.validation.mlflow_client import get_trial_count

    doc = get_trial_count.__doc__ or ""
    assert "distinct" in doc
    assert "effectively independent" not in doc
