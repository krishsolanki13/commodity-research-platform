"""The /risk endpoint with stored files and with a report from RiskEngine."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.routers.portfolio as portfolio_router
from src.core.types import RiskReport, VarBacktest, VarBacktestLevel
from src.performance.portfolio import save_risk_report


def _report() -> RiskReport:
    block = VarBacktestLevel(
        n=300,
        exceptions=4,
        expected=3.0,
        kupiec_lr=0.31,
        kupiec_p=0.58,
        christoffersen_lr=0.11,
        christoffersen_p=0.74,
        cc_lr=0.42,
        cc_p=0.81,
        traffic_light="green",
        traffic_light_exceptions=4,
    )
    return RiskReport(
        strategy_name="ema_crossover",
        run_id="stored_risk_test",
        assets=["gold"],
        computation_date=date(2026, 7, 2),
        lookback_days=100,
        initial_capital_total=1_000_000.0,
        portfolio_var_95=5_000.0,
        portfolio_var_99=8_000.0,
        portfolio_var_95_pct=0.005,
        portfolio_var_99_pct=0.008,
        portfolio_es_95=7_000.0,
        portfolio_es_99=12_000.0,
        asset_var_95={"gold": 5_000.0},
        asset_var_99={"gold": float("nan")},
        avg_gross_notional_by_asset={"gold": 100_000.0},
        avg_net_notional_by_asset={"gold": 100_000.0},
        total_avg_gross_notional=100_000.0,
        total_avg_net_notional=100_000.0,
        as_of_date=date(2026, 7, 1),
        n_obs=100,
        portfolio_es_99_pct=0.012,
        portfolio_var_99_pct_gross=0.08,
        diversification_ratio=1.25,
        diversification_excluded=["silver"],
        var_backtest=VarBacktest(
            status="ok", reason=None, window=100, levels={"99": block}
        ),
        asset_var_backtest={
            "gold": VarBacktest(status="not_applicable", reason="few", window=100)
        },
        asset_contribution_to_vol_usd={"gold": 900.0},
        asset_contribution_to_vol_pct={"gold": 1.0},
        portfolio_pnl_vol_usd=900.0,
        ctr_method="euler_covariance",
        ctr_excluded=["silver"],
    )


def test_old_risk_file_with_a_null_asset_var_is_served(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file without the newer fields or a stored ratio, one asset VaR null.

    Fails on summing the null, a TypeError.
    """
    run_id = "old_risk_file_test"
    (tmp_path / run_id).mkdir()
    (tmp_path / run_id / "portfolio_risk.json").write_text(
        json.dumps(
            {
                "portfolio_var_95": 5000.0,
                "portfolio_var_99": 8000.0,
                "portfolio_var_95_pct": 0.005,
                "portfolio_var_99_pct": 0.008,
                "portfolio_es_95": 7000.0,
                "portfolio_es_99": 12000.0,
                "asset_var_95": {"gold": 5000.0, "silver": None},
                "asset_var_99": {"gold": 10000.0, "silver": None},
                "avg_gross_notional_by_asset": {},
                "avg_net_notional_by_asset": {},
                "total_avg_gross_notional": 100000.0,
                "total_avg_net_notional": 100000.0,
                "n_backtesting_days": 252,
                "exceptions_99": 3,
                "asset_contribution_to_vol": {"gold": 0.01},
                "asset_contribution_to_vol_pct": {"gold": 1.0},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(portfolio_router, "RUNS_DIR", tmp_path)

    response = client.get(f"/api/portfolio/{run_id}/risk")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["portfolio_diversification_benefit"] == pytest.approx(1.25)
    assert data["var_backtest"] is None
    assert data["asset_var_backtest"] == {}
    assert data["as_of_date"] is None
    assert data["ctr_method"] is None
    assert data["asset_contribution_to_vol_usd"] == {}
    assert data["asset_contribution_to_vol_pct"] == {"gold": 1.0}
    assert "n_backtesting_days" not in data
    assert "asset_contribution_to_vol" not in data


def test_stored_and_in_memory_reports_give_the_same_response(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One report served from memory and from the file it was written to.

    Fails on a field that the writer or either reader leaves out.
    """
    report = _report()
    stored = replace(report, run_id="stored_risk_test")
    save_risk_report(stored, tmp_path / stored.run_id)
    monkeypatch.setattr(portfolio_router, "RUNS_DIR", tmp_path)
    from_disk = client.get(f"/api/portfolio/{stored.run_id}/risk")

    import api.state as state

    task_id = "memory_risk_test"
    state.register(task_id)
    with state._lock:
        state._store[task_id]["status"] = "complete"
        state._store[task_id]["risk_report"] = report
    from_memory = client.get(f"/api/portfolio/{task_id}/risk")

    assert from_disk.status_code == 200, from_disk.text
    assert from_memory.status_code == 200, from_memory.text
    disk, memory = from_disk.json(), from_memory.json()
    assert disk.pop("run_id") != memory.pop("run_id")
    assert disk == memory
    assert disk["var_backtest"]["levels"]["99"]["traffic_light"] == "green"
    assert disk["asset_var_99"] == {"gold": None}
    assert disk["lookback_days"] == 100
