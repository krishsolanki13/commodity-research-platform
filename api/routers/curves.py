"""
Commodity intelligence routes — Phase 2 backend (M08-M13).

Exposes FuturesCurveBuilder and TermStructureAnalyzer via HTTP.
These backend modules are complete and tested (186 backend tests).
This file wires them into the FastAPI shell for the first time.

Endpoints:
  GET /api/curves/available              → assets with contract Parquet data
  GET /api/curves/{asset}/snapshot       → latest forward curve + analytics
  GET /api/curves/{asset}/history        → monthly term-structure history
  GET /api/curves/{asset}/valid-dates    -> dates with a valid carry chain

A date without a valid chain is a 200 answer that says why, never a curve
and never a 404.

NaN fields: TermStructureSnapshot floats are math.nan when < 2 contracts
available. @field_serializer on Pydantic models converts to JSON null.

ADR-001: basis uses continuous close as pseudo-spot proxy. DataLoader
provides continuous close; it never enters the TermStructureAnalyzer
alongside contract data. Dashboard is the only orchestration point.

Note: FuturesCurveBuilder takes config: Config (creates ContractDataLoader
internally). It does not accept contract_loader= — that keyword was incorrect
relative to the Phase 2 API and is intentionally not used here.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from api.curve_coverage import get_valid_chain_dates
from api.dependencies import get_data_loader
from api.models import (
    CurveAvailableResponse,
    CurveHistoryResponse,
    CurvePointResponse,
    CurveValidDatesResponse,
    FuturesCurveResponse,
    TermStructureSnapshotSummary,
)
from src.data.expiry_calendar import FIRST_YEAR, LAST_YEAR, CalendarRangeError

if TYPE_CHECKING:
    from src.data.loader import DataLoader

router = APIRouter(prefix="/api/curves", tags=["commodity-intelligence"])


def _require_calendar_date(day: date, name: str) -> None:
    """Answer 422 for a date whose expiries the holiday rules do not cover."""
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{name} {day} is outside the years covered by the expiry "
                f"calendar ({FIRST_YEAR} to {LAST_YEAR})"
            ),
        )


@router.get("/available", response_model=CurveAvailableResponse)
async def get_available_assets() -> CurveAvailableResponse:
    """Return list of assets with processed Parquet contract data.

    Calls FuturesCurveBuilder.available_assets() which checks
    data/processed/contracts/{asset}/ for Parquet files.
    """
    from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415

    builder = FuturesCurveBuilder(Config.load())
    try:
        assets = builder.available_assets()
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to list available assets: {exc}",
        ) from exc
    return CurveAvailableResponse(assets=assets)


@router.get("/{asset}/snapshot", response_model=FuturesCurveResponse)
async def get_curve_snapshot(
    asset: str,
    n_contracts: int = Query(default=6, ge=1, le=12),
    observation_date: str | None = Query(
        default=None,
        description="ISO date for historical snapshot, e.g. 2025-01-01. "
        "Defaults to the last date with a valid chain when absent.",
    ),
    data_loader: DataLoader = Depends(get_data_loader),  # noqa: B008
) -> FuturesCurveResponse:
    """Construct the forward curve for {asset}.

    Without observation_date the last date with a valid chain is used. A date
    without a valid chain gives chain_status no_valid_chain and no points.
    continuous_close: from DataLoader for basis (ADR-001 pseudo-basis).
    If continuous data is unavailable, basis fields are NaN → null.
    """
    from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
    from src.commodity.term_structure import TermStructureAnalyzer  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415

    builder = FuturesCurveBuilder(Config.load())
    analyzer = TermStructureAnalyzer()

    available = builder.available_assets()
    if asset not in available:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Asset '{asset}' has no processed contract data. "
                f"Available: {available}"
            ),
        )

    valid_dates, _ = get_valid_chain_dates(asset)
    first_valid = str(valid_dates[0]) if valid_dates else None
    last_valid = str(valid_dates[-1]) if valid_dates else None

    if observation_date is not None:
        try:
            obs_date = date.fromisoformat(observation_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid observation_date format: {exc}. "
                f"Expected ISO date, e.g. 2025-01-01.",
            ) from exc
        _require_calendar_date(obs_date, "observation_date")
    else:
        obs_date = valid_dates[-1] if valid_dates else date.today()

    try:
        curve = builder.build(
            asset=asset,
            observation_date=obs_date,
            n_contracts=n_contracts,
        )
    except CalendarRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Curve build failed: {exc}"
        ) from exc

    if not curve.has_valid_chain:
        return FuturesCurveResponse(
            asset=asset,
            observation_date=str(obs_date),
            chain_status="no_valid_chain",
            reason=curve.chain_state,
            date=str(obs_date),
            first_valid_date=first_valid,
            last_valid_date=last_valid,
            regime=None,
            front_price=None,
            back_price=None,
            n_contracts=0,
            annualized_slope_pct=None,
            roll_yield_annualized=None,
            basis=None,
            basis_pct=None,
            points=[],
        )

    # Continuous close for basis — ADR-001 pseudo-basis
    continuous_close: float = float("nan")
    try:
        closes = data_loader.load(asset)["close"].dropna()
        continuous_close = float(closes[closes.index.date <= obs_date].iloc[-1])
    except Exception:
        pass  # basis fields will be NaN → serialized as null

    try:
        snapshot = analyzer.analyze(
            curve=curve,
            continuous_close=continuous_close,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {exc}") from exc

    points = [
        CurvePointResponse(
            ticker=cp.metadata.ticker,
            close=cp.close,
            vs_front=(
                cp.close / curve.front_price - 1.0 if curve.front_price > 0 else None
            ),
            days_to_delivery=cp.days_to_delivery,
            data_date=str(cp.data_date),
        )
        for cp in curve.points
    ]

    return FuturesCurveResponse(
        asset=asset,
        observation_date=str(snapshot.observation_date),
        chain_status="valid",
        date=str(obs_date),
        first_valid_date=first_valid,
        last_valid_date=last_valid,
        regime=str(snapshot.regime),  # TermStructureRegime is str,Enum
        front_price=snapshot.front_price,
        back_price=snapshot.back_price,
        n_contracts=snapshot.n_contracts,
        annualized_slope_pct=snapshot.annualized_slope_pct,
        roll_yield_annualized=snapshot.roll_yield_annualized,
        basis=snapshot.basis,
        basis_pct=snapshot.basis_pct,
        points=points,
    )


@router.get("/{asset}/history", response_model=CurveHistoryResponse)
async def get_curve_history(
    asset: str,
    from_date: str = Query(..., description="ISO date, e.g. 2023-01-01"),
    to_date: str = Query(..., description="ISO date, e.g. 2026-07-16"),
    n_contracts: int = Query(default=6, ge=1, le=12),
    data_loader: DataLoader = Depends(get_data_loader),  # noqa: B008
) -> CurveHistoryResponse:
    """Return monthly TermStructureSnapshots for {asset} over a date range.

    Sampling: first business day of each month between from_date and to_date.
    For a 5-year window: ~60 snapshots. For 1 year: ~12 snapshots.
    curve.points is omitted from history (too large); use /snapshot for that.
    """
    from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
    from src.commodity.term_structure import TermStructureAnalyzer  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415

    try:
        start = date.fromisoformat(from_date)
        end = date.fromisoformat(to_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"Invalid date format: {exc}"
        ) from exc

    if start >= end:
        raise HTTPException(
            status_code=422,
            detail="from_date must be strictly before to_date",
        )
    _require_calendar_date(start, "from_date")
    _require_calendar_date(end, "to_date")

    builder = FuturesCurveBuilder(Config.load())
    available = builder.available_assets()
    if asset not in available:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Asset '{asset}' has no processed contract data. "
                f"Available: {available}"
            ),
        )

    # Monthly sample dates — first business day of each month
    sample_dates: list[date] = []
    current = start.replace(day=1)
    while current <= end:
        bdate_range = pd.bdate_range(
            start=current,
            end=current + timedelta(days=10),
            freq="B",
        )
        if len(bdate_range) > 0:
            bd_date = bdate_range[0].date()
            if start <= bd_date <= end:
                sample_dates.append(bd_date)
        current = (
            current.replace(year=current.year + 1, month=1)
            if current.month == 12
            else current.replace(month=current.month + 1)
        )

    if not sample_dates:
        return CurveHistoryResponse(
            asset=asset,
            from_date=from_date,
            to_date=to_date,
            n_snapshots=0,
            n_dates=0,
            n_valid=0,
            snapshots=[],
        )

    try:
        curves = builder.build_historical_curves(
            asset=asset,
            dates=sample_dates,
            n_contracts=n_contracts,
        )
    except CalendarRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Historical curve build failed: {exc}",
        ) from exc

    # Continuous OHLCV for per-date basis (aligned to sorted curves)
    ohlcv_close: pd.Series = pd.Series(dtype=float)
    try:
        ohlcv = data_loader.load(asset)
        ohlcv_close = ohlcv["close"].dropna()
    except Exception:
        pass

    continuous_closes: list[float] = []
    for curve in curves:
        obs_date = curve.observation_date
        try:
            mask = ohlcv_close.index.date <= obs_date  # type: ignore[attr-defined]
            continuous_closes.append(
                float(ohlcv_close[mask].iloc[-1]) if mask.any() else float("nan")
            )
        except Exception:
            continuous_closes.append(float("nan"))

    analyzer = TermStructureAnalyzer()
    try:
        snapshots = analyzer.analyze_series(
            curves=curves,
            continuous_closes=continuous_closes,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Series analysis failed: {exc}",
        ) from exc

    summaries = []
    for curve, snap in zip(curves, snapshots, strict=True):
        if curve.has_valid_chain:
            summaries.append(
                TermStructureSnapshotSummary(
                    observation_date=str(snap.observation_date),
                    valid=True,
                    regime=str(snap.regime),
                    annualized_slope_pct=snap.annualized_slope_pct,
                    roll_yield_annualized=snap.roll_yield_annualized,
                    basis=snap.basis,
                    front_price=snap.front_price,
                    n_contracts=snap.n_contracts,
                )
            )
        else:
            summaries.append(
                TermStructureSnapshotSummary(
                    observation_date=str(curve.observation_date),
                    valid=False,
                    reason=curve.chain_state,
                    regime=None,
                    annualized_slope_pct=None,
                    roll_yield_annualized=None,
                    basis=None,
                    front_price=None,
                    n_contracts=0,
                )
            )
    valid_dates = [s.observation_date for s in summaries if s.valid]

    return CurveHistoryResponse(
        asset=asset,
        from_date=from_date,
        to_date=to_date,
        n_snapshots=len(summaries),
        n_dates=len(summaries),
        n_valid=len(valid_dates),
        first_valid_date=valid_dates[0] if valid_dates else None,
        last_valid_date=valid_dates[-1] if valid_dates else None,
        snapshots=summaries,
    )


@router.get("/{asset}/valid-dates", response_model=CurveValidDatesResponse)
def get_curve_valid_dates(asset: str) -> CurveValidDatesResponse:
    """Return every trading day on which {asset} has a valid carry chain."""
    from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415

    available = FuturesCurveBuilder(Config.load()).available_assets()
    if asset not in available:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Asset '{asset}' has no processed contract data. "
                f"Available: {available}"
            ),
        )

    valid, n_dates = get_valid_chain_dates(asset)
    return CurveValidDatesResponse(
        asset=asset,
        n_dates=n_dates,
        n_valid=len(valid),
        first_valid_date=str(valid[0]) if valid else None,
        last_valid_date=str(valid[-1]) if valid else None,
        dates=[str(day) for day in valid],
    )
