"""Prints the rows of the portfolio DSR report.json (September 2026 study).

Origin: diagnostics_print_portfolio_dsr.py (57 lines, last modified 2026-09-07 13:35:34,
SHA-256 CCB5CFECC0891B31EC3892D1E5FFCF430B04EAFFE9A41240493D7CD2237ACE80), an
untracked investigation script kept outside version control. Copied here on
2026-12-07 by EM15-0 P3 so that the published September numbers and the EM15
before column come from version-controlled code. The logic is unchanged.

Purpose: reads report.json written by portfolio_dsr_study.py and prints one line
per portfolio row, then whether any row is significant and the best rows by DSR
and by Sharpe. This script has no output of its own: --out names the folder that
holds report.json, the same folder that portfolio_dsr_study.py --out writes
(default data/sweeps/_portfolio_dsr, the original location).

Differences from the original: this docstring and the --out argument. The script
needs no src imports.
"""

import argparse
import json
import math
from pathlib import Path

parser = argparse.ArgumentParser(
    description=__doc__,
    formatter_class=argparse.RawDescriptionHelpFormatter,
)
parser.add_argument(
    "--out",
    type=Path,
    default=Path("data/sweeps/_portfolio_dsr"),
    help="folder that holds report.json (default: %(default)s)",
)
args = parser.parse_args()

d = json.loads((args.out / "report.json").read_text(encoding="utf-8"))
print("generated", d["generated_at"])
print("step0", d["step0_signature"])
print("wf", d["step0_portfolio_walk_forward"])
print(
    "n_trials",
    d["n_trials"],
    "carry_from",
    d["carry_from_date"],
    "rows",
    len(d["rows"]),
)
print()


def fmt(x, n=4):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "nan"
    return format(float(x), f".{n}f")


for r in d["rows"]:
    if r.get("status") != "complete":
        print("FAILED", r.get("strategy"), r.get("sizing"), r.get("error"))
        continue
    print(
        r["strategy"],
        r["sizing"],
        "n=",
        r["n_assets"],
        "sharpe",
        fmt(r["sharpe"]),
        "IS",
        fmt(r["is_sharpe"]),
        "OOS",
        fmt(r["oos_sharpe"]),
        "div",
        fmt(r["div_benefit"], 3),
        "corr",
        fmt(r["avg_pairwise_corr"], 3),
        "dsr",
        fmt(r["dsr"], 8),
        "sig",
        r["is_significant"],
        "skipped",
        r.get("skipped"),
        "window",
        r.get("window"),
        "psr",
        fmt(r.get("psr")),
    )

complete = [r for r in d["rows"] if r.get("status") == "complete"]
print("any_sig", any(r.get("is_significant") for r in complete))
print("n_complete", len(complete))
if complete:
    best = max(complete, key=lambda r: r.get("dsr") if r.get("dsr") is not None else -1)
    print("best_dsr", best["strategy"], best["sizing"], best["dsr"], best["sharpe"])
    best_s = max(
        complete, key=lambda r: r.get("sharpe") if r.get("sharpe") is not None else -99
    )
    print(
        "best_sharpe",
        best_s["strategy"],
        best_s["sizing"],
        best_s["sharpe"],
        best_s["dsr"],
    )
