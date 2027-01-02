"""What the API gives the screens, against values worked out from the seed data.

Synthetic prices in a temporary folder. Every case names the input on which the
earlier code gave another value.
"""

from __future__ import annotations

import datetime
import json
import math
import os
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.core.config import Config
from tests.synthetic_store import bars, random_walk, temporary_config, write_prices

ASSETS = ("brent", "copper", "gold", "natural_gas", "silver", "wti")
N_BARS = 1200


def _frame(asset: str, n: int = N_BARS) -> pd.DataFrame:
    """Prices of one market. Every market misses days and ends on one of its own."""
    seed = ASSETS.index(asset)
    days = pd.bdate_range("2020-01-02", periods=n + 20, tz="UTC")
    days = days.delete(range(50 + seed, n, 97 + seed))[: n - seed]
    return bars(random_walk(len(days), seed=seed, start=50.0 * (seed + 1)), days)


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """Six markets and an empty run store, seen by every Config.load()."""
    from api.routers import portfolio, sweeps, validation

    config = temporary_config(tmp_path, monkeypatch)
    runs = Path(config.paths["runs"])
    runs.mkdir(parents=True)
    monkeypatch.setattr(portfolio, "RUNS_DIR", runs)
    monkeypatch.setattr(validation, "_VALIDATION_DIR", tmp_path / "validation")
    monkeypatch.setattr(sweeps, "_SWEEPS_DIR", tmp_path / "sweeps")
    for asset in ASSETS:
        write_prices(config, asset, _frame(asset))
    return config


def _get(client: TestClient, path: str) -> Any:
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def _backtest(client: TestClient, **changes: Any) -> str:
    request = {"asset": "wti", "strategy": "momentum", "params": {}, **changes}
    response = client.post("/api/backtests", json=request)
    assert response.status_code == 202, response.text
    status = _get(client, f"/api/backtests/{response.json()['run_id']}/status")
    assert status["status"] == "complete", status
    return status["run_id"]


def _record(config: Config, run_id: str, name: str = "params.json") -> dict[str, Any]:
    path = Path(config.paths["runs"]) / run_id / name
    return json.loads(path.read_text(encoding="utf-8"))


# -- Market and asset pages ----------------------------------------------------


def test_the_year_return_covers_252_bars(client: TestClient, config: Config) -> None:
    """Failing input: 4,256 bars. The page took a price 252 points back from a
    series thinned to 3,000 points, which is more than a year."""
    days = pd.bdate_range("2010-01-04", periods=4256, tz="UTC")
    close = random_walk(4256, seed=1, start=1100.0)
    write_prices(config, "gold", bars(close, days))
    summary = _get(client, "/api/assets/gold/summary")
    assert summary["return_1y"] == pytest.approx(close[-1] / close[-253] - 1)
    assert summary["return_1w"] == pytest.approx(close[-1] / close[-6] - 1)
    assert summary["return_1m"] == pytest.approx(close[-1] / close[-22] - 1)
    assert summary["closes_20d"] == pytest.approx(close[-20:].tolist())

    write_prices(config, "gold", bars(close[:253], days[:253]))
    summary = _get(client, "/api/assets/gold/summary")
    assert summary["return_1y"] == pytest.approx(close[252] / close[0] - 1)
    write_prices(config, "gold", bars(close[:252], days[:252]))
    assert _get(client, "/api/assets/gold/summary")["return_1y"] is None


def test_the_distribution_route_covers_every_bar(
    client: TestClient, config: Config
) -> None:
    close = _frame("wti")["close"].to_numpy()
    body = _get(client, "/api/assets/wti/return-distribution")
    returns = close[1:] / close[:-1] - 1
    assert body["n"] == len(close) - 1 == sum(body["counts"])
    assert body["mean"] == pytest.approx(returns.mean())
    assert body["median"] == pytest.approx(float(np.median(returns)))


def test_each_market_keeps_its_own_dates(client: TestClient, config: Config) -> None:
    """Failing input: six markets with different holidays. The chart put the
    values of all markets on the dates of gold."""
    start = "2022-03-01"
    body = _get(client, f"/api/assets/cumulative-returns?from_date={start}")
    assert set(body["series"]) == set(ASSETS)
    for asset, series in body["series"].items():
        frame = _frame(asset)["close"]
        frame = frame[frame.index >= pd.Timestamp(start, tz="UTC")]
        days = [int(day.timestamp() * 1000) for day in frame.index]
        assert series["index"] == days
        expected = (frame / frame.iloc[0] - 1).tolist()
        assert series["columns"]["value"] == pytest.approx(expected)
    assert body["series"]["gold"]["index"] != body["series"]["wti"]["index"]


def test_every_screen_gets_the_same_health(client: TestClient, config: Config) -> None:
    """Failing input: gold with a settlement above its high, silver with a high
    under its low. The market page said "ok" and no flag for every market."""
    gold, silver = _frame("gold"), _frame("silver")
    gold.iloc[9, gold.columns.get_loc("high")] = gold["close"].iloc[9] - 0.05
    silver.iloc[9, silver.columns.get_loc("high")] = 1.0
    write_prices(config, "gold", gold)
    write_prices(config, "silver", silver)
    folder = Path(config.paths["processed_data"]) / "continuous"
    for i, asset in enumerate(ASSETS):
        os.utime(folder / f"{asset}.parquet", (1_790_000_000 + i,) * 2)

    universe = _get(client, "/api/assets")
    status = _get(client, "/api/system/data-status")
    for row in status["assets"]:
        asset = row["name"]
        qc = _get(client, f"/api/system/data/qc?asset={asset}")
        summary = universe["summaries"][asset]
        detail = _get(client, f"/api/assets/{asset}/summary")
        expected = ("crit", 1) if asset == "silver" else ("ok", 0)
        for source in (row, qc, summary, detail):
            got = (source["data_health"], source["flagged_anomalies"])
            assert got == expected, (asset, source)
        assert len(row["flags"]) == row["flagged_anomalies"]
    assert status["total_flags"] == 1
    assert (
        "1 closes outside" in _get(client, "/api/system/data/qc?asset=gold")["notes"][0]
    )
    newest = datetime.datetime.fromtimestamp(1_790_000_005, tz=datetime.UTC)
    assert datetime.datetime.fromisoformat(universe["last_ingestion"]) == newest
    last_days = [_frame(asset).index[-1].date().isoformat() for asset in ASSETS]
    assert universe["prices_to"] == min(last_days) < max(last_days)


# -- Run pages -----------------------------------------------------------------


def test_trade_statistics_cover_every_page_and_follow_the_filter(
    client: TestClient, config: Config
) -> None:
    """Failing input: a run with more than 100 trades. The averages came from the
    trades of the page on the screen."""
    n = 6000
    days = pd.bdate_range("2003-01-02", periods=n, tz="UTC")
    write_prices(config, "wti", bars(random_walk(n, seed=4), days))
    config.data = {**config.data, "default_start_date": "2003-01-01"}
    run_id = _backtest(client, sizing_method="volatility_scaled")
    metrics = _get(client, f"/api/runs/{run_id}")["metrics"]
    count = int(metrics["n_trades"])
    assert count > 200
    pages = [
        _get(client, f"/api/runs/{run_id}/trades?page={page}")
        for page in range(1, 2 + count // 100)
    ]
    for page in pages:
        assert page["stats"] == {
            "n_trades": metrics["n_trades"],
            "avg_duration_bars": metrics["avg_trade_duration_bars"],
            "avg_win": metrics["avg_win"],
            "avg_loss": metrics["avg_loss"],
            "largest_win": metrics["largest_win"],
            "largest_loss": metrics["largest_loss"],
        }
    trades = [trade for page in pages for trade in page["trades"]]
    assert len(trades) == count
    short = [trade for trade in trades if trade["direction"] == "short"]
    stats = _get(client, f"/api/runs/{run_id}/trades?direction=short")["stats"]
    losses = [trade["net_pnl"] for trade in short if trade["net_pnl"] < 0]
    assert stats["n_trades"] == len(short)
    assert stats["avg_loss"] == pytest.approx(sum(losses) / len(losses))
    assert stats["largest_loss"] == pytest.approx(min(losses))


def test_a_run_without_trades_has_no_averages(
    client: TestClient, config: Config
) -> None:
    run_id = _backtest(client, params={"entry_threshold": 3.0, "lookback_period": 252})
    if _get(client, f"/api/runs/{run_id}")["metrics"]["n_trades"] == 0:
        stats = _get(client, f"/api/runs/{run_id}/trades")["stats"]
        assert stats["n_trades"] == 0 and stats["avg_win"] is None
    empty = _get(client, f"/api/runs/{run_id}/trades?force_closed=true&direction=long")
    if empty["total"] == 0:
        assert empty["stats"]["largest_loss"] is None


def test_the_rolling_series_of_a_run(client: TestClient, config: Config) -> None:
    """Failing input: bar 100. The browser used the 63 days before the bar and the
    population deviation, and the comparison answered a constant 0."""
    run_id = _backtest(client)
    folder = Path(config.paths["runs"]) / run_id
    equity = pd.read_parquet(folder / "equity_curve.parquet")["equity"].to_numpy()
    pnl = pd.read_parquet(folder / "pnl_series.parquet")["pnl"].to_numpy()
    returns = np.concatenate([[0.0], pnl[1:] / equity[:-1]])

    sharpe = _get(client, f"/api/runs/{run_id}/series/rolling_sharpe_63")["data"]
    values = sharpe["columns"]["value"]
    assert values[:62] == [None] * 62
    for bar in (100, 500, len(equity) - 1):
        window = returns[bar - 62 : bar + 1]
        expected = window.mean() / window.std(ddof=1) * math.sqrt(252)
        assert values[bar] == pytest.approx(expected)
    drawdown = _get(client, f"/api/runs/{run_id}/series/rolling_drawdown")["data"]
    expected = equity / np.maximum.accumulate(equity) - 1
    assert drawdown["columns"]["value"] == pytest.approx(expected.tolist())


def test_the_comparison_gives_the_differences(
    client: TestClient, config: Config
) -> None:
    first = _backtest(client)
    second = _backtest(client, params={"lookback_period": 60})
    body = client.post("/api/runs/compare", json={"ids": [first, second]}).json()
    one, two = body["runs"]
    assert set(one["metrics_vs_first"].values()) <= {0.0, None}
    assert two["metrics_vs_first"]["sharpe"] == pytest.approx(
        two["metrics"]["sharpe"] - one["metrics"]["sharpe"]
    )
    assert set(body["aligned_series"][0]) == {"run_id", "equity_normalized"}
    last = body["aligned_series"][1]["equity_normalized"]["columns"]["value"][-1]
    assert last == pytest.approx(100 * two["metrics"]["total_return"])


def test_a_stored_ic_has_its_standard_error(client: TestClient, config: Config) -> None:
    window = {"from_date": "2021-01-01", "to_date": "2023-12-31"}
    run_id = _backtest(client, evaluation_window=window)
    evaluation = _get(client, f"/api/runs/{run_id}")["signal_evaluation"]
    assert evaluation["ic_se"] == pytest.approx(evaluation["n_obs"] ** -0.5)
    days = _frame("wti").loc["2021-01-01":"2023-12-31"]
    assert evaluation["n_obs"] == len(days) - 82 - 1
    row = _get(client, "/api/runs")["runs"][0]
    assert (row["run_id"], row["ic_se"]) == (run_id, evaluation["ic_se"])


def test_the_rolling_ic_covers_the_period_of_the_evaluation(
    client: TestClient, config: Config
) -> None:
    """Failing input: an evaluation from 2022. The rolling IC started in 2020."""
    path = "/api/signals/rolling-ic?asset=wti&strategy=momentum&params={}"
    body = _get(client, f"{path}&from_date=2022-01-03&to_date=2023-06-30")
    first = datetime.datetime.fromtimestamp(
        body["data"]["index"][0] / 1000, datetime.UTC
    )
    last = datetime.datetime.fromtimestamp(
        body["data"]["index"][-1] / 1000, datetime.UTC
    )
    assert first.date() > datetime.date(2022, 1, 3)
    assert datetime.date(2023, 6, 20) < last.date() <= datetime.date(2023, 6, 30)
    assert body["ic_se"] == pytest.approx(63**-0.5)
    assert client.get(f"{path}&from_date=2022-13-01").status_code == 422
    assert client.get(
        f"{path}&from_date=2023-01-02&to_date=2022-01-03"
    ).status_code == (422)


# -- Validation of a run -------------------------------------------------------


def _validate(client: TestClient, **request: Any) -> dict[str, Any]:
    body = {
        "asset": "wti",
        "strategy_name": "momentum",
        "parameters": {},
        "n_splits": 3,
        "mode": "fixed",
        **request,
    }
    response = client.post("/api/validation/run", json=body)
    assert response.status_code == 202, response.text
    validation_id = response.json()["validation_run_id"]
    status = _get(client, f"/api/validation/{validation_id}/status")
    assert status["status"] == "complete", status
    return _get(client, f"/api/validation/{validation_id}/report")


def test_a_validation_of_a_run_trades_as_the_run_did(
    client: TestClient, config: Config
) -> None:
    """Failing input: a run with volatility scaling, 2 million of capital and its
    own costs, from 2020-06 to 2024-03. Its validation used a fixed 100,000
    dollars, the default costs and the whole history, and did not say so."""
    run_id = _backtest(
        client,
        sizing_method="volatility_scaled",
        target_annual_vol=0.04,
        initial_capital=2_000_000.0,
        commission_per_trade=250.0,
        slippage_ticks=3,
        from_date="2020-06-01",
        to_date="2024-03-29",
    )
    metrics = _get(client, f"/api/runs/{run_id}")["metrics"]
    record = _record(config, run_id)
    report = _validate(client, run_id=run_id)
    assert report["insample_sharpe"] == pytest.approx(metrics["sharpe"], rel=1e-12)
    assert report["insample_return"] == pytest.approx(metrics["total_return"])
    execution = report["execution"]
    assert execution["source"] == "run" and execution["run_id"] == run_id
    assert execution["sizing"] == record["sizing"]
    assert execution["sizing"]["sizer"] == "volatility_scaled"
    assert execution["initial_capital_usd"] == 2_000_000.0
    assert execution["commission_per_trade"] == 250.0
    assert execution["slippage_ticks"] == 3
    assert (execution["first_bar"], execution["last_bar"]) == (
        record["first_bar_used"],
        record["last_bar_used"],
    )
    default = _validate(client)
    assert default["insample_sharpe"] != pytest.approx(metrics["sharpe"], abs=1e-3)

    # A walk-forward choice trades with the same sizing, costs and capital.
    chosen = _validate(client, run_id=run_id, mode="optimise", n_splits=2)
    assert chosen["execution"] == execution


def test_a_later_window_has_positions_from_its_first_bar(config: Config) -> None:
    """Failing input: the second window of a volatility-scaled run. Prepared with
    the prices of the window alone, the sizer had no estimate for 21 bars."""
    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.sizing import VolatilityScaledSizer
    from src.validation.basis import ExecutionBasis

    ohlcv = _frame("gold")
    window = ohlcv.iloc[600:700]
    always_long = pd.Series(1, index=window.index)
    sizer = ExecutionBasis(sizer=VolatilityScaledSizer(0.05)).trading_sizer(ohlcv)
    result = VectorizedBacktester("gold", "s", "s", config, sizer=sizer).run(
        always_long, window
    )
    returns = ohlcv["close"].pct_change().iloc[600 - 62 : 601]
    volatility = returns.std() * math.sqrt(252)
    assert result.positions.iloc[1] == pytest.approx(0.05 * 1_000_000 / volatility)


def test_the_defaults_of_a_validation_are_unchanged_and_stated(
    client: TestClient, config: Config
) -> None:
    default = _validate(client)
    given = _validate(
        client,
        sizing_method="fixed_notional",
        notional_usd=100_000.0,
        commission_per_trade=5.0,
        slippage_ticks=1,
        initial_capital=1_000_000.0,
    )
    assert default["execution"]["source"] == "defaults"
    assert given["execution"]["source"] == "request"
    for name in ("insample_sharpe", "outsample_sharpe", "psr", "dsr", "folds"):
        assert default[name] == given[name]
    dearer = _validate(client, commission_per_trade=5_000.0)
    assert dearer["insample_sharpe"] < default["insample_sharpe"]


def test_a_grid_under_other_costs_is_another_trial(
    client: TestClient, config: Config
) -> None:
    """The count of tried setups grows by one for other costs, and not for the
    defaults written out."""
    first = _validate(client, mode="optimise", n_splits=2)
    written_out = _validate(client, mode="optimise", n_splits=2, slippage_ticks=1)
    assert written_out["grid_sha256"] == first["grid_sha256"]
    assert written_out["n_trials"] == first["n_trials"] == 1
    other = _validate(client, mode="optimise", n_splits=2, slippage_ticks=9)
    assert other["grid_sha256"] != first["grid_sha256"]
    assert other["n_trials"] == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"commission_per_trade": 1.0},
        {"asset": "gold"},
        {"parameters": {"lookback_period": 21}},
    ],
)
def test_a_validation_refuses_a_run_of_something_else(
    client: TestClient, config: Config, changes: dict[str, Any]
) -> None:
    run_id = _backtest(client)
    body = {"asset": "wti", "strategy_name": "momentum", "parameters": {}}
    response = client.post(
        "/api/validation/run", json={**body, "run_id": run_id, **changes}
    )
    assert response.status_code == 422, response.text


def test_a_validation_of_a_missing_run_is_refused(
    client: TestClient, config: Config
) -> None:
    body = {"asset": "wti", "strategy_name": "momentum", "parameters": {}}
    response = client.post("/api/validation/run", json={**body, "run_id": "nothing"})
    assert response.status_code == 404


# -- Portfolio -----------------------------------------------------------------


def _portfolio(client: TestClient, **changes: Any) -> str:
    request = {"strategy": "momentum", "params": {}, **changes}
    response = client.post("/api/portfolio/run", json=request)
    assert response.status_code == 202, response.text
    status = _get(client, f"/api/portfolio/{response.json()['run_id']}/status")
    assert status["status"] == "complete", status
    return status["run_id"]


def test_a_portfolio_uses_the_capital_and_costs_of_its_launch(
    client: TestClient, config: Config
) -> None:
    """Failing input: 5,000,000 dollars per asset and 500 dollars of commission.
    The run used 1,000,000 and 5, and gave the same P&L as the defaults."""
    default = _portfolio(client)
    other = _portfolio(
        client,
        initial_capital_per_asset=5_000_000.0,
        commission_per_trade=500.0,
        slippage_ticks=2,
    )
    before = _get(client, f"/api/portfolio/{default}/summary")
    after = _get(client, f"/api/portfolio/{other}/summary")
    assert after["initial_capital_per_asset"] == 5_000_000.0
    assert after["initial_capital_total"] == 30_000_000.0
    assets = _get(client, f"/api/portfolio/{other}/assets")
    for asset, run_id in assets["asset_run_ids"].items():
        record = _record(config, run_id)
        assert record["initial_capital_usd"] == 5_000_000.0
        assert record["cost_model_params"] == {
            "commission_per_trade": 500.0,
            "slippage_ticks": 2,
        }
        trades = _record(config, run_id, "metrics.json")["trade_statistics"]["n_trades"]
        assert assets["asset_metrics"][asset]["n_trades"] == trades
        paid = trades * (495.0 + config.assets[asset]["tick_value"])
        pnl = [s["absolute_pnl_by_asset"][asset] for s in (before, after)]
        # Costs of trades before the first date of the portfolio are not in it.
        assert pnl[0] - pnl[1] == pytest.approx(paid, abs=3 * 520)
        assert after["pnl_pct_by_asset"][asset] == pytest.approx(pnl[1] / 5_000_000)


def test_the_drawdown_of_a_portfolio(client: TestClient, config: Config) -> None:
    run_id = _portfolio(client, assets=["gold", "wti"])
    body = _get(client, f"/api/portfolio/{run_id}/equity")
    equity = np.array(body["portfolio_equity"]["columns"]["value"])
    expected = equity / np.maximum.accumulate(equity) - 1
    got = body["portfolio_drawdown"]["columns"]["value"]
    assert got == pytest.approx(expected.tolist())


@pytest.mark.parametrize(
    "window",
    [
        {"from_date": "2021-02-30"},
        {"to_date": "31/12/2022"},
        {"from_date": "2023-01-02", "to_date": "2022-01-03"},
    ],
)
def test_a_portfolio_refuses_a_bad_date(
    client: TestClient, config: Config, window: dict[str, str]
) -> None:
    """Failing input: 2021-02-30. The run ignored it and used the full history."""
    body = {"strategy": "momentum", "params": {}, **window}
    assert client.post("/api/portfolio/run", json=body).status_code == 422


def test_the_mirrored_rolling_correlation_names_the_other_asset() -> None:
    """Failing input: gold and wti. The mirror named wti on both sides."""
    from api.routers.portfolio import _symmetrize_rolling

    series = pd.Series([0.5], index=pd.DatetimeIndex(["2024-01-02"], tz="UTC"))
    both = _symmetrize_rolling({"gold": {"wti": series}})
    for a, b in (("gold", "wti"), ("wti", "gold")):
        assert (both[a][b].asset_a, both[a][b].asset_b) == (a, b)


# -- Sweeps and texts ----------------------------------------------------------


def test_failed_sweep_runs_come_last_in_both_directions() -> None:
    """Failing input: the default order, highest first. The failed run was on top."""
    from api.routers.sweeps import _result_to_response

    def run(name: str, sharpe: float | None, status: str = "complete") -> dict:
        return {
            "run_id": name,
            "parameters": {},
            "sharpe": sharpe,
            "total_return": sharpe,
            "max_drawdown": sharpe,
            "status": status,
        }

    data = {
        "sweep_id": "s",
        "asset": "gold",
        "strategy_name": "x",
        "runs": [run("bad", None, "failed"), run("b", -0.2), run("a", 0.4)],
    }
    for metric in ("sharpe", "total_return", "max_drawdown"):
        for direction, names in (("desc", "a b bad"), ("asc", "b a bad")):
            got = _result_to_response(data, metric, direction)
            assert [r.run_id for r in got.runs] == names.split()
            assert got.best_run_id == "a"


def test_the_texts_say_what_the_signals_do(client: TestClient) -> None:
    texts = {
        row["name"]: row["description"]
        for row in _get(client, "/api/strategies")["strategies"]
    }
    assert "Time-series" in texts["momentum"] and "0.5" in texts["momentum"]
    assert "ross-sectional" not in texts["momentum"]
    assert "Long WTI when WTI is cheap against Brent" in texts["wti_brent_spread"]
    assert Config.load("config/").assets["brent"]["exchange"] == "NYMEX"
