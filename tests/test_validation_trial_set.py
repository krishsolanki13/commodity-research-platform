"""Behaviour tests for trial-set wiring inside walk-forward validation.

Confirm that validation reports one trial when no registry is supplied, that an
injected registry drives the distinct / unique / effective counts and the
dispersion benchmark, that the validation surface carries no stale standard-error
wording, and that position construction is delegated rather than re-implemented.
Data access is patched to a synthetic frame so no data folder or tracking store
is read.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"


def _synthetic_ohlcv(n: int = 520, seed: int = 11) -> pd.DataFrame:
    """Deterministic NormalizedOHLCV frame long enough for walk-forward splits."""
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

    monkeypatch.setattr(
        DataLoader, "load", lambda self, *a, **k: ohlcv.copy(), raising=True
    )


def test_validate_without_registry_reports_one_trial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a registry, validation reports exactly one trial and DSR equals PSR."""
    from src.core.config import Config
    from src.validation.walk_forward import WalkForwardValidator

    _patch_loader(monkeypatch, _synthetic_ohlcv())

    validator = WalkForwardValidator(Config.load("config/"))
    report = validator.validate(
        asset="gold",
        strategy_name="ema_crossover",
        parameters={"fast_period": 10, "slow_period": 50},
        n_splits=2,
        embargo_bars=10,
        mode="fixed",
    )

    assert report.n_trials == 1
    assert report.n_trials_unique == 1
    assert report.n_trials_raw == 1
    assert report.dsr_method == "null_approx"
    assert report.sharpe_se_method == "mertens_2002"
    assert report.dsr == pytest.approx(report.psr)


def test_validate_with_registry_fills_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An injected registry drives trial counts and the dispersion benchmark."""
    from mlflow.tracking import MlflowClient

    from src.core.config import Config
    from src.validation.inference import expected_max_z
    from src.validation.trials import TrialRegistry
    from src.validation.walk_forward import WalkForwardValidator

    uri = (tmp_path / "mlruns").as_uri()
    client = MlflowClient(tracking_uri=uri)
    exp = client.create_experiment(f"{_PREFIX}_gold")

    def _run(params: dict) -> None:
        run_id = client.create_run(exp).info.run_id
        client.log_param(run_id, "strategy_name", "ema_crossover")
        for key, value in params.items():
            client.log_param(run_id, f"param_{key}", value)
        client.set_tag(run_id, "kind", "backtest")
        client.set_terminated(run_id, status="FINISHED")

    _run({"fast_period": 10, "slow_period": 50})
    _run({"fast_period": 10, "slow_period": 50, "signal_threshold": 0.0})
    _run({"fast_period": 20, "slow_period": 100})

    _patch_loader(monkeypatch, _synthetic_ohlcv())

    registry = TrialRegistry(
        SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri),
        tracking_uri=uri,
    )
    validator = WalkForwardValidator(Config.load("config/"), trial_registry=registry)
    report = validator.validate(
        asset="gold",
        strategy_name="ema_crossover",
        parameters={"fast_period": 10, "slow_period": 50},
        n_splits=2,
        embargo_bars=10,
        mode="fixed",
    )

    assert report.n_trials_distinct == 3
    assert report.n_trials_unique == 2
    assert report.n_trials == report.n_trials_unique
    counts = report.trial_set_manifest["counts"]
    assert counts["unique"] == report.n_trials_unique
    assert counts["distinct"] == report.n_trials_distinct
    assert report.sr_benchmark == pytest.approx(
        report.trial_sharpe_std * expected_max_z(report.n_trials)
    )


def test_no_newey_west_text_in_validation_code() -> None:
    """The validation surface carries no stale standard-error wording."""
    targets = [
        *sorted(Path("src/validation").glob("*.py")),
        Path("src/core/types.py"),
        Path("api/models.py"),
        Path("api/routers/validation.py"),
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "newey" not in text.lower(), f"{path} contains stale wording"


def test_walk_forward_builds_no_positions_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Walk-forward delegates position construction and calls it once per tested config."""
    source = Path("src/validation/walk_forward.py").read_text(encoding="utf-8")
    assert "PositionSignalConstructor" not in source

    import src.validation.trials as trials_mod
    from src.core.config import Config
    from src.validation.walk_forward import WalkForwardValidator

    _patch_loader(monkeypatch, _synthetic_ohlcv())

    original = trials_mod._positions_for
    counter = {"n": 0}

    def wrapped(*args, **kwargs):
        counter["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(trials_mod, "_positions_for", wrapped)

    validator = WalkForwardValidator(Config.load("config/"))
    validator.validate(
        asset="gold",
        strategy_name="ema_crossover",
        parameters={"fast_period": 10, "slow_period": 50},
        n_splits=2,
        embargo_bars=10,
        mode="fixed",
    )

    assert counter["n"] == 1
