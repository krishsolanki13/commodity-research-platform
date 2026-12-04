"""Rebuild processed Parquet from the raw data already on disk (OPS-01).

Re-runs the documented slow path for the continuous series and for every raw
contract CSV, so that the processed Parquet reflects the current raw files:

    DataLoader(cfg).load(asset, force_reload=True)
    ContractDataLoader(cfg).load_contract(asset, ticker, force_reload=True)

Properties (from the loaders' source):
- Nothing is downloaded, and no file is deleted or edited by this script.
  Parquet is never deleted to force a rebuild.
- Continuous: DataLoader re-reads data/raw/continuous/{asset}.csv and rewrites
  data/processed/continuous/{asset}.parquet.
- Contracts: ContractParquetStore.write() MERGES with the existing Parquet
  (union of dates; the incoming row wins on an overlapping date), so processed
  history that is no longer in the raw CSV is kept. The frame the loader
  returns is derived from the raw CSV only, so the bars printed for contracts
  are raw-derived bars; the stored Parquet may hold more.
- A failure on one asset or contract is reported and the run continues; the
  exit code is non-zero if anything failed.

Stop the API and any other process that reads data/processed/ before a real run.

Usage (from the repository root, with .venv active):
    python scripts/rebuild_processed.py --dry-run
    python scripts/rebuild_processed.py
    python scripts/rebuild_processed.py --assets gold wti --no-contracts

Exit codes: 0 = OK, 1 = at least one asset or contract failed, 2 = usage or
configuration error (nothing was rebuilt).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Ensure project root is on sys.path when run as a script
project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


class AssetReport:
    """What was rebuilt for one asset."""

    def __init__(self, asset: str) -> None:
        self.asset = asset
        self.continuous: tuple[int, str, str] | None = None
        self.contracts_ok = 0
        self.contracts_bars = 0
        self.contracts_first = ""
        self.contracts_last = ""
        self.failures: list[str] = []


def _date_str(value: Any) -> str:
    return str(value)[:10]


def _frame_summary(df: Any) -> tuple[int, str, str]:
    """(bars, first date, last date) of a loader result; an empty frame is an error."""
    if len(df) == 0:
        raise ValueError("pipeline returned 0 rows")
    return len(df), _date_str(df.index.min()), _date_str(df.index.max())


def rebuild_continuous(loader: Any, asset: str) -> tuple[int, str, str]:
    """Force the continuous pipeline for one asset."""
    return _frame_summary(loader.load(asset, force_reload=True))


def rebuild_contract(loader: Any, asset: str, ticker: str) -> tuple[int, str, str]:
    """Force the contract pipeline for one raw contract CSV."""
    return _frame_summary(loader.load_contract(asset, ticker, force_reload=True))


def describe_plan(
    cfg: Any, assets: list[str], do_continuous: bool, do_contracts: bool
) -> list[str]:
    """Read-only description of what a real run would touch. Builds no loader."""
    from src.data.sources.futures_contract import (  # noqa: PLC0415
        FuturesContractSource,
        parse_contract_ticker,
    )

    source = FuturesContractSource(cfg)
    raw_continuous = Path(cfg.paths["raw_data"]) / "continuous"
    processed_continuous = Path(cfg.paths["processed_data"]) / "continuous"
    processed_contracts = Path(cfg.paths["contracts_processed"])

    lines: list[str] = []
    for asset in assets:
        lines.append(f"[{asset}]")
        if do_continuous:
            raw = raw_continuous / f"{asset}.csv"
            processed = processed_continuous / f"{asset}.parquet"
            raw_text = f"{raw.stat().st_size} bytes" if raw.is_file() else "MISSING"
            processed_text = (
                f"{processed.stat().st_size} bytes" if processed.is_file() else "absent"
            )
            lines.append(f"  continuous raw CSV: {raw} ({raw_text})")
            lines.append(
                f"  continuous processed Parquet to be replaced: {processed} "
                f"({processed_text})"
            )
        if do_contracts:
            raw_tickers = source.list_available_tickers(asset)
            asset_dir = processed_contracts / asset
            processed_tickers = (
                sorted(p.stem for p in asset_dir.glob("*.parquet"))
                if asset_dir.is_dir()
                else []
            )
            contract_root = cfg.assets[asset].get("contract_root", "")
            unparseable: list[str] = []
            for ticker in raw_tickers:
                try:
                    parse_contract_ticker(ticker, asset, contract_root)
                except ValueError:
                    unparseable.append(ticker)
            unprocessed = sorted(set(raw_tickers) - set(processed_tickers))
            orphans = sorted(set(processed_tickers) - set(raw_tickers))
            with_expiry = with_notice = 0
            for ticker in processed_tickers:
                sidecar = asset_dir / f"{ticker}.meta.json"
                if not sidecar.is_file():
                    continue
                try:
                    meta = json.loads(sidecar.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                with_expiry += bool(meta.get("expiry_date"))
                with_notice += bool(meta.get("first_notice_date"))
            lines.append(
                f"  contracts: {len(raw_tickers)} raw CSV -> load_contract("
                f"force_reload=True) each; {len(processed_tickers)} processed "
                "Parquet exist (merge-on-write keeps their history)"
            )
            lines.append(f"  raw CSV with no processed Parquet yet: {unprocessed}")
            lines.append(
                "  processed Parquet with no raw CSV (not touched by this "
                f"script): {orphans}"
            )
            lines.append(
                f"  raw tickers parse_contract_ticker cannot parse: {unparseable}"
            )
            lines.append(
                f"  existing sidecars with expiry_date set: {with_expiry}; "
                f"first_notice_date set: {with_notice} (each sidecar is "
                "rewritten from the ticker by the loader)"
            )
    return lines


def run(
    cfg: Any,
    assets: list[str],
    *,
    do_continuous: bool,
    do_contracts: bool,
    dry_run: bool,
    continuous_loader: Any = None,
    contract_loader: Any = None,
    out: Callable[[str], None] = print,
) -> int:
    """Rebuild (or, with dry_run, describe) the processed data. Returns the exit code."""
    if cfg.storage_backend != "parquet":
        out(
            f"Refusing to run: storage.backend is {cfg.storage_backend!r}; this "
            "script rebuilds the Parquet backend only."
        )
        return EXIT_USAGE

    if dry_run:
        for line in describe_plan(cfg, assets, do_continuous, do_contracts):
            out(line)
        out("DRY RUN: no loader was constructed or called; nothing was written.")
        return EXIT_OK

    started = time.monotonic()
    source: Any = None
    if do_continuous and continuous_loader is None:
        from src.data.loader import DataLoader  # noqa: PLC0415

        continuous_loader = DataLoader(cfg)
    if do_contracts:
        from src.data.sources.futures_contract import (  # noqa: PLC0415
            FuturesContractSource,
        )

        source = FuturesContractSource(cfg)
        if contract_loader is None:
            from src.data.contract_loader import ContractDataLoader  # noqa: PLC0415

            contract_loader = ContractDataLoader(cfg)

    reports: list[AssetReport] = []
    for asset in assets:
        report = AssetReport(asset)
        if do_continuous:
            try:
                report.continuous = rebuild_continuous(continuous_loader, asset)
            except Exception as exc:
                report.failures.append(f"continuous: {type(exc).__name__}: {exc}")
        if do_contracts:
            tickers = source.list_available_tickers(asset)
            if not tickers:
                out(f"  note: {asset}: no raw contract CSVs found")
            firsts: list[str] = []
            lasts: list[str] = []
            for ticker in tickers:
                try:
                    bars, first, last = rebuild_contract(contract_loader, asset, ticker)
                except Exception as exc:
                    report.failures.append(
                        f"contract {ticker}: {type(exc).__name__}: {exc}"
                    )
                    continue
                report.contracts_ok += 1
                report.contracts_bars += bars
                firsts.append(first)
                lasts.append(last)
            if firsts:
                report.contracts_first = min(firsts)
                report.contracts_last = max(lasts)
        reports.append(report)
        out(_format_report(report, do_continuous, do_contracts))

    failures = [(r.asset, f) for r in reports for f in r.failures]
    out("")
    out(f"elapsed: {time.monotonic() - started:.1f} s")
    if failures:
        for asset, failure in failures:
            out(f"FAILED {asset}: {failure}")
        out(f"RESULT: FAILED ({len(failures)} failure(s))")
        return EXIT_FAILED
    out("RESULT: OK")
    return EXIT_OK


def _format_report(report: AssetReport, do_continuous: bool, do_contracts: bool) -> str:
    parts = [f"{report.asset:<12}"]
    if do_continuous:
        if report.continuous is None:
            parts.append("continuous: FAILED")
        else:
            bars, first, last = report.continuous
            parts.append(f"continuous: {bars} bars {first}..{last}")
    if do_contracts:
        failed = sum(1 for f in report.failures if f.startswith("contract "))
        parts.append(
            f"contracts: {report.contracts_ok} ok, {failed} failed, "
            f"{report.contracts_bars} raw-derived bars "
            f"{report.contracts_first}..{report.contracts_last}"
        )
    return " | ".join(parts)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--assets",
        nargs="+",
        metavar="ASSET",
        default=None,
        help="assets to rebuild (default: all assets in config/assets.yaml)",
    )
    parser.add_argument(
        "--continuous",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="rebuild the continuous series (default: yes)",
    )
    parser.add_argument(
        "--contracts",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="rebuild every raw contract CSV (default: yes)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be rebuilt; construct no loader, write nothing",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.continuous and not args.contracts:
        print(
            "Nothing to do: both --no-continuous and --no-contracts were given.",
            file=sys.stderr,
        )
        return EXIT_USAGE

    # Config paths are relative to the repository root.
    os.chdir(project_root)
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    from src.core.config import Config  # noqa: PLC0415

    cfg = Config.load("config/")
    known = list(cfg.assets)
    assets = list(dict.fromkeys(args.assets)) if args.assets else known
    unknown = [a for a in assets if a not in known]
    if unknown:
        print(f"Unknown asset(s): {unknown}. Known: {known}", file=sys.stderr)
        return EXIT_USAGE

    return run(
        cfg,
        assets,
        do_continuous=args.continuous,
        do_contracts=args.contracts,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
