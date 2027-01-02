"""Start the runs of the screen truth test through the API and wait for them.

Usage: python tests/screen_truth/launch.py <API address> <folder>

Writes launched.json into the folder: the request of every job and the identifier the
server gave it. No result of a job is stored, because expected.py has to work the
results out for itself.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MOMENTUM = {
    "lookback_period": 20,
    "z_score_window": 63,
    "entry_threshold": 0.5,
    "exit_threshold": 0.0,
}
OPEN = {"from_date": None, "to_date": None}

RUNS: dict[str, dict[str, Any]] = {
    "ema": {
        "asset": "gold",
        "strategy": "ema_crossover",
        "params": {"fast_period": 50, "slow_period": 200},
        "evaluation_window": OPEN,
    },
    "momentum_scaled": {
        "asset": "wti",
        "strategy": "momentum",
        "params": MOMENTUM,
        "from_date": "2012-01-03",
        "initial_capital": 2_000_000,
        "commission_per_trade": 7.5,
        "slippage_ticks": 2,
        "sizing_method": "volatility_scaled",
        "target_annual_vol": 0.05,
        "evaluation_window": {"from_date": "2012-01-03", "to_date": None},
    },
    "momentum_slow": {
        "asset": "wti",
        "strategy": "momentum",
        "params": {**MOMENTUM, "lookback_period": 60},
        "from_date": "2015-01-02",
        "to_date": "2026-06-30",
        "evaluation_window": {"from_date": "2015-01-02", "to_date": "2026-06-30"},
    },
    "rsi": {
        "asset": "natural_gas",
        "strategy": "rsi_reversion",
        "params": {
            "period": 14,
            "oversold_threshold": 30,
            "overbought_threshold": 70,
            "exit_level": 50,
        },
        "evaluation_window": OPEN,
    },
    "donchian": {
        "asset": "copper",
        "strategy": "donchian_breakout",
        "params": {"channel_period": 20},
    },
    "cot": {
        "asset": "silver",
        "strategy": "cot_positioning",
        "params": {"upper_pct": 80.0, "lower_pct": 20.0},
        "evaluation_window": OPEN,
    },
    "eia": {
        "asset": "brent",
        "strategy": "eia_inventory",
        "params": {"threshold": 1.0},
        "evaluation_window": OPEN,
    },
}
PORTFOLIO = {
    "strategy": "momentum",
    "params": MOMENTUM,
    "from_date": "2013-01-02",
    "to_date": "2026-11-30",
    "initial_capital_per_asset": 5_000_000,
    "commission_per_trade": 500,
    "slippage_ticks": 3,
    "sizing_method": "volatility_scaled",
    "target_annual_vol": 0.05,
}
SWEEP = {
    "asset": "gold",
    "strategy_name": "ema_crossover",
    "param_grid": {"fast_period": [10, 20, 60], "slow_period": [50, 100]},
}


class Api:
    """The few calls a client needs, with the standard library."""

    def __init__(self, address: str) -> None:
        self._address = address
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def call(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self._address + path, data, {"Content-Type": "application/json"}
        )
        try:
            with self._open(request, timeout=120) as answer:
                content = json.load(answer)
        except urllib.error.HTTPError as error:
            raise RuntimeError(
                f"{path}: {error.code} {error.read().decode()}"
            ) from error
        assert isinstance(content, dict)
        return content

    def finish(self, path: str, limit: float = 600.0) -> dict[str, Any]:
        """Wait until a job is complete and return its last state."""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            state = self.call(path)
            if state["status"] == "complete":
                return state
            if state["status"] == "failed":
                raise RuntimeError(f"{path} failed: {state}")
            time.sleep(0.25)
        raise TimeoutError(path)


def launch(address: str, folder: Path) -> None:
    """Run every job one after another, so the order of the runs is known."""
    api = Api(address)
    done: dict[str, Any] = {"runs": {}}
    for name, request in RUNS.items():
        job = api.call("/api/backtests", request)["run_id"]
        state = api.finish(f"/api/backtests/{job}/status")
        done["runs"][name] = {"id": state["run_id"], "request": request}

    job = api.call("/api/portfolio/run", PORTFOLIO)["run_id"]
    state = api.finish(f"/api/portfolio/{job}/status")
    done["portfolio"] = {"id": state["run_id"], "request": PORTFOLIO}

    sweep_id = api.call("/api/sweeps", SWEEP)["sweep_id"]
    api.finish(f"/api/sweeps/{sweep_id}/status")
    done["sweep"] = {"id": sweep_id, "request": SWEEP}
    (folder / "launched.json").write_text(json.dumps(done, indent=2), encoding="utf-8")


if __name__ == "__main__":
    launch(sys.argv[1], Path(sys.argv[2]))
