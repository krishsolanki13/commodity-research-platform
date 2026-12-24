"""API tests for the two validation modes, their grids and older reports.

Data access is patched to a seeded synthetic frame. Reports go to a temporary
folder and runs to the test session's temporary tracking store.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.parameter_validation import validate_strategy_params
from api.routers.signals import STRATEGY_CATALOG
from src.core.config import Config
from src.validation.wfo import MAX_GRID_POINTS, build_grid

client = TestClient(app)

_PARAMS = {"fast_period": 10, "slow_period": 50}
_GRID = [_PARAMS, {"fast_period": 20, "slow_period": 100}]
_PAYLOAD = {
    "asset": "silver",
    "strategy_name": "ema_crossover",
    "parameters": _PARAMS,
    "n_splits": 2,
    "embargo_bars": 5,
}


def _ohlcv(n: int = 1500) -> pd.DataFrame:
    rng = np.random.default_rng(53)
    close = 100.0 * np.exp(np.cumsum(0.01 * rng.standard_normal(n)))
    opens = np.concatenate([[close[0]], close[:-1]])
    frame = pd.DataFrame(
        {
            "open": opens,
            "high": np.maximum(opens, close) * 1.002,
            "low": np.minimum(opens, close) * 0.998,
            "close": close,
            "volume": np.full(n, 25000.0),
            "open_interest": np.full(n, np.nan),
        },
        index=pd.bdate_range("2012-01-02", periods=n, tz="UTC"),
    )
    frame.attrs["source"] = "synthetic"
    frame.attrs["continuous"] = True
    return frame


@pytest.fixture
def validation_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import api.routers.validation as router
    from src.data.loader import DataLoader

    frame = _ohlcv()
    monkeypatch.setattr(DataLoader, "load", lambda self, *a, **k: frame.copy())
    monkeypatch.setattr(router, "_VALIDATION_DIR", tmp_path)
    return tmp_path


def _launch(payload: dict) -> tuple[str, dict, dict]:
    launched = client.post("/api/validation/run", json=payload)
    assert launched.status_code == 202, launched.text
    run_id = launched.json()["validation_run_id"]
    status = client.get(f"/api/validation/{run_id}/status").json()
    assert status["status"] == "complete", status
    report = client.get(f"/api/validation/{run_id}/report")
    assert report.status_code == 200, report.text
    return run_id, status, report.json()


def test_optimise_report_carries_the_out_of_sample_track(
    validation_dir: Path,
) -> None:
    """End to end with a two-point grid. Fails on any missing or wrong field.

    Every fold's choice is recomputed from trial_set.json alone.
    """
    run_id, status, report = _launch({**_PAYLOAD, "grid": _GRID})

    assert (status["completed"], status["total"]) == (4, 4)
    assert report["validation_run_id"] == run_id
    assert report["mode"] == "optimise"
    assert report["status"] == "ok"
    assert report["returns_basis"] == "out_of_sample"
    assert report["grid"] == _GRID
    assert report["n_wfo_configs"] == report["n_trials"] >= 1
    assert report["n_trials_raw"] is None and report["insample_return"] is None
    assert report["n_folds_requested"] == report["n_folds_valid"] == 2
    assert sum(e["n_folds"] for e in report["parameter_stability"]) == 2
    assert [e["parameters"] for e in report["parameter_stability"]] == _GRID
    assert "overfitting_ratio" not in report
    for name in (
        "median_oos_is_sharpe_ratio",
        "outsample_sharpe",
        "outsample_sortino",
        "outsample_max_drawdown",
        "outsample_return",
        "sharpe_se",
        "psr",
        "dsr",
    ):
        assert name in report
    assert report["outsample_sharpe"] is not None

    days = sum(fold["split"]["n_test_bars"] for fold in report["folds"])
    series = report["oos_series"]
    assert sorted(series["columns"]) == ["equity", "return"]
    assert len(series["index"]) == len(series["columns"]["return"]) == days
    first = datetime.datetime.fromtimestamp(series["index"][0] / 1000, datetime.UTC)
    assert str(first.date()) == report["folds"][0]["split"]["test_start"]
    for fold in report["folds"]:
        assert fold["chosen_parameters"] in _GRID
        assert fold["valid"] is True and fold["invalid_reason"] is None
        assert "oos_is_sharpe_ratio" in fold

    path = validation_dir / run_id / "trial_set.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    stored = manifest.pop("manifest_sha256")
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(payload.encode("utf-8")).hexdigest() == stored
    assert report["trial_set_sha256"] == stored
    assert manifest["schema"] == "wfo/1"
    assert manifest["grid_sha256"] == report["grid_sha256"]
    assert manifest["n_wfo_configs"] == report["n_wfo_configs"]
    assert {"costs", "sizer", "window", "code_sha", "dirty"} <= set(manifest)
    distance = {p["key"]: p["default_distance"] for p in manifest["points"]}
    for fold in manifest["folds"]:
        eligible = [p for p in fold["points"] if p["eligible"]]
        assert all(p["position_days"] >= 60 for p in eligible)
        best = min(
            eligible,
            key=lambda p: (-p["train_sharpe"], distance[p["key"]], p["key"]),
        )
        assert fold["chosen"] == best["key"]


def test_fixed_mode_report_is_labelled_in_sample(validation_dir: Path) -> None:
    """Fails if a fixed-parameter report is presented as out-of-sample."""
    run_id, status, report = _launch({**_PAYLOAD, "mode": "fixed"})

    assert (status["completed"], status["total"]) == (None, None)
    assert report["validation_run_id"] == run_id
    assert (report["mode"], report["returns_basis"]) == ("fixed", "in_sample")
    assert report["status"] == "ok"
    assert report["grid"] is None and report["oos_series"] is None
    assert report["parameter_stability"] == []
    assert report["n_wfo_configs"] is None
    assert report["n_folds_requested"] == 2
    assert report["n_trials_distinct"] >= 1
    assert all(fold["chosen_parameters"] is None for fold in report["folds"])
    manifest = json.loads(
        (validation_dir / run_id / "trial_set.json").read_text(encoding="utf-8")
    )
    assert manifest["schema"] == "trial_set/1"


def test_report_stored_before_modes_is_served_as_fixed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old file holds a mean ratio. Fails if it is shown as the median."""
    import api.routers.validation as router

    run_id = "20240101_120000_validation_gold_ema_crossover_older"
    fold = {
        "fold_idx": 0,
        "train_start": "2010-01-04",
        "train_end": "2010-12-31",
        "test_start": "2011-01-18",
        "test_end": "2011-12-30",
        "n_train_bars": 252,
        "n_test_bars": 240,
        "embargo_bars": 10,
        "train_sharpe": 0.5,
        "test_sharpe": 0.2,
        "overfitting_ratio": 0.4,
    }
    old = {
        "validation_run_id": run_id,
        "asset": "gold",
        "strategy_name": "ema_crossover",
        "folds": [fold],
        "overfitting_ratio": 3.8,
        "dsr": 0.8,
    }
    (tmp_path / run_id).mkdir()
    (tmp_path / run_id / "validation_report.json").write_text(
        json.dumps(old), encoding="utf-8"
    )
    monkeypatch.setattr(router, "_VALIDATION_DIR", tmp_path)

    response = client.get(f"/api/validation/{run_id}/report")

    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["mode"], data["returns_basis"]) == ("fixed", "in_sample")
    assert data["median_oos_is_sharpe_ratio"] is None
    assert "overfitting_ratio" not in data
    for name in ("status", "grid", "grid_sha256", "oos_series", "n_folds_valid"):
        assert data[name] is None
    assert data["parameter_stability"] == []
    assert data["folds"][0]["valid"] is None
    assert data["folds"][0]["oos_is_sharpe_ratio"] is None
    assert data["dsr"] == pytest.approx(0.8)


@pytest.mark.parametrize(
    "change",
    [
        {"embargo_bars": -100},
        {"embargo_bars": 64},
        {"n_splits": 1},
        {"n_splits": 21},
    ],
)
def test_out_of_range_split_settings_are_refused(
    change: dict, validation_dir: Path
) -> None:
    """A negative embargo was accepted and tested on training bars."""
    response = client.post("/api/validation/run", json={**_PAYLOAD, **change})

    assert response.status_code == 422, response.text
    assert list(validation_dir.iterdir()) == []


@pytest.mark.parametrize(
    "change",
    [
        {"grid": [{"fast_period": fast} for fast in range(10, 38)]},
        {"grid": [{"fast": 10}]},
        {
            "strategy_name": "momentum",
            "parameters": {"exit_threshold": 0.3},
        },
        {"mode": "fixed", "grid": _GRID},
        {"grid": []},
    ],
    ids=["28_points", "unknown_name", "exit_above_entry", "fixed", "empty"],
)
def test_bad_grids_are_refused(change: dict, validation_dir: Path) -> None:
    """Each request must be refused before a job starts."""
    response = client.post("/api/validation/run", json={**_PAYLOAD, **change})

    assert response.status_code == 422, response.text
    assert list(validation_dir.iterdir()) == []


@pytest.mark.parametrize("strategy", [meta.name for meta in STRATEGY_CATALOG])
def test_every_configured_grid_point_is_a_valid_request(strategy: str) -> None:
    """Fails on a misspelt name or a value outside the catalog's range."""
    strategies = Config.load("config/").strategies

    for base in ({}, dict(strategies[strategy])):
        points = build_grid(strategy, base, strategies)
        assert 2 <= len(points) <= MAX_GRID_POINTS
        for point in points:
            validate_strategy_params(strategy, point.params)


def test_grids_are_not_strategy_defaults() -> None:
    """A grid inside a strategy's block would be sent back as a parameter."""
    for meta in STRATEGY_CATALOG:
        assert "wfo_grid" not in meta.default_params
        assert set(meta.default_params) <= {spec.name for spec in meta.params_schema}
