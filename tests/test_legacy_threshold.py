"""Behaviour tests for legacy signal_threshold handling in the trial registry and trial sets."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"
_PARAMS = {"fast_period": 10, "slow_period": 50}


def _store(tmp_path: Path):
    from mlflow.tracking import MlflowClient

    uri = (tmp_path / "mlruns").as_uri()
    client = MlflowClient(tracking_uri=uri)
    return uri, client, client.create_experiment(f"{_PREFIX}_gold")


def _run(client, exp, params, name, strategy="ema_crossover", status="FINISHED"):
    run_id = client.create_run(exp, run_name=name).info.run_id
    client.log_param(run_id, "strategy_name", strategy)
    for key, value in params.items():
        client.log_param(run_id, f"param_{key}", value)
    client.set_terminated(run_id, status=status)


def _ohlcv(n: int = 700, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    walk = rng.normal(0.0, 0.8, size=n).cumsum()
    closes = [max(100.0 + float(step), 5.0) for step in walk]
    dates = pd.bdate_range(start="2018-01-02", periods=n, freq="B")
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


def _config(tmp_path: Path):
    from src.core.config import Config

    cfg = Config.load("config/")
    cfg.paths = {**cfg.paths, "runs": str(tmp_path / "runs")}
    return cfg


def _executed(cfg, ohlcv, threshold: float) -> pd.Series:
    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.research.pipeline import FeaturePipeline
    from src.signal.position import PositionSignalConstructor

    indicators, generator = build_pipeline_components(
        strategy_name="ema_crossover", parameters=dict(_PARAMS), config=cfg
    )
    frame = FeaturePipeline(indicators).compute(ohlcv, asset="gold")
    raw = generator.generate(frame)
    signal = PositionSignalConstructor().build(raw, threshold=threshold)
    return (
        VectorizedBacktester(
            asset="gold",
            strategy_name="ema_crossover",
            signal_name=generator.name,
            config=cfg,
            parameters=dict(_PARAMS),
        )
        .run(signal, ohlcv)
        .positions
    )


def _band(cfg, ohlcv) -> float:
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.research.pipeline import FeaturePipeline

    indicators, generator = build_pipeline_components(
        strategy_name="ema_crossover", parameters=dict(_PARAMS), config=cfg
    )
    raw = generator.generate(FeaturePipeline(indicators).compute(ohlcv, asset="gold"))
    return float(raw.abs().median())


def _write_positions(tmp_path: Path, name: str, positions: pd.Series) -> None:
    folder = tmp_path / "runs" / name
    folder.mkdir(parents=True, exist_ok=True)
    positions.to_frame(name="position").to_parquet(folder / "positions.parquet")


def _evaluate(uri, cfg, ohlcv, tested=None):
    from src.validation.trials import TrialRegistry, evaluate_trials

    registry = TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        tracking_uri=uri,
    )
    read = registry.read("gold", "ema_crossover")
    return evaluate_trials(
        "gold",
        "ema_crossover",
        list(read.configs),
        tested or dict(_PARAMS),
        ohlcv,
        cfg,
        invalid=read.invalid,
        n_runs_raw=read.n_runs_raw,
    )


def _by_entry(result, entry: str):
    return [t for t in result.trials if t.entry == entry and t.legacy]


def _flip(series: pd.Series, positions) -> pd.Series:
    out = series.copy()
    for pos in positions:
        out.iloc[pos] = 1000.0 if out.iloc[pos] <= 0.0 else -1000.0
    return out


def _case(z: int, b: int, n: int = 6000):
    """Stored, dead-band and zero series whose sign differences are z and b."""
    rng = np.random.default_rng(3)
    index = pd.DatetimeIndex(pd.bdate_range("2005-01-03", periods=n), tz="UTC")
    zero = pd.Series(rng.choice([-1000.0, 0.0, 1000.0], size=n), index=index)
    stored = _flip(zero, range(z))
    dead = _flip(stored, range(1000, 1000 + b))
    return stored, dead, zero


def _gold_inputs(tmp_path: Path):
    cfg = _config(tmp_path)
    ohlcv = _ohlcv()
    band = _band(cfg, ohlcv)
    zero = _executed(cfg, ohlcv, 0.0)
    dead = _executed(cfg, ohlcv, band)
    return SimpleNamespace(cfg=cfg, ohlcv=ohlcv, band=band, zero=zero, dead=dead)


def test_zero_threshold_is_not_legacy(tmp_path: Path) -> None:
    from src.validation.trials import TrialRegistry

    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": 0.0}, "run_zero")
    read = TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        tracking_uri=uri,
    ).read("gold", "ema_crossover")
    assert len(read.configs) == 1
    assert read.configs[0].legacy is False


def test_threshold_outside_catalog_range_is_valid(tmp_path: Path) -> None:
    from src.validation.trials import (
        ParamBound,
        StrategyBounds,
        TrialRegistry,
    )

    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": 20}, "run_big")
    catalog = {
        "ema_crossover": StrategyBounds(
            params={
                "fast_period": ParamBound(kind="int", minimum=2, maximum=200),
                "slow_period": ParamBound(kind="int", minimum=10, maximum=500),
                "signal_threshold": ParamBound(kind="float", minimum=0.0, maximum=1.0),
            }
        )
    }
    read = TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        catalog=catalog,
        tracking_uri=uri,
    ).read("gold", "ema_crossover")
    assert len(read.invalid) == 0
    assert len(read.configs) == 1
    assert read.configs[0].legacy is True


def test_non_numeric_threshold_is_invalid(tmp_path: Path) -> None:
    from src.validation.trials import ParamBound, StrategyBounds, TrialRegistry

    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": "abc"}, "run_abc")
    catalog = {
        "ema_crossover": StrategyBounds(
            params={
                "fast_period": ParamBound(kind="int", minimum=2, maximum=200),
                "slow_period": ParamBound(kind="int", minimum=10, maximum=500),
                "signal_threshold": ParamBound(kind="float", minimum=0.0, maximum=1.0),
            }
        )
    }
    read = TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        catalog=catalog,
        tracking_uri=uri,
    ).read("gold", "ema_crossover")
    assert [item.reason for item in read.invalid] == ["not_numeric:signal_threshold"]
    assert len(read.configs) == 0


def test_registry_records_run_names_of_legacy_configs(tmp_path: Path) -> None:
    from src.validation.trials import TrialRegistry

    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": 3}, "run_b")
    _run(client, exp, {**_PARAMS, "signal_threshold": 3}, "run_a")
    _run(client, exp, {"fast_period": 20, "slow_period": 100}, "run_plain")
    read = TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        tracking_uri=uri,
    ).read("gold", "ema_crossover")
    by_legacy = {item.legacy: item for item in read.configs}
    assert by_legacy[True].run_names == ("run_a", "run_b")
    assert by_legacy[True].shared_names == ()
    assert by_legacy[False].run_names == ()


def test_applied_run_is_replayed_as_a_dead_band(tmp_path: Path) -> None:
    from src.validation.trials import _position_hash, _sharpe, backtest_returns

    g = _gold_inputs(tmp_path)
    assert not (np.sign(g.dead) == np.sign(g.zero)).all()
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_applied")
    _write_positions(tmp_path, "run_applied", g.dead)

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].legacy_classes == {"APPLIED": 1}
    returns, positions = backtest_returns(
        "gold", "ema_crossover", {**_PARAMS, "signal_threshold": g.band}, g.ohlcv, g.cfg
    )
    assert entries[0].sharpe == pytest.approx(_sharpe(returns, 252.0)[0])
    assert entries[0].position_hash == _position_hash(positions)


def test_label_run_is_replayed_with_threshold_zero(tmp_path: Path) -> None:
    g = _gold_inputs(tmp_path)
    assert not (np.sign(g.dead) == np.sign(g.zero)).all()
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS}, "run_plain")
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_label")
    _write_positions(tmp_path, "run_label", g.zero)

    result = _evaluate(uri, g.cfg, g.ohlcv)
    zero_entries = _by_entry(result, "zero")
    assert len(zero_entries) == 1
    assert zero_entries[0].legacy_classes == {"LABEL": 1}
    assert zero_entries[0].key.endswith("|entry=zero")
    plain = [t for t in result.trials if not t.legacy]
    assert len(plain) == 1
    assert zero_entries[0].position_hash == plain[0].position_hash
    assert (
        zero_entries[0].duplicate_of == plain[0].key
        or plain[0].duplicate_of == zero_entries[0].key
    )
    assert result.n_trials_distinct == 2
    assert result.n_trials_unique == 1


def test_mixed_classes_make_two_entries(tmp_path: Path) -> None:
    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_one")
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_two")
    _write_positions(tmp_path, "run_one", g.dead)
    _write_positions(tmp_path, "run_two", g.zero)

    result = _evaluate(uri, g.cfg, g.ohlcv)
    legacy = [t for t in result.trials if t.legacy]
    assert sorted(t.entry for t in legacy) == ["dead_band", "zero"]
    assert all(t.n_runs == 1 for t in legacy)
    assert len({t.key for t in legacy}) == 2
    assert result.n_trials_legacy == 2


def test_missing_or_unreadable_artifact_is_unverified(tmp_path: Path) -> None:
    from src.validation.trials import _position_hash, backtest_returns

    cfg = _config(tmp_path)
    ohlcv = _ohlcv()
    band = _band(cfg, ohlcv)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": band}, "run_missing")
    _run(client, exp, {**_PARAMS, "signal_threshold": band}, "run_broken")
    folder = tmp_path / "runs" / "run_broken"
    folder.mkdir(parents=True)
    (folder / "positions.parquet").write_text("not a parquet file", encoding="utf-8")

    result = _evaluate(uri, cfg, ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].legacy_classes == {"UNVERIFIED": 2}
    assert entries[0].legacy_reasons == {"NO_ARTIFACT": 2}
    _, positions = backtest_returns(
        "gold", "ema_crossover", {**_PARAMS, "signal_threshold": band}, ohlcv, cfg
    )
    assert entries[0].position_hash == _position_hash(positions)


def test_threshold_that_changes_nothing_is_class_both(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    ohlcv = _ohlcv()
    zero = _executed(cfg, ohlcv, 0.0)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": 1e-12}, "run_tiny")
    _write_positions(tmp_path, "run_tiny", zero)

    result = _evaluate(uri, cfg, ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].legacy_classes == {"BOTH": 1}


def test_class_compares_signs_not_sizes(tmp_path: Path) -> None:
    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_scaled")
    _write_positions(tmp_path, "run_scaled", g.dead * 7.0)

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "dead_band")
    assert entries[0].legacy_classes == {"APPLIED": 1}


def test_validate_marks_the_tested_configuration_legacy_by_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.core.config import Config
    from src.data.loader import DataLoader
    from src.validation.walk_forward import WalkForwardValidator

    ohlcv = _ohlcv(520)
    monkeypatch.setattr(DataLoader, "load", lambda self, *a, **k: ohlcv.copy())
    validator = WalkForwardValidator(Config.load("config/"))
    zero = validator.validate(
        "gold",
        "ema_crossover",
        {**_PARAMS, "signal_threshold": 0.0},
        n_splits=2,
        embargo_bars=10,
        mode="fixed",
    )
    band = validator.validate(
        "gold",
        "ema_crossover",
        {**_PARAMS, "signal_threshold": 1.5},
        n_splits=2,
        embargo_bars=10,
        mode="fixed",
    )
    assert zero.n_trials_legacy == 0
    assert band.n_trials_legacy == 1


def test_trials_module_docstring_names_the_run_folders() -> None:
    import src.validation.trials as trials_mod

    doc = trials_mod.__doc__ or ""
    assert "run folders" in doc
    assert "writes nothing" in doc
    assert "reads only" not in doc


def test_gold_run_with_a_short_tail_is_label() -> None:
    from src.validation.trials import classify_stored_positions

    stored, dead, zero = _case(20, 420)
    found = classify_stored_positions(stored, dead, zero, asset="gold")
    assert found.label == "LABEL"
    assert found.reason == ""
    assert found.diffs_zero == 20
    assert found.diffs_dead_band == 420


def test_the_margin_is_for_gold_only() -> None:
    from src.validation.trials import classify_stored_positions

    stored, dead, zero = _case(20, 420)
    for asset in ("brent", "silver", ""):
        found = classify_stored_positions(stored, dead, zero, asset=asset)
        assert found.label == "NEITHER"
        assert found.diffs_zero == 20
        assert found.diffs_dead_band == 420
    stored, dead, zero = _case(0, 420)
    assert classify_stored_positions(stored, dead, zero, asset="brent").label == "LABEL"
    stored, dead, zero = _case(420, 0)
    assert (
        classify_stored_positions(stored, dead, zero, asset="brent").label == "APPLIED"
    )


def test_gold_run_near_neither_replay_is_neither() -> None:
    from src.validation.trials import classify_stored_positions

    stored, dead, zero = _case(2443, 2453)
    found = classify_stored_positions(stored, dead, zero, asset="gold")
    assert found.label == "NEITHER"
    assert found.reason == ""
    assert found.diffs_zero == 2443
    assert found.diffs_dead_band == 2453


def test_gold_margin_boundaries() -> None:
    from src.validation.trials import classify_stored_positions

    expected = [
        (20, 100, "LABEL"),
        (20, 99, "NEITHER"),
        (100, 20, "APPLIED"),
        (99, 20, "NEITHER"),
        (1, 5, "LABEL"),
        (5, 1, "APPLIED"),
        (1, 4, "NEITHER"),
    ]
    for z, b, label in expected:
        stored, dead, zero = _case(z, b)
        found = classify_stored_positions(stored, dead, zero, asset="gold")
        assert (z, b, found.label) == (z, b, label)


def test_both_needs_no_margin() -> None:
    from src.validation.trials import classify_stored_positions

    stored, dead, zero = _case(0, 0)
    for asset in ("gold", "brent"):
        found = classify_stored_positions(stored, dead, zero, asset=asset)
        assert found.label == "BOTH"
        assert (found.diffs_zero, found.diffs_dead_band) == (0, 0)


def test_stored_dates_missing_from_the_replay_are_neither_or_shared() -> None:
    from src.validation.trials import classify_stored_positions

    stored, dead, zero = _case(0, 50)
    moved = stored.iloc[:50].copy()
    moved.index = moved.index + pd.Timedelta(days=1)
    found = classify_stored_positions(moved, dead, zero, asset="gold")
    assert found.label == "NEITHER"
    assert found.reason == "stored_dates_not_in_replay"
    assert found.diffs_zero is None
    shared = classify_stored_positions(moved, dead, zero, asset="gold", shared_id=True)
    assert (shared.label, shared.reason) == ("UNVERIFIED", "SHARED_ID")


def test_gold_runs_with_a_short_tail_keep_their_class(tmp_path: Path) -> None:
    g = _gold_inputs(tmp_path)
    assert int((np.sign(g.dead) != np.sign(g.zero)).sum()) >= 20
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_tail_zero")
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_tail_dead")
    _write_positions(tmp_path, "run_tail_zero", _flip(g.zero, range(600, 603)))
    _write_positions(tmp_path, "run_tail_dead", _flip(g.dead, range(600, 603)))

    result = _evaluate(uri, g.cfg, g.ohlcv)
    found = {t.entry: dict(t.legacy_classes) for t in result.trials if t.legacy}
    assert found == {"dead_band": {"APPLIED": 1}, "zero": {"LABEL": 1}}


def test_neither_on_a_unique_run_id_is_not_exempt(tmp_path: Path) -> None:
    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_unique")
    _write_positions(tmp_path, "run_unique", _flip(g.zero, range(100, 300)))

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].legacy_classes == {"NEITHER": 1}
    assert entries[0].legacy_reasons == {}


def test_neither_on_a_shared_run_id_is_unverified(tmp_path: Path) -> None:
    from src.validation.trials import _position_hash, backtest_returns

    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_shared")
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_shared")
    _write_positions(tmp_path, "run_shared", _flip(g.zero, range(100, 300)))

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].n_runs == 2
    assert entries[0].legacy_classes == {"UNVERIFIED": 2}
    assert entries[0].legacy_reasons == {"SHARED_ID": 2}
    assert result.n_trials_legacy == 1
    _, positions = backtest_returns(
        "gold", "ema_crossover", {**_PARAMS, "signal_threshold": g.band}, g.ohlcv, g.cfg
    )
    assert entries[0].position_hash == _position_hash(positions)


def test_a_run_id_shared_with_a_run_without_a_threshold_is_shared(
    tmp_path: Path,
) -> None:
    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_twin")
    _run(client, exp, {**_PARAMS}, "run_twin")
    _write_positions(tmp_path, "run_twin", _flip(g.zero, range(100, 300)))

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].legacy_classes == {"UNVERIFIED": 1}
    assert entries[0].legacy_reasons == {"SHARED_ID": 1}


def test_a_failed_run_with_the_same_id_does_not_share_it(tmp_path: Path) -> None:
    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_failed_twin")
    _run(client, exp, {**_PARAMS}, "run_failed_twin", status="FAILED")
    _write_positions(tmp_path, "run_failed_twin", _flip(g.zero, range(100, 300)))

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "dead_band")
    assert len(entries) == 1
    assert entries[0].legacy_classes == {"NEITHER": 1}


def test_a_shared_run_id_keeps_a_label_class_and_counts_each_run(
    tmp_path: Path,
) -> None:
    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_two_labels")
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_two_labels")
    _write_positions(tmp_path, "run_two_labels", g.zero)

    result = _evaluate(uri, g.cfg, g.ohlcv)
    entries = _by_entry(result, "zero")
    assert len(entries) == 1
    assert entries[0].n_runs == 2
    assert entries[0].legacy_classes == {"LABEL": 2}
    assert entries[0].legacy_reasons == {}


def test_the_registry_classifies_through_the_public_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.validation.trials as trials_mod

    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_spy")
    _write_positions(tmp_path, "run_spy", g.zero)
    calls = []

    def fake(stored, dead_band, flat, asset="", shared_id=False):
        calls.append((asset, shared_id))
        return trials_mod.StoredComparison("APPLIED", "", 0, 9)

    monkeypatch.setattr(trials_mod, "classify_stored_positions", fake)
    result = _evaluate(uri, g.cfg, g.ohlcv)
    assert calls == [("gold", False)]
    assert _by_entry(result, "dead_band")[0].legacy_classes == {"APPLIED": 1}


def test_manifest_records_the_class_and_the_reason_of_each_legacy_trial(
    tmp_path: Path,
) -> None:
    from src.validation.trials import build_trial_manifest

    g = _gold_inputs(tmp_path)
    uri, client, exp = _store(tmp_path)
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_listed")
    _run(client, exp, {**_PARAMS, "signal_threshold": g.band}, "run_listed")
    _write_positions(tmp_path, "run_listed", _flip(g.zero, range(100, 300)))
    result = _evaluate(uri, g.cfg, g.ohlcv)
    manifest = build_trial_manifest(
        result,
        window={"start": "a", "end": "b", "n_bars": len(g.ohlcv)},
        costs={},
        sizer="default",
        code_sha="abc",
        dirty=False,
        annual_factor=252.0,
        catalog_checked=False,
        dsr_method="null_approx",
        sr_benchmark=0.0,
    )
    legacy = [item for item in manifest["trials"] if item["legacy"]]
    assert len(legacy) == 1
    assert legacy[0]["entry"] == "dead_band"
    assert legacy[0]["legacy_classes"] == {"UNVERIFIED": 2}
    assert legacy[0]["legacy_reasons"] == {"SHARED_ID": 2}
    plain = [item for item in manifest["trials"] if not item["legacy"]]
    assert all(item["legacy_reasons"] == {} for item in plain)
