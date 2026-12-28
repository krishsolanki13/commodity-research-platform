"""Synthetic prices and contracts in a temporary data folder.

A helper for tests that drive whole jobs without any stored data.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config
from src.core.types import ContractMetadata
from src.data.contract_store import ContractParquetStore
from src.data.expiry_calendar import LISTED_MONTHS, last_trade_date

MONTH_CODES = "FGHJKMNQUVXZ"
Closes = Callable[[int, pd.DatetimeIndex], np.ndarray]


def bars(close: np.ndarray, index: pd.DatetimeIndex) -> pd.DataFrame:
    """A price frame that opens at the previous close."""
    close = np.asarray(close, dtype=float)
    return pd.DataFrame(
        {
            "open": np.r_[close[0], close[:-1]],
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
            "volume": 25000.0,
            "open_interest": np.nan,
        },
        index=index if index.tz is not None else index.tz_localize("UTC"),
    )


def random_walk(n: int, seed: int, start: float = 100.0) -> np.ndarray:
    """Positive prices with daily changes of about 0.8 percent."""
    steps = np.random.default_rng(seed).normal(0.0002, 0.008, size=n)
    return start * np.exp(steps.cumsum())


def temporary_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """A Config whose data folders and tracking store are all in tmp_path/data.

    Config.load() returns it for the rest of the test.
    """
    config = Config.load("config/")
    data = tmp_path / "data"
    config.paths = {
        **config.paths,
        "raw_data": str(data / "raw"),
        "processed_data": str(data / "processed"),
        "runs": str(data / "runs"),
        "contracts_raw": str(data / "raw" / "contracts"),
        "contracts_processed": str(data / "processed" / "contracts"),
    }
    uri = (data / "mlruns").as_uri()
    config._config.setdefault("mlflow", {})["tracking_uri"] = uri
    # Logging a run sets this variable; the patch puts the old value back.
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(config))
    return config


def write_prices(config: Config, asset: str, frame: pd.DataFrame) -> None:
    """Store a continuous price frame."""
    folder = Path(config.paths["processed_data"]) / "continuous"
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(folder / f"{asset}.parquet")


def write_contracts(
    config: Config,
    asset: str,
    days: pd.DatetimeIndex,
    closes: Closes,
    n_ahead: int = 8,
) -> list[str]:
    """Store every listed contract that is among the nearest on any of the days.

    Args:
        config: Config with temporary contract folders.
        asset: Platform asset name.
        days: Trading days without a time zone.
        closes: Gives the closes of one contract on its days. Its first argument
            is the delivery month as year * 12 + month - 1.
        n_ahead: Listed months stored beyond the last day.

    Returns:
        The tickers, nearest delivery first.
    """
    store = ContractParquetStore(config)
    root = config.assets[asset]["contract_root"]
    month = days[0].year * 12 + days[0].month - 1
    tickers: list[str] = []
    beyond = 0
    while beyond < n_ahead:
        year, number = month // 12, month % 12 + 1
        if number in LISTED_MONTHS[asset]:
            last = pd.Timestamp(last_trade_date(asset, year, number))
            traded = days[days <= last]
            if len(traded) > 0:
                ticker = f"{root}{MONTH_CODES[number - 1]}{year % 100:02d}"
                meta = ContractMetadata(ticker, asset, root, number, year)
                store.write(bars(closes(month, traded), traded), asset, ticker, meta)
                tickers.append(ticker)
            beyond += last >= days[-1]
        month += 1
    return tickers
