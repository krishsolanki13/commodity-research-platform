"""Eight-signal honest parameter sweep with walk-forward DSR (September 2026 study).

Origin: diagnostics_honest_sweep.py (625 lines, last modified 2026-09-07 13:10:52,
SHA-256 E69D12AAB02A7335005A733E9A1578713C5A8DE937EC160E6F5748A362B98918), an
untracked investigation script kept outside version control. Copied here on
2026-12-07 by EM15-0 P3 so that the published September numbers and the EM15
before column come from version-controlled code. The logic is unchanged.

Purpose: for eight signals on six assets, runs SweepRunner (MLflow-logged trials)
and WalkForwardValidator, and writes one JSON file per sweep plus report.json.

Differences from the original: this docstring; an --out argument (default
data/sweeps/_honest_dsr, the original location); a file-level lint waiver (see
the comment below). SweepRunner, WalkForwardValidator and MLflow still write to
data/runs, data/mlruns and data/validation: --out redirects only this script's own
JSON files. The script imports src.*: run it from the repository root with the
repository root on PYTHONPATH (the original sat in the repository root).
"""

# E402: os.environ.setdefault must run before the src imports. I001, UP017: the
# autofixes would reorder or alias imports; kept exactly as in the original.
# ruff: noqa: E402, I001, UP017

from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback
from datetime import date, datetime, timezone
from pathlib import Path

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

from src.backtesting.sweep_runner import SweepRunner
from src.core.config import Config
from src.validation.mlflow_client import get_trial_count
from src.validation.walk_forward import WalkForwardValidator

ALL_ASSETS = ["gold", "silver", "copper", "wti", "brent", "natural_gas"]
TECH_ASSETS = ALL_ASSETS
COT_ASSETS = ["gold", "silver", "copper", "wti", "natural_gas"]  # Brent has no CFTC COT
EIA_ASSETS = ["wti", "brent"]
SPREAD_ASSETS = ["wti"]
CARRY_ASSETS = ALL_ASSETS

# 5–10 combinations per signal. Grids use parameters the generators actually consume.
# RSI oversold/overbought and spread threshold are applied via PositionSignalConstructor
# (SweepRunner hardcodes threshold=0.0; HonestSweepRunner restores the catalog wiring).
GRIDS: dict[str, dict] = {
    "ema_crossover": {
        "fast_period": [10, 20, 50],
        "slow_period": [50, 100, 200],
    },
    "momentum": {
        "lookback_period": [10, 20, 60],
        "z_score_window": [21, 63],
    },
    "rsi_reversion": {
        "period": [7, 14, 21],
        "oversold_threshold": [20, 30],
        "overbought_threshold": [80, 70],
    },
    "donchian_breakout": {
        "channel_period": [10, 20, 40, 55, 100],
    },
    "carry": {
        "n_contracts": [2, 3, 4, 5, 6],
        "threshold": [0.0],
    },
    "wti_brent_spread": {
        "lookback": [30, 63, 90],
        "threshold": [1.0, 1.5],
    },
    "cot_positioning": {
        "upper_pct": [70.0, 80.0, 90.0],
        "lower_pct": [30.0, 20.0, 10.0],
    },
    "eia_inventory": {
        "threshold": [0.5, 1.0, 1.5, 2.0, 2.5],
    },
}

# RSI / COT grids above are Cartesian and would exceed 5–10 if fully expanded.
# Restrict to paired (fast,slow) / (upper,lower) / (oversold,overbought) lists instead.
PAIRED_COMBOS: dict[str, list[dict]] = {
    "ema_crossover": [
        {"fast_period": 10, "slow_period": 50},
        {"fast_period": 20, "slow_period": 50},
        {"fast_period": 20, "slow_period": 100},
        {"fast_period": 50, "slow_period": 200},
        {"fast_period": 12, "slow_period": 26},
    ],
    "rsi_reversion": [
        {"period": 7, "oversold_threshold": 30, "overbought_threshold": 70},
        {"period": 14, "oversold_threshold": 30, "overbought_threshold": 70},
        {"period": 21, "oversold_threshold": 30, "overbought_threshold": 70},
        {"period": 7, "oversold_threshold": 20, "overbought_threshold": 80},
        {"period": 14, "oversold_threshold": 20, "overbought_threshold": 80},
        {"period": 21, "oversold_threshold": 20, "overbought_threshold": 80},
    ],
    "cot_positioning": [
        {"upper_pct": 70.0, "lower_pct": 30.0},
        {"upper_pct": 75.0, "lower_pct": 25.0},
        {"upper_pct": 80.0, "lower_pct": 20.0},
        {"upper_pct": 85.0, "lower_pct": 15.0},
        {"upper_pct": 90.0, "lower_pct": 10.0},
    ],
}

ASSETS_FOR = {
    "ema_crossover": TECH_ASSETS,
    "momentum": TECH_ASSETS,
    "rsi_reversion": TECH_ASSETS,
    "donchian_breakout": TECH_ASSETS,
    "wti_brent_spread": SPREAD_ASSETS,
    "cot_positioning": COT_ASSETS,
    "eia_inventory": EIA_ASSETS,
    "carry": CARRY_ASSETS,  # slowest — last so other signals still finish if interrupted
}

OUT_DIR = Path("data/sweeps/_honest_dsr")
REPORT_PATH = OUT_DIR / "report.json"


def log(msg: str) -> None:
    print(msg, flush=True)


def _pos_threshold(strategy_name: str, parameters: dict) -> float:
    """PositionSignalConstructor threshold implied by catalog params."""
    if strategy_name == "wti_brent_spread":
        return float(parameters.get("threshold", 1.0))
    if strategy_name == "rsi_reversion":
        oversold = parameters.get("oversold_threshold")
        if oversold is None:
            return 0.0
        return abs(50.0 - float(oversold)) / 50.0
    return float(parameters.get("signal_threshold", 0.0))


class HonestSweepRunner(SweepRunner):
    """SweepRunner with (optional) date window and catalog position thresholds."""

    def __init__(
        self, config: Config, start: date | None = None, end: date | None = None
    ) -> None:
        super().__init__(config)
        self._start = start
        self._end = end

    def run_sweep(
        self, asset, strategy_name, param_grid, sweep_id, progress_callback=None
    ):
        from src.data.loader import DataLoader

        orig = DataLoader.load

        def load(this, a, start=None, end=None, force_reload=False):
            return orig(
                this,
                a,
                start=start if start is not None else self._start,
                end=end if end is not None else self._end,
                force_reload=force_reload,
            )

        DataLoader.load = load  # type: ignore[method-assign]
        try:
            return super().run_sweep(
                asset, strategy_name, param_grid, sweep_id, progress_callback
            )
        finally:
            DataLoader.load = orig  # type: ignore[method-assign]

    def _tag_mlflow_run(self, run_id: str, sweep_id: str, asset: str) -> None:
        """No-op: RunManager already logged the trial; search_runs on the
        local file store hangs for minutes per combo and would dominate runtime.
        get_trial_count() reads run names, not sweep_id tags.
        """
        return

    def _run_single(
        self, asset, strategy_name, parameters, sweep_id, combination_idx, ohlcv
    ):
        from src.signal.position import PositionSignalConstructor

        t = _pos_threshold(strategy_name, parameters)
        orig = PositionSignalConstructor.build

        def build(this, raw_signal, threshold=0.0):
            return orig(this, raw_signal, threshold=t)

        PositionSignalConstructor.build = build  # type: ignore[method-assign]
        try:
            return super()._run_single(
                asset, strategy_name, parameters, sweep_id, combination_idx, ohlcv
            )
        finally:
            PositionSignalConstructor.build = orig  # type: ignore[method-assign]


def _grid_for(strategy: str) -> dict[str, list]:
    """Expand to a SweepRunner param_grid.

    Paired strategies are encoded as parallel singleton lists is not possible
    with itertools.product, so we run them as one-combo grids in a loop
    OR we use a dummy key. Simpler: return the catalog GRIDS for product
    strategies, and for paired ones the caller iterates PAIRED_COMBOS by
    wrapping each combo as a 1-point grid.
    """
    return GRIDS[strategy]


def _combo_grids(strategy: str) -> list[dict[str, list]]:
    """Return a list of SweepRunner param_grids whose product is the intended set.

    For paired signals, each intended combo is a 1-point grid so product
    cannot generate illegal pairs (e.g. fast=50/slow=50, or upper=70/lower=10).
    """
    if strategy in PAIRED_COMBOS:
        return [{k: [v] for k, v in combo.items()} for combo in PAIRED_COMBOS[strategy]]
    return [_grid_for(strategy)]


def _save_sweep(sweep_id: str, result) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    runs = []
    for run in result.runs:
        runs.append(
            {
                "sweep_id": run.sweep_id,
                "run_id": run.run_id,
                "parameters": run.parameters,
                "sharpe": None
                if (isinstance(run.sharpe, float) and math.isnan(run.sharpe))
                else run.sharpe,
                "total_return": None
                if (
                    isinstance(run.total_return, float) and math.isnan(run.total_return)
                )
                else run.total_return,
                "max_drawdown": None
                if (
                    isinstance(run.max_drawdown, float) and math.isnan(run.max_drawdown)
                )
                else run.max_drawdown,
                "n_trades": run.n_trades,
                "status": run.status,
                "error": run.error,
            }
        )
    data = {
        "sweep_id": result.sweep_id,
        "asset": result.asset,
        "strategy_name": result.strategy_name,
        "param_grid": result.param_grid,
        "n_combinations": result.n_combinations,
        "n_complete": result.n_complete,
        "n_failed": result.n_failed,
        "computation_date": str(result.computation_date),
        "runs": runs,
    }
    path = OUT_DIR / f"{sweep_id}.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


_MLFLOW_COUNT_DEAD = False


def _mlflow_trial_count_on_disk(asset: str, strategy: str) -> int:
    """Count MLflow file-store runs whose run_name contains strategy_name.

    Same semantics as get_trial_count(), without hanging search_runs().
    """
    import yaml

    root = Path("data/mlruns")
    if not root.exists():
        return 0
    target_exp = f"commodity_research_{asset}"
    count = 0
    for exp in root.iterdir():
        if not exp.is_dir() or exp.name in {".trash", "0"}:
            continue
        emeta = exp / "meta.yaml"
        if not emeta.exists():
            continue
        try:
            name = (yaml.safe_load(emeta.read_text(encoding="utf-8")) or {}).get(
                "name", ""
            )
        except Exception:  # noqa: BLE001
            continue
        if name != target_exp:
            continue
        for run in exp.iterdir():
            if not run.is_dir():
                continue
            rm = run / "meta.yaml"
            if not rm.exists():
                continue
            try:
                data = yaml.safe_load(rm.read_text(encoding="utf-8")) or {}
            except Exception:  # noqa: BLE001
                continue
            run_name = str(
                data.get("run_name")
                or (data.get("tags") or {}).get("mlflow.runName")
                or ""
            )
            if strategy in run_name:
                count += 1
        break
    return count


def _mlflow_trial_count(cfg: Config, asset: str, strategy: str) -> int:
    """Prefer on-disk count; fall back to get_trial_count with a timeout."""
    n_disk = _mlflow_trial_count_on_disk(asset, strategy)
    if n_disk > 0:
        return n_disk

    global _MLFLOW_COUNT_DEAD
    import threading

    import mlflow

    if _MLFLOW_COUNT_DEAD:
        return 0

    mlflow.set_tracking_uri(cfg.mlflow_tracking_uri)
    box: list = []

    def _run() -> None:
        try:
            box.append(int(get_trial_count(asset, strategy)))
        except Exception as exc:  # noqa: BLE001
            box.append(exc)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=20.0)
    if t.is_alive() or not box or not isinstance(box[0], int):
        log(
            f"  get_trial_count({asset},{strategy}) timed out — using sweep cell counts"
        )
        _MLFLOW_COUNT_DEAD = True
        return 0
    return box[0]


def _coverage_start(asset: str, n_contracts: int = 4) -> date | None:
    from api.curve_coverage import get_curve_coverage_start

    return get_curve_coverage_start(asset, n_contracts)


def _compute_ic(
    cfg: Config, asset: str, strategy: str, params: dict, start: date | None
) -> float | None:
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.data.loader import DataLoader
    from src.research.feature_frame import FeatureFrame
    from src.research.pipeline import FeaturePipeline
    from src.signal.evaluation import SignalEvaluator

    ohlcv = DataLoader(cfg).load(asset, start=start)
    indicators, gen = build_pipeline_components(strategy, params, cfg)
    if indicators:
        frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    else:
        frame = FeatureFrame(ohlcv, feature_specs=[], asset=asset)
    raw = gen.generate(frame)
    try:
        ev = SignalEvaluator(asset=asset).evaluate(raw, ohlcv)
        return float(ev.ic)
    except Exception as exc:  # noqa: BLE001
        log(f"  IC failed for {strategy}/{asset}: {exc}")
        return None


def _validate_winner(
    cfg: Config,
    asset: str,
    strategy: str,
    params: dict,
    n_trials: int,
    start: date | None,
    n_trials_sweep: int | None = None,
) -> dict:
    from src.data.loader import DataLoader
    from src.signal.position import PositionSignalConstructor

    orig_load = DataLoader.load
    orig_build = PositionSignalConstructor.build
    t = _pos_threshold(strategy, params)
    start_date = start

    def load(this, a, start=None, end=None, force_reload=False):
        return orig_load(
            this,
            a,
            start=start if start is not None else start_date,
            end=end,
            force_reload=force_reload,
        )

    def build(this, raw_signal, threshold=0.0):
        return orig_build(this, raw_signal, threshold=t)

    DataLoader.load = load  # type: ignore[method-assign]
    PositionSignalConstructor.build = build  # type: ignore[method-assign]
    try:
        validator = WalkForwardValidator(cfg)
        last_err = None
        for n_splits in (5, 3, 2):
            try:
                report = validator.validate(
                    asset=asset,
                    strategy_name=strategy,
                    parameters=params,
                    n_splits=n_splits,
                    embargo_bars=10,
                    n_trials=n_trials,
                )
                extra_dsr = None
                extra_sig = None
                if (
                    n_trials_sweep
                    and n_trials_sweep != n_trials
                    and report.sharpe_se
                    and report.sharpe_se > 0
                    and not math.isnan(report.insample_sharpe)
                ):
                    from src.validation.inference import expected_max_sharpe, _norm_cdf

                    z = (
                        report.insample_sharpe
                        - expected_max_sharpe(int(n_trials_sweep))
                    ) / report.sharpe_se
                    extra_dsr = float(_norm_cdf(z))
                    extra_sig = extra_dsr >= 0.95
                return {
                    "validation_run_id": report.validation_run_id,
                    "n_splits": report.n_splits,
                    "insample_sharpe": report.insample_sharpe,
                    "outsample_sharpe": report.outsample_sharpe,
                    "psr": report.psr,
                    "n_trials": report.n_trials,
                    "sr_benchmark": report.sr_benchmark,
                    "dsr": report.dsr,
                    "is_significant": report.is_significant,
                    "overfitting_ratio": report.overfitting_ratio,
                    "sharpe_se": report.sharpe_se,
                    "dsr_this_sweep_only": extra_dsr,
                    "is_significant_this_sweep_only": extra_sig,
                }
            except ValueError as exc:
                last_err = str(exc)
                log(f"  walk-forward n_splits={n_splits} failed: {exc}")
        return {"error": last_err or "walk-forward failed"}
    finally:
        DataLoader.load = orig_load  # type: ignore[method-assign]
        PositionSignalConstructor.build = orig_build  # type: ignore[method-assign]


def _best_run(all_runs: list[dict]) -> dict | None:
    complete = [
        r
        for r in all_runs
        if r.get("status") == "complete" and r.get("sharpe") is not None
    ]
    if not complete:
        return None
    return max(complete, key=lambda r: (r["sharpe"], r.get("n_trades") or 0))


def run_all() -> dict:
    cfg = Config.load()
    import mlflow

    mlflow.set_tracking_uri(cfg.mlflow_tracking_uri)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    log("=" * 72)
    log("HONEST SWEEP — SweepRunner + walk-forward DSR")
    log(f"started {datetime.now(timezone.utc).isoformat()}")
    log("=" * 72)

    coverage: dict[str, str | None] = {}
    for asset in CARRY_ASSETS:
        d = _coverage_start(asset, n_contracts=4)
        coverage[asset] = str(d) if d else None
        log(f"curve_coverage_start {asset:12} n_contracts=4 -> {d}")

    sweep_index: dict[str, list[dict]] = {s: [] for s in GRIDS}

    # STEP 1 — sweeps
    for strategy, assets in ASSETS_FOR.items():
        combo_grids = _combo_grids(strategy)
        log("")
        log(f"--- STEP 1  {strategy}  assets={assets}  grids={len(combo_grids)} ---")
        for asset in assets:
            start = (
                date.fromisoformat(coverage[asset])
                if strategy == "carry" and coverage.get(asset)
                else None
            )
            sweep_id = f"20260907_honest_{strategy}_{asset}"
            cached = OUT_DIR / f"{sweep_id}.json"
            if cached.exists():
                data = json.loads(cached.read_text(encoding="utf-8"))
                log(
                    f"  RESUME {sweep_id}  complete={data.get('n_complete')} failed={data.get('n_failed')}"
                )
                sweep_index[strategy].append(data)
                continue

            t0 = time.time()
            runner = HonestSweepRunner(cfg, start=start, end=None)
            # Merge paired 1-point grids into one product grid when possible;
            # otherwise run each 1-point grid and concatenate.
            if strategy in PAIRED_COMBOS:
                from src.core.types import SweepResult

                all_summaries = []
                n_failed = 0
                n_complete = 0
                merged_grid: dict[str, list] = {}
                for g in combo_grids:
                    for k, vals in g.items():
                        merged_grid.setdefault(k, [])
                        for v in vals:
                            if v not in merged_grid[k]:
                                merged_grid[k].append(v)
                    sub_id = f"{sweep_id}_{len(all_summaries)}"
                    result = runner.run_sweep(
                        asset=asset,
                        strategy_name=strategy,
                        param_grid=g,
                        sweep_id=sub_id,
                    )
                    all_summaries.extend(result.runs)
                    n_complete += result.n_complete
                    n_failed += result.n_failed

                wrapped = SweepResult(
                    sweep_id=sweep_id,
                    asset=asset,
                    strategy_name=strategy,
                    param_grid=merged_grid,
                    n_combinations=len(all_summaries),
                    n_complete=n_complete,
                    n_failed=n_failed,
                    computation_date=date.today(),
                    runs=all_summaries,
                )
                data = _save_sweep(sweep_id, wrapped)
            else:
                result = runner.run_sweep(
                    asset=asset,
                    strategy_name=strategy,
                    param_grid=combo_grids[0],
                    sweep_id=sweep_id,
                )
                data = _save_sweep(sweep_id, result)

            elapsed = time.time() - t0
            log(
                f"  DONE {sweep_id}  complete={data['n_complete']}/{data['n_combinations']} "
                f"failed={data['n_failed']}  {elapsed:.1f}s  window_start={start}"
            )
            sweep_index[strategy].append(data)

    # STEP 2+3 — MLflow trial counts, pick winner, walk-forward + DSR
    final: dict[str, dict] = {}
    for strategy, assets in ASSETS_FOR.items():
        all_runs = []
        for data in sweep_index[strategy]:
            for run in data.get("runs", []):
                row = dict(run)
                row["asset"] = data["asset"]
                all_runs.append(row)

        sweep_complete = sum(1 for r in all_runs if r.get("status") == "complete")
        mlflow_counts = {a: _mlflow_trial_count(cfg, a, strategy) for a in assets}
        mlflow_sum = sum(mlflow_counts.values())
        # DSR correction = actual trials attempted in this sweep across assets.
        # MLflow sum is the source of truth when logging succeeded; otherwise
        # fall back to completed SweepRunner cells so we never under-correct.
        n_trials_sweep = max(sweep_complete, 1)
        # Official DSR correction: MLflow trial count for this strategy across
        # all swept assets (get_trial_count semantics, summed). Never smaller
        # than this sweep's completed cells.
        n_trials = max(mlflow_sum, n_trials_sweep)

        winner = _best_run(all_runs)
        log("")
        log(
            f"--- STEP 2  {strategy}  sweep_complete={sweep_complete}  mlflow_sum={mlflow_sum}  n_trials={n_trials} ---"
        )
        log(f"  mlflow per asset: {mlflow_counts}")
        if winner is None:
            final[strategy] = {
                "best": None,
                "n_trials": n_trials,
                "mlflow_counts": mlflow_counts,
                "sweep_complete": sweep_complete,
                "error": "no complete runs",
            }
            continue

        asset = winner["asset"]
        params = winner["parameters"]
        start = (
            date.fromisoformat(coverage[asset])
            if strategy == "carry" and coverage.get(asset)
            else None
        )
        log(
            f"  winner {asset} {params}  raw_sharpe={winner['sharpe']:.4f}  n_trades={winner['n_trades']}"
        )

        ic = _compute_ic(cfg, asset, strategy, params, start)
        log(f"  raw IC={ic}")

        val = _validate_winner(
            cfg, asset, strategy, params, n_trials, start, n_trials_sweep=n_trials_sweep
        )
        log(f"  validation {val}")

        final[strategy] = {
            "best_asset": asset,
            "best_params": params,
            "raw_sharpe_sweep": winner["sharpe"],
            "raw_ic": ic,
            "n_trades": winner["n_trades"],
            "sweep_complete_cells": sweep_complete,
            "mlflow_counts": mlflow_counts,
            "n_trials": n_trials,
            "window_start": str(start) if start else "full_history",
            "validation": val,
        }

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "coverage": coverage,
        "results": final,
    }
    REPORT_PATH.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    log("")
    log(f"wrote {REPORT_PATH}")
    return payload


if __name__ == "__main__":
    import argparse
    import logging

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_DIR,
        help="folder for the per-sweep JSON files and report.json (default: %(default)s)",
    )
    args = parser.parse_args()
    OUT_DIR = args.out
    REPORT_PATH = OUT_DIR / REPORT_PATH.name

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        run_all()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
