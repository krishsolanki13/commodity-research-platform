"""Validation routes — statistical validation for strategy/asset combinations.

Endpoints:
  POST /api/validation/run             — async launch, returns validation_run_id
  GET  /api/validation/{id}/status     — queued | running | complete | failed
  GET  /api/validation/{id}/report     — ValidationReportResponse (when complete)
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, BackgroundTasks, HTTPException

from api.dependencies import get_run_path_or_404
from api.exceptions import ApiError
from api.models import (
    ColumnarSeries,
    ParameterStabilityResponse,
    TrainTestSplitResponse,
    ValidationLaunchRequest,
    ValidationReportResponse,
    ValidationStatusResponse,
    WalkForwardFoldResponse,
    df_to_columnar,
)
from api.parameter_validation import (
    validate_strategy_params,
    validate_walk_forward_grid,
)
from src.core.config import Config
from src.core.ids import time_stamped_id
from src.core.provenance import as_json_fields

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.validation.basis import ExecutionBasis
    from src.validation.trials import StrategyBounds

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/validation", tags=["validation"])

# ── State management ──────────────────────────────────────────────────────────
# Matches the register/update/get helper pattern from the portfolio router.
# Keys: status (queued|running|complete|failed), error (str|None), report (obj|None),
# completed and total (int|None, training evaluations of an optimise run).

_validation_tasks: dict[str, dict] = {}


def _register(run_id: str) -> None:
    """Register a new validation run with initial queued status."""
    _validation_tasks[run_id] = {
        "status": "queued",
        "error": None,
        "report": None,
        "completed": None,
        "total": None,
    }


def _update(run_id: str, status: str, **kwargs: object) -> None:
    """Update task status and optional fields (error=, report=)."""
    if run_id in _validation_tasks:
        _validation_tasks[run_id]["status"] = status
        _validation_tasks[run_id].update(kwargs)


def _get(run_id: str) -> dict | None:
    """Return task state dict or None if not in memory."""
    return _validation_tasks.get(run_id)


# ── Validation artifacts directory ────────────────────────────────────────────
# Separate from data/runs/ — validation is not a backtest run.

_VALIDATION_DIR = Path(Config.load().paths["validation"])


# ── Utilities ─────────────────────────────────────────────────────────────────


def _safe(v: object) -> object:
    """NaN → None for JSON serialization."""
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def _trial_catalog() -> Mapping[str, StrategyBounds]:
    """Build the trial catalog from the strategy catalog.

    Each strategy's declared parameter specs (kind / min / max) become the
    inclusive numeric bounds the registry uses to flag out-of-range or
    unknown-parameter configurations.
    """
    from api.routers.signals import STRATEGY_CATALOG  # noqa: PLC0415
    from src.validation.trials import ParamBound, StrategyBounds  # noqa: PLC0415

    catalog: dict[str, StrategyBounds] = {}
    for strategy in STRATEGY_CATALOG:
        bounds = {
            spec.name: ParamBound(kind=spec.kind, minimum=spec.min, maximum=spec.max)
            for spec in strategy.params_schema
        }
        catalog[strategy.name] = StrategyBounds(params=bounds)
    return catalog


def _ensure_manifest_hash(manifest: dict) -> str:
    """Return the manifest self-hash, computing and storing it when absent.

    A manifest built by build_trial_manifest already carries its
    manifest_sha256 (the canonical hash of the manifest without that key). A
    manifest assembled elsewhere may not; the hash is then computed over the
    manifest as-is and stored so write_trial_set can read it back.
    """
    existing = manifest.get("manifest_sha256")
    if isinstance(existing, str):
        return existing
    payload = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    manifest["manifest_sha256"] = digest
    return digest


# -- Execution basis ---------------------------------------------------------


def _run_record(run_id: str) -> dict[str, Any]:
    """Read params.json of a run, 404 without it."""
    path = get_run_path_or_404(run_id) / "params.json"
    if not path.exists():
        raise ApiError(
            code="RUN_NOT_FOUND",
            message=f"Run '{run_id}' has no parameter record.",
            status=404,
        )
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return record


def _check_run_request(request: ValidationLaunchRequest) -> None:
    """Refuse a request whose run is missing or is a run of something else."""
    if request.run_id is None:
        return
    record = _run_record(request.run_id)
    stored = {
        "asset": record.get("asset"),
        "strategy_name": record.get("strategy_name") or record.get("strategy"),
        "parameters": record.get("parameters") or {},
    }
    other = [name for name, value in stored.items() if getattr(request, name) != value]
    if other:
        raise ApiError(
            code="RUN_MISMATCH",
            message=f"{', '.join(other)} differ from run '{request.run_id}'.",
            status=422,
        )


def _execution_basis(request: ValidationLaunchRequest) -> ExecutionBasis:
    """Return what the validation trades with: a run, the request or defaults."""
    from src.backtesting.sizing import (  # noqa: PLC0415
        FixedNotionalSizer,
        VolatilityScaledSizer,
    )
    from src.validation.basis import ExecutionBasis, basis_of_run  # noqa: PLC0415

    if request.run_id is not None:
        return basis_of_run(request.run_id, _run_record(request.run_id))

    sizer: FixedNotionalSizer | VolatilityScaledSizer | None = None
    if request.sizing_method == "volatility_scaled":
        # Without a target the sizer's own default applies, as for a backtest
        sizer = (
            VolatilityScaledSizer()
            if request.target_annual_vol is None
            else VolatilityScaledSizer(target_annual_vol=request.target_annual_vol)
        )
    elif request.notional_usd is not None:
        sizer = FixedNotionalSizer(notional_usd=request.notional_usd)
    given = (
        request.sizing_method,
        request.notional_usd,
        request.commission_per_trade,
        request.slippage_ticks,
        request.initial_capital,
    )
    return ExecutionBasis(
        sizer=sizer,
        commission_usd=request.commission_per_trade,
        slippage_ticks=request.slippage_ticks,
        initial_capital_usd=request.initial_capital,
        source="defaults" if all(value is None for value in given) else "request",
    )


# ── Background task ───────────────────────────────────────────────────────────


def _run_validation_task(
    validation_run_id: str,
    request: ValidationLaunchRequest,
) -> None:
    """Background task: run walk-forward validation and persist results to disk."""
    from src.validation.trials import TrialRegistry, write_trial_set  # noqa: PLC0415
    from src.validation.walk_forward import WalkForwardValidator  # noqa: PLC0415

    _update(validation_run_id, "running")
    try:
        config = Config.load("config/")
        basis = _execution_basis(request)
        catalog = _trial_catalog()
        registry = TrialRegistry(config, catalog=catalog)

        def _progress(completed: int, total: int) -> None:
            _update(validation_run_id, "running", completed=completed, total=total)

        validator = WalkForwardValidator(config, trial_registry=registry)
        report = validator.validate(
            asset=request.asset,
            strategy_name=request.strategy_name,
            parameters=request.parameters,
            n_splits=request.n_splits,
            embargo_bars=request.embargo_bars,
            mode=request.mode,
            grid=request.grid,
            progress=_progress,
            basis=basis,
        )
        # The id the caller polls with is the one the report must carry.
        report.validation_run_id = validation_run_id

        # Persist to disk before updating in-memory state (disk is authoritative)
        run_dir = _VALIDATION_DIR / validation_run_id
        run_dir.mkdir(parents=True, exist_ok=False)

        # The trial-set manifest is written to its own file (never into the
        # report JSON). The report records the file name and the returned hash.
        manifest = getattr(report, "trial_set_manifest", None)
        if manifest is not None:
            _ensure_manifest_hash(manifest)
            _, trial_set_sha256 = write_trial_set(manifest, run_dir)
            report.trial_set_path = "trial_set.json"
            report.trial_set_sha256 = trial_set_sha256

        _save_validation_report(report, run_dir)

        _update(validation_run_id, "complete", report=report)
        logger.info(
            "Validation complete: %s | DSR=%.4f | n_trials=%d",
            validation_run_id,
            report.dsr,
            report.n_trials,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error("Validation failed: %s — %s", validation_run_id, exc)
        _update(validation_run_id, "failed", error=str(exc))


# ── Persistence helpers ───────────────────────────────────────────────────────


def _save_validation_report(report: object, run_dir: Path) -> None:
    """Persist ValidationReport dataclass to disk as validation_report.json."""
    from src.core.types import ValidationReport, WalkForwardFold  # noqa: PLC0415

    assert isinstance(report, ValidationReport)

    folds_data = []
    for fold in report.folds:
        assert isinstance(fold, WalkForwardFold)
        folds_data.append(
            {
                "fold_idx": fold.split.fold_idx,
                "train_start": str(fold.split.train_start),
                "train_end": str(fold.split.train_end),
                "test_start": str(fold.split.test_start),
                "test_end": str(fold.split.test_end),
                "n_train_bars": fold.split.n_train_bars,
                "n_test_bars": fold.split.n_test_bars,
                "embargo_bars": fold.split.embargo_bars,
                "train_sharpe": _safe(fold.train_sharpe),
                "test_sharpe": _safe(fold.test_sharpe),
                "train_return": _safe(fold.train_return),
                "test_return": _safe(fold.test_return),
                "train_max_dd": _safe(fold.train_max_dd),
                "test_max_dd": _safe(fold.test_max_dd),
                "train_n_trades": fold.train_n_trades,
                "test_n_trades": fold.test_n_trades,
                "oos_is_sharpe_ratio": _safe(fold.oos_is_sharpe_ratio),
                "chosen_parameters": fold.chosen_parameters,
                "valid": fold.valid,
                "invalid_reason": fold.invalid_reason,
            }
        )

    series = report.oos_series

    data = {
        "validation_run_id": report.validation_run_id,
        "asset": report.asset,
        "strategy_name": report.strategy_name,
        "parameters": report.parameters,
        "n_splits": report.n_splits,
        "embargo_bars": report.embargo_bars,
        "computation_date": str(report.computation_date),
        "folds": folds_data,
        "insample_sharpe": _safe(report.insample_sharpe),
        "outsample_sharpe": _safe(report.outsample_sharpe),
        "insample_return": _safe(report.insample_return),
        "outsample_return": _safe(report.outsample_return),
        "median_oos_is_sharpe_ratio": _safe(report.median_oos_is_sharpe_ratio),
        "sharpe_se": _safe(report.sharpe_se),
        "psr": _safe(report.psr),
        "n_trials": report.n_trials,
        "sr_benchmark": _safe(report.sr_benchmark),
        "dsr": _safe(report.dsr),
        "is_significant": report.is_significant,
        "dsr_threshold": report.dsr_threshold,
        # Trial-set fields. The manifest itself is never written here.
        "n_trials_raw": report.n_trials_raw,
        "n_trials_distinct": report.n_trials_distinct,
        "n_trials_unique": report.n_trials_unique,
        "n_trials_effective": report.n_trials_effective,
        "n_trials_invalid": report.n_trials_invalid,
        "n_trials_legacy": report.n_trials_legacy,
        "trial_sharpe_std": _safe(report.trial_sharpe_std),
        "dsr_effective_n": _safe(report.dsr_effective_n),
        "dsr_method": report.dsr_method,
        "sharpe_se_method": report.sharpe_se_method,
        "trial_set_path": report.trial_set_path,
        "trial_set_sha256": report.trial_set_sha256,
        "mode": report.mode,
        "status": report.status,
        "returns_basis": report.returns_basis,
        "grid": report.grid,
        "grid_sha256": report.grid_sha256,
        "n_wfo_configs": report.n_wfo_configs,
        "parameter_stability": report.parameter_stability,
        "outsample_sortino": _safe(report.outsample_sortino),
        "outsample_max_drawdown": _safe(report.outsample_max_drawdown),
        "oos_series": None if series is None else df_to_columnar(series).model_dump(),
        "n_folds_requested": report.n_folds_requested,
        "n_folds_valid": report.n_folds_valid,
        "execution": report.execution,
        **as_json_fields(report),
    }
    (run_dir / "validation_report.json").write_text(
        json.dumps(data, indent=2), encoding="utf-8"
    )


def _report_to_response(data: dict) -> ValidationReportResponse:
    """Convert a persisted dict (from disk or JSON round-trip) to response model."""
    folds = []
    for f in data.get("folds", []):
        split = TrainTestSplitResponse(
            fold_idx=f["fold_idx"],
            train_start=f["train_start"],
            train_end=f["train_end"],
            test_start=f["test_start"],
            test_end=f["test_end"],
            n_train_bars=f["n_train_bars"],
            n_test_bars=f["n_test_bars"],
            embargo_bars=f["embargo_bars"],
        )
        folds.append(
            WalkForwardFoldResponse(
                split=split,
                train_sharpe=f.get("train_sharpe"),
                test_sharpe=f.get("test_sharpe"),
                train_return=f.get("train_return"),
                test_return=f.get("test_return"),
                train_max_dd=f.get("train_max_dd"),
                test_max_dd=f.get("test_max_dd"),
                train_n_trades=f.get("train_n_trades", 0),
                test_n_trades=f.get("test_n_trades", 0),
                oos_is_sharpe_ratio=f.get("oos_is_sharpe_ratio"),
                chosen_parameters=f.get("chosen_parameters"),
                valid=f.get("valid"),
                invalid_reason=f.get("invalid_reason"),
            )
        )

    series = data.get("oos_series")

    return ValidationReportResponse(
        validation_run_id=data["validation_run_id"],
        asset=data["asset"],
        strategy_name=data["strategy_name"],
        parameters=data.get("parameters", {}),
        n_splits=data.get("n_splits", 0),
        embargo_bars=data.get("embargo_bars", 0),
        computation_date=data.get("computation_date", ""),
        folds=folds,
        insample_sharpe=data.get("insample_sharpe"),
        outsample_sharpe=data.get("outsample_sharpe"),
        insample_return=data.get("insample_return"),
        outsample_return=data.get("outsample_return"),
        median_oos_is_sharpe_ratio=data.get("median_oos_is_sharpe_ratio"),
        sharpe_se=data.get("sharpe_se"),
        psr=data.get("psr"),
        n_trials=data.get("n_trials", 1),
        sr_benchmark=data.get("sr_benchmark"),
        dsr=data.get("dsr"),
        is_significant=data.get("is_significant", False),
        dsr_threshold=data.get("dsr_threshold", 0.95),
        git_sha=data.get("git_sha", "unknown"),
        dirty_flag=bool(data.get("dirty_flag", False)),
        package_versions=data.get("package_versions") or {},
        # Trial-set fields (trial_set_path is intentionally not exposed).
        n_trials_raw=data.get("n_trials_raw"),
        n_trials_distinct=data.get("n_trials_distinct"),
        n_trials_unique=data.get("n_trials_unique"),
        n_trials_effective=data.get("n_trials_effective"),
        n_trials_invalid=data.get("n_trials_invalid"),
        n_trials_legacy=data.get("n_trials_legacy"),
        trial_sharpe_std=data.get("trial_sharpe_std"),
        dsr_effective_n=data.get("dsr_effective_n"),
        dsr_method=data.get("dsr_method"),
        sharpe_se_method=data.get("sharpe_se_method"),
        trial_set_sha256=data.get("trial_set_sha256"),
        mode=data.get("mode", "fixed"),
        status=data.get("status"),
        returns_basis=data.get("returns_basis", "in_sample"),
        grid=data.get("grid"),
        grid_sha256=data.get("grid_sha256"),
        n_wfo_configs=data.get("n_wfo_configs"),
        parameter_stability=[
            ParameterStabilityResponse(**entry)
            for entry in data.get("parameter_stability") or []
        ],
        outsample_sortino=data.get("outsample_sortino"),
        outsample_max_drawdown=data.get("outsample_max_drawdown"),
        oos_series=None if series is None else ColumnarSeries(**series),
        n_folds_requested=data.get("n_folds_requested"),
        n_folds_valid=data.get("n_folds_valid"),
        execution=data.get("execution"),
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.post("/run", response_model=ValidationStatusResponse, status_code=202)
async def launch_validation(
    request: ValidationLaunchRequest,
    background_tasks: BackgroundTasks,
) -> ValidationStatusResponse:
    """Launch a walk-forward validation run asynchronously.

    With run_id the validation trades as that run did, and with explicit sizing,
    costs or capital as the request says. The report states what it used.

    Returns immediately with validation_run_id and status='queued'.
    Poll GET /api/validation/{id}/status to detect completion.
    Retrieve results with GET /api/validation/{id}/report once complete.
    """

    validate_strategy_params(request.strategy_name, request.parameters)
    validate_walk_forward_grid(
        request.strategy_name,
        request.parameters,
        request.mode,
        request.grid,
        Config.load("config/").strategies,
    )
    _check_run_request(request)

    validation_run_id = time_stamped_id(
        "validation", request.asset, request.strategy_name
    )

    _register(validation_run_id)
    background_tasks.add_task(
        _run_validation_task,
        validation_run_id=validation_run_id,
        request=request,
    )

    logger.info("Validation queued: %s", validation_run_id)
    return ValidationStatusResponse(
        validation_run_id=validation_run_id,
        status="queued",
    )


@router.get("/{validation_run_id}/status", response_model=ValidationStatusResponse)
async def get_validation_status(validation_run_id: str) -> ValidationStatusResponse:
    """Poll validation run status.

    Returns queued / running / complete / failed.
    Falls back to disk when run_id is not in memory (e.g. after server restart).
    """
    task = _get(validation_run_id)
    if task is not None:
        return ValidationStatusResponse(
            validation_run_id=validation_run_id,
            status=task["status"],
            error=task.get("error"),
            completed=task.get("completed"),
            total=task.get("total"),
        )

    # Disk fallback: completed runs survive server restarts
    report_path = _VALIDATION_DIR / validation_run_id / "validation_report.json"
    if report_path.exists():
        return ValidationStatusResponse(
            validation_run_id=validation_run_id,
            status="complete",
        )

    raise HTTPException(
        status_code=404,
        detail={
            "code": "VALIDATION_NOT_FOUND",
            "message": f"Validation run '{validation_run_id}' not found.",
        },
    )


@router.get("/{validation_run_id}/report", response_model=ValidationReportResponse)
async def get_validation_report(validation_run_id: str) -> ValidationReportResponse:
    """Return the full validation report.

    Returns 409 if the run exists but is not yet complete.
    Returns 404 if the run_id is not found in memory or on disk.
    Disk artifact is the authoritative source — always read from JSON on disk.
    """
    task = _get(validation_run_id)
    if task is not None:
        if task["status"] != "complete":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "VALIDATION_NOT_COMPLETE",
                    "message": (
                        f"Validation status is '{task['status']}', not complete."
                    ),
                },
            )
        # In-memory fast path: read from disk artifact (authoritative source)
        report_path = _VALIDATION_DIR / validation_run_id / "validation_report.json"
        if report_path.exists():
            data = json.loads(report_path.read_text(encoding="utf-8"))
            return _report_to_response(data)

    # Disk fallback
    report_path = _VALIDATION_DIR / validation_run_id / "validation_report.json"
    if report_path.exists():
        data = json.loads(report_path.read_text(encoding="utf-8"))
        return _report_to_response(data)

    raise HTTPException(
        status_code=404,
        detail={
            "code": "VALIDATION_NOT_FOUND",
            "message": f"Validation run '{validation_run_id}' not found.",
        },
    )
