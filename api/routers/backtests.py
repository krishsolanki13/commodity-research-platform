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
    SignalEvaluateRequest,
    SignalEvaluationData,
    TaskLaunchResponse,
    TaskStatusResponse,
)
from api.parameter_validation import validate_strategy_params
from api.routers.signals import _evaluate_signal_sync
from src.core.ids import time_stamped_id

router = APIRouter(prefix="/api", tags=["backtests"])


def _evaluate_window(request: BacktestLaunchRequest) -> SignalEvaluationData | None:
    """Evaluate the signal on the requested window, or return None without one.

    The numbers come from the function behind POST /api/signals/evaluate. An
    error is left to the caller, so the job fails with its reason.
    """
    if request.evaluation_window is None:
        return None
    response = _evaluate_signal_sync(
        SignalEvaluateRequest(
            asset=request.asset,
            strategy=request.strategy,
            params=request.params,
            from_date=request.evaluation_window.from_date,
            to_date=request.evaluation_window.to_date,
        )
    )
    return response.evaluation


def _api_eval_to_core(
    se: SignalEvaluationData,
    *,
    signal_name: str,
    asset: str,
) -> Any:
    """Convert API SignalEvaluationData → core SignalEvaluation dataclass.

    evaluation_window maps to ic_rolling_window, and the bars of the window give
    the evaluation dates. ic_band and computed_at are API-only fields and are not
    stored on the dataclass (they remain in params.json via
    _persist_signal_evaluation).

    Raises:
        ValueError: If the evaluation does not name its window.
    """
    from src.core.types import SignalEvaluation  # noqa: PLC0415

    if se.window is None:
        raise ValueError("the evaluation does not name its window")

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
        evaluation_start=datetime.date.fromisoformat(se.window.first_bar),
        evaluation_end=datetime.date.fromisoformat(se.window.last_bar),
        n_obs=se.n_obs,
        ic_se=se.ic_se,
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
    # Through JSON, so a number that is not defined is stored as null.
    params["signal_evaluation"] = (
        json.loads(se_data.model_dump_json()) if se_data is not None else None
    )
    params_path.write_text(json.dumps(params, indent=2), encoding="utf-8")


def _run_backtest_task(polling_run_id: str, request: BacktestLaunchRequest) -> None:
    """Background task: full research pipeline for one asset."""
    try:
        state.update(polling_run_id, "running")

        from src.backtesting.engine import VectorizedBacktester  # noqa: PLC0415
        from src.backtesting.pipeline_builder import (  # noqa: PLC0415
            build_pipeline_components,
        )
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
        from src.signal.parameters import entry_rule_for  # noqa: PLC0415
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

        # The gate comes before the backtest. Without a window there is no
        # evaluation, and the run records the override.
        se_data = _evaluate_window(request)

        indicators, signal_gen = build_pipeline_components(
            request.strategy, request.params, cfg
        )
        if indicators:
            feature_frame = FeaturePipeline(indicators).compute(
                ohlcv, asset=request.asset
            )
        else:
            feature_frame = FeatureFrame(ohlcv, feature_specs=[], asset=request.asset)

        raw_signal = signal_gen.generate(feature_frame)

        signal_evaluation = (
            _api_eval_to_core(se_data, signal_name=signal_gen.name, asset=request.asset)
            if se_data is not None
            else None
        )

        rule = entry_rule_for(request.strategy, request.params, cfg.strategies)
        pos_signal = PositionSignalConstructor().build(
            raw_signal,
            entry=rule.entry_long,
            exit=rule.exit,
            entry_short=rule.entry_short,
        )

        sizer: VolatilityScaledSizer | FixedNotionalSizer
        if request.sizing_method == "volatility_scaled":
            # Without a target the sizer's own default applies, as for a portfolio.
            sizer = (
                VolatilityScaledSizer()
                if request.target_annual_vol is None
                else VolatilityScaledSizer(target_annual_vol=request.target_annual_vol)
            )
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

    With evaluation_window the job evaluates the signal on that window first and
    stores the numbers with the run; an evaluation that fails fails the job.
    evaluation_window: null is accepted without error; gate enforcement is
    client-side doctrine only (ADR-007).
    """
    validate_strategy_params(request.strategy, request.params)
    n_contracts = int(request.params.get("n_contracts", 4))
    raise_if_insufficient_curve_coverage(
        request.strategy,
        request.asset,
        request.from_date,
        n_contracts=n_contracts,
    )
    if request.evaluation_window is not None:
        raise_if_insufficient_curve_coverage(
            request.strategy,
            request.asset,
            request.evaluation_window.from_date,
            n_contracts=n_contracts,
        )

    polling_run_id = f"poll_{time_stamped_id(request.strategy, request.asset)}"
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
