"""The server computes the signal evaluation that is stored with a launched run.

Every test runs on synthetic prices in a temporary folder.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.core.config import Config

_WINDOW = {"from_date": "2020-01-01", "to_date": "2020-12-31"}


def _prices(n: int = 900, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = np.maximum(100.0 + rng.normal(0.02, 0.8, size=n).cumsum(), 5.0)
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
def runs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two synthetic assets and an empty run store, seen by every Config.load()."""
    config = Config.load("config/")
    config.paths = {
        **config.paths,
        "raw_data": str(tmp_path / "raw"),
        "processed_data": str(tmp_path / "processed"),
        "runs": str(tmp_path / "runs"),
    }
    uri = (tmp_path / "mlruns").as_uri()
    config._config.setdefault("mlflow", {})["tracking_uri"] = uri
    # Logging a run sets this variable; the patch puts the old value back.
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(config))
    folder = tmp_path / "processed" / "continuous"
    folder.mkdir(parents=True)
    _prices().to_parquet(folder / "gold.parquet")
    _prices(seed=11).to_parquet(folder / "silver.parquet")
    return tmp_path / "runs"


def _launch(client: TestClient, **changes: Any) -> dict[str, Any]:
    """Launch a backtest; the test client runs the job before it returns."""
    body = {
        "asset": "gold",
        "strategy": "ema_crossover",
        "params": {"fast_period": 5, "slow_period": 200},
        **changes,
    }
    response = client.post("/api/backtests", json=body)
    assert response.status_code == 202, response.text
    status = client.get(f"/api/backtests/{response.json()['run_id']}/status")
    return status.json()


def _params(runs_dir: Path, run_id: str) -> dict[str, Any]:
    text = (runs_dir / run_id / "params.json").read_text(encoding="utf-8")
    return json.loads(text)


def _evaluate(client: TestClient, params: dict[str, Any], **window: Any) -> dict:
    response = client.post(
        "/api/signals/evaluate",
        json={
            "asset": "gold",
            "strategy": "ema_crossover",
            "params": params,
            **window,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["evaluation"]


def test_numbers_typed_by_the_client_are_refused(client: TestClient) -> None:
    """Failing input: a launch that carries signal_evaluation with an IC of 0.99."""
    typed = {
        "ic": 0.99,
        "icir": 9.0,
        "turnover": 0.01,
        "decay": [{"horizon": 1, "ic": 0.99}],
        "evaluation_window": 252,
        "computed_at": "2026-01-01T00:00:00.000Z",
        "ic_band": "strong",
    }
    response = client.post(
        "/api/backtests",
        json={
            "asset": "gold",
            "strategy": "ema_crossover",
            "params": {"fast_period": 50, "slow_period": 200},
            "signal_evaluation": typed,
        },
    )
    assert response.status_code == 422
    assert "evaluation_window" in response.text


def test_the_stored_numbers_equal_a_direct_evaluation(
    client: TestClient, runs_dir: Path
) -> None:
    """Failing input: 5/200 launched after an evaluation of 20/50.

    The stored numbers must be those of 5/200 on the window, although the
    backtest itself runs on another period.
    """
    other = _evaluate(client, {"fast_period": 20, "slow_period": 50}, **_WINDOW)
    done = _launch(client, evaluation_window=_WINDOW, from_date="2019-06-03")
    assert done["status"] == "complete", done
    stored = _params(runs_dir, done["run_id"])
    evaluation = stored["signal_evaluation"]

    direct = _evaluate(client, {"fast_period": 5, "slow_period": 200}, **_WINDOW)
    assert evaluation["ic"] is not None
    for name in ("ic", "rank_ic", "icir", "turnover", "decay", "ic_band"):
        assert evaluation[name] == direct[name]
    assert evaluation["ic"] != other["ic"]
    assert evaluation["window"] == {
        **_WINDOW,
        "first_bar": "2020-01-01",
        "last_bar": "2020-12-31",
    }
    assert stored["ic_gate_override"] is False
    assert stored["data_start"] == "2019-06-03"

    detail = client.get(f"/api/runs/{done['run_id']}").json()
    assert detail["signal_evaluation"]["window"] == evaluation["window"]


def test_an_open_end_reports_the_bars_it_found(
    client: TestClient, runs_dir: Path
) -> None:
    window = {"from_date": "2021-01-01", "to_date": None}
    done = _launch(client, evaluation_window=window)
    evaluation = _params(runs_dir, done["run_id"])["signal_evaluation"]
    last = _prices().index[-1].date().isoformat()
    assert evaluation["window"] == {
        **window,
        "first_bar": "2021-01-01",
        "last_bar": last,
    }


def test_without_a_window_the_run_records_the_override(
    client: TestClient, runs_dir: Path
) -> None:
    for body in ({}, {"evaluation_window": None, "signal_evaluation": None}):
        done = _launch(client, **body)
        assert done["status"] == "complete", done
        stored = _params(runs_dir, done["run_id"])
        assert stored["signal_evaluation"] is None
        assert stored["ic_gate_override"] is True


def test_an_evaluation_that_fails_fails_the_job(
    client: TestClient, runs_dir: Path
) -> None:
    """Failing input: a window without bars. It must not become an override."""
    window = {"from_date": "2001-01-01", "to_date": "2001-12-31"}
    done = _launch(client, evaluation_window=window)
    assert done["status"] == "failed"
    assert "Insufficient valid observations" in done["error"]
    assert not runs_dir.exists() or not list(runs_dir.glob("*_gold"))


@pytest.mark.parametrize(
    "window",
    [
        {"from_date": "2020-13-01", "to_date": None},
        {"from_date": "last year", "to_date": "2020-12-31"},
        {"from_date": "2021-01-01", "to_date": "2020-01-01"},
        {"from_date": "2021-01-01"},
        {},
    ],
)
def test_a_bad_window_is_refused(client: TestClient, window: dict[str, Any]) -> None:
    response = client.post(
        "/api/backtests",
        json={
            "asset": "gold",
            "strategy": "ema_crossover",
            "params": {"fast_period": 50, "slow_period": 200},
            "evaluation_window": window,
        },
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "path, strategy",
    [
        ("/api/signals/evaluate", "ema_crossover"),
        ("/api/signals/generate", "ema_crossover"),
        ("/api/signals/evaluate-async", "carry"),
    ],
)
def test_the_signal_endpoints_check_parameters_like_a_launch(
    client: TestClient, path: str, strategy: str
) -> None:
    """Failing input: evaluate with the unknown name fast_perid."""
    body = {"asset": "gold", "strategy": strategy, "params": {"fast_perid": 5}}
    response = client.post(path, json=body)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "INVALID_PARAMETERS"
    assert "fast_perid" in error["field_errors"]


def test_a_portfolio_without_parameters_uses_the_configured_ones(
    runs_dir: Path,
) -> None:
    """Failing input: a momentum portfolio with an empty parameter map."""
    from src.backtesting.multi_asset import MultiAssetRunner

    config = Config.load()
    assets = ["gold", "silver"]
    empty = MultiAssetRunner(config).run(assets, "momentum", {})
    full = MultiAssetRunner(config).run(
        assets, "momentum", dict(config.strategies["momentum"])
    )
    assert empty.assets == assets and empty.skipped_assets == []
    assert empty.portfolio_equity_curve.equals(full.portfolio_equity_curve)
    # What is stored is what was given.
    metadata = empty.asset_results["gold"].metadata
    assert metadata.parameters == {}
    assert metadata.entry_rule["source"] == "default"


def test_a_missing_name_comes_from_the_configured_block(runs_dir: Path) -> None:
    """The filled value is the one in strategies.yaml, not one in the code."""
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.signal.parameters import complete_params, entry_rule_for

    config = Config.load()
    strategies = copy.deepcopy(config.strategies)
    strategies["momentum"].update(lookback_period=33, entry_threshold=0.9)
    config.strategies = strategies
    given = {"z_score_window": 40}

    indicators, _ = build_pipeline_components("momentum", given, config)
    assert indicators[0].column_name == "momentum_33"
    assert given == {"z_score_window": 40}
    assert complete_params("momentum", given, strategies)["z_score_window"] == 40

    rule = entry_rule_for("momentum", given, strategies)
    assert (rule.entry_long, rule.source) == (0.9, "default")
    rule = entry_rule_for("momentum", {"exit_threshold": 0.2}, strategies)
    assert (rule.entry_long, rule.exit, rule.source) == (0.9, 0.2, "parameters")
