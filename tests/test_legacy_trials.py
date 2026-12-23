"""Stored configurations that carry signal_threshold stay valid trials.

The catalog no longer declares the name. Each test builds its own store under
tmp_path and never touches a live tracking store.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"


def _read(tmp_path: Path, strategy: str, stored: dict):
    """Store one finished run and read it with the catalog of the platform."""
    from mlflow.tracking import MlflowClient

    from api.routers.validation import _trial_catalog
    from src.validation.trials import TrialRegistry

    uri = (tmp_path / "mlruns").as_uri()
    client = MlflowClient(tracking_uri=uri)
    experiment = client.create_experiment(f"{_PREFIX}_gold")
    run_id = client.create_run(experiment, run_name="stored").info.run_id
    client.log_param(run_id, "strategy_name", strategy)
    for key, value in stored.items():
        client.log_param(run_id, f"param_{key}", value)
    client.set_terminated(run_id, status="FINISHED")
    config = SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri)
    catalog = _trial_catalog()
    assert "signal_threshold" not in catalog[strategy].params
    registry = TrialRegistry(config, catalog=catalog, tracking_uri=uri)
    return registry.read("gold", strategy)


@pytest.mark.parametrize(
    ("strategy", "stored"),
    [
        (
            "momentum",
            {"lookback_period": 20, "z_score_window": 63, "signal_threshold": 0.5},
        ),
        (
            "ema_crossover",
            {"fast_period": 10, "slow_period": 50, "signal_threshold": 20},
        ),
    ],
    ids=["momentum", "ema_crossover"],
)
def test_stored_threshold_is_a_valid_legacy_trial(
    tmp_path: Path, strategy: str, stored: dict
) -> None:
    read = _read(tmp_path, strategy, stored)

    assert read.invalid == []
    assert [item.params for item in read.configs] == [stored]
    assert [item.legacy for item in read.configs] == [True]


def test_stored_threshold_that_is_not_a_number_is_invalid(tmp_path: Path) -> None:
    stored = {"fast_period": 10, "slow_period": 50, "signal_threshold": "abc"}

    read = _read(tmp_path, "ema_crossover", stored)

    assert [item.reason for item in read.invalid] == ["not_numeric:signal_threshold"]
