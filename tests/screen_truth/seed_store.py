"""A complete synthetic data folder for the screen truth test.

The prices are made to hurt: every market has holidays of its own, so no two series
share positions; WTI settles at 18.27, -37.63 and 10.01 on 17, 20 and 21 April 2020;
natural gas moves by more than 15 percent on some days; some gold settlements lie
outside the traded range; one copper bar has its high under its low. Four markets
have listed contracts for the last 300 bars, with a curve that changes between
contango and backwardation.

This module writes files and returns nothing about them. What a screen has to show
is worked out from the files by expected.py, which shares no code with the platform.
"""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from src.core.config import Config
from src.core.types import ContractMetadata
from src.data.contract_store import ContractParquetStore
from src.data.expiry_calendar import LISTED_MONTHS, last_trade_date
from src.data.release_calendar import cot_release_table, eia_release_table

LAST_DAY = "2026-12-03"
N_BARS = 4256
CONTRACT_BARS = 300
MONTH_CODES = "FGHJKMNQUVXZ"
WRITTEN = datetime(2026, 12, 3, 22, 15, tzinfo=UTC)

# Market: last price, daily volatility, decimals of the tick, tick, share of holidays
MARKETS = {
    "gold": (4200.0, 0.010, 1, 0.10, 0.030),
    "silver": (58.0, 0.018, 3, 0.005, 0.034),
    "copper": (5.3, 0.014, 4, 0.0005, 0.020),
    "wti": (59.7, 0.024, 2, 0.01, 0.026),
    "brent": (63.2, 0.022, 2, 0.01, 0.022),
    "natural_gas": (4.9, 0.045, 3, 0.001, 0.030),
}
CONTRACT_MARKETS = {"wti": 12, "brent": 10, "gold": 8, "natural_gas": 12}
APRIL_2020 = {
    "2020-04-17": (19.72, 20.19, 17.31, 18.27),
    "2020-04-20": (17.73, 17.85, -40.32, -37.63),
    "2020-04-21": (-14.00, 13.86, -16.74, 10.01),
}


def _trading_days(seed: int, holidays: float) -> pd.DatetimeIndex:
    """The last N_BARS business days without the holidays of one market."""
    days = pd.bdate_range(end=LAST_DAY, periods=N_BARS + 400)
    closed = np.random.default_rng(100 + seed).random(len(days)) < holidays
    fixed = pd.to_datetime([*APRIL_2020, "2020-04-22", LAST_DAY])
    return days[~closed | days.isin(fixed)][-N_BARS:]


def _closes(seed: int, last: float, volatility: float) -> np.ndarray:
    """A positive walk with calm and nervous years that ends at a given price."""
    rng = np.random.default_rng(200 + seed)
    calm = 1.0 + 0.5 * np.sin(np.arange(N_BARS) / 310.0 + seed)
    steps = rng.standard_t(5, N_BARS) * volatility * calm / np.sqrt(5 / 3)
    path = np.exp(steps.cumsum() - 0.25 * steps.sum() * np.arange(N_BARS) / N_BARS)
    return np.asarray(last * path / path[-1])


def _through_april_2020(close: np.ndarray, days: pd.DatetimeIndex) -> np.ndarray:
    """Two walks that meet the settlements of April 2020."""
    first, last = days.get_loc("2020-04-17"), days.get_loc("2020-04-21")
    before = close[: first + 1] * 18.27 / close[first]
    after = close[last:] * np.linspace(10.01 / close[last], 1.0, len(close) - last)
    return np.concatenate([before, [-37.63], after])


def _bars(
    close: np.ndarray, days: pd.DatetimeIndex, seed: int, step: float
) -> pd.DataFrame:
    """Daily bars around the closes, rounded to the tick."""
    rng = np.random.default_rng(300 + seed)
    previous = np.r_[close[0], close[:-1]]
    size = np.abs(close) * 0.006
    open_ = previous + rng.normal(0, 1, len(close)) * size * 0.4
    high = np.maximum(open_, close) + rng.random(len(close)) * size
    low = np.minimum(open_, close) - rng.random(len(close)) * size
    frame = pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close}, index=days
    )
    frame = (frame / step).round() * step
    frame["volume"] = np.round(rng.lognormal(10.5, 0.4, len(close)))
    frame["open_interest"] = np.nan
    return frame


def _plant(asset: str, bars: pd.DataFrame) -> pd.DataFrame:
    """The bars of a market that a screen has to survive."""
    if asset == "wti":
        for day, prices in APRIL_2020.items():
            bars.loc[day, ["open", "high", "low", "close"]] = prices
    if asset == "gold":
        for i in (700, 1900, 3100, 4100):
            bars.iloc[i, bars.columns.get_loc("high")] = bars["close"].iloc[i] - 0.5
            low = min(bars["low"].iloc[i], bars["close"].iloc[i] - 2.0)
            bars.iloc[i, bars.columns.get_loc("low")] = low
            bars.iloc[i, bars.columns.get_loc("open")] = low + 0.5
    if asset == "silver":
        bars.iloc[[900, 2500], bars.columns.get_loc("volume")] = 0.0
    if asset == "copper":
        high, low = bars.columns.get_loc("high"), bars.columns.get_loc("low")
        bars.iloc[1500, [high, low]] = bars.iloc[1500, [low, high]].to_numpy()
    return bars


def _write_contracts(config: Config, asset: str, spot: pd.Series, n_ahead: int) -> None:
    """Every listed contract that is among the nearest on any of the days."""
    store = ContractParquetStore(config)
    root = config.assets[asset]["contract_root"]
    days = spot.index
    step = MARKETS[asset][3]
    wave = 0.16 * np.sin(np.arange(len(days)) / 38.0 + len(asset)) - 0.02
    bend = 0.05 * np.cos(np.arange(len(days)) / 25.0)
    month, beyond = days[0].year * 12 + days[0].month - 1, 0
    while beyond < n_ahead:
        year, number = month // 12, month % 12 + 1
        if number in LISTED_MONTHS[asset]:
            last = pd.Timestamp(last_trade_date(asset, year, number))
            traded = np.asarray(days <= last)
            if traded.any():
                years = (pd.Timestamp(year, number, 1) - days).days.to_numpy() / 365.0
                noise = np.random.default_rng(month).normal(0, 0.0008, len(days))
                price = spot.to_numpy() * np.exp(
                    wave * years + bend * years**2 + noise.cumsum() * 0.2
                )
                seed = month % 1000
                frame = _bars(price[traded], days[traded], seed, step)
                frame.index = frame.index.tz_localize("UTC")
                ticker = f"{root}{MONTH_CODES[number - 1]}{year % 100:02d}"
                meta = ContractMetadata(ticker, asset, root, number, year)
                store.write(frame, asset, ticker, meta)
            beyond += last >= days[-1]
        month += 1


def _write_positioning(folder: Path, asset: str, seed: int) -> None:
    """Weekly net positions, their rank in a year and the day they can be used."""
    reports = pd.date_range("2010-08-03", "2026-11-24", freq="W-TUE")
    rng = np.random.default_rng(400 + seed)
    net = np.round(120_000 * np.sin(np.arange(len(reports)) / (9.0 + seed)))
    net = net + np.round(rng.normal(0, 25_000, len(reports)))
    series = pd.Series(net, index=reports)
    rank = series.rolling(52, min_periods=10).apply(
        lambda w: 100.0 * (w[:-1] < w[-1]).sum() / (len(w) - 1), raw=True
    )
    releases = cot_release_table(reports).set_index("report_date")
    frame = pd.DataFrame(
        {
            "net_speculative": series,
            "long_specs": series.clip(lower=0) + 100_000,
            "short_specs": (-series).clip(lower=0) + 100_000,
            "percentile_rank": rank,
            "contract_code": f"{seed:06d}",
        }
    )
    for name in ("release_date", "effective_date"):
        if name in releases:
            dates = pd.DatetimeIndex(releases.loc[reports, name])
            frame[name] = dates if dates.tz is not None else dates.tz_localize("UTC")
    frame.index = frame.index.tz_localize("UTC")
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(folder / f"{asset}.parquet")


def _write_inventories(folder: Path, asset: str) -> None:
    """Weekly stocks, their surprise and the day they can be used."""
    periods = pd.date_range("2010-08-06", "2026-11-27", freq="W-FRI")
    rng = np.random.default_rng(500)
    surprise = np.round(rng.normal(0, 3_000, len(periods)))
    season = 15_000 * np.sin(np.arange(len(periods)) * 2 * np.pi / 52)
    frame = pd.DataFrame(
        {
            "inventory": np.round(420_000 + season + surprise.cumsum() * 0.1),
            "surprise": surprise,
            "surprise_zscore": surprise / 3_000,
            "series_id": "WCESTUS1",
            "proxy": asset == "brent",
        },
        index=periods,
    )
    releases = eia_release_table(periods).set_index("period")
    for name in ("release_date", "effective_date"):
        if name in releases:
            dates = pd.DatetimeIndex(releases.loc[periods, name])
            frame[name] = dates if dates.tz is not None else dates.tz_localize("UTC")
    frame.index = frame.index.tz_localize("UTC")
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(folder / f"{asset}.parquet")


def write_store(root: Path) -> None:
    """Fill the folder with prices, contracts and weekly reports.

    Needs CRP_DATA_ROOT to name the folder: the store classes write where the
    configuration points, and nothing may reach the data of the checkout.
    """
    config = Config.load("config/")
    processed = Path(config.paths["processed_data"])
    if Path(root).resolve() not in processed.resolve().parents:
        raise RuntimeError(f"{processed} is not below {root}; nothing was written")

    continuous = processed / "continuous"
    continuous.mkdir(parents=True)
    for seed, (asset, market) in enumerate(MARKETS.items()):
        last, volatility, _decimals, step, holidays = market
        days = _trading_days(seed, holidays)
        close = _closes(seed, last, volatility)
        if asset == "wti":
            close = _through_april_2020(close, days)
        bars = _plant(asset, _bars(close, days, seed, step))
        stored = bars.copy()
        stored.index = stored.index.tz_localize("UTC")
        path = continuous / f"{asset}.parquet"
        stored.to_parquet(path)
        moment = WRITTEN.timestamp() - 3600.0 * seed
        os.utime(path, (moment, moment))
        _write_positioning(processed / "cot", asset, seed)
        if asset in ("wti", "brent"):
            _write_inventories(processed / "eia", asset)
        if asset in CONTRACT_MARKETS:
            spot = bars["close"].iloc[-CONTRACT_BARS:]
            _write_contracts(config, asset, spot, CONTRACT_MARKETS[asset])


def copy_settings(source: Path, target: Path) -> None:
    """Copy the three configuration files; a file with keys stays where it is."""
    target.mkdir(parents=True)
    for name in ("config.yaml", "assets.yaml", "strategies.yaml"):
        shutil.copyfile(source / name, target / name)
