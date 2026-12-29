"""The sizing method of a launch request is the one that the run uses.

Runs on synthetic prices in a temporary folder.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.core.config import Config
from tests.synthetic_store import bars, random_walk, temporary_config, write_prices


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """One synthetic asset and an empty run store, seen by every Config.load()."""
    config = temporary_config(tmp_path, monkeypatch)
    index = pd.bdate_range("2019-01-02", periods=900, tz="UTC")
    write_prices(config, "gold", bars(random_walk(900, seed=7), index))
    return config


def _launch(client: TestClient, config: Config, **sizing: Any) -> tuple[Any, dict]:
    """Launch gold EMA 5/20 and return its equity curve and its sizing record."""
    response = client.post(
        "/api/backtests",
        json={
            "asset": "gold",
            "strategy": "ema_crossover",
            "params": {"fast_period": 5, "slow_period": 20},
            **sizing,
        },
    )
    assert response.status_code == 202, response.text
    status = client.get(f"/api/backtests/{response.json()['run_id']}/status").json()
    assert status["status"] == "complete", status
    folder = Path(config.paths["runs"]) / status["run_id"]
    record = json.loads((folder / "params.json").read_text(encoding="utf-8"))
    return pd.read_parquet(folder / "equity_curve.parquet"), record["sizing"]


@pytest.mark.parametrize("missing", [{}, {"target_annual_vol": None}])
def test_volatility_scaling_without_a_target_uses_the_default_target(
    client: TestClient, config: Config, missing: dict[str, None]
) -> None:
    """The same launch with fixed notional, with volatility scaling and no target,
    and with a target of 0.01.

    Failing input: a launch without a target that is sized at the fixed notional
    and says nothing, so that its equity equals the first one.
    """
    fixed, fixed_record = _launch(client, config, sizing_method="fixed_notional")
    default, default_record = _launch(
        client, config, sizing_method="volatility_scaled", **missing
    )
    given, given_record = _launch(
        client, config, sizing_method="volatility_scaled", target_annual_vol=0.01
    )

    pd.testing.assert_frame_equal(default, given, check_exact=True)
    assert default_record == given_record
    assert default_record["sizer"] == "volatility_scaled"
    assert default_record["target_annual_vol"] == 0.01
    assert fixed_record["sizer"] == "fixed_notional"
    assert not fixed.equals(default)
