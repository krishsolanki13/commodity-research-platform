from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal, cast

import pandas as pd
from fastapi import APIRouter, Query

from api import state
from api.exceptions import ApiError
from api.models import (
    AlignedRunSeries,
    CompareRequest,
    CompareResponse,
    CompareRunSummary,
    DeleteResponse,
    ProvenanceInfo,
    RegimeAttributionResponse,
    RegimeMetricsResponse,
    RunDetailResponse,
    RunListItem,
    RunListResponse,
    SeriesResponse,
    SignalEvaluationData,
    TradeRecord,
    TradesPageResponse,
    TradeStats,
    series_to_columnar,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/runs", tags=["runs"])


def _runs_dir() -> Path:
    from src.core.config import Config  # noqa: PLC0415

    cfg = Config.load()
    return Path(cfg.paths["runs"])


def _load_params(run_dir: Path) -> dict[str, Any]:
    p = run_dir / "params.json"
    if not p.exists():
        return {}
    return cast(dict[str, Any], json.loads(p.read_text()))


def _load_metrics(run_dir: Path) -> dict[str, float | None] | None:
    p = run_dir / "metrics.json"
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text())
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Run Explorer: skipping corrupted metrics file %s — %s",
            p,
            exc,
        )
        return None
    metrics: dict[str, float | None] = {}
    for section in ("scalar_metrics", "signal_metrics"):
        for k, v in raw.get(section, {}).items():
            metrics[k] = float(v) if v is not None else None
    trade_stats = raw.get("trade_statistics", {})
    if "n_trades" in trade_stats:
        metrics["n_trades"] = float(trade_stats["n_trades"])
    return metrics


def _param_date(params: dict[str, Any], start: bool) -> str:
    if start:
        val = params.get("data_start") or params.get("from_date", "")
    else:
        val = params.get("data_end") or params.get("to_date", "")
    return str(val) if val else ""


def _trade_direction(val: object) -> Literal["long", "short"]:
    if val in ("long", "short"):
        return val  # type: ignore[return-value]
    if val in (1, 1.0, "1"):
        return "long"
    if val in (-1, -1.0, "-1"):
        return "short"
    return "long"


_ROLLING_SERIES = ("rolling_sharpe_63", "rolling_drawdown")


def _load_run_series(run_dir: Path, name: str) -> pd.Series:
    """Load a stored series, or compute a rolling one from the stored ones."""
    if name not in _ROLLING_SERIES:
        return _load_parquet_series(run_dir, name)
    from src.performance.rolling import rolling_series  # noqa: PLC0415

    pnl = _load_parquet_series(run_dir, "pnl")
    equity = _load_parquet_series(run_dir, "equity_curve")
    return rolling_series(pnl, equity)[name]


def _load_parquet_series(run_dir: Path, name: str) -> pd.Series:
    """Load a single-column parquet artifact as a Series."""
    parquet_map = {
        "equity_curve": "equity_curve.parquet",
        "pnl": "pnl_series.parquet",
        "positions": "positions.parquet",
    }
    fname = parquet_map.get(name)
    if fname is None:
        raise ApiError(
            code="INVALID_SERIES_NAME",
            message=(
                f"Series '{name}' is not valid. Use: equity_curve, pnl, positions, "
                f"{', '.join(_ROLLING_SERIES)}."
            ),
            status=400,
        )
    path = run_dir / fname
    if not path.exists():
        raise ApiError(
            code="SERIES_NOT_FOUND",
            message=f"Series '{name}' not found for this run.",
            status=404,
        )
    df = pd.read_parquet(path)
    col = df.columns[0]
    return df[col]


def _list_all_runs(
    strategy: str | None = None,
    asset: str | None = None,
    sort_by: str = "executed_at",
    sort_order: str = "desc",
) -> list[dict[str, Any]]:
    """List runs from SQLite index. Falls back to disk scan if index empty."""
    from src.data.run_index import backfill_from_disk, query_runs  # noqa: PLC0415

    rd = _runs_dir()
    results = query_runs(
        strategy=strategy,
        asset=asset,
        limit=None,
        runs_dir=rd,
        sort_by=sort_by,
        sort_order=sort_order,
    )

    if not results:
        logger.info("Run index empty — backfilling from disk...")
        backfill_from_disk(rd)
        results = query_runs(
            strategy=strategy,
            asset=asset,
            limit=None,
            runs_dir=rd,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    return results


def _stored_ic_se(row: dict[str, Any]) -> float | None:
    """Read the standard error of the IC from the metrics kept in the index."""
    try:
        signal = json.loads(row.get("metrics_json") or "{}").get("signal_metrics")
        value = (signal or {}).get("ic_se")
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _build_provenance(params: dict[str, Any]) -> ProvenanceInfo:
    """Extract provenance from params.json BacktestMetadata fields."""
    git_sha = params.get("git_sha") or params.get("git_commit_hash", "unknown")
    return ProvenanceInfo(
        git_sha=str(git_sha)[:8],
        dirty_flag=bool(params.get("dirty_flag", False)),
        package_versions=params.get("package_versions", {}),
    )


@router.get("", response_model=RunListResponse)
def list_runs(
    strategy: str | None = Query(None),
    asset: str | None = Query(None),
    sort: str | None = Query(None),
    order: str | None = Query(None),
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> RunListResponse:
    """List all completed backtest runs with headline metrics."""
    all_runs = _list_all_runs(
        strategy=strategy,
        asset=asset,
        sort_by=sort or "executed_at",
        sort_order=order or "desc",
    )

    items: list[RunListItem] = []
    for r in all_runs:
        if q and q.lower() not in str(r["run_id"]).lower():
            continue

        task = state.get(r["run_id"])
        status = task["status"] if task else "complete"
        n_trades = r.get("n_trades")
        items.append(
            RunListItem(
                run_id=r["run_id"],
                asset=r.get("asset") or "",
                strategy=r.get("strategy") or "",
                status=status,
                from_date=r.get("from_date") or "",
                to_date=r.get("to_date") or "",
                sharpe=r.get("sharpe"),
                max_drawdown=r.get("max_drawdown"),
                total_return=r.get("total_return"),
                cagr=r.get("cagr"),
                win_rate=r.get("win_rate"),
                n_trades=int(n_trades) if n_trades is not None else None,
                ic=r.get("ic"),
                ic_se=_stored_ic_se(r),
                ic_band=r.get("ic_band"),
                executed_at=r.get("executed_at") or r["run_id"],
            )
        )

    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start : start + page_size]

    return RunListResponse(
        runs=page_items,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{run_id}", response_model=RunDetailResponse)
def get_run_detail(run_id: str) -> RunDetailResponse:
    """Full run detail: params, metrics, provenance."""
    artifact_id = state.get_artifact_id(run_id) or run_id
    run_dir = _runs_dir() / artifact_id
    if not run_dir.exists():
        raise ApiError(
            code="RUN_NOT_FOUND",
            message=f"Run '{run_id}' not found.",
            status=404,
        )
    params = _load_params(run_dir)
    metrics = _load_metrics(run_dir) or {}
    provenance = _build_provenance(params)

    raw_se = params.get("signal_evaluation")
    signal_evaluation: SignalEvaluationData | None
    if raw_se is None:
        signal_evaluation = None
    else:
        signal_evaluation = SignalEvaluationData.model_validate(raw_se)

    return RunDetailResponse(
        run_id=artifact_id,
        asset=params.get("asset", ""),
        strategy=params.get("strategy_name") or params.get("strategy", ""),
        status="complete",
        from_date=_param_date(params, start=True),
        to_date=_param_date(params, start=False),
        params=params,
        metrics=metrics,
        provenance=provenance,
        signal_evaluation=signal_evaluation,
    )


@router.get("/{run_id}/series/{name}", response_model=SeriesResponse)
def get_run_series(run_id: str, name: str) -> SeriesResponse:
    """Return one series of a run.

    equity_curve, pnl and positions are stored. rolling_sharpe_63 and
    rolling_drawdown are computed from them on every bar; the drawdown is the one
    from the highest equity so far, not of a window.
    """
    artifact_id = state.get_artifact_id(run_id) or run_id
    run_dir = _runs_dir() / artifact_id
    if not run_dir.exists():
        raise ApiError(
            code="RUN_NOT_FOUND",
            message=f"Run '{run_id}' not found.",
            status=404,
        )
    series = _load_run_series(run_dir, name)
    return SeriesResponse(
        run_id=artifact_id,
        name=name,  # type: ignore[arg-type]
        data=series_to_columnar(series, col_name="value"),
    )


@router.get("/{run_id}/trades", response_model=TradesPageResponse)
def get_run_trades(
    run_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    direction: str | None = Query(None),
    force_closed: bool | None = Query(None),
) -> TradesPageResponse:
    """Paginated trade log for a run.

    stats covers every trade that passes the filters, whatever the page. Without
    a filter it equals the trade metrics of the run.
    """
    from src.performance.metrics import trade_averages  # noqa: PLC0415

    artifact_id = state.get_artifact_id(run_id) or run_id
    run_dir = _runs_dir() / artifact_id
    if not run_dir.exists():
        raise ApiError(
            code="RUN_NOT_FOUND",
            message=f"Run '{run_id}' not found.",
            status=404,
        )

    trades_path = run_dir / "trades.parquet"
    if not trades_path.exists():
        return TradesPageResponse(
            run_id=artifact_id,
            trades=[],
            page=page,
            page_size=page_size,
            total=0,
            stats=TradeStats(
                n_trades=0,
                avg_duration_bars=None,
                avg_win=None,
                avg_loss=None,
                largest_win=None,
                largest_loss=None,
            ),
        )

    df = pd.read_parquet(trades_path)

    # Parquet stores direction as int64 (1/-1/0); normalize before filter + response.
    if "direction" in df.columns:
        mapped = df["direction"].map({1: "long", -1: "short", 0: "flat"})
        df = df.copy()
        df["direction"] = mapped.where(mapped.notna(), df["direction"])

    if direction is not None and "direction" in df.columns:
        df = df[df["direction"] == direction]
    if force_closed is not None and "force_closed" in df.columns:
        df = df[df["force_closed"] == force_closed]

    total = len(df)
    start = (page - 1) * page_size
    page_df = df.iloc[start : start + page_size]

    trades: list[TradeRecord] = []
    for _, row in page_df.iterrows():
        trades.append(
            TradeRecord(
                direction=_trade_direction(row.get("direction", "long")),
                entry_date=str(row.get("entry_date", "")),
                exit_date=str(row.get("exit_date", "")),
                entry_price=float(row.get("entry_price", 0)),
                exit_price=float(row.get("exit_price", 0)),
                duration_bars=int(row.get("duration_bars", 0)),
                gross_pnl=float(row.get("gross_pnl", 0)),
                cost=float(row.get("transaction_cost", row.get("cost", 0))),
                net_pnl=float(row.get("net_pnl", 0)),
                return_pct=float(row.get("return_pct", 0)),
                force_closed=bool(row.get("force_closed", False)),
            )
        )

    # The log of a run without trades has no columns
    averages = trade_averages(
        df["net_pnl"].tolist() if total else [],
        df["duration_bars"].tolist() if total else [],
    )
    return TradesPageResponse(
        run_id=artifact_id,
        trades=trades,
        page=page,
        page_size=page_size,
        total=total,
        stats=TradeStats(**asdict(averages)),
    )


def _difference(
    metrics: dict[str, float | None], first: dict[str, float | None]
) -> dict[str, float | None]:
    """Return each metric minus that of the first run, None where one is missing."""
    result: dict[str, float | None] = {}
    for name in metrics.keys() | first.keys():
        value, base = metrics.get(name), first.get(name)
        result[name] = None if value is None or base is None else value - base
    return result


@router.post("/compare", response_model=CompareResponse)
def compare_runs(request: CompareRequest) -> CompareResponse:
    """Compare multiple runs: aligned equity curves + metric matrix."""
    rd = _runs_dir()
    summaries: list[CompareRunSummary] = []
    series_list: list[AlignedRunSeries] = []
    equity_series: dict[str, pd.Series] = {}

    for run_id in request.ids:
        artifact_id = state.get_artifact_id(run_id) or run_id
        run_dir = rd / artifact_id
        if not run_dir.exists():
            raise ApiError(
                code="RUN_NOT_FOUND",
                message=f"Run '{run_id}' not found.",
                status=404,
            )
        params = _load_params(run_dir)
        metrics = _load_metrics(run_dir) or {}
        summaries.append(
            CompareRunSummary(
                run_id=artifact_id,
                asset=params.get("asset", ""),
                strategy=params.get("strategy_name") or params.get("strategy", ""),
                params=params,
                metrics=metrics,
                metrics_vs_first=_difference(
                    metrics, summaries[0].metrics if summaries else metrics
                ),
                from_date=_param_date(params, start=True),
                to_date=_param_date(params, start=False),
            )
        )

        ec_path = run_dir / "equity_curve.parquet"
        if ec_path.exists():
            ec_df = pd.read_parquet(ec_path)
            equity_series[artifact_id] = ec_df.iloc[:, 0]

    if len(equity_series) >= 2:
        common_idx = equity_series[list(equity_series.keys())[0]].index
        for s in equity_series.values():
            common_idx = common_idx.intersection(s.index)
        intersection_from = (
            common_idx[0].date().isoformat() if len(common_idx) else None
        )
        intersection_to = common_idx[-1].date().isoformat() if len(common_idx) else None
        intersection_bars = len(common_idx) if len(common_idx) else None

        for rid, s in equity_series.items():
            aligned = s.loc[common_idx]
            start_val = aligned.iloc[0] if len(aligned) else 1.0
            normalized = (aligned / start_val - 1.0) * 100.0
            series_list.append(
                AlignedRunSeries(
                    run_id=rid,
                    equity_normalized=series_to_columnar(normalized, "value"),
                )
            )
    else:
        intersection_from = None
        intersection_to = None
        intersection_bars = None

    assets = [s.asset for s in summaries]
    mixed_assets = len(set(assets)) > 1

    return CompareResponse(
        runs=summaries,
        aligned_series=series_list,
        intersection_from=intersection_from,
        intersection_to=intersection_to,
        intersection_bars=intersection_bars,
        mixed_assets=mixed_assets,
    )


@router.get("/{run_id}/regime-attribution")
async def get_regime_attribution(
    run_id: str,
    n_contracts: int = Query(default=4, ge=1, le=12),
) -> RegimeAttributionResponse:
    """Compute regime-conditional performance attribution for a completed run.

    Loads run artifacts via RunManager.load_run(), reconstructs the data
    needed by RegimeAttributionEngine, and returns per-regime metrics.
    On-demand — not cached in run artifacts. NaN → null for regimes with
    < 20 trading days.
    """
    import math as _math  # noqa: PLC0415
    import types as _types  # noqa: PLC0415

    from src.analytics.regime_attribution import (  # noqa: PLC0415
        RegimeAttributionEngine,
    )
    from src.backtesting.run_manager import RunManager  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415
    from src.core.provenance import as_json_fields  # noqa: PLC0415

    config = Config.load("config/")
    manager = RunManager(config)

    try:
        artifact = manager.load_run(run_id)
    except Exception as exc:
        raise ApiError(
            code="RUN_NOT_FOUND",
            message=f"Run '{run_id}' not found: {exc}",
            status=404,
        ) from exc

    # Reconstruct a proxy object from the artifact dict so the engine
    # can use getattr() as designed. Trades DataFrame → list of SimpleNamespace.
    params = artifact.get("params", {})
    trades_df = artifact.get("trades")

    trade_list = []
    if trades_df is not None and len(trades_df) > 0:
        for _, row in trades_df.iterrows():
            trade_list.append(
                _types.SimpleNamespace(
                    entry_date=row.get("entry_date"),
                    net_pnl=row.get("net_pnl", 0.0),
                )
            )

    class _RunProxy:
        pass

    proxy = _RunProxy()
    proxy.run_id = params.get("run_id", run_id)
    # Prefer strategy_name (BacktestMetadata), fall back to strategy
    proxy.strategy_name = params.get("strategy_name") or params.get(
        "strategy", "unknown"
    )
    proxy.asset = params.get("asset", run_id.split("_")[-1])
    proxy.pnl_series = artifact.get("pnl_series")
    proxy.equity_curve = artifact.get("equity_curve")
    proxy.trades = trade_list

    asset = proxy.asset
    engine = RegimeAttributionEngine(config)
    try:
        report = engine.compute(
            backtest_result=proxy,
            asset=asset,
            n_contracts=n_contracts,
        )
    except Exception as exc:
        raise ApiError(
            code="COMPUTATION_ERROR",
            message=f"Regime attribution failed: {exc}",
            status=500,
        ) from exc

    def _safe(v: object) -> object:
        if isinstance(v, float) and _math.isnan(v):
            return None
        return v

    regime_metrics_resp = {
        regime_str: RegimeMetricsResponse(
            regime=m.regime,
            n_days=m.n_days,
            coverage=m.coverage,
            sharpe=_safe(m.sharpe),
            total_return=_safe(m.total_return),
            max_drawdown=_safe(m.max_drawdown),
            n_trades=m.n_trades,
            win_rate=_safe(m.win_rate),
        )
        for regime_str, m in report.regime_metrics.items()
    }

    return RegimeAttributionResponse(
        run_id=report.run_id,
        asset=report.asset,
        strategy_name=report.strategy_name,
        n_contracts=report.n_contracts,
        computation_date=str(report.computation_date),
        regime_metrics=regime_metrics_resp,
        regime_coverage=report.regime_coverage,
        dominant_regime=report.dominant_regime,
        total_days_with_regime=report.total_days_with_regime,
        total_days_in_run=report.total_days_in_run,
        **as_json_fields(report),
    )


@router.delete("/{run_id}", response_model=DeleteResponse)
def delete_run(run_id: str) -> DeleteResponse:
    """Delete a run's artifacts from disk."""
    from src.backtesting.run_manager import RunManager  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415

    artifact_id = state.get_artifact_id(run_id) or run_id
    cfg = Config.load()
    rm = RunManager(cfg)

    try:
        rm.delete_run(artifact_id)
    except Exception as e:
        raise ApiError(
            code="DELETE_FAILED",
            message=f"Could not delete run '{artifact_id}': {e}",
            status=500,
        ) from e

    return DeleteResponse(deleted=True, run_id=artifact_id)
