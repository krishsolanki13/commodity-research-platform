"""Guards for the snapshot basis date and the regime of a date without a chain."""

from __future__ import annotations

import copy
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.curve_coverage import invalidate_curve_coverage_cache
from api.main import create_app
from src.analytics.regime_attribution import RegimeAttributionEngine
from src.core.config import Config
from src.core.types import ContractMetadata
from src.data.contract_store import ContractParquetStore


def _bars(closes: pd.Series) -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": 1000.0,
            "open_interest": float("nan"),
        }
    )
    frame.index = pd.DatetimeIndex(closes.index, tz="UTC")
    return frame


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    cfg = Config.load("config/")
    cfg.paths = {
        **cfg.paths,
        "processed_data": str(tmp_path / "processed"),
        "contracts_raw": str(tmp_path / "contracts_raw"),
        "contracts_processed": str(tmp_path / "contracts"),
    }
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(cfg))
    store = ContractParquetStore(cfg)
    days = pd.bdate_range("2026-06-01", "2026-07-17")
    for ticker, month, close in (("CLQ26", 8, 79.0), ("CLU26", 9, 78.0)):
        meta = ContractMetadata(ticker, "wti", "CL", month, 2026)
        store.write(_bars(pd.Series(close, index=days)), "wti", ticker, meta)
    series = tmp_path / "processed" / "continuous" / "wti.parquet"
    series.parent.mkdir(parents=True)
    closes = pd.Series(80.0, index=pd.bdate_range("2026-04-01", "2026-07-17"))
    closes.iloc[-1] = 90.0
    _bars(closes).to_parquet(series)
    return cfg


def test_the_basis_uses_the_close_of_the_date_shown(config: Config) -> None:
    invalidate_curve_coverage_cache()
    client = TestClient(create_app())

    past = client.get("/api/curves/wti/snapshot?observation_date=2026-07-16").json()
    last = client.get("/api/curves/wti/snapshot?observation_date=2026-07-17").json()

    invalidate_curve_coverage_cache()
    assert past["front_price"] == last["front_price"] == 79.0
    assert abs(past["basis"]) == pytest.approx(1.0)
    assert abs(last["basis"]) == pytest.approx(11.0)


def test_a_date_without_a_chain_is_insufficient_and_never_flat(
    config: Config,
) -> None:
    index = pd.bdate_range("2026-05-01", "2026-07-17", tz="UTC")
    result = MagicMock()
    result.run_id = "guard"
    result.strategy_name = "ema_crossover"
    result.pnl_series = pd.Series(1.0, index=index)
    result.equity_curve = pd.Series(1_000_000.0, index=index)
    result.trades = []
    # August is the front from 23 June and July is never stored.
    without = int((index < pd.Timestamp("2026-06-23", tz="UTC")).sum())

    report = RegimeAttributionEngine(config).compute(result, asset="wti")

    share = without / len(index)
    assert report.regime_coverage["insufficient"] == pytest.approx(share)
    assert report.regime_coverage["flat"] == 0.0
    assert sum(report.regime_coverage.values()) == pytest.approx(1.0)
