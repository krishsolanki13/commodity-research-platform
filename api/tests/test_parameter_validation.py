"""Request validation of strategy parameters.

The background tasks are replaced by stubs, so an accepted request starts no
run and reads no data.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

MESSAGE = (
    "signal_threshold is not accepted; set the entry and exit parameters of the "
    "strategy (for momentum: entry_threshold, exit_threshold)"
)


@pytest.fixture(autouse=True)
def _no_background_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    for target in (
        "api.routers.backtests._run_backtest_task",
        "api.routers.portfolio._run_portfolio_task",
        "api.routers.sweeps._run_sweep_task",
        "api.routers.validation._run_validation_task",
    ):
        monkeypatch.setattr(target, lambda *args, **kwargs: None)


def _backtest(client: TestClient, strategy: str, params: dict, **extra: Any):
    body = {"asset": "gold", "strategy": strategy, "params": params, **extra}
    return client.post("/api/backtests", json=body)


@pytest.mark.parametrize(
    ("strategy", "params", "name"),
    [
        ("ema_crossover", {"mystery": 1}, "mystery"),
        ("donchian_breakout", {"lookback_period": 20}, "lookback_period"),
        ("momentum", {"threshold": 0.5}, "threshold"),
        ("momentum", {"entry_threshold": -1}, "entry_threshold"),
        ("rsi_reversion", {"exit_level": 60}, "exit_level"),
        (
            "momentum",
            {"entry_threshold": 0.5, "exit_threshold": 0.6},
            "exit_threshold",
        ),
        ("wti_brent_spread", {"exit_threshold": 1.5}, "exit_threshold"),
        (
            "rsi_reversion",
            {"oversold_threshold": 25, "exit_level": 28},
            "exit_level",
        ),
        ("ema_crossover", {"fast_period": "ten"}, "fast_period"),
        ("wti_brent_spread", {"gate": "always"}, "gate"),
        ("wti_brent_spread", {"gate_alpha": 0.0}, "gate_alpha"),
    ],
    ids=[
        "unknown_name",
        "name_of_another_strategy",
        "threshold_on_momentum",
        "below_minimum",
        "above_maximum",
        "momentum_exit_above_entry",
        "spread_exit_above_entry",
        "rsi_exit_beyond_an_entry",
        "not_a_number",
        "unknown_gate",
        "gate_alpha_zero",
    ],
)
def test_backtest_parameters_are_refused(
    client: TestClient, strategy: str, params: dict, name: str
) -> None:
    response = _backtest(client, strategy, params)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "INVALID_PARAMETERS"
    assert name in error["message"]


def test_valid_parameters_are_accepted(client: TestClient) -> None:
    params = {
        "oversold_threshold": 30,
        "overbought_threshold": 70,
        "exit_level": 30,
    }

    assert _backtest(client, "rsi_reversion", params).status_code == 202


def test_threshold_field_of_a_backtest_is_refused(client: TestClient) -> None:
    response = _backtest(client, "momentum", {}, signal_threshold=0.0)

    assert response.status_code == 422
    assert [item["msg"] for item in response.json()["detail"]] == [MESSAGE]


def test_threshold_field_of_a_portfolio_is_refused(client: TestClient) -> None:
    body = {"strategy": "momentum", "params": {}, "signal_threshold": 0.0}

    response = client.post("/api/portfolio/run", json=body)

    assert response.status_code == 422
    assert [item["msg"] for item in response.json()["detail"]] == [MESSAGE]


def test_threshold_inside_params_is_refused(client: TestClient) -> None:
    response = _backtest(client, "ema_crossover", {"signal_threshold": 0.0})

    assert response.status_code == 422
    assert response.json()["error"]["message"] == MESSAGE


def test_portfolio_parameters_are_refused(client: TestClient) -> None:
    body = {"strategy": "momentum", "params": {"mystery": 1}}

    response = client.post("/api/portfolio/run", json=body)

    assert response.status_code == 422


def test_sweep_grid_with_one_value_out_of_range_is_refused(
    client: TestClient,
) -> None:
    body = {
        "asset": "gold",
        "strategy_name": "momentum",
        "param_grid": {"entry_threshold": [0.5, 9.0]},
    }

    assert client.post("/api/sweeps", json=body).status_code == 422


def test_validation_parameters_are_refused(client: TestClient) -> None:
    body = {
        "asset": "gold",
        "strategy_name": "donchian_breakout",
        "parameters": {"lookback_period": 20},
    }

    assert client.post("/api/validation/run", json=body).status_code == 422


def test_preview_answers_422_when_the_levels_are_out_of_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pandas as pd

    from api.main import app
    from src.data.loader import DataLoader

    days = pd.bdate_range("2023-01-02", periods=200, tz="UTC")
    close = pd.Series(range(100, 300), index=days, dtype="float64")
    frame = pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1.0}
    )
    monkeypatch.setattr(DataLoader, "load", lambda *args, **kwargs: frame)

    response = TestClient(app).post(
        "/api/signals/generate",
        json={
            "asset": "gold",
            "strategy": "momentum",
            "params": {"entry_threshold": 0.5, "exit_threshold": 1.0},
        },
    )

    assert response.status_code == 422
    assert "exit" in response.text


def test_evaluate_answers_422_when_the_levels_are_out_of_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pandas as pd

    from api.main import app
    from src.data.loader import DataLoader

    days = pd.bdate_range("2023-01-02", periods=200, tz="UTC")
    close = pd.Series(range(100, 300), index=days, dtype="float64")
    frame = pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1.0}
    )
    monkeypatch.setattr(DataLoader, "load", lambda *args, **kwargs: frame)

    response = TestClient(app).post(
        "/api/signals/evaluate",
        json={
            "asset": "gold",
            "strategy": "momentum",
            "params": {"entry_threshold": 0.5, "exit_threshold": 1.0},
        },
    )

    assert response.status_code == 422
    assert "exit" in response.text
