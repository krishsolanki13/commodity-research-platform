from __future__ import annotations

import datetime
import json
import math
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks

from api import state
from api.curve_coverage import raise_if_insufficient_curve_coverage
from api.exceptions import ApiError
from api.models import (
    BacktestLaunchRequest,
    SignalEvaluationData,
    TaskLaunchResponse,
    TaskStatusResponse,
)
from api.parameter_validation import validate_strategy_params

router = APIRouter(prefix="/api", tags=["backtests"])


def _build_full_pipeline(
    strategy: str, params: dict[str, Any], asset: str
) -> tuple[list[Any], Any]:
    """Return (indicators, signal_generator) for strategy + params.

    Mirrors _build_signal_pipeline() in signals.py — kept local to avoid
    cross-router imports. TD-M14-A equivalent: extract to pipeline_builder.py
    in a future housekeeping pass.
    """
    from src.research.momentum import Momentum  # noqa: PLC0415
    from src.research.moving_averages import EMA  # noqa: PLC0415
    from src.research.oscillators import RSI  # noqa: PLC0415
    from src.signal.breakout import DonchianBreakoutSignal  # noqa: PLC0415
    from src.signal.reversion import RSIReversionSignal  # noqa: PLC0415
    from src.signal.trend import EMACrossoverSignal, MomentumSignal  # noqa: PLC0415

    if strategy == "ema_crossover":
        fast = params.get("fast_period", 50)
        slow = params.get("slow_period", 200)
        return [EMA(period=fast), EMA(period=slow)], EMACrossoverSignal(
            fast_period=fast, slow_period=slow
        )

    if strategy == "momentum":
        lookback = params.get("lookback_period", 20)
        z_window = params.get("z_score_window", 63)
        return [Momentum(lookback=lookback)], MomentumSignal(
            lookback=lookback, z_score_window=z_window
        )

    if strategy == "rsi_reversion":
        period = params.get("period", 14)
        return [RSI(period=period)], RSIReversionSignal(period=period)

    if strategy == "donchian_breakout":
        ch_period = params.get("channel_period", 20)
        return [], DonchianBreakoutSignal(channel_period=ch_period)

    if strategy == "carry":
        from src.core.config import Config  # noqa: PLC0415
        from src.signal.carry import CarrySignal  # noqa: PLC0415

        return [], CarrySignal(
            config=Config.load(),
            threshold=params.get("threshold", 0.0),
            n_contracts=int(params.get("n_contracts", 4)),
        )

    if strategy == "wti_brent_spread":
        from src.core.config import Config  # noqa: PLC0415
        from src.signal.spread import WTIBrentSpreadSignal  # noqa: PLC0415

        if asset != "wti":
            raise ValueError(f"wti_brent_spread requires asset='wti', got '{asset}'")
        return [], WTIBrentSpreadSignal(
            config=Config.load(),
            lookback=int(params.get("lookback", 63)),
            threshold=float(params.get("threshold", 1.0)),
            gate=str(params.get("gate", "expanding")),
            gate_alpha=float(params.get("gate_alpha", 0.05)),
            gate_min_obs=int(params.get("gate_min_obs", 252)),
        )

    if strategy == "cot_positioning":
        from src.core.config import Config  # noqa: PLC0415
        from src.signal.cot import COTPositioningSignal  # noqa: PLC0415

        return [], COTPositioningSignal(
            config=Config.load(),
            upper_pct=float(params.get("upper_pct", 80.0)),
            lower_pct=float(params.get("lower_pct", 20.0)),
        )

    if strategy == "eia_inventory":
        from src.core.config import Config  # noqa: PLC0415
        from src.signal.eia import EIAInventorySignal  # noqa: PLC0415

        return [], EIAInventorySignal(
            config=Config.load(),
            threshold=float(params.get("threshold", 1.0)),
        )

    raise ApiError(
        code="UNKNOWN_STRATEGY",
        message=f"Strategy '{strategy}' is not registered.",
        status=400,
    )


def _api_eval_to_core(
    se: SignalEvaluationData,
    *,
    signal_name: str,
    asset: str,
    evaluation_start: datetime.date,
    evaluation_end: datetime.date,
) -> Any:
    """Convert API SignalEvaluationData → core SignalEvaluation dataclass.

    evaluation_window maps to ic_rolling_window. ic_band and computed_at are
    API-only fields and are not stored on the dataclass (they remain in
    params.json via _persist_signal_evaluation).
    """
    from src.core.types import SignalEvaluation  # noqa: PLC0415

    def _f(v: float | None) -> float:
        return float("nan") if v is None else v

    ic_decay: dict[int, float] = {}
    for e in se.decay:
        if e.ic is None or (isinstance(e.ic, float) and math.isnan(e.ic)):
            continue
        ic_decay[e.horizon] = e.ic

    return SignalEvaluation(
        signal_name=signal_name,
        asset=asset,
        ic=_f(se.ic),
        icir=_f(se.icir),
        ic_decay=ic_decay,
        turnover=_f(se.turnover),
        ic_rolling_window=se.evaluation_window,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
    )


def _persist_signal_evaluation(
    cfg: Any,
    run_id: str,
    se_data: SignalEvaluationData | None,
) -> None:
    """Write signal_evaluation into params.json after RunManager.save().

    RunManager only serialises BacktestMetadata — signal_evaluation lives on
    BacktestResult and is not written by save(). The API layer patches
    params.json so GET /api/runs/{id} can return the IC Gate payload.
    """
    params_path = Path(cfg.paths["runs"]) / run_id / "params.json"
    params = json.loads(params_path.read_text(encoding="utf-8"))
    params["signal_evaluation"] = se_data.model_dump() if se_data is not None else None
    params_path.write_text(json.dumps(params, indent=2), encoding="utf-8")


def _run_backtest_task(polling_run_id: str, request: BacktestLaunchRequest) -> None:
    """Background task: full research pipeline for one asset."""
    try:
        state.update(polling_run_id, "running")

        from src.backtesting.engine import VectorizedBacktester  # noqa: PLC0415
        from src.backtesting.run_manager import RunManager  # noqa: PLC0415
        from src.backtesting.run_record import (  # noqa: PLC0415
            build_run_record,
            gate_status_of,
        )
        from src.backtesting.sizing import (  # noqa: PLC0415
            FixedNotionalSizer,
            VolatilityScaledSizer,
        )
        from src.core.config import Config  # noqa: PLC0415
        from src.data.loader import DataLoader  # noqa: PLC0415
        from src.performance.report import PerformanceEngine  # noqa: PLC0415
        from src.research.feature_frame import FeatureFrame  # noqa: PLC0415
        from src.research.pipeline import FeaturePipeline  # noqa: PLC0415
        from src.signal.entry_rules import resolve_entry_rule  # noqa: PLC0415
        from src.signal.position import PositionSignalConstructor  # noqa: PLC0415

        cfg = Config.load()
        cfg.costs = {
            **cfg.costs,
            "default_commission_usd": request.commission_per_trade,
            "default_slippage_ticks": request.slippage_ticks,
        }

        start = (
            datetime.date.fromisoformat(request.from_date)
            if request.from_date
            else None
        )
        end = datetime.date.fromisoformat(request.to_date) if request.to_date else None
        ohlcv = DataLoader(cfg).load(request.asset, start=start, end=end)

        indicators, signal_gen = _build_full_pipeline(
            request.strategy, request.params, request.asset
        )
        if indicators:
            feature_frame = FeaturePipeline(indicators).compute(
                ohlcv, asset=request.asset
            )
        else:
            feature_frame = FeatureFrame(ohlcv, feature_specs=[], asset=request.asset)

        raw_signal = signal_gen.generate(feature_frame)

        # Prefer client-provided IC Gate evaluation. None = IC Gate override
        # (or absent field) — persist null and skip recompute so override is
        # visible on the Signal Quality tab.
        se_data = request.signal_evaluation
        if se_data is not None:
            eval_start = ohlcv.index[0].date()
            eval_end = ohlcv.index[-1].date()
            signal_evaluation = _api_eval_to_core(
                se_data,
                signal_name=signal_gen.name,
                asset=request.asset,
                evaluation_start=eval_start,
                evaluation_end=eval_end,
            )
        else:
            signal_evaluation = None

        rule = resolve_entry_rule(request.strategy, request.params)
        pos_signal = PositionSignalConstructor().build(
            raw_signal,
            entry=rule.entry_long,
            exit=rule.exit,
            entry_short=rule.entry_short,
        )

        sizer: VolatilityScaledSizer | FixedNotionalSizer
        if (
            request.sizing_method == "volatility_scaled"
            and request.target_annual_vol is not None
        ):
            sizer = VolatilityScaledSizer(target_annual_vol=request.target_annual_vol)
        else:
            sizer = FixedNotionalSizer(notional_usd=request.notional_usd)

        backtester = VectorizedBacktester(
            asset=request.asset,
            strategy_name=request.strategy,
            signal_name=signal_gen.name,
            config=cfg,
            parameters=request.params,
            initial_capital_usd=request.initial_capital,
            sizer=sizer,
        )
        backtest_result = backtester.run(pos_signal, ohlcv)
        backtest_result.signal_evaluation = signal_evaluation
        backtest_result.gate_status = gate_status_of(signal_gen)
        backtest_result.metadata = replace(
            backtest_result.metadata,
            **build_run_record(
                backtest_result.metadata,
                config=cfg,
                ohlcv=ohlcv,
                rule=rule,
                signal_gen=signal_gen,
                ic_gate_override=se_data is None,
            ),
        )

        perf_report = PerformanceEngine().compute(backtest_result)

        # EM14 / TD-FEP-PORTFOLIO-RACE: do not report complete until artifacts
        # (and the SQLite index upsert) are on disk. Carry on MAX is slow enough
        # that a launch-time poll_ id vs save-time run_id gap used to 404
        # GET /api/runs/{stripped_poll_id} immediately after "complete".
        state.update(polling_run_id, "persisting")
        run_manager = RunManager(cfg)
        run_manager.save(backtest_result)
        run_manager.save_metrics(backtest_result.run_id, perf_report)
        _persist_signal_evaluation(cfg, backtest_result.run_id, se_data)

        state.set_artifact_id(polling_run_id, backtest_result.run_id)

        executed_at = (
            datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")
        )
        state.update(polling_run_id, "complete", executed_at=executed_at)

    except Exception as e:
        state.update(
            polling_run_id,
            "failed",
            error=f"{type(e).__name__}: {e}\n{traceback.format_exc()[:800]}",
        )


@router.post("/backtests", response_model=TaskLaunchResponse, status_code=202)
def launch_backtest(
    request: BacktestLaunchRequest,
    background_tasks: BackgroundTasks,
) -> TaskLaunchResponse:
    """Launch a backtest asynchronously. Returns polling run_id immediately.

    signal_evaluation: null is accepted without error — gate
    enforcement is client-side doctrine only (ADR-007).
    """
    validate_strategy_params(request.strategy, request.params)
    n_contracts = int(request.params.get("n_contracts", 4))
    raise_if_insufficient_curve_coverage(
        request.strategy,
        request.asset,
        request.from_date,
        n_contracts=n_contracts,
    )

    ts = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    polling_run_id = f"poll_{ts}_{request.strategy}_{request.asset}"
    state.register(polling_run_id)
    background_tasks.add_task(_run_backtest_task, polling_run_id, request)
    return TaskLaunchResponse(run_id=polling_run_id, status="queued")


@router.get("/backtests/{run_id}/status", response_model=TaskStatusResponse)
def get_backtest_status(run_id: str) -> TaskStatusResponse:
    """Poll task status. Returns queued|running|persisting|complete|failed.

    Once artifacts are written, run_id is the on-disk artifact id (not the
    poll_ launch id) so the client can navigate to GET /api/runs/{id}.
    """
    task = state.get(run_id)
    if task is None:
        raise ApiError(
            code="RUN_NOT_FOUND",
            message=f"Run '{run_id}' not found.",
            status=404,
        )
    artifact_id = state.get_artifact_id(run_id)
    return TaskStatusResponse(
        run_id=artifact_id or run_id,
        status=task["status"],
        error=task.get("error"),
        executed_at=task.get("executed_at"),
    )
