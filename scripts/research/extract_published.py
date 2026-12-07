"""Read-only extractor for the September 2026 study outputs (and any re-run of them).

Reads the output folders of eight_signal_study.py (report.json plus one JSON file
per sweep), portfolio_dsr_study.py (report.json) and, if it has a report.json, the
regime study. Writes summary.json and summary.md into --out. It never writes into a
source folder and never touches any other store.

Tables: per strategy the validated winner (asset, Sharpe, PSR, DSR, N trials, out of
sample Sharpe), per strategy and asset the sweep summary, and the portfolio rows
(signal x sizer). It also lists every row with PSR >= 0.95, and the rows behind the
statement that COT clears PSR 0.95 but not DSR.

Created by EM15-0 P3c on 2026-12-07. Run from the repository root:
    python scripts/research/extract_published.py
    python scripts/research/extract_published.py --honest DIR --portfolio DIR
        --regime none --out DIR --label TEXT
"""

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

PSR_LEVEL = 0.95


def clean(obj):
    """Replace NaN and infinity by None so the output is strict JSON."""
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return None
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    return obj


def sha256_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def load_json(path):
    return json.loads(path.read_bytes().decode("utf-8-sig"))


def fnum(x, nd=4):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    return format(float(x), f".{nd}f")


def fsci(x):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    return format(float(x), ".3e")


def sharpe_key(run):
    value = run.get("sharpe")
    return -99.0 if value is None or value != value else value


def read_honest(folder, sources):
    report_path = folder / "report.json"
    if not report_path.is_file():
        return None
    sources.append(
        {
            "path": str(report_path),
            "bytes": report_path.stat().st_size,
            "sha256": sha256_file(report_path),
        }
    )
    report = load_json(report_path)
    winners = []
    for strategy, res in report["results"].items():
        val = res.get("validation") or {}
        winners.append(
            {
                "strategy": strategy,
                "asset": res.get("best_asset"),
                "params": res.get("best_params"),
                "sharpe": res.get("raw_sharpe_sweep"),
                "psr": val.get("psr"),
                "dsr": val.get("dsr"),
                "n_trials": val.get("n_trials", res.get("n_trials")),
                "oos_sharpe": val.get("outsample_sharpe"),
                "sr_benchmark": val.get("sr_benchmark"),
                "sharpe_se": val.get("sharpe_se"),
                "dsr_this_sweep_only": val.get("dsr_this_sweep_only"),
                "is_significant": val.get("is_significant"),
                "n_trades": res.get("n_trades"),
                "window_start": res.get("window_start"),
                "validation_run_id": val.get("validation_run_id"),
            }
        )
    sweeps = []
    for path in sorted(folder.glob("*.json")):
        if path.name == "report.json":
            continue
        sources.append(
            {
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
        data = load_json(path)
        done = [r for r in data.get("runs", []) if r.get("status") == "complete"]
        best = max(done, key=sharpe_key) if done else None
        sweeps.append(
            {
                "strategy": data.get("strategy_name"),
                "asset": data.get("asset"),
                "n_combinations": data.get("n_combinations"),
                "n_complete": data.get("n_complete"),
                "n_failed": data.get("n_failed"),
                "best_sharpe": best.get("sharpe") if best else None,
                "best_params": best.get("parameters") if best else None,
                "best_n_trades": best.get("n_trades") if best else None,
            }
        )
    return {
        "generated_at": report.get("generated_at"),
        "coverage": report.get("coverage"),
        "winners": winners,
        "sweeps": sweeps,
    }


def read_portfolio(folder, sources):
    report_path = folder / "report.json"
    if not report_path.is_file():
        return None
    sources.append(
        {
            "path": str(report_path),
            "bytes": report_path.stat().st_size,
            "sha256": sha256_file(report_path),
        }
    )
    report = load_json(report_path)
    rows = []
    for i, r in enumerate(report["rows"]):
        rows.append(
            {
                "row_index": i,
                "strategy": r.get("strategy"),
                "sizing": r.get("sizing"),
                "status": r.get("status"),
                "n_assets": r.get("n_assets"),
                "assets": r.get("assets"),
                "from_date": r.get("from_date"),
                "window": r.get("window"),
                "sharpe": r.get("sharpe"),
                "is_sharpe": r.get("is_sharpe"),
                "oos_sharpe": r.get("oos_sharpe"),
                "psr": r.get("psr"),
                "dsr": r.get("dsr"),
                "n_trials": r.get("n_trials"),
                "is_significant": r.get("is_significant"),
                "total_return": r.get("total_return"),
                "max_drawdown": r.get("max_drawdown"),
                "elapsed_s": r.get("elapsed_s"),
                "run_id": r.get("run_id"),
            }
        )
    return {
        "generated_at": report.get("generated_at"),
        "n_trials": report.get("n_trials"),
        "carry_from_date": report.get("carry_from_date"),
        "coverage": report.get("coverage"),
        "params": report.get("params"),
        "rows": rows,
    }


def read_regime(folder, sources):
    if folder is None:
        return {"published": False, "note": "not requested for this extraction"}
    if not folder.is_dir():
        return {
            "published": False,
            "note": f"not published: folder {folder} does not exist",
        }
    files = sorted(p.name for p in folder.iterdir() if p.is_file())
    report_path = folder / "report.json"
    if not report_path.is_file():
        return {
            "published": False,
            "note": "not published: no source file (no report.json)",
            "folder_holds": files,
        }
    sources.append(
        {
            "path": str(report_path),
            "bytes": report_path.stat().st_size,
            "sha256": sha256_file(report_path),
        }
    )
    report = load_json(report_path)
    return {"published": True, "folder_holds": files, "report": report}


def collect_flags(honest, portfolio):
    """Every row with PSR >= 0.95, and the rows behind the COT statement."""
    hits = []
    if honest:
        for w in honest["winners"]:
            hits.append(
                {
                    "source": "eight_signal_study report.json",
                    "kind": "single-asset winner",
                    "strategy": w["strategy"],
                    "asset_or_sizing": w["asset"],
                    "sharpe": w["sharpe"],
                    "psr": w["psr"],
                    "dsr": w["dsr"],
                    "n_trials": w["n_trials"],
                    "oos_sharpe": w["oos_sharpe"],
                    "is_significant": w["is_significant"],
                }
            )
    if portfolio:
        for r in portfolio["rows"]:
            if r["status"] != "complete":
                continue
            hits.append(
                {
                    "source": "portfolio_dsr_study report.json",
                    "kind": f"portfolio row {r['row_index']}",
                    "strategy": r["strategy"],
                    "asset_or_sizing": r["sizing"],
                    "sharpe": r["sharpe"],
                    "psr": r["psr"],
                    "dsr": r["dsr"],
                    "n_trials": r["n_trials"],
                    "oos_sharpe": r["oos_sharpe"],
                    "is_significant": r["is_significant"],
                }
            )
    psr_rows = [h for h in hits if h["psr"] is not None and h["psr"] >= PSR_LEVEL]
    cot_rows = [
        h
        for h in psr_rows
        if h["strategy"] == "cot_positioning" and not h["is_significant"]
    ]
    return psr_rows, cot_rows


def md_table(headers, rows):
    out = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join(["---"] * len(headers)) + "|",
    ]
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def build_markdown(label, honest, portfolio, regime, psr_rows, cot_rows, sources):
    lines = [f"# {label}: study results", ""]
    lines.append(
        "Extracted read-only by scripts/research/extract_published.py. "
        "DSR is shown as stored in the source files (the code as it was)."
    )
    lines.append("")
    if honest:
        lines.append("## Single-asset winners: eight_signal_study")
        lines.append("")
        lines.append(f"Report generated_at: {honest['generated_at']}")
        lines.append("")
        rows = [
            [
                w["strategy"],
                w["asset"],
                fnum(w["sharpe"]),
                fnum(w["psr"]),
                fsci(w["dsr"]),
                w["n_trials"],
                fnum(w["oos_sharpe"]),
                w["is_significant"],
            ]
            for w in honest["winners"]
        ]
        lines.append(
            md_table(
                [
                    "Strategy",
                    "Winning asset",
                    "Sharpe",
                    "PSR",
                    "DSR",
                    "N trials",
                    "OOS Sharpe",
                    "Significant",
                ],
                rows,
            )
        )
        lines.append("")
        lines.append("## Sweeps per strategy and asset: eight_signal_study")
        lines.append("")
        rows = [
            [
                s["strategy"],
                s["asset"],
                s["n_combinations"],
                s["n_complete"],
                s["n_failed"],
                fnum(s["best_sharpe"]),
                json.dumps(s["best_params"], sort_keys=True),
            ]
            for s in honest["sweeps"]
        ]
        lines.append(
            md_table(
                [
                    "Strategy",
                    "Asset",
                    "Cells",
                    "Complete",
                    "Failed",
                    "Best raw Sharpe",
                    "Best parameters",
                ],
                rows,
            )
        )
        lines.append("")
        lines.append(
            "Per-asset PSR, DSR and OOS Sharpe exist only for the winning asset of "
            "each strategy (table above); the sweep files hold raw Sharpe only."
        )
        lines.append("")
    else:
        lines.append("## Single-asset winners: not available (no report.json)")
        lines.append("")
    if portfolio:
        lines.append("## Portfolio rows: portfolio_dsr_study")
        lines.append("")
        lines.append(
            f"Report generated_at: {portfolio['generated_at']}; "
            f"n_trials: {portfolio['n_trials']}; "
            f"carry from: {portfolio['carry_from_date']}"
        )
        lines.append("")
        rows = [
            [
                r["row_index"],
                r["strategy"],
                r["sizing"],
                r["n_assets"],
                fnum(r["sharpe"]),
                fnum(r["psr"]),
                fsci(r["dsr"]),
                r["n_trials"],
                fnum(r["oos_sharpe"]),
                fnum(r["total_return"]),
                fnum(r["max_drawdown"]),
                r["run_id"],
            ]
            for r in portfolio["rows"]
        ]
        lines.append(
            md_table(
                [
                    "Row",
                    "Signal",
                    "Sizer",
                    "Assets",
                    "Sharpe",
                    "PSR",
                    "DSR",
                    "N trials",
                    "OOS Sharpe",
                    "Total return",
                    "Max DD",
                    "Run id",
                ],
                rows,
            )
        )
        lines.append("")
    else:
        lines.append("## Portfolio rows: not available (no report.json)")
        lines.append("")
    lines.append(f"## Rows with PSR >= {PSR_LEVEL}")
    lines.append("")
    rows = [
        [
            h["source"],
            h["kind"],
            h["strategy"],
            h["asset_or_sizing"],
            fnum(h["sharpe"]),
            fnum(h["psr"]),
            fsci(h["dsr"]),
            h["n_trials"],
            fnum(h["oos_sharpe"]),
        ]
        for h in psr_rows
    ]
    if rows:
        lines.append(
            md_table(
                [
                    "Source",
                    "Row",
                    "Signal",
                    "Asset / sizer",
                    "Sharpe",
                    "PSR",
                    "DSR",
                    "N trials",
                    "OOS Sharpe",
                ],
                rows,
            )
        )
    else:
        lines.append("None.")
    lines.append("")
    lines.append(f"Count: {len(psr_rows)}")
    lines.append("")
    lines.append("## Rows behind: COT clears PSR 0.95 but not DSR")
    lines.append("")
    if cot_rows:
        for h in cot_rows:
            lines.append(
                f"- {h['source']}, {h['kind']}: cot_positioning, {h['asset_or_sizing']}, "
                f"PSR {fnum(h['psr'], 4)}, DSR {fsci(h['dsr'])}, N trials {h['n_trials']}"
            )
    else:
        lines.append("None in this extraction.")
    lines.append("")
    lines.append("## Regime study")
    lines.append("")
    lines.append(
        regime.get("note", "published") if not regime["published"] else "published"
    )
    if regime.get("folder_holds") is not None:
        lines.append("")
        lines.append("Folder holds: " + ", ".join(regime["folder_holds"]))
    lines.append("")
    lines.append("## Source files")
    lines.append("")
    rows = [[s["path"], s["bytes"], s["sha256"]] for s in sources]
    lines.append(md_table(["Path", "Bytes", "SHA-256"], rows))
    lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--honest", type=Path, default=Path("data/sweeps/_honest_dsr"))
    parser.add_argument(
        "--portfolio", type=Path, default=Path("data/sweeps/_portfolio_dsr")
    )
    parser.add_argument(
        "--regime",
        default="data/sweeps/_regime_conditional_dsr",
        help="folder of the regime study, or none",
    )
    parser.add_argument(
        "--out", type=Path, default=Path("data/research/published_sept")
    )
    parser.add_argument("--label", default="Published (Sep)")
    args = parser.parse_args()

    regime_dir = None if args.regime.lower() == "none" else Path(args.regime)
    sources_dirs = [args.honest.resolve(), args.portfolio.resolve()]
    if regime_dir is not None:
        sources_dirs.append(regime_dir.resolve())
    if args.out.resolve() in sources_dirs:
        print("refusing: --out is one of the source folders", file=sys.stderr)
        return 2

    sources = []
    honest = read_honest(args.honest, sources)
    portfolio = read_portfolio(args.portfolio, sources)
    regime = read_regime(regime_dir, sources)
    if honest is None and portfolio is None:
        print(
            "nothing to extract: no report.json in the given folders", file=sys.stderr
        )
        return 1
    psr_rows, cot_rows = collect_flags(honest, portfolio)

    summary = clean(
        {
            "label": args.label,
            "extractor": "scripts/research/extract_published.py",
            "psr_level": PSR_LEVEL,
            "source_files": sources,
            "honest": honest,
            "portfolio": portfolio,
            "regime": regime,
            "psr_rows": psr_rows,
            "cot_clears_psr_not_dsr": cot_rows,
        }
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8"
    )
    md = build_markdown(
        args.label, honest, portfolio, regime, psr_rows, cot_rows, sources
    )
    (args.out / "summary.md").write_text(md, encoding="utf-8")
    print(f"wrote {args.out / 'summary.json'} and {args.out / 'summary.md'}")
    print(
        f"strategies: {len(honest['winners']) if honest else 0}; "
        f"sweep files: {len(honest['sweeps']) if honest else 0}; "
        f"portfolio rows: {len(portfolio['rows']) if portfolio else 0}; "
        f"PSR>={PSR_LEVEL} rows: {len(psr_rows)}; COT rows: {len(cot_rows)}; "
        f"source files: {len(sources)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
