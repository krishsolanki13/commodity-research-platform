"""Behaviour tests for how the trial registry judges stored parameter values.

A stored run is a trial of its strategy when the catalog knows every parameter
name it carries and every value has the declared type. The catalog's minimum and
maximum are a rule for new requests: they are not applied to values that were
stored by runs that already happened. Each test builds its own store under
tmp_path and never touches a live tracking store.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"


def _bounds():
    from src.validation.trials import ParamBound, StrategyBounds

    return StrategyBounds(
        params={
            "fast_period": ParamBound(kind="int", minimum=2, maximum=200),
            "slow_period": ParamBound(kind="int", minimum=10, maximum=500),
            "signal_threshold": ParamBound(kind="float", minimum=0.0, maximum=1.0),
        }
    )


def _client(uri: str):
    from mlflow.tracking import MlflowClient

    return MlflowClient(tracking_uri=uri)


def _read(tmp_path: Path, stored: list[dict]):
    """Store one finished run per mapping and return the registry read."""
    from src.validation.trials import TrialRegistry

    uri = (tmp_path / "mlruns").as_uri()
    client = _client(uri)
    experiment = client.create_experiment(f"{_PREFIX}_gold")
    for number, params in enumerate(stored):
        run_id = client.create_run(experiment, run_name=f"stored_{number}").info.run_id
        client.log_param(run_id, "strategy_name", "ema_crossover")
        for key, value in params.items():
            client.log_param(run_id, f"param_{key}", value)
        client.set_terminated(run_id, status="FINISHED")
    config = SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri)
    registry = TrialRegistry(
        config, catalog={"ema_crossover": _bounds()}, tracking_uri=uri
    )
    return registry.read("gold", "ema_crossover")


def test_value_above_the_catalog_maximum_is_a_valid_configuration(
    tmp_path: Path,
) -> None:
    read = _read(tmp_path, [{"fast_period": 10, "slow_period": 2200}])

    assert read.invalid == []
    assert [item.params for item in read.configs] == [
        {"fast_period": 10, "slow_period": 2200}
    ]
    assert read.n_runs_raw == 1


def test_value_below_the_catalog_minimum_is_a_valid_configuration(
    tmp_path: Path,
) -> None:
    read = _read(tmp_path, [{"fast_period": 1, "slow_period": 50}])

    assert read.invalid == []
    assert len(read.configs) == 1


def test_out_of_range_sets_count_beside_in_range_sets(tmp_path: Path) -> None:
    stored = [
        {"fast_period": 10, "slow_period": 50},
        {"fast_period": 10, "slow_period": 2200},
        {"fast_period": 1, "slow_period": 50},
        {"fast_period": 10, "slow_period": 2200},
    ]

    read = _read(tmp_path, stored)

    assert read.invalid == []
    assert len(read.configs) == 3
    assert sorted(item.n_runs for item in read.configs) == [1, 1, 2]
    assert read.n_runs_raw == 4


def test_out_of_range_threshold_is_a_valid_legacy_configuration(
    tmp_path: Path,
) -> None:
    read = _read(
        tmp_path, [{"fast_period": 10, "slow_period": 50, "signal_threshold": 25}]
    )

    assert read.invalid == []
    assert [item.legacy for item in read.configs] == [True]


def test_non_numeric_value_is_invalid(tmp_path: Path) -> None:
    read = _read(tmp_path, [{"fast_period": 10, "slow_period": "abc"}])

    assert read.configs == []
    assert [item.reason for item in read.invalid] == ["not_numeric:slow_period"]


def test_unknown_parameter_name_is_invalid(tmp_path: Path) -> None:
    read = _read(tmp_path, [{"fast_period": 10, "slow_period": 50, "mystery": 5}])

    assert read.configs == []
    assert [item.reason for item in read.invalid] == ["unknown_parameter:mystery"]


def test_an_out_of_range_value_does_not_hide_an_unknown_name(tmp_path: Path) -> None:
    read = _read(tmp_path, [{"fast_period": 1, "slow_period": 50, "mystery": 5}])

    assert read.configs == []
    assert [item.reason for item in read.invalid] == ["unknown_parameter:mystery"]


def test_validate_config_does_not_apply_the_ranges() -> None:
    from src.validation.trials import _validate_config

    params = {"fast_period": 1, "slow_period": 2200, "signal_threshold": 25}

    assert _validate_config(params, _bounds()) is None


def test_validate_config_rejects_a_boolean_as_not_numeric() -> None:
    from src.validation.trials import _validate_config

    reason = _validate_config({"fast_period": True, "slow_period": 50}, _bounds())

    assert reason == "not_numeric:fast_period"
