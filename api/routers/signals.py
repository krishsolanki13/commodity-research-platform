from __future__ import annotations

import concurrent.futures as _cf
import datetime
import logging
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.encoders import jsonable_encoder

from api.curve_coverage import raise_if_insufficient_curve_coverage
from api.exceptions import ApiError
from api.models import (
    DecayEntry,
    ParamSpec,
    RollingICResponse,
    SignalEvaluateRequest,
    SignalEvaluateResponse,
    SignalEvaluationData,
    SignalGenerateRequest,
    SignalGenerateResponse,
    StrategyCatalogResponse,
    StrategyMeta,
    series_to_columnar,
)

router = APIRouter(prefix="/api", tags=["signals"])
logger = logging.getLogger(__name__)


def _evaluate_with_timeout(fn, timeout_seconds: int = 120):
    """Run a sync callable with a hard timeout (evaluate is not async)."""
    with _cf.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(fn)
        try:
            return future.result(timeout=timeout_seconds)
        except _cf.TimeoutError:
            raise TimeoutError(
                f"Signal evaluation timed out after {timeout_seconds}s. "
                "Try a shorter date range (use 1Y–3Y instead of full history)."
            ) from None


def classify_ic_band(
    ic: float | None,
) -> Literal["strong", "weak_positive", "weak_inverse", "inverse_meaningful", "noise"]:
    """ADR-007 five-way IC classification."""
    if ic is None:
        return "noise"
    abs_ic = abs(ic)
    if abs_ic >= 0.05:
        return "strong" if ic > 0 else "inverse_meaningful"
    if abs_ic >= 0.02:
        return "weak_positive" if ic > 0 else "weak_inverse"
    return "noise"


def _load_strategy_catalog() -> list[StrategyMeta]:
    """Build strategy catalog from strategies.yaml defaults."""
    from pathlib import Path  # noqa: PLC0415

    import yaml  # noqa: PLC0415

    p = Path("config/strategies.yaml")
    raw: dict[str, Any] = yaml.safe_load(p.read_text()) if p.exists() else {}

    strategies = [
        StrategyMeta(
            name="ema_crossover",
            display_name="EMA Crossover",
            description=(
                "Long when fast EMA > slow EMA, short when fast EMA < slow EMA. "
                "Classic trend-following signal."
            ),
            params_schema=[
                ParamSpec(
                    name="fast_period",
                    kind="int",
                    default=50,
                    min=2,
                    max=200,
                    description="Fast EMA period",
                    unit="bars",
                ),
                ParamSpec(
                    name="slow_period",
                    kind="int",
                    default=200,
                    min=10,
                    max=500,
                    description="Slow EMA period",
                    unit="bars",
                ),
            ],
            default_params=raw.get("ema_crossover", {}),
        ),
        StrategyMeta(
            name="momentum",
            display_name="Momentum",
            description=(
                "Long when z-scored momentum is positive, short when negative. "
                "Cross-sectional momentum adapted for single-asset use."
            ),
            params_schema=[
                ParamSpec(
                    name="lookback_period",
                    kind="int",
                    default=20,
                    min=5,
                    max=252,
                    description="Momentum lookback",
                    unit="bars",
                ),
                ParamSpec(
                    name="z_score_window",
                    kind="int",
                    default=63,
                    min=10,
                    max=252,
                    description="Z-score window",
                    unit="bars",
                ),
                ParamSpec(
                    name="entry_threshold",
                    kind="float",
                    default=0.5,
                    min=0.0,
                    max=3.0,
                    description="Z-score beyond which a position opens",
                ),
                ParamSpec(
                    name="exit_threshold",
                    kind="float",
                    default=0.0,
                    min=0.0,
                    max=3.0,
                    description="Z-score at which an open position closes",
                ),
            ],
            default_params=raw.get("momentum", {}),
        ),
        StrategyMeta(
            name="rsi_reversion",
            display_name="RSI Reversion",
            description=(
                "Long when RSI is oversold, short when overbought. "
                "Mean-reversion signal using RSI oscillator."
            ),
            params_schema=[
                ParamSpec(
                    name="period",
                    kind="int",
                    default=14,
                    min=2,
                    max=50,
                    description="RSI period",
                    unit="bars",
                ),
                ParamSpec(
                    name="oversold_threshold",
                    kind="float",
                    default=30.0,
                    min=10.0,
                    max=45.0,
                    description="Oversold level",
                ),
                ParamSpec(
                    name="overbought_threshold",
                    kind="float",
                    default=70.0,
                    min=55.0,
                    max=90.0,
                    description="Overbought level",
                ),
                ParamSpec(
                    name="exit_level",
                    kind="float",
                    default=50.0,
                    min=10.0,
                    max=50.0,
                    description="RSI level that closes a long; mirrored for a short",
                ),
            ],
            default_params=raw.get("rsi_reversion", {}),
        ),
        StrategyMeta(
            name="donchian_breakout",
            display_name="Donchian Breakout",
            description=(
                "Long on upward channel breakout, short on downward breakout. "
                "Classic trend-following channel system."
            ),
            params_schema=[
                ParamSpec(
                    name="channel_period",
                    kind="int",
                    default=20,
                    min=5,
                    max=252,
                    description="Channel lookback",
                    unit="bars",
                ),
            ],
            default_params=raw.get("donchian_breakout", {}),
        ),
        StrategyMeta(
            name="carry",
            display_name="Carry",
            description=(
                "Long in backwardation (positive roll yield), short in contango. "
                "Commodity risk premium from the futures curve."
            ),
            params_schema=[
                ParamSpec(
                    name="threshold",
                    kind="float",
                    default=0.0,
                    min=0.0,
                    max=0.5,
                    description="Minimum annualized roll yield magnitude to generate signal",
                ),
                ParamSpec(
                    name="n_contracts",
                    kind="int",
                    default=4,
                    min=2,
                    max=12,
                    description="Number of contracts used in forward curve construction",
                ),
            ],
            default_params=raw.get("carry", {}),
        ),
        StrategyMeta(
            name="wti_brent_spread",
            display_name="WTI-Brent Spread",
            description=(
                "Mean-reversion signal based on the WTI-Brent crude oil spread z-score. "
                "Long WTI when spread is narrow (WTI cheap); short WTI when wide. "
                "Requires asset='wti'. Single-asset approximation of a spread trade."
            ),
            params_schema=[
                ParamSpec(
                    name="lookback",
                    kind="int",
                    default=63,
                    min=20,
                    max=252,
                    description="Rolling window for spread mean and std (trading days)",
                ),
                ParamSpec(
                    name="threshold",
                    kind="float",
                    default=1.0,
                    min=0.5,
                    max=3.0,
                    description="Entry threshold (|z| > threshold to enter position)",
                ),
                ParamSpec(
                    name="exit_threshold",
                    kind="float",
                    default=0.0,
                    min=0.0,
                    max=3.0,
                    description="|z| at which an open position closes",
                ),
                ParamSpec(
                    name="gate",
                    kind="str",
                    default="expanding",
                    description=(
                        "ADF on the 1:1 spread (known cointegrating vector): "
                        "expanding or none"
                    ),
                ),
                ParamSpec(
                    name="gate_alpha",
                    kind="float",
                    default=0.05,
                    min=0.0,
                    max=0.2,
                    description="p-value below which the gate opens",
                ),
                ParamSpec(
                    name="gate_min_obs",
                    kind="int",
                    default=252,
                    min=60,
                    description="Observations needed before the gate can open",
                    unit="bars",
                ),
            ],
            default_params=raw.get("wti_brent_spread", {}),
        ),
        StrategyMeta(
            name="cot_positioning",
            display_name="COT Positioning",
            description=(
                "Contrarian signal from CFTC net speculative positioning. "
                "Percentile rank > 80 → short (overcrowded long). < 20 → long."
            ),
            params_schema=[
                ParamSpec(
                    name="upper_pct",
                    kind="float",
                    default=80.0,
                    min=50.0,
                    max=99.0,
                    description="Percentile rank above which to go short (overcrowded long)",
                ),
                ParamSpec(
                    name="lower_pct",
                    kind="float",
                    default=20.0,
                    min=1.0,
                    max=50.0,
                    description="Percentile rank below which to go long (overcrowded short)",
                ),
            ],
            default_params=raw.get("cot_positioning", {}),
        ),
        StrategyMeta(
            name="eia_inventory",
            display_name="EIA Inventory",
            description=(
                "Fundamental signal from EIA weekly petroleum inventory surprise. "
                "WTI and Brent only. Drawdown (negative surprise) -> long. "
                "Build (positive) -> short. Flat for all non-crude assets."
            ),
            params_schema=[
                ParamSpec(
                    name="threshold",
                    kind="float",
                    default=1.0,
                    min=0.5,
                    max=3.0,
                    description="Z-score threshold for inventory surprise entry",
                ),
            ],
            default_params=raw.get("eia_inventory", {}),
        ),
    ]
    return strategies


STRATEGY_CATALOG = _load_strategy_catalog()
_STRATEGY_MAP: dict[str, StrategyMeta] = {s.name: s for s in STRATEGY_CATALOG}

# Strategies whose generate() calls FuturesCurveBuilder.build_historical_curves()
# and cannot finish a multi-year window inside the sync 120s timeout.
# Extensible: add any future curve-builder signal here.
SLOW_EVALUATE_STRATEGIES = frozenset({"carry"})

_evaluate_tasks: dict[str, dict] = {}


def _parse_date(s: str | None) -> datetime.date | None:
    if s is None:
        return None
    return datetime.date.fromisoformat(s)


def _build_signal_pipeline(
    strategy: str, params: dict[str, Any], asset: str
) -> tuple[list[Any], Any]:
    """Return (indicators, signal_generator) for a given strategy + params."""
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


def _run_signal_pipeline(
    asset: str,
    strategy: str,
    params: dict[str, Any],
    from_date: str | None,
    to_date: str | None,
):
    """Full pipeline: DataLoader → FeaturePipeline → SignalGenerator."""
    from src.core.config import Config  # noqa: PLC0415
    from src.data.loader import DataLoader  # noqa: PLC0415
    from src.research.feature_frame import FeatureFrame  # noqa: PLC0415
    from src.research.pipeline import FeaturePipeline  # noqa: PLC0415
    from src.signal.entry_rules import resolve_entry_rule  # noqa: PLC0415
    from src.signal.position import PositionSignalConstructor  # noqa: PLC0415

    cfg = Config.load()
    ohlcv = DataLoader(cfg).load(
        asset,
        start=_parse_date(from_date),
        end=_parse_date(to_date),
    )

    indicators, signal_gen = _build_signal_pipeline(strategy, params, asset)

    if indicators:
        feature_frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    else:
        feature_frame = FeatureFrame(ohlcv, feature_specs=[], asset=asset)

    raw_signal = signal_gen.generate(feature_frame)

    try:
        rule = resolve_entry_rule(strategy, params)
        pos_signal = PositionSignalConstructor().build(
            raw_signal,
            entry=rule.entry_long,
            exit=rule.exit,
            entry_short=rule.entry_short,
        )
    except ValueError as exc:
        raise ApiError(code="INVALID_PARAMETERS", message=str(exc), status=422) from exc

    return ohlcv, raw_signal, pos_signal


@router.get("/strategies", response_model=StrategyCatalogResponse)
def get_strategies() -> StrategyCatalogResponse:
    """Strategy catalog: names, param schemas, strategies.yaml defaults."""
    return StrategyCatalogResponse(strategies=STRATEGY_CATALOG)


@router.post("/signals/generate", response_model=SignalGenerateResponse)
def generate_signal(request: SignalGenerateRequest) -> SignalGenerateResponse:
    """Generate RawSignal and PositionSignal for an asset + strategy."""
    if request.strategy not in _STRATEGY_MAP:
        raise ApiError(
            code="UNKNOWN_STRATEGY",
            message=f"Strategy '{request.strategy}' is not registered.",
            status=400,
        )

    def _run_gen():
        return _run_signal_pipeline(
            request.asset,
            request.strategy,
            request.params,
            request.from_date,
            request.to_date,
        )

    try:
        # Carry generate is on the Workbench evaluate chain and has no other
        # timeout; wrap it unconditionally (not only the missing-date path).
        if request.strategy == "carry":
            ohlcv, raw_signal, pos_signal = _evaluate_with_timeout(_run_gen)
        else:
            ohlcv, raw_signal, pos_signal = _run_gen()
    except TimeoutError as exc:
        raise HTTPException(
            status_code=408,
            detail={"code": "EVALUATION_TIMEOUT", "message": str(exc)},
        ) from exc

    valid = raw_signal.dropna()
    return SignalGenerateResponse(
        asset=request.asset,
        strategy=request.strategy,
        params=request.params,
        bars=len(valid),
        raw_signal=series_to_columnar(valid, col_name="raw"),
        position_signal=series_to_columnar(
            pos_signal.loc[valid.index], col_name="position"
        ),
        carry_chain=raw_signal.attrs.get("carry_chain"),
    )


def _evaluate_signal_sync(request: SignalEvaluateRequest) -> SignalEvaluateResponse:
    """Run signal evaluation with the requested window unmodified.

    Shared by the synchronous /evaluate endpoint and the async job runner.
    Does not apply a window clamp or a wall-clock timeout.
    """
    if request.strategy not in _STRATEGY_MAP:
        raise ApiError(
            code="UNKNOWN_STRATEGY",
            message=f"Strategy '{request.strategy}' is not registered.",
            status=400,
        )

    from src.signal.evaluation import SignalEvaluator  # noqa: PLC0415

    ohlcv, raw_signal, _ = _run_signal_pipeline(
        request.asset,
        request.strategy,
        request.params,
        request.from_date,
        request.to_date,
    )
    evaluation = SignalEvaluator(asset=request.asset).evaluate(raw_signal, ohlcv)

    decay = [
        DecayEntry(horizon=h, ic=evaluation.ic_decay.get(h))
        for h in sorted(evaluation.ic_decay)
    ]

    rank_ic_decay = evaluation.rank_ic_decay or {}
    rank_decay = [
        DecayEntry(horizon=h, ic=rank_ic_decay.get(h)) for h in sorted(rank_ic_decay)
    ]

    eval_data = SignalEvaluationData(
        ic=evaluation.ic,
        rank_ic=evaluation.rank_ic,
        rank_decay=rank_decay,
        icir_rolling_overlapping=evaluation.icir_rolling_overlapping,
        icir=evaluation.icir,
        turnover=evaluation.turnover,
        decay=decay,
        evaluation_window=len(raw_signal.dropna()),
        computed_at=datetime.datetime.now(datetime.UTC).strftime(
            "%Y-%m-%dT%H:%M:%S.%f"
        )[:-3]
        + "Z",
        ic_band=classify_ic_band(evaluation.ic),
    )

    return SignalEvaluateResponse(
        asset=request.asset,
        strategy=request.strategy,
        params=request.params,
        evaluation=eval_data,
        adf_table=raw_signal.attrs.get("adf_table"),
        carry_chain=raw_signal.attrs.get("carry_chain"),
    )


def _run_evaluate_task(job_id: str, request: SignalEvaluateRequest) -> None:
    """Background task: run unclamped evaluation and store the result."""
    _evaluate_tasks[job_id]["status"] = "running"
    try:
        result = _evaluate_signal_sync(request)
        _evaluate_tasks[job_id].update(
            {"status": "complete", "result": jsonable_encoder(result)}
        )
        logger.info("Evaluate job complete: %s", job_id)
    except Exception as exc:  # noqa: BLE001
        logger.error("Evaluate job failed: %s — %s", job_id, exc)
        _evaluate_tasks[job_id].update({"status": "failed", "error": str(exc)})


@router.post("/signals/evaluate", response_model=SignalEvaluateResponse)
def evaluate_signal(request: SignalEvaluateRequest) -> SignalEvaluateResponse:
    """Evaluate signal quality: IC, ICIR, decay. This is the IC Gate data source.

    Slow strategies (see SLOW_EVALUATE_STRATEGIES) must use
    POST /api/signals/evaluate-async — they are rejected here so a
    multi-year Carry window cannot hang the synchronous request.
    """
    if request.strategy in SLOW_EVALUATE_STRATEGIES:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "ASYNC_REQUIRED_STRATEGY",
                "message": (
                    f"'{request.strategy}' requires async evaluation — "
                    "use POST /api/signals/evaluate-async instead."
                ),
            },
        )

    try:
        return _evaluate_with_timeout(lambda: _evaluate_signal_sync(request))
    except TimeoutError as exc:
        raise HTTPException(
            status_code=408,
            detail={"code": "EVALUATION_TIMEOUT", "message": str(exc)},
        ) from exc


@router.post("/signals/evaluate-async", status_code=202)
async def evaluate_signal_async(
    request: SignalEvaluateRequest,
    background_tasks: BackgroundTasks,
) -> dict:
    """Launch async evaluation for slow (curve-builder) strategies."""
    if request.strategy not in SLOW_EVALUATE_STRATEGIES:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "SYNC_ONLY_STRATEGY",
                "message": (
                    f"'{request.strategy}' does not require async "
                    "evaluation — use POST /api/signals/evaluate instead."
                ),
            },
        )

    n_contracts = int(request.params.get("n_contracts", 4))
    raise_if_insufficient_curve_coverage(
        request.strategy,
        request.asset,
        request.from_date,
        n_contracts=n_contracts,
    )

    now = datetime.datetime.now(datetime.UTC)
    job_id = f"{now.strftime('%Y%m%d_%H%M%S')}_eval_{request.strategy}_{request.asset}"
    _evaluate_tasks[job_id] = {"status": "queued", "result": None, "error": None}
    background_tasks.add_task(_run_evaluate_task, job_id=job_id, request=request)
    logger.info("Evaluate job queued: %s", job_id)
    return {"job_id": job_id, "status": "queued"}


@router.get("/signals/evaluate-async/{job_id}/status")
async def get_evaluate_status(job_id: str) -> dict:
    """Poll async evaluation job status."""
    task = _evaluate_tasks.get(job_id)
    if task is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "JOB_NOT_FOUND",
                "message": f"Evaluate job '{job_id}' not found.",
            },
        )
    return {"job_id": job_id, "status": task["status"]}


@router.get("/signals/evaluate-async/{job_id}/result")
async def get_evaluate_result(job_id: str) -> dict:
    """Return evaluation result when the async job is complete."""
    task = _evaluate_tasks.get(job_id)
    if task is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "JOB_NOT_FOUND",
                "message": f"Evaluate job '{job_id}' not found.",
            },
        )
    if task["status"] != "complete":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "JOB_NOT_COMPLETE",
                "message": f"Status: {task['status']}",
            },
        )
    return task["result"]


@router.get("/signals/rolling-ic")
async def get_rolling_ic(
    asset: str,
    strategy: str,
    params: str = "{}",
    window: int = Query(default=63, ge=10, le=252),
) -> RollingICResponse:
    """Rolling IC: Pearson(RawSignal, forward_return) over a rolling window.

    Query parameters:
      asset:    Asset identifier (e.g. 'gold')
      strategy: Strategy name (e.g. 'ema_crossover')
      params:   JSON-encoded parameter dict
      window:   Rolling window in bars (default 63, min 10, max 252)

    Returns RollingICResponse with ColumnarSeries (epoch-ms index,
    rolling_ic column). Null for first window-1 bars.
    Invalid params JSON → 422.
    """
    import json as _json  # noqa: PLC0415

    from src.signal.evaluation import SignalEvaluator  # noqa: PLC0415

    try:
        parameters = _json.loads(params)
    except _json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid params JSON: {exc}",
        ) from exc

    try:
        evaluator = SignalEvaluator(asset=asset, ic_rolling_window=window)
        rolling_ic_series = evaluator.compute_rolling_ic(
            strategy_name=strategy,
            parameters=parameters,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500,
            detail=f"Rolling IC computation failed: {exc}",
        ) from exc

    columnar = series_to_columnar(rolling_ic_series, col_name="rolling_ic")

    return RollingICResponse(
        asset=asset,
        strategy_name=strategy,
        parameters=parameters,
        window=window,
        data=columnar,
    )
