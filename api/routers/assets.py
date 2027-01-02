from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

import pandas as pd
from fastapi import APIRouter, Depends, Query

from api.dependencies import KNOWN_ASSETS, get_asset_or_404
from api.downsample import lttb_ohlcv
from api.models import (
    AssetMetadata,
    AssetSummaryResponse,
    ColumnarSeries,
    CumulativeReturnsResponse,
    DataHealth,
    OhlcvResponse,
    ReturnDistributionResponse,
    UniverseResponse,
    df_to_columnar,
    series_to_columnar,
)

if TYPE_CHECKING:
    from src.data.acquisition_qc import QCReport

router = APIRouter(prefix="/api/assets", tags=["assets"])


def _display_name(asset_key: str) -> str:
    if asset_key == "wti":
        return "WTI"
    return asset_key.replace("_", " ").title()


def _safe_float(v) -> float | None:
    import math

    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _load_asset_metadata(cfg) -> list[AssetMetadata]:
    """Build AssetMetadata list from assets.yaml via Config."""
    result: list[AssetMetadata] = []
    for name, meta in cfg.assets.items():
        result.append(
            AssetMetadata(
                name=name,
                display_name=_display_name(name),
                ticker_continuous=meta["ticker_continuous"],
                contract_root=meta["contract_root"],
                exchange_suffix=meta["exchange_suffix"],
                exchange=meta["exchange"],
                currency=meta["currency"],
                unit=meta["unit"],
                contract_multiplier=meta["contract_multiplier"],
                tick_size=meta["tick_size"],
                tick_value=meta["tick_value"],
            )
        )
    return sorted(result, key=lambda a: a.name)


def _load_ohlcv(asset: str) -> pd.DataFrame:
    """Load processed Parquet for an asset. Returns NormalizedOHLCV DataFrame."""
    from src.core.config import Config
    from src.data.loader import DataLoader

    cfg = Config.load()
    loader = DataLoader(cfg)
    return loader.load(asset)


def _missing_summary(asset: str) -> AssetSummaryResponse:
    """Return the summary of an asset without prices."""
    return AssetSummaryResponse(
        name=asset,
        last_price=None,
        last_date=None,
        return_1d=None,
        return_1w=None,
        return_1m=None,
        realized_vol_63d=None,
        avg_volume_20d=None,
        bar_count=0,
        data_health="missing",
        flagged_anomalies=0,
        return_1y=None,
        closes_20d=[],
    )


def _compute_summary(
    asset: str, ohlcv: pd.DataFrame, qc: QCReport | None = None
) -> AssetSummaryResponse:
    """Headline figures of the given prices, with the health of the stored file.

    Without a report of the file the health is that of the given prices.
    """
    from src.data.acquisition_qc import compute_qc  # noqa: PLC0415
    from src.research import market_stats as stats  # noqa: PLC0415

    if len(ohlcv) == 0:
        return _missing_summary(asset)

    qc = qc or compute_qc(ohlcv, asset)
    close = ohlcv["close"]
    recent = close.iloc[-stats.SPARKLINE_BARS :]
    return AssetSummaryResponse(
        name=asset,
        last_price=_safe_float(close.iloc[-1]),
        last_date=ohlcv.index[-1].date().isoformat(),
        return_1d=stats.period_return(close, 1),
        return_1w=stats.period_return(close, stats.WEEK),
        return_1m=stats.period_return(close, stats.MONTH),
        realized_vol_63d=_safe_float(stats.realized_volatility(close)),
        avg_volume_20d=_safe_float(ohlcv["volume"].iloc[-20:].mean()),
        bar_count=len(ohlcv),
        data_health=cast("DataHealth", qc.data_health),
        flagged_anomalies=qc.flagged_anomalies,
        return_1y=stats.period_return(close, stats.YEAR),
        closes_20d=[_safe_float(value) for value in recent],
    )


def _in_window(
    ohlcv: pd.DataFrame, from_date: str | None, to_date: str | None
) -> pd.DataFrame:
    """Keep the bars from from_date to to_date, both included."""
    if from_date:
        ohlcv = ohlcv[ohlcv.index >= pd.Timestamp(from_date, tz="UTC")]
    if to_date:
        ohlcv = ohlcv[ohlcv.index <= pd.Timestamp(to_date, tz="UTC")]
    return ohlcv


@router.get("", response_model=UniverseResponse)
def get_assets() -> UniverseResponse:
    """Universe summary: all 6 assets with metadata and headline stats."""
    from src.core.config import Config
    from src.data.acquisition_qc import price_file_written_at, stored_qc

    cfg = Config.load()

    asset_meta = _load_asset_metadata(cfg)

    summaries: dict[str, AssetSummaryResponse] = {}
    for name in sorted(KNOWN_ASSETS):
        try:
            ohlcv = _load_ohlcv(name)
            summaries[name] = _compute_summary(name, ohlcv, stored_qc(name, cfg))
        except Exception:
            summaries[name] = _missing_summary(name)

    runs_dir = Path(cfg.paths["runs"])
    total_runs = len(list(runs_dir.glob("*/params.json"))) if runs_dir.exists() else 0
    last_dates = [s.last_date for s in summaries.values() if s.last_date]
    written = [price_file_written_at(name, cfg) for name in summaries]
    newest = max((time for time in written if time is not None), default=None)

    return UniverseResponse(
        assets=asset_meta,
        summaries=summaries,
        total_runs=total_runs,
        prices_to=min(last_dates, default=None),
        last_ingestion=None if newest is None else newest.isoformat(),
    )


@router.get("/cumulative-returns", response_model=CumulativeReturnsResponse)
def get_cumulative_returns(
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
    downsample: str | None = Query(None),
) -> CumulativeReturnsResponse:
    """Return of each market since its first price of the period.

    Every market keeps its own trading days. ?downsample=view thins a series of
    more than 3,000 bars after its returns are computed, for drawing.
    """
    from src.research.market_stats import cumulative_return  # noqa: PLC0415

    series: dict[str, ColumnarSeries] = {}
    for name in sorted(KNOWN_ASSETS):
        try:
            close = _in_window(_load_ohlcv(name), from_date, to_date)["close"]
        except Exception:
            continue  # a market without data has no line
        returns = cumulative_return(close).to_frame("close")
        if downsample == "view":
            returns = lttb_ohlcv(returns.dropna(), threshold=3_000)
        series[name] = series_to_columnar(returns["close"], "value")
    return CumulativeReturnsResponse(
        from_date=from_date, to_date=to_date, series=series
    )


@router.get("/{asset}/return-distribution", response_model=ReturnDistributionResponse)
def get_return_distribution(
    asset: str = Depends(get_asset_or_404),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
    bins: int = Query(40, ge=5, le=200),
) -> ReturnDistributionResponse:
    """Histogram, mean and median of the daily price returns of every bar."""
    from src.research.market_stats import return_distribution  # noqa: PLC0415

    ohlcv = _in_window(_load_ohlcv(asset), from_date, to_date)
    result = return_distribution(ohlcv["close"], bins)
    return ReturnDistributionResponse(
        asset=asset,
        from_date=ohlcv.index[0].date().isoformat() if len(ohlcv) else "",
        to_date=ohlcv.index[-1].date().isoformat() if len(ohlcv) else "",
        n=result.n,
        edges=result.edges,
        counts=result.counts,
        mean=result.mean,
        median=result.median,
    )


@router.get("/{asset}/ohlcv", response_model=OhlcvResponse)
def get_ohlcv(
    asset: str = Depends(get_asset_or_404),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
    downsample: str | None = Query(None),
) -> OhlcvResponse:
    """OHLCV data in columnar format. ?downsample=view applies LTTB to ≤3,000 bars."""
    ohlcv = _in_window(_load_ohlcv(asset), from_date, to_date)

    bars_original = len(ohlcv)
    did_downsample = False

    if downsample == "view" and bars_original > 3_000:
        ohlcv = lttb_ohlcv(ohlcv, threshold=3_000)
        did_downsample = True

    cols = [c for c in ["open", "high", "low", "close", "volume"] if c in ohlcv.columns]
    data = df_to_columnar(ohlcv[cols])

    from_str = ohlcv.index[0].date().isoformat() if len(ohlcv) else ""
    to_str = ohlcv.index[-1].date().isoformat() if len(ohlcv) else ""

    return OhlcvResponse(
        asset=asset,
        from_date=from_str,
        to_date=to_str,
        bars=len(ohlcv),
        bars_original=bars_original,
        downsampled=did_downsample,
        data=data,
    )


@router.get("/{asset}/summary", response_model=AssetSummaryResponse)
def get_asset_summary(
    asset: str = Depends(get_asset_or_404),
    from_date: str | None = Query(None),
    to_date: str | None = Query(None),
) -> AssetSummaryResponse:
    """Headline metrics for one asset: last price, returns, vol, bar count."""
    from src.core.config import Config  # noqa: PLC0415
    from src.data.acquisition_qc import stored_qc  # noqa: PLC0415

    ohlcv = _in_window(_load_ohlcv(asset), from_date, to_date)
    return _compute_summary(asset, ohlcv, stored_qc(asset, Config.load()))
