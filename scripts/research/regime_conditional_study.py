"""Diagnostic 1: regime-conditional Sharpe and DSR (September 2026 investigation).

Origin: diagnostics_regime_conditional.py (582 lines, last modified 2026-09-11 00:27:24,
SHA-256 299176E216CC3AA770E57EB9E95E326BE9B8EA64664CC7C16F0420DACBCBA9BB), an
untracked investigation script kept outside version control. Copied here on
2026-12-07 by EM15-0 P3 for version control only; EM15-0 does not run it. The
logic is unchanged.

Investigation only; no output was retained, so no September numbers exist for this
study.

Purpose: reads the canonical EMA crossover portfolio run
(20260910_095142_portfolio_ema_crossover) and its per-asset runs from data/runs,
may run missing backtests (run_missing_backtest), splits each run's PnL by the
term-structure regime, and reports Sharpe, PSR and DSR per regime.

Differences from the original: this docstring; a module constant OUT_DIR and an
--out argument (default data/sweeps/_regime_conditional_dsr, the original
location); a file-level lint waiver (see the comment below). The script imports
src.*: run it from the repository root with the repository root on PYTHONPATH.
"""

# E402: os.environ.setdefault must run before the src imports; kept exactly as in
# the original.
# ruff: noqa: E402

from __future__ import annotations

import json
import logging
import math
import os
import sys
import traceback
from pathlib import Path

os.environ.setdefault("PYTHONUNBUFFERED", "1")

import pandas as pd

from src.analytics.regime_attribution import (
    RegimeAttributionEngine,
    _make_run_proxy,
)
from src.backtesting.run_manager import RunManager
from src.core.config import Config
from src.validation.inference import deflated_sharpe_ratio, probabilistic_sharpe_ratio
from src.validation.walk_forward import walk_forward_split

CANONICAL_PORTFOLIO = "20260910_095142_portfolio_ema_crossover"
N_TRIALS_FAMILY = 16  # 8 signals x 2 sizers, same as portfolio DSR test
MIN_REGIME_DAYS = 20
OUT_DIR = Path("data/sweeps/_regime_conditional_dsr")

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
    "ema_crossover": ["gold", "silver", "copper", "wti", "brent", "natural_gas"],
    "momentum": ["gold", "silver", "copper", "wti", "brent", "natural_gas"],
    "rsi_reversion": ["gold", "silver", "copper", "wti", "brent", "natural_gas"],
    "donchian_breakout": ["gold", "silver", "copper", "wti", "brent", "natural_gas"],
    "carry": ["gold", "silver", "copper", "wti", "brent", "natural_gas"],
    "wti_brent_spread": ["wti"],
    "cot_positioning": ["gold", "silver", "copper", "wti", "natural_gas"],
    "eia_inventory": ["wti", "brent"],
}

CANONICAL_CHILDREN = {
    "gold": "20260910_095143_ema_crossover_gold",
    "silver": "20260910_095143_ema_crossover_silver",
    "copper": "20260910_095144_ema_crossover_copper",
    "wti": "20260910_095145_ema_crossover_wti",
    "brent": "20260910_095146_ema_crossover_brent",
    "natural_gas": "20260910_095146_ema_crossover_natural_gas",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def _norm_params(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, int | float):
            out[k] = float(v)
        else:
            out[k] = v
    return out


def _params_match(stored: dict, expected: dict) -> bool:
    a = _norm_params(stored or {})
    b = _norm_params(expected)
    # stored may contain extra keys (signal_threshold etc.)
    return all(a.get(k) == v for k, v in b.items())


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
    is_idx = idx[:cut]
    oos_idx = idx[cut:]
    return {
        "n": n,
        "n_is": len(is_idx),
        "n_oos": len(oos_idx),
        "is_sharpe": _sharpe(returns.loc[is_idx]),
        "oos_sharpe": _sharpe(returns.loc[oos_idx]),
    }


def _walk_forward_pnl(returns: pd.Series) -> dict:
    """P&L-level expanding-window walk-forward on an already-filtered series.

    This does not re-trade. It applies the same split geometry as
    WalkForwardValidator (expanding train, embargo, test) to regime-day
    returns. Reports insufficient-sample rather than inventing folds.
    """
    idx = returns.dropna().index
    n = len(idx)
    if n < 2:
        return {"status": "insufficient", "n": n, "reason": "n<2"}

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
        oos = []
        for split in splits:
            test = returns.loc[str(split.test_start) : str(split.test_end)]
            oos.append(_sharpe(test))
        valid = [x for x in oos if not math.isnan(x)]
        mean_oos = float(sum(valid) / len(valid)) if valid else float("nan")
        return {
            "status": "ok",
            "n": n,
            "spec": spec,
            "n_folds": len(splits),
            "n_valid_oos": len(valid),
            "mean_oos_sharpe": mean_oos,
            "fold_oos_sharpes": oos,
            "relaxed": spec != attempts[0],
        }
    return {"status": "insufficient", "n": n, "reason": last_err or "no spec fit"}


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


def signal_threshold(strategy: str, params: dict) -> float:
    if strategy == "wti_brent_spread":
        return float(params.get("threshold", 1.0))
    if strategy == "rsi_reversion":
        oversold = float(params.get("oversold_threshold", 30))
        return abs(50.0 - oversold) / 50.0
    if strategy == "momentum":
        return 0.5
    return 0.0


def find_existing_runs() -> dict[tuple[str, str], str]:
    """Map (strategy, asset) -> best existing run_id at canonical params."""
    found: dict[tuple[str, str], tuple[str, str]] = {}
    runs = Path("data/runs")
    for d in runs.iterdir():
        if not d.is_dir() or "portfolio" in d.name:
            continue
        pj = d / "params.json"
        if not pj.exists():
            continue
        try:
            params = json.loads(pj.read_text(encoding="utf-8"))
        except Exception:
            continue
        strategy = params.get("strategy_name") or params.get("strategy")
        asset = params.get("asset")
        if strategy not in PARAMS or asset is None:
            continue
        stored = params.get("parameters") or {}
        if not _params_match(stored, PARAMS[strategy]):
            continue
        # prefer canonical children, then later timestamps
        rank = "2"
        if strategy == "ema_crossover" and CANONICAL_CHILDREN.get(asset) == d.name:
            rank = "0"
        elif d.name.startswith("20260910_"):
            rank = "1"
        key = (strategy, asset)
        prev = found.get(key)
        if prev is None or (rank, d.name) < (prev[0], prev[1]):
            # wait: later timestamps are better except canonical rank 0
            pass
        # Use rank then newest name
        if prev is None or rank < prev[0] or (rank == prev[0] and d.name > prev[1]):
            found[key] = (rank, d.name)
    return {k: v[1] for k, v in found.items()}


def run_missing_backtest(cfg: Config, strategy: str, asset: str) -> str | None:
    """Run one canonical-param backtest; return run_id or None."""
    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.backtesting.sizing import FixedNotionalSizer
    from src.data.loader import DataLoader
    from src.research.feature_frame import FeatureFrame
    from src.research.pipeline import FeaturePipeline
    from src.signal.position import PositionSignalConstructor

    params = dict(PARAMS[strategy])
    thresh = signal_threshold(strategy, params)
    log(f"  RE-RUN {strategy}/{asset} params={params} thresh={thresh}")
    try:
        ohlcv = DataLoader(cfg).load(asset)
        if strategy == "carry":
            from api.curve_coverage import get_curve_coverage_start

            start = get_curve_coverage_start(asset, 4)
            if start is not None:
                ohlcv = ohlcv[ohlcv.index.date >= start]
                log(f"    carry clipped to {start}, n={len(ohlcv)}")
        indicators, signal_gen = build_pipeline_components(
            strategy_name=strategy, parameters=params, config=cfg
        )
        if indicators:
            feature_frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
        else:
            feature_frame = FeatureFrame(ohlcv, feature_specs=[], asset=asset)
        raw_signal = signal_gen.generate(feature_frame)
        position_signal = PositionSignalConstructor().build(
            raw_signal, threshold=thresh
        )
        sizer = FixedNotionalSizer(notional_usd=float(cfg.sizing["fixed_notional_usd"]))
        bt = VectorizedBacktester(
            asset=asset,
            strategy_name=strategy,
            signal_name=getattr(signal_gen, "name", strategy),
            config=cfg,
            parameters=params,
            sizer=sizer,
        )
        result = bt.run(position_signal, ohlcv)
        manager = RunManager(cfg)
        manager.save(result)
        log(f"    saved {result.run_id}")
        return result.run_id
    except Exception as exc:  # noqa: BLE001
        log(f"    FAILED {strategy}/{asset}: {exc}")
        traceback.print_exc()
        return None


def regime_series_for_run(
    engine: RegimeAttributionEngine, proxy, asset: str
) -> pd.Series:
    """Rebuild the same date→regime alignment RegimeAttributionEngine uses."""
    from src.commodity.curve import FuturesCurveBuilder
    from src.commodity.term_structure import TermStructureAnalyzer

    pnl = proxy.pnl_series
    dates = [d.date() for d in pnl.index]
    builder = FuturesCurveBuilder(engine._config)
    if asset not in builder.available_assets():
        return pd.Series([None] * len(pnl), index=pnl.index)
    curves = builder.build_historical_curves(asset=asset, dates=dates, n_contracts=4)
    snaps = TermStructureAnalyzer().analyze_series(curves=curves)
    regime_map = {snap.observation_date: str(snap.regime) for snap in snaps}
    return pd.Series([regime_map.get(d) for d in dates], index=pnl.index)


def fmt(x: object) -> str:
    if x is None:
        return "None"
    if isinstance(x, float):
        if math.isnan(x):
            return "nan"
        return f"{x:.4f}"
    return str(x)


def main() -> None:
    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(name)s %(message)s"
    )
    logging.getLogger("src.analytics.regime_attribution").setLevel(logging.INFO)
    logging.getLogger("src.commodity.curve").setLevel(logging.WARNING)

    cfg = Config.load()
    engine = RegimeAttributionEngine(cfg)
    manager = RunManager(cfg)

    # ── STEP A: RegimeAttributionEngine on canonical EMA children ─────────
    log("=" * 72)
    log("STEP A — RegimeAttributionEngine on canonical EMA children")
    summary = json.loads(
        (Path("data/runs") / CANONICAL_PORTFOLIO / "portfolio_summary.json").read_text(
            encoding="utf-8"
        )
    )
    asset_run_ids = summary.get("asset_run_ids", {})
    log(f"portfolio={CANONICAL_PORTFOLIO} children={asset_run_ids}")

    ema_reports = {}
    ema_uncond = {}
    for asset, run_id in asset_run_ids.items():
        run_data = manager.load_run(run_id)
        proxy = _make_run_proxy(run_data, run_id, asset)
        pnl = run_data["pnl_series"]
        eq = run_data["equity_curve"]
        capital = float(eq.iloc[0]) if len(eq) else 1.0
        uncond = _sharpe(pnl / capital)
        ema_uncond[asset] = {
            "sharpe": uncond,
            "n": int(pnl.dropna().shape[0]),
            "capital": capital,
        }
        try:
            report = engine.compute(backtest_result=proxy, asset=asset, n_contracts=4)
            ema_reports[asset] = report
            log(
                f"{asset}: uncond_sharpe={uncond:.4f} n={ema_uncond[asset]['n']} "
                f"days_with_regime={report.total_days_with_regime}/"
                f"{report.total_days_in_run} dominant={report.dominant_regime}"
            )
            for regime, metrics in report.regime_metrics.items():
                log(
                    f"  {regime}: sharpe={fmt(metrics.sharpe)} n_days={metrics.n_days} "
                    f"coverage={metrics.coverage:.4f} n_trades={metrics.n_trades} "
                    f"ret={fmt(metrics.total_return)}"
                )
        except Exception as exc:  # noqa: BLE001
            log(f"{asset}: FAILED - {exc}")
            traceback.print_exc()

    # ── STEP B: locate or generate canonical-param runs for all 8 signals ─
    log("=" * 72)
    log("STEP B — locate canonical-param runs for all 8 signals")
    existing = find_existing_runs()
    needed: dict[tuple[str, str], str] = {}
    for strategy, assets in ASSETS.items():
        for asset in assets:
            rid = existing.get((strategy, asset))
            if strategy == "ema_crossover":
                rid = asset_run_ids.get(asset, rid)
            if rid:
                needed[(strategy, asset)] = rid
                log(f"  FOUND {strategy}/{asset} -> {rid}")
            else:
                log(f"  MISSING {strategy}/{asset}")

    missing = [
        (s, a) for s, assets in ASSETS.items() for a in assets if (s, a) not in needed
    ]
    log(f"missing combinations: {len(missing)}")
    for strategy, asset in missing:
        rid = run_missing_backtest(cfg, strategy, asset)
        if rid:
            needed[(strategy, asset)] = rid

    # ── STEP C: regime maps cached per asset (curve build once on longest run)
    log("=" * 72)
    log("STEP C — regime-conditional DSR / walk-forward on each run")
    regime_map_by_asset: dict[str, dict] = {}
    rows = []

    def _run_order(item: tuple[tuple[str, str], str]) -> tuple[int, str, str]:
        (strategy, asset), _rid = item
        # EMA first so the longest date span populates the per-asset regime cache
        return (0 if strategy == "ema_crossover" else 1, strategy, asset)

    for (strategy, asset), run_id in sorted(needed.items(), key=_run_order):
        log(f"-- {strategy}/{asset} run={run_id}")
        try:
            run_data = manager.load_run(run_id)
        except Exception as exc:  # noqa: BLE001
            log(f"  load failed: {exc}")
            continue
        proxy = _make_run_proxy(run_data, run_id, asset)
        pnl = run_data["pnl_series"]
        eq = run_data["equity_curve"]
        capital = float(eq.iloc[0]) if len(eq) else 1.0
        uncond_ret = (pnl / capital).dropna()
        uncond = _dsr_block(uncond_ret)
        uncond_split = _split_70_30(uncond_ret)
        uncond_wf = _walk_forward_pnl(uncond_ret)

        if asset not in regime_map_by_asset:
            try:
                rseries = regime_series_for_run(engine, proxy, asset)
                dates = [d.date() if hasattr(d, "date") else d for d in rseries.index]
                regime_map_by_asset[asset] = dict(
                    zip(dates, rseries.tolist(), strict=True)
                )
                log(
                    f"  regime coverage: {int(rseries.notna().sum())}/{len(rseries)} "
                    f"counts={rseries.value_counts(dropna=False).to_dict()}"
                )
            except Exception as exc:  # noqa: BLE001
                log(f"  regime series FAILED: {exc}")
                traceback.print_exc()
                regime_map_by_asset[asset] = {}

        rmap = regime_map_by_asset.get(asset, {})
        rseries = pd.Series(
            [rmap.get(d.date() if hasattr(d, "date") else d) for d in pnl.index],
            index=pnl.index,
        )
        # If this run extends beyond the cached map, rebuild once for this asset
        missing_dates = [
            d.date() if hasattr(d, "date") else d
            for d in pnl.index
            if (d.date() if hasattr(d, "date") else d) not in rmap
        ]
        if missing_dates and len(missing_dates) > 5:
            log(f"  cache miss {len(missing_dates)} dates — rebuilding regime map")
            try:
                rseries = regime_series_for_run(engine, proxy, asset)
                dates = [d.date() if hasattr(d, "date") else d for d in rseries.index]
                regime_map_by_asset[asset] = dict(
                    zip(dates, rseries.tolist(), strict=True)
                )
                rseries = pd.Series(
                    [
                        regime_map_by_asset[asset].get(
                            d.date() if hasattr(d, "date") else d
                        )
                        for d in pnl.index
                    ],
                    index=pnl.index,
                )
            except Exception as exc:  # noqa: BLE001
                log(f"  rebuild FAILED: {exc}")

        regimes = ["contango", "backwardation", "flat"]
        # include whatever the engine actually emitted
        extra = sorted(
            {str(x) for x in rseries.dropna().unique() if str(x) not in regimes}
        )
        for regime in regimes + extra:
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
                flag = "  << FLAG n>=252 and |dSharpe|>=0.3"
            elif (
                n_days >= MIN_REGIME_DAYS
                and not math.isnan(delta)
                and abs(delta) >= 0.5
            ):
                flag = "  << NOTE |dSharpe|>=0.5 but sample may be small"
            dsr16 = stats["dsr_n16"]
            if not math.isnan(dsr16) and dsr16 >= 0.95:
                flag += "  << DSR16>=0.95"
            dsr1 = stats["dsr_n1"]
            if not math.isnan(dsr1) and dsr1 >= 0.95:
                flag += "  << DSR1>=0.95"
            log(
                f"  {regime:14s} n={n_days:5d} cov={coverage:5.2f} "
                f"sh={fmt(stats['sharpe']):>8} uncond={fmt(uncond['sharpe']):>8} "
                f"d={fmt(delta):>8} oos={fmt(split.get('oos_sharpe')):>8} "
                f"psr={fmt(stats['psr'])} dsr1={fmt(stats['dsr_n1'])} "
                f"dsr16={fmt(stats['dsr_n16'])} wf={wf.get('status')}"
                f"{flag}"
            )

    out = OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "canonical_portfolio": CANONICAL_PORTFOLIO,
        "n_trials_family": N_TRIALS_FAMILY,
        "params": PARAMS,
        "run_ids": {f"{s}/{a}": rid for (s, a), rid in needed.items()},
        "ema_uncond": ema_uncond,
        "rows": rows,
    }
    (out / "report.json").write_text(
        json.dumps(payload, indent=2, default=str), encoding="utf-8"
    )
    log(f"wrote {out / 'report.json'} rows={len(rows)}")

    # compact table
    log("=" * 72)
    log(
        "COMPACT TABLE  strategy  asset  regime  n  cond_sharpe  uncond  dsr_n16  oos  wf"
    )
    for r in rows:
        log(
            f"{r['strategy']:20s} {r['asset']:12s} {r['regime']:14s} "
            f"{r['n_days']:5d} {fmt(r['cond_sharpe']):>8} {fmt(r['uncond_sharpe']):>8} "
            f"{fmt(r['dsr_n16']):>8} {fmt(r['oos_sharpe']):>8} {r['wf_status']}"
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_DIR,
        help="folder for report.json (default: %(default)s)",
    )
    args = parser.parse_args()
    OUT_DIR = args.out
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
