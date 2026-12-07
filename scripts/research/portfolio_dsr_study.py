"""Portfolio-level DSR test: 8 signals x 2 sizers, a priori defaults (September 2026 study).

Origin: diagnostics_portfolio_dsr.py (320 lines, last modified 2026-09-07 13:27:43,
SHA-256 75424BF7CFF246F0239B4003A1D9020DACDCF7438A4423D94E48CE49C2E95A7D), an
untracked investigation script kept outside version control. Copied here on
2026-12-07 by EM15-0 P3 so that the published September numbers and the EM15
before column come from version-controlled code. The logic is unchanged.

Purpose: for each of eight signals and two sizers (fixed notional, volatility
scaled), builds one multi-asset portfolio with the a priori default parameters,
computes Sharpe, PSR and DSR, and writes report.json.

Differences from the original: this docstring; an --out argument (default
data/sweeps/_portfolio_dsr, the original location); a file-level lint waiver (see
the comment below). MultiAssetRunner still writes portfolio run folders under
data/runs and the script still logs to MLflow (data/mlruns): --out redirects only
report.json. The script imports src.*: run it from the repository root with the
repository root on PYTHONPATH (the original sat in the repository root).
"""

# E402: os.environ.setdefault must run before the src imports. UP017: the autofix
# would alias timezone.utc. F401: the unused date import is kept exactly as in the
# original.
# ruff: noqa: E402, F401, UP017

from __future__ import annotations

import json
import math
import os
import sys
import traceback
from datetime import date, datetime, timezone
from pathlib import Path

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
os.environ.setdefault("PYTHONUNBUFFERED", "1")

from src.analytics.correlation import CorrelationEngine
from src.backtesting.multi_asset import MultiAssetRunner
from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer
from src.core.config import Config
from src.performance.portfolio import PortfolioPerformanceEngine
from src.risk.risk_engine import RiskEngine
from src.validation.inference import deflated_sharpe_ratio, probabilistic_sharpe_ratio

OUT = Path("data/sweeps/_portfolio_dsr")
N_TRIALS = 16
TECH_ASSETS = ["gold", "silver", "copper", "wti", "brent", "natural_gas"]

# strategies.yaml defaults — a priori, not sweep winners.
PARAMS = {
    "ema_crossover": {"fast_period": 50, "slow_period": 200},
    "momentum": {"lookback_period": 20, "z_score_window": 63},
    "rsi_reversion": {
        "period": 14,
        "oversold_threshold": 30,
        "overbought_threshold": 70,
    },
    "donchian_breakout": {"channel_period": 20},
    "wti_brent_spread": {"lookback": 63, "threshold": 1.0},
    "cot_positioning": {"upper_pct": 80.0, "lower_pct": 20.0},
    "eia_inventory": {"threshold": 1.0},
    "carry": {"n_contracts": 4, "threshold": 0.0},
}

ASSETS = {
    "ema_crossover": TECH_ASSETS,
    "momentum": TECH_ASSETS,
    "rsi_reversion": TECH_ASSETS,
    "donchian_breakout": TECH_ASSETS,
    "carry": TECH_ASSETS,
    "wti_brent_spread": ["wti"],
    "cot_positioning": ["gold", "silver", "copper", "wti", "natural_gas"],
    "eia_inventory": ["wti", "brent"],
}


def log(msg: str) -> None:
    print(msg, flush=True)


def signal_threshold(strategy: str, params: dict) -> float:
    """PositionSignalConstructor threshold implied by strategies.yaml."""
    if strategy == "wti_brent_spread":
        return float(params.get("threshold", 1.0))
    if strategy == "rsi_reversion":
        oversold = float(params.get("oversold_threshold", 30))
        return abs(50.0 - oversold) / 50.0
    if strategy == "momentum":
        return 0.5  # strategies.yaml signal_threshold
    return 0.0


def _sharpe(pnl, capital: float) -> float:
    r = (pnl / capital).dropna()
    if len(r) < 2:
        return float("nan")
    std = float(r.std())
    if std <= 0:
        return float("nan")
    return float(r.mean() / std * math.sqrt(252))


def _split_70_30(pnl, capital: float) -> dict:
    r_index = pnl.dropna().index
    n = len(r_index)
    if n < 20:
        return {
            "n_bars": n,
            "is_sharpe": float("nan"),
            "oos_sharpe": float("nan"),
            "is_end": None,
            "oos_start": None,
        }
    cut = max(int(n * 0.70), 10)
    if cut >= n - 5:
        cut = n - 5
    is_idx = r_index[:cut]
    oos_idx = r_index[cut:]
    return {
        "n_bars": n,
        "n_is": len(is_idx),
        "n_oos": len(oos_idx),
        "is_start": str(is_idx[0].date()),
        "is_end": str(is_idx[-1].date()),
        "oos_start": str(oos_idx[0].date()),
        "oos_end": str(oos_idx[-1].date()),
        "is_sharpe": _sharpe(pnl.loc[is_idx], capital),
        "oos_sharpe": _sharpe(pnl.loc[oos_idx], capital),
    }


def _log_mlflow(cfg: Config, row: dict) -> None:
    import mlflow

    mlflow.set_tracking_uri(cfg.mlflow_tracking_uri)
    mlflow.set_experiment("portfolio_dsr_test")
    with mlflow.start_run(run_name=row["run_id"]):
        mlflow.set_tag("test", "portfolio_dsr")
        mlflow.set_tag("strategy", row["strategy"])
        mlflow.set_tag("sizing", row["sizing"])
        mlflow.log_params(
            {
                "strategy": row["strategy"],
                "sizing": row["sizing"],
                "assets": ",".join(row["assets"]),
                **{f"param_{k}": str(v) for k, v in row["params"].items()},
            }
        )
        metrics = {
            k: v
            for k, v in {
                "sharpe": row.get("sharpe"),
                "is_sharpe": row.get("is_sharpe"),
                "oos_sharpe": row.get("oos_sharpe"),
                "dsr": row.get("dsr"),
                "psr": row.get("psr"),
                "div_benefit": row.get("div_benefit"),
                "avg_pairwise_corr": row.get("avg_pairwise_corr"),
                "n_trials": float(N_TRIALS),
            }.items()
            if isinstance(v, int | float) and not math.isnan(float(v))
        }
        if metrics:
            mlflow.log_metrics(metrics)


def run() -> dict:
    import inspect

    from src.validation.walk_forward import WalkForwardValidator

    sig = str(inspect.signature(WalkForwardValidator.validate))
    log("STEP 0 — WalkForwardValidator.validate signature: " + sig)
    wf_ok = False  # single-asset only: (asset, strategy_name, parameters, ...)

    cfg = Config.load()
    OUT.mkdir(parents=True, exist_ok=True)

    from api.curve_coverage import get_curve_coverage_start

    coverage = {a: get_curve_coverage_start(a, 4) for a in TECH_ASSETS}
    log(f"curve_coverage_start n_contracts=4: {coverage}")
    carry_from = max(d for d in coverage.values() if d is not None)
    log(
        f"Carry portfolio from_date={carry_from} "
        f"(intersection / MultiAssetRunner inner-join; latest coverage is gold)"
    )

    runner = MultiAssetRunner(cfg)
    perf = PortfolioPerformanceEngine()
    risk_eng = RiskEngine()
    corr_eng = CorrelationEngine()

    notional = float(cfg.sizing["fixed_notional_usd"])
    target_vol = float(cfg.sizing["target_annual_vol"])
    log(f"sizing defaults: fixed_notional={notional} target_annual_vol={target_vol}")

    rows: list[dict] = []
    for strategy, params in PARAMS.items():
        assets = ASSETS[strategy]
        thresh = signal_threshold(strategy, params)
        from_date = carry_from if strategy == "carry" else None
        for sizing_name in ("fixed_notional", "vol_scaled"):
            log(
                f"--- {strategy} / {sizing_name} assets={assets} from={from_date} thresh={thresh}"
            )
            if sizing_name == "fixed_notional":
                sizer = FixedNotionalSizer(notional_usd=notional)
            else:
                sizer = VolatilityScaledSizer(target_annual_vol=target_vol)

            t0 = datetime.now(timezone.utc)
            try:
                multi = runner.run(
                    assets=list(assets),
                    strategy_name=strategy,
                    parameters=dict(params),
                    sizer=sizer,
                    signal_threshold=thresh,
                    from_date=from_date,
                    to_date=None,
                )
            except Exception as exc:  # noqa: BLE001
                log(f"  FAILED: {exc}")
                rows.append(
                    {
                        "strategy": strategy,
                        "sizing": sizing_name,
                        "status": "failed",
                        "error": str(exc)[:500],
                        "params": params,
                    }
                )
                continue

            report = perf.compute(multi)
            capital = float(report.initial_capital_total)
            sharpe = float(report.portfolio_metrics.get("sharpe", float("nan")))
            split = _split_70_30(multi.portfolio_pnl_series, capital)
            daily = (multi.portfolio_pnl_series / capital).dropna()
            psr = (
                float(probabilistic_sharpe_ratio(daily, sr_benchmark=0.0))
                if len(daily) >= 4
                else float("nan")
            )
            dsr = (
                float(deflated_sharpe_ratio(daily, n_trials=N_TRIALS))
                if len(daily) >= 4
                else float("nan")
            )
            is_sig = bool(not math.isnan(dsr) and dsr >= 0.95)

            div_benefit = float("nan")
            avg_corr = float("nan")
            try:
                corr = corr_eng.compute(multi)
                avg_corr = float(corr.avg_pairwise_correlation)
            except Exception as exc:  # noqa: BLE001
                log(f"  corr failed: {exc}")
                corr = None
            try:
                risk = risk_eng.compute(multi, corr_report=corr)
                div_benefit = float(risk.portfolio_diversification_benefit)
            except Exception as exc:  # noqa: BLE001
                log(f"  risk failed: {exc}")

            elapsed = (datetime.now(timezone.utc) - t0).total_seconds()
            row = {
                "status": "complete",
                "strategy": strategy,
                "sizing": sizing_name,
                "params": params,
                "assets": multi.assets,
                "skipped": multi.skipped_assets,
                "run_id": multi.run_id,
                "from_date": str(from_date) if from_date else "full_history",
                "window": [str(d) for d in report.portfolio_date_range],
                "n_assets": len(multi.assets),
                "sharpe": sharpe,
                "is_sharpe": split["is_sharpe"],
                "oos_sharpe": split["oos_sharpe"],
                "split": {
                    k: v
                    for k, v in split.items()
                    if k not in ("is_sharpe", "oos_sharpe")
                },
                "psr": psr,
                "dsr": dsr,
                "is_significant": is_sig,
                "n_trials": N_TRIALS,
                "div_benefit": div_benefit,
                "avg_pairwise_corr": avg_corr,
                "total_return": float(
                    report.portfolio_metrics.get("total_return", float("nan"))
                ),
                "max_drawdown": float(
                    report.portfolio_metrics.get("max_drawdown", float("nan"))
                ),
                "elapsed_s": elapsed,
            }
            log(
                f"  Sharpe={sharpe:.4f} IS={split['is_sharpe']:.4f} "
                f"OOS={split['oos_sharpe']:.4f} DSR={dsr:.6f} sig={is_sig} "
                f"div={div_benefit:.3f} corr={avg_corr:.3f} {elapsed:.1f}s "
                f"skipped={multi.skipped_assets}"
            )
            try:
                _log_mlflow(cfg, row)
            except Exception as exc:  # noqa: BLE001
                log(f"  MLflow log failed (non-fatal): {exc}")
            rows.append(row)

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "step0_signature": sig,
        "step0_portfolio_walk_forward": wf_ok,
        "n_trials": N_TRIALS,
        "carry_from_date": str(carry_from),
        "coverage": {k: str(v) for k, v in coverage.items()},
        "params": PARAMS,
        "rows": rows,
    }
    out = OUT / "report.json"
    out.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    log(f"wrote {out}")
    n_ok = sum(1 for r in rows if r.get("status") == "complete")
    log(f"complete {n_ok}/{len(rows)}")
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
        default=OUT,
        help="folder for report.json (default: %(default)s)",
    )
    args = parser.parse_args()
    OUT = args.out

    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(name)s %(message)s",
    )
    logging.getLogger("src.backtesting.multi_asset").setLevel(logging.INFO)
    logging.getLogger("src.signal.carry").setLevel(logging.INFO)
    try:
        run()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
