"""Read-only data-state fingerprint for the Commodity Systematic Research Platform.

Purpose
-------
Captures the state of every dataset the platform depends on (continuous futures,
contract-level futures, CFTC COT, EIA inventory, golden-master fixture, run store)
so that a data refresh can be verified mechanically: take a fingerprint before the
refresh, take one after, and compare. The comparison fails loudly if any history
was lost (fewer bars, a later first date, a contract that disappeared).

Every series with a close column also carries the SHA-256 of its closes. A hash
that changed while the rows and dates stayed the same means that stored prices
were revised. The comparison names these series as information; it does not fail.

This script never writes to data/ except the single JSON file passed via --out.
It imports nothing from src/ so that it keeps working even if src/ is broken.

Usage (from the repository root, PowerShell or bash)
----------------------------------------------------
    python scripts/data_fingerprint.py --out data/ops/fingerprint_20261201_pre.json
    ... run the refresh ...
    python scripts/data_fingerprint.py --out data/ops/fingerprint_20261201_post.json
    python scripts/data_fingerprint.py --compare \
        data/ops/fingerprint_20261201_pre.json data/ops/fingerprint_20261201_post.json

Exit codes: 0 = OK (or no regression), 1 = regression detected, 2 = usage / IO error.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd

DATE_COLUMN_CANDIDATES = (
    "date",
    "Date",
    "timestamp",
    "report_date",
    "period",
    "release_date",
    "datetime",
)


def _date_index(df: pd.DataFrame) -> pd.DatetimeIndex | None:
    """Return the observation dates of a frame, wherever they are stored."""
    if isinstance(df.index, pd.DatetimeIndex):
        idx = df.index
    else:
        idx = None
        for col in DATE_COLUMN_CANDIDATES:
            if col in df.columns:
                idx = pd.DatetimeIndex(pd.to_datetime(df[col], errors="coerce"))
                break
        if idx is None:
            for col in df.columns:
                if pd.api.types.is_datetime64_any_dtype(df[col]):
                    idx = pd.DatetimeIndex(df[col])
                    break
    if idx is None:
        return None
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    return idx.dropna()


def _summarise(path: Path) -> dict[str, Any]:
    try:
        df = pd.read_parquet(path)
    except (
        OSError,
        ValueError,
    ) as exc:  # unreadable or corrupt file: report, never raise
        return {"error": f"{type(exc).__name__}: {exc}"}
    idx = _date_index(df)
    out: dict[str, Any] = {"rows": len(df)}
    if idx is not None and len(idx) > 0:
        out["first"] = idx.min().date().isoformat()
        out["last"] = idx.max().date().isoformat()
        out["duplicate_dates"] = int(idx.duplicated().sum())
    else:
        out["first"] = out["last"] = None
    if "close" in df.columns:
        closes = df["close"].to_numpy(dtype="<f8")
        out["close_sha256"] = hashlib.sha256(closes.tobytes()).hexdigest()
    return out


def _scan_flat(directory: Path) -> dict[str, Any]:
    if not directory.exists():
        return {}
    return {p.stem: _summarise(p) for p in sorted(directory.glob("*.parquet"))}


def _scan_contracts(processed: Path, raw: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if not processed.exists():
        return result
    for asset_dir in sorted(d for d in processed.iterdir() if d.is_dir()):
        tickers = {p.stem: _summarise(p) for p in sorted(asset_dir.glob("*.parquet"))}
        firsts = [t["first"] for t in tickers.values() if t.get("first")]
        lasts = [t["last"] for t in tickers.values() if t.get("last")]
        raw_dir = raw / asset_dir.name
        result[asset_dir.name] = {
            "n_contracts": len(tickers),
            "n_raw_csv": len(list(raw_dir.glob("*.csv"))) if raw_dir.exists() else 0,
            "total_bars": int(sum(t.get("rows", 0) for t in tickers.values())),
            "earliest_bar": min(firsts) if firsts else None,
            "latest_bar": max(lasts) if lasts else None,
            "tickers": tickers,
        }
    return result


def _golden_master(repo: Path) -> dict[str, Any]:
    path = repo / "tests" / "fixtures" / "engine_golden_master.json"
    if not path.exists():
        return {"present": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"present": True, "error": str(exc)}
    keep = {
        k: data[k] for k in ("n_trades", "final_equity", "data_end_date") if k in data
    }
    keep["present"] = True
    return keep


def take_fingerprint(repo: Path) -> dict[str, Any]:
    data = repo / "data"
    runs = data / "runs"
    raw_cot = data / "raw" / "cot"
    return {
        "taken_at": _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds"),
        "repo": str(repo.resolve()),
        "continuous": _scan_flat(data / "processed" / "continuous"),
        "contracts": _scan_contracts(
            data / "processed" / "contracts", data / "raw" / "contracts"
        ),
        "cot": _scan_flat(data / "processed" / "cot"),
        "eia": _scan_flat(data / "processed" / "eia"),
        "raw_cot_zips": {
            p.name: p.stat().st_size for p in sorted(raw_cot.glob("*.zip"))
        }
        if raw_cot.exists()
        else {},
        "golden_master": _golden_master(repo),
        "runs": {
            "n_run_dirs": len([d for d in runs.iterdir() if d.is_dir()])
            if runs.exists()
            else 0,
            "index_db_present": (runs / "index.db").exists(),
        },
    }


def _print_summary(fp: dict[str, Any]) -> None:
    print(f"Fingerprint taken {fp['taken_at']} for {fp['repo']}")
    print("\nCONTINUOUS")
    for asset, s in fp["continuous"].items():
        print(
            f"  {asset:<12} rows={s.get('rows')!s:>6}  {s.get('first')} -> {s.get('last')}"
            f"  dup_dates={s.get('duplicate_dates')}"
        )
    print("\nCONTRACTS")
    for asset, s in fp["contracts"].items():
        print(
            f"  {asset:<12} contracts={s['n_contracts']:>3} raw_csv={s['n_raw_csv']:>3}"
            f"  bars={s['total_bars']:>7}  {s['earliest_bar']} -> {s['latest_bar']}"
        )
    for label in ("cot", "eia"):
        print(f"\n{label.upper()}")
        for asset, s in fp[label].items():
            print(
                f"  {asset:<12} rows={s.get('rows')!s:>6}  {s.get('first')} -> {s.get('last')}"
            )
    print(f"\nRAW COT ZIPS: {len(fp['raw_cot_zips'])} files")
    print(f"GOLDEN MASTER: {fp['golden_master']}")
    print(f"RUNS: {fp['runs']}")


def compare(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Return a list of regressions. Growth is expected; loss of history is not."""
    problems: list[str] = []

    def check_series(
        section: str, key: str, a: dict[str, Any], b: dict[str, Any] | None
    ) -> None:
        if b is None:
            problems.append(
                f"{section}/{key}: MISSING after refresh (was {a.get('rows')} rows)"
            )
            return
        if "error" in b:
            problems.append(f"{section}/{key}: unreadable after refresh: {b['error']}")
            return
        if (b.get("rows") or 0) < (a.get("rows") or 0):
            problems.append(
                f"{section}/{key}: rows fell {a.get('rows')} -> {b.get('rows')}"
            )
        if a.get("first") and b.get("first") and b["first"] > a["first"]:
            problems.append(
                f"{section}/{key}: first date moved later {a['first']} -> {b['first']}"
            )
        if a.get("last") and b.get("last") and b["last"] < a["last"]:
            problems.append(
                f"{section}/{key}: last date moved earlier {a['last']} -> {b['last']}"
            )
        if (b.get("duplicate_dates") or 0) > 0:
            problems.append(
                f"{section}/{key}: {b['duplicate_dates']} duplicate dates after refresh"
            )

    for section in ("continuous", "cot", "eia"):
        for key, a in old.get(section, {}).items():
            check_series(section, key, a, new.get(section, {}).get(key))

    for asset, a in old.get("contracts", {}).items():
        b = new.get("contracts", {}).get(asset)
        if b is None:
            problems.append(f"contracts/{asset}: asset directory MISSING after refresh")
            continue
        if (
            a.get("earliest_bar")
            and b.get("earliest_bar")
            and b["earliest_bar"] > a["earliest_bar"]
        ):
            problems.append(
                f"contracts/{asset}: earliest bar moved later "
                f"{a['earliest_bar']} -> {b['earliest_bar']}"
            )
        for ticker, ta in a.get("tickers", {}).items():
            check_series(
                f"contracts/{asset}", ticker, ta, b.get("tickers", {}).get(ticker)
            )

    for name in old.get("raw_cot_zips", {}):
        if name not in new.get("raw_cot_zips", {}):
            problems.append(f"raw_cot_zips/{name}: MISSING after refresh")

    return problems


def _price_series(fp: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every series of a fingerprint that has a close hash, by name."""
    series = {f"continuous/{key}": s for key, s in fp.get("continuous", {}).items()}
    for asset, contracts in fp.get("contracts", {}).items():
        for ticker, s in contracts.get("tickers", {}).items():
            series[f"contracts/{asset}/{ticker}"] = s
    return {name: s for name, s in series.items() if s.get("close_sha256")}


def close_changes(
    old: dict[str, Any], new: dict[str, Any]
) -> tuple[list[str], int, int]:
    """Series whose closes changed on the same dates, how many grew, how many had no hash.

    The hash of a series with other rows or dates always changes, so it says
    nothing about the old values. A series without a hash in the older
    fingerprint cannot be compared. Both kinds are only counted.
    """
    revised: list[str] = []
    grew = unknown = 0
    before = _price_series(old)
    for name, b in _price_series(new).items():
        a = before.get(name)
        if a is None:
            unknown += 1
        elif a["close_sha256"] == b["close_sha256"]:
            continue
        elif all(a.get(key) == b.get(key) for key in ("rows", "first", "last")):
            revised.append(name)
        else:
            grew += 1
    return revised, grew, unknown


def _report_close_changes(old: dict[str, Any], new: dict[str, Any]) -> None:
    revised, grew, unknown = close_changes(old, new)
    compared = len(_price_series(new)) - grew - unknown
    print("CLOSE PRICES (information, never a failure)")
    for name in revised:
        print(f"  {name}: close prices changed on the same rows and dates")
    print(f"  {compared} series compared, {len(revised)} revised")
    if grew:
        print(f"  {grew} series have other rows or dates, so their hash changed too")
    if unknown:
        print(
            f"  {unknown} series have no hash in the older file and were not compared"
        )


def _report_growth(old: dict[str, Any], new: dict[str, Any]) -> None:
    print("GROWTH (expected after a refresh)")
    for section in ("continuous", "cot", "eia"):
        for key, b in new.get(section, {}).items():
            a = old.get(section, {}).get(key, {})
            print(
                f"  {section}/{key:<12} rows {a.get('rows')} -> {b.get('rows')}"
                f"  last {a.get('last')} -> {b.get('last')}"
            )
    for asset, b in new.get("contracts", {}).items():
        a = old.get("contracts", {}).get(asset, {})
        print(
            f"  contracts/{asset:<12} contracts {a.get('n_contracts')} -> {b.get('n_contracts')}"
            f"  bars {a.get('total_bars')} -> {b.get('total_bars')}"
            f"  earliest {a.get('earliest_bar')} -> {b.get('earliest_bar')}"
        )
    print(f"  golden_master {old.get('golden_master')} -> {new.get('golden_master')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--repo", default=".", help="repository root (default: current directory)"
    )
    parser.add_argument("--out", help="write the fingerprint JSON to this path")
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("OLD", "NEW"),
        help="compare two fingerprint files",
    )
    args = parser.parse_args(argv)

    if args.compare:
        try:
            old = json.loads(Path(args.compare[0]).read_text(encoding="utf-8"))
            new = json.loads(Path(args.compare[1]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"ERROR reading fingerprints: {exc}", file=sys.stderr)
            return 2
        _report_growth(old, new)
        _report_close_changes(old, new)
        problems = compare(old, new)
        if problems:
            print(f"\nREGRESSIONS ({len(problems)}) - history was lost or corrupted:")
            for p in problems:
                print(f"  - {p}")
            return 1
        print("\nNo regressions: every series kept or extended its history.")
        return 0

    repo = Path(args.repo)
    if not (repo / "data").exists():
        print(
            f"ERROR: {repo.resolve()} has no data/ directory - run from the repository root",
            file=sys.stderr,
        )
        return 2
    fp = take_fingerprint(repo)
    _print_summary(fp)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(fp, indent=2), encoding="utf-8")
        print(f"\nWritten: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
