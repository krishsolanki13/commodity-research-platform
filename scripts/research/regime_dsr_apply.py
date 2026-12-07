"""Resume of diagnostic 1: persist regime maps, then DSR (September 2026 investigation).

Origin: diagnostics_regime_dsr_apply.py (332 lines, last modified 2026-09-11 09:50:00,
SHA-256 E75D2C731A4B4A4841ED2437D3757FD6360856B29A513054A81C80E29B2A512C), an
untracked investigation script kept outside version control. Copied here on
2026-12-07 by EM15-0 P3 for version control only; EM15-0 does not run it. The
logic is unchanged.

Investigation only; no output was retained: the September output folder holds only
regimes_gold.parquet, and no report.json exists, so no September numbers exist for
this study.

Purpose: phase maps persists one regime map per asset (regimes_<asset>.parquet)
under the output folder; phase dsr applies the DSR computation per regime; the
default phase is all.

Usage: [--out FOLDER] [maps|dsr|all] [asset ...]. The positional arguments are
unchanged from the original.

Differences from the original: this docstring; an --out argument (default
data/sweeps/_regime_conditional_dsr, the original location); a file-level lint
waiver (see the comment below). The script imports src.*: run it from the
repository root with the repository root on PYTHONPATH.
"""

# E402: os.environ.setdefault must run before the src imports; kept exactly as in
# the original.
# ruff: noqa: E402

from __future__ import annotations

import gc
import json
import math
import os
import sys
import traceback
from pathlib import Path

os.environ.setdefault("PYTHONUNBUFFERED", "1")

import pandas as pd

from src.backtesting.run_manager import RunManager
from src.core.config import Config
from src.validation.inference import deflated_sharpe_ratio, probabilistic_sharpe_ratio
from src.validation.walk_forward import walk_forward_split

OUT = Path("data/sweeps/_regime_conditional_dsr")
CANONICAL_CHILDREN = {
    "gold": "20260910_095143_ema_crossover_gold",
    "silver": "20260910_095143_ema_crossover_silver",
    "copper": "20260910_095144_ema_crossover_copper",
    "wti": "20260910_095145_ema_crossover_wti",
    "brent": "20260910_095146_ema_crossover_brent",
    "natural_gas": "20260910_095146_ema_crossover_natural_gas",
}
RUN_IDS = {
    "ema_crossover/gold": "20260910_095143_ema_crossover_gold",
    "ema_crossover/silver": "20260910_095143_ema_crossover_silver",
    "ema_crossover/copper": "20260910_095144_ema_crossover_copper",
    "ema_crossover/wti": "20260910_095145_ema_crossover_wti",
    "ema_crossover/brent": "20260910_095146_ema_crossover_brent",
    "ema_crossover/natural_gas": "20260910_095146_ema_crossover_natural_gas",
    "momentum/gold": "20260907_064021_momentum_gold",
    "momentum/silver": "20260907_064033_momentum_silver",
    "momentum/copper": "20260907_064045_momentum_copper",
    "momentum/wti": "20260907_064056_momentum_wti",
    "momentum/brent": "20260907_064108_momentum_brent",
    "momentum/natural_gas": "20260907_064119_momentum_natural_gas",
    "rsi_reversion/gold": "20260907_064126_rsi_reversion_gold",
    "rsi_reversion/silver": "20260907_064134_rsi_reversion_silver",
    "rsi_reversion/copper": "20260907_064141_rsi_reversion_copper",
    "rsi_reversion/wti": "20260907_064149_rsi_reversion_wti",
    "rsi_reversion/brent": "20260907_064156_rsi_reversion_brent",
    "rsi_reversion/natural_gas": "20260907_064202_rsi_reversion_natural_gas",
    "donchian_breakout/gold": "20260907_064210_donchian_breakout_gold",
    "donchian_breakout/silver": "20260907_064220_donchian_breakout_silver",
    "donchian_breakout/copper": "20260907_064229_donchian_breakout_copper",
    "donchian_breakout/wti": "20260907_064239_donchian_breakout_wti",
    "donchian_breakout/brent": "20260907_064249_donchian_breakout_brent",
    "donchian_breakout/natural_gas": "20260907_064300_donchian_breakout_natural_gas",
    "carry/gold": "20260907_064457_carry_gold",
    "carry/silver": "20260907_064842_carry_silver",
    "carry/copper": "20260907_065400_carry_copper",
    "carry/wti": "20260907_070134_carry_wti",
    "carry/brent": "20260907_070927_carry_brent",
    "carry/natural_gas": "20260907_071923_carry_natural_gas",
    "wti_brent_spread/wti": "20260907_064312_wti_brent_spread_wti",
    "cot_positioning/gold": "20260907_064321_cot_positioning_gold",
    "cot_positioning/silver": "20260907_064328_cot_positioning_silver",
    "cot_positioning/copper": "20260907_064334_cot_positioning_copper",
    "cot_positioning/wti": "20260907_064341_cot_positioning_wti",
    "cot_positioning/natural_gas": "20260907_064347_cot_positioning_natural_gas",
    "eia_inventory/wti": "20260907_064352_eia_inventory_wti",
    "eia_inventory/brent": "20260907_064358_eia_inventory_brent",
}
MIN_REGIME_DAYS = 20
N_TRIALS_FAMILY = 16


def log(msg: str) -> None:
    print(msg, flush=True)


def _sharpe(returns: pd.Series) -> float:
    clean = returns.dropna()
    if len(clean) < 2:
        return float("nan")
    std = float(clean.std(ddof=1))
    if std <= 0:
        return float("nan")
    return float(clean.mean() / std * math.sqrt(252))


def _split_70_30(returns: pd.Series) -> dict:
    idx = returns.dropna().index
    n = len(idx)
    if n < 20:
        return {
            "n": n,
            "is_sharpe": float("nan"),
            "oos_sharpe": float("nan"),
            "n_is": 0,
            "n_oos": 0,
        }
    cut = max(int(n * 0.70), 10)
    if cut >= n - 5:
        cut = n - 5
    is_idx, oos_idx = idx[:cut], idx[cut:]
    return {
        "n": n,
        "n_is": len(is_idx),
        "n_oos": len(oos_idx),
        "is_sharpe": _sharpe(returns.loc[is_idx]),
        "oos_sharpe": _sharpe(returns.loc[oos_idx]),
    }


def _walk_forward_pnl(returns: pd.Series) -> dict:
    idx = returns.dropna().index
    n = len(idx)
    attempts = [
        {"n_splits": 5, "embargo_bars": 10, "min_train_bars": 252},
        {"n_splits": 3, "embargo_bars": 10, "min_train_bars": 126},
        {"n_splits": 2, "embargo_bars": 5, "min_train_bars": 60},
    ]
    last_err = None
    for spec in attempts:
        need = spec["min_train_bars"] + spec["embargo_bars"] + spec["n_splits"]
        if n < need:
            last_err = f"n={n} < {need} for {spec}"
            continue
        try:
            splits = walk_forward_split(idx, **spec)
        except ValueError as exc:
            last_err = str(exc)
            continue
        oos = [
            _sharpe(returns.loc[str(s.test_start) : str(s.test_end)]) for s in splits
        ]
        valid = [x for x in oos if not math.isnan(x)]
        return {
            "status": "ok",
            "n": n,
            "spec": spec,
            "n_folds": len(splits),
            "n_valid_oos": len(valid),
            "mean_oos_sharpe": float(sum(valid) / len(valid))
            if valid
            else float("nan"),
            "relaxed": spec != attempts[0],
        }
    return {"status": "insufficient", "n": n, "reason": last_err}


def _dsr_block(returns: pd.Series) -> dict:
    clean = returns.dropna()
    n = len(clean)
    if n < 4:
        return {
            "n": n,
            "sharpe": _sharpe(clean),
            "psr": float("nan"),
            "dsr_n1": float("nan"),
            "dsr_n16": float("nan"),
        }
    return {
        "n": n,
        "sharpe": _sharpe(clean),
        "psr": float(probabilistic_sharpe_ratio(clean, sr_benchmark=0.0)),
        "dsr_n1": float(deflated_sharpe_ratio(clean, n_trials=1)),
        "dsr_n16": float(deflated_sharpe_ratio(clean, n_trials=N_TRIALS_FAMILY)),
    }


def fmt(x: object) -> str:
    if isinstance(x, float):
        return "nan" if math.isnan(x) else f"{x:.4f}"
    return str(x)


def build_one_asset(cfg: Config, manager: RunManager, asset: str) -> Path:
    out = OUT / f"regimes_{asset}.parquet"
    if out.exists():
        log(f"SKIP {asset}: {out} exists")
        return out
    from src.commodity.curve import FuturesCurveBuilder
    from src.commodity.term_structure import TermStructureAnalyzer

    run_id = CANONICAL_CHILDREN[asset]
    pnl = manager.load_run(run_id)["pnl_series"]
    dates = [d.date() for d in pnl.index]
    log(f"BUILD {asset}: {len(dates)} dates from {run_id}")
    builder = FuturesCurveBuilder(cfg)
    analyzer = TermStructureAnalyzer()
    labels = []
    for i, obs in enumerate(dates):
        if i % 250 == 0:
            log(f"  {asset} {i}/{len(dates)}")
        try:
            curve = builder.build(asset, observation_date=obs, n_contracts=4)
        except ValueError:
            labels.append(None)
            continue
        snap = analyzer.analyze(curve)
        labels.append(str(snap.regime))
    series = pd.Series(labels, index=pnl.index, name="regime")
    OUT.mkdir(parents=True, exist_ok=True)
    series.to_frame().to_parquet(out)
    log(f"WROTE {out} counts={series.value_counts(dropna=False).to_dict()}")
    del labels, series
    gc.collect()
    return out


def apply_dsr(cfg: Config) -> None:
    manager = RunManager(cfg)
    maps: dict[str, pd.Series] = {}
    for asset in CANONICAL_CHILDREN:
        p = OUT / f"regimes_{asset}.parquet"
        maps[asset] = pd.read_parquet(p)["regime"]
        log(f"loaded map {asset}: {maps[asset].notna().sum()}/{len(maps[asset])}")

    rows = []
    for key, run_id in RUN_IDS.items():
        strategy, asset = key.split("/", 1)
        log(f"-- {key} {run_id}")
        data = manager.load_run(run_id)
        pnl = data["pnl_series"]
        eq = data["equity_curve"]
        capital = float(eq.iloc[0]) if len(eq) else 1.0
        uncond_ret = (pnl / capital).dropna()
        uncond = _dsr_block(uncond_ret)
        uncond_split = _split_70_30(uncond_ret)
        uncond_wf = _walk_forward_pnl(uncond_ret)

        rmap = maps[asset]
        rseries = rmap.reindex(pnl.index)
        # date-based fallback if indexes don't align (tz etc.)
        if rseries.notna().sum() == 0:
            r_by_date = {
                d.date() if hasattr(d, "date") else d: v for d, v in rmap.items()
            }
            rseries = pd.Series(
                [
                    r_by_date.get(d.date() if hasattr(d, "date") else d)
                    for d in pnl.index
                ],
                index=pnl.index,
            )
        log(
            f"  aligned regime {int(rseries.notna().sum())}/{len(pnl)} {rseries.value_counts(dropna=False).to_dict()}"
        )

        for regime in ["contango", "backwardation", "flat"]:
            mask = rseries == regime
            n_days = int(mask.sum())
            coverage = n_days / len(pnl) if len(pnl) else 0.0
            subset = (pnl[mask] / capital) if n_days else pd.Series(dtype=float)
            stats = (
                _dsr_block(subset)
                if n_days >= 2
                else {
                    "n": n_days,
                    "sharpe": float("nan"),
                    "psr": float("nan"),
                    "dsr_n1": float("nan"),
                    "dsr_n16": float("nan"),
                }
            )
            split = (
                _split_70_30(subset)
                if n_days >= MIN_REGIME_DAYS
                else {
                    "n": n_days,
                    "is_sharpe": float("nan"),
                    "oos_sharpe": float("nan"),
                    "n_is": 0,
                    "n_oos": 0,
                }
            )
            wf = (
                _walk_forward_pnl(subset)
                if n_days >= MIN_REGIME_DAYS
                else {"status": "skipped_lt_min_regime_days", "n": n_days}
            )
            delta = (
                stats["sharpe"] - uncond["sharpe"]
                if not math.isnan(stats["sharpe"]) and not math.isnan(uncond["sharpe"])
                else float("nan")
            )
            row = {
                "strategy": strategy,
                "asset": asset,
                "run_id": run_id,
                "regime": regime,
                "n_days": n_days,
                "coverage": coverage,
                "below_min_days": n_days < MIN_REGIME_DAYS,
                "cond_sharpe": stats["sharpe"],
                "uncond_sharpe": uncond["sharpe"],
                "delta_sharpe": delta,
                "psr": stats["psr"],
                "dsr_n1": stats["dsr_n1"],
                "dsr_n16": stats["dsr_n16"],
                "is_sharpe": split.get("is_sharpe"),
                "oos_sharpe": split.get("oos_sharpe"),
                "n_is": split.get("n_is"),
                "n_oos": split.get("n_oos"),
                "uncond_psr": uncond["psr"],
                "uncond_dsr_n1": uncond["dsr_n1"],
                "uncond_dsr_n16": uncond["dsr_n16"],
                "uncond_oos": uncond_split.get("oos_sharpe"),
                "wf_status": wf.get("status"),
                "wf_n": wf.get("n"),
                "wf_spec": wf.get("spec"),
                "wf_relaxed": wf.get("relaxed"),
                "wf_mean_oos": wf.get("mean_oos_sharpe"),
                "wf_reason": wf.get("reason"),
                "uncond_wf_status": uncond_wf.get("status"),
                "uncond_wf_mean_oos": uncond_wf.get("mean_oos_sharpe"),
                "uncond_n": uncond["n"],
            }
            rows.append(row)
            flag = ""
            if n_days >= 252 and not math.isnan(delta) and abs(delta) >= 0.3:
                flag = " FLAG"
            if not math.isnan(stats["dsr_n16"]) and stats["dsr_n16"] >= 0.95:
                flag += " DSR16>=0.95"
            if not math.isnan(stats["dsr_n1"]) and stats["dsr_n1"] >= 0.95:
                flag += " DSR1>=0.95"
            log(
                f"  {regime:14s} n={n_days:5d} cov={coverage:5.2f} "
                f"sh={fmt(stats['sharpe']):>8} uncond={fmt(uncond['sharpe']):>8} "
                f"d={fmt(delta):>8} oos={fmt(split.get('oos_sharpe')):>8} "
                f"psr={fmt(stats['psr'])} dsr1={fmt(stats['dsr_n1'])} "
                f"dsr16={fmt(stats['dsr_n16'])} wf={wf.get('status')}{flag}"
            )

    payload = {"n_trials_family": N_TRIALS_FAMILY, "run_ids": RUN_IDS, "rows": rows}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.json").write_text(
        json.dumps(payload, indent=2, default=str), encoding="utf-8"
    )
    log(f"wrote {OUT / 'report.json'} rows={len(rows)}")
    log("COMPACT TABLE")
    for r in rows:
        log(
            f"{r['strategy']:20s} {r['asset']:12s} {r['regime']:14s} "
            f"{r['n_days']:5d} {fmt(r['cond_sharpe']):>8} {fmt(r['uncond_sharpe']):>8} "
            f"{fmt(r['dsr_n16']):>8} {fmt(r['oos_sharpe']):>8} {r['wf_status']}"
        )


def main() -> None:
    import logging

    logging.basicConfig(level=logging.WARNING)
    cfg = Config.load()
    manager = RunManager(cfg)
    OUT.mkdir(parents=True, exist_ok=True)
    phase = sys.argv[1] if len(sys.argv) > 1 else "all"
    if phase in ("maps", "all"):
        assets = (
            sys.argv[2:]
            if phase == "maps" and len(sys.argv) > 2
            else list(CANONICAL_CHILDREN)
        )
        for asset in assets:
            build_one_asset(cfg, manager, asset)
    if phase in ("dsr", "all"):
        missing = [
            a for a in CANONICAL_CHILDREN if not (OUT / f"regimes_{a}.parquet").exists()
        ]
        if missing:
            log(f"maps missing: {missing} — build those first")
            sys.exit(2)
        apply_dsr(cfg)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT,
        help="folder for the regime maps and report.json (default: %(default)s)",
    )
    args, rest = parser.parse_known_args()
    OUT = args.out
    sys.argv = [sys.argv[0], *rest]
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
