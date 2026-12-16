#!/usr/bin/env python
"""Download and process CFTC COT disaggregated futures data.

Downloads annual ZIP files from CFTC, selects each platform asset by its CFTC
contract market code, computes net speculative positioning (Managed Money
longs minus Managed Money shorts) and a rolling percentile rank, attaches the
publication dates, and saves data/processed/cot/{asset}.parquet.

Selection is by the stripped contract market code, never by market name: the
2010 to 2014 files carry a trailing space and other market names, and the name
of a market changes over the years. The market name is kept as metadata.

    gold 088691, silver 084691, copper 085692, wti 067651,
    natural_gas 023651, brent 06765T (first report 2011-10-18)

Every processed row is indexed by its report date and carries release_date (the
day the CFTC published it), effective_date (the first business day after the
release; a signal may use the row from that day on), release_verified and
release_basis. The dates come from src/data/release_calendar.py and
config/release_overrides.yaml.

Usage:
    python scripts/acquire_cot_data.py
    python scripts/acquire_cot_data.py --no-download --cutoff 2026-12-03
    python scripts/acquire_cot_data.py --refresh-current-year
    python scripts/acquire_cot_data.py --years 2020 2021 2022

The processed files are built from every cached ZIP in data/raw/cot, whatever
--years says; --years controls the download only. A cached year is not
downloaded again unless --refresh-current-year names it (the current year, and
the previous year in January). --no-download builds from the cache and touches
no network. --cutoff drops every row whose effective date is after the given
day. A build that would write fewer rows than a file already holds is refused
unless --allow-shrink is given. Writes are atomic: a temporary file is
replaced over the target, so a failed write leaves the old file intact.

TLS: certificates are verified with the operating system store (truststore)
when it is installed, else with certifi. --insecure turns verification off and
logs a warning.
User-Agent note: CFTC server returns 403 without a browser User-Agent.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import ssl
import sys
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple
from urllib.error import URLError
from urllib.request import Request, urlopen

import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data.cot_loader import COT_CONTRACT_CODES  # noqa: E402
from src.data.release_calendar import (  # noqa: E402
    OverrideTable,
    cot_release_table,
    load_overrides,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

RAW_DIR = Path("data/raw/cot")
PROCESSED_DIR = Path("data/processed/cot")
CFTC_URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"

CODE_TO_ASSET: dict[str, str] = {
    code: asset for asset, code in COT_CONTRACT_CODES.items()
}

PROCESSED_COLUMNS = [
    "net_speculative",
    "long_specs",
    "short_specs",
    "percentile_rank",
    "contract_code",
    "market_name",
    "report_date",
    "release_date",
    "effective_date",
    "release_verified",
    "release_basis",
]


class ShrinkError(RuntimeError):
    """A build would write fewer rows than the file it replaces holds."""


class ColumnChoice(NamedTuple):
    """Names of the columns that the processor reads from a CFTC file."""

    market: str
    code: str
    long: str
    short: str
    dates: list[str]


def build_ssl_context(insecure: bool = False) -> ssl.SSLContext:
    """Return a verifying SSL context: truststore if installed, else certifi."""
    if insecure:
        logger.warning("TLS verification is OFF (--insecure)")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())


def download_year(
    year: int,
    *,
    raw_dir: Path = RAW_DIR,
    refresh: bool = False,
    insecure: bool = False,
) -> Path | None:
    """Download the COT ZIP of a year. Returns the local path or None on failure.

    A cached file is kept unless ``refresh`` is true. The download is written
    to a temporary file, checked as a ZIP, and replaced over the target.
    """
    raw_dir.mkdir(parents=True, exist_ok=True)
    out_path = raw_dir / f"fut_disagg_{year}.zip"
    if out_path.exists() and not refresh:
        logger.info("Year %d: already downloaded at %s", year, out_path)
        return out_path

    url = CFTC_URL.format(year=year)
    logger.info("Downloading COT %d from %s ...", year, url)
    tmp_path = out_path.with_name(out_path.name + ".tmp")
    try:
        # CFTC server returns 403 without a browser User-Agent header
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, context=build_ssl_context(insecure), timeout=60) as response:
            data = response.read()
        tmp_path.write_bytes(data)
        if not zipfile.is_zipfile(tmp_path):
            logger.error("Year %d: the download is not a ZIP file", year)
            return None
        os.replace(tmp_path, out_path)
        logger.info("Year %d: downloaded (%d bytes)", year, len(data))
        return out_path
    except URLError as exc:
        logger.error("Year %d: download failed - %s", year, exc)
        return None
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def cached_zip_paths(raw_dir: Path = RAW_DIR) -> list[Path]:
    """Every cached COT ZIP in the raw folder, in file-name order."""
    return sorted(raw_dir.glob("fut_disagg_*.zip"))


def parse_zip(zip_path: Path) -> pd.DataFrame:
    """Parse a CFTC COT ZIP file into a raw DataFrame of text columns.

    Every value is read as text so that a contract code keeps its leading
    zeros and its trailing space until the processor strips it.
    """
    with zipfile.ZipFile(zip_path) as zf:
        csv_files = [
            n for n in zf.namelist() if n.endswith(".csv") or n.endswith(".txt")
        ]
        if not csv_files:
            logger.warning("No data file in %s", zip_path)
            return pd.DataFrame()
        with zf.open(csv_files[0]) as f:
            df = pd.read_csv(f, low_memory=False, dtype=str, keep_default_na=False)
        df.columns = [c.lower().strip() for c in df.columns]
        return df


def select_columns(columns: Sequence[str]) -> ColumnChoice | None:
    """Pick the market, code, Managed Money and date columns by name.

    The Managed Money long and short columns are the "all" positions columns;
    when those exact names are absent the first column that mentions
    m_money, long (or short) and not spread is used.
    """
    cols = list(columns)
    market = next((c for c in cols if "market" in c and "exchange" in c), None)
    code = "cftc_contract_market_code" if "cftc_contract_market_code" in cols else None
    if code is None:
        code = next((c for c in cols if "contract_market_code" in c), None)

    def money(side: str) -> str | None:
        exact = f"m_money_positions_{side}_all"
        if exact in cols:
            return exact
        return next(
            (c for c in cols if "m_money" in c and side in c and "spread" not in c),
            None,
        )

    long_col = money("long")
    short_col = money("short")
    dates = [c for c in cols if "mm_dd_yyyy" in c or "yyyy-mm-dd" in c]
    if market is None or code is None or long_col is None or short_col is None:
        return None
    return ColumnChoice(market, code, long_col, short_col, dates)


def _percentile_rank(net: pd.Series) -> pd.Series:
    return net.rolling(window=52, min_periods=10).apply(
        lambda x: float((x.iloc[:-1] < x.iloc[-1]).sum() / max(len(x) - 1, 1) * 100),
        raw=False,
    )


def build_processed(
    all_years_df: pd.DataFrame,
    cutoff: dt.date | None = None,
    overrides: OverrideTable | None = None,
) -> dict[str, pd.DataFrame]:
    """Build the per-asset processed frames from the combined raw text frame.

    No file is read or written. Rows are selected by the stripped contract
    code. When ``cutoff`` is given, rows whose effective date is after it are
    dropped before the percentile rank is computed.
    """
    choice = select_columns(list(all_years_df.columns))
    if choice is None:
        raise ValueError(
            "Could not identify the required columns. Found: "
            f"{list(all_years_df.columns[:20])}"
        )
    logger.info(
        "Columns: market=%s code=%s long=%s short=%s dates=%s",
        choice.market,
        choice.code,
        choice.long,
        choice.short,
        choice.dates,
    )

    code = all_years_df[choice.code].astype(str).str.strip()
    df = all_years_df[code.isin(CODE_TO_ASSET)].copy()
    df["contract_code"] = code[df.index]
    df["market_name"] = df[choice.market].astype(str).str.strip()

    # Two date column formats exist across years (mm_dd_yyyy and yyyy-mm-dd).
    # Combine both into one report date.
    report = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")
    for date_col in choice.dates:
        parsed = pd.to_datetime(df[date_col], errors="coerce", format="mixed")
        report = report.fillna(parsed)
    missing_dates = int(report.isna().sum())
    if missing_dates:
        raise ValueError(
            f"{missing_dates} rows of the six contract codes have no parsable report date"
        )
    df["date"] = report

    long_raw = pd.to_numeric(df[choice.long], errors="coerce")
    short_raw = pd.to_numeric(df[choice.short], errors="coerce")
    n_filled = int(long_raw.isna().sum() + short_raw.isna().sum())
    if n_filled:
        logger.warning("%d empty Managed Money values were read as 0", n_filled)
    df["long_specs"] = long_raw.fillna(0).astype("int64")
    df["short_specs"] = short_raw.fillna(0).astype("int64")
    df["net_speculative"] = df["long_specs"] - df["short_specs"]
    df["asset"] = df["contract_code"].map(CODE_TO_ASSET)

    if cutoff is not None:
        # A report released after the cutoff cannot have an effective date on
        # or before it, so these rows are dropped before the calendar runs.
        df = df[df["date"] <= pd.Timestamp(cutoff)]
    if df.empty:
        return {}

    table = cot_release_table(df["date"].unique(), overrides).set_index("report_date")
    frames: dict[str, pd.DataFrame] = {}
    for asset, group in df.groupby("asset"):
        asset_df = group.sort_values("date")
        n_duplicates = int(asset_df["date"].duplicated().sum())
        if n_duplicates:
            logger.warning("%s: %d duplicate report dates dropped", asset, n_duplicates)
        joined = (
            asset_df.drop_duplicates("date").set_index("date").join(table, how="left")
        )
        if cutoff is not None:
            joined = joined[joined["effective_date"] <= pd.Timestamp(cutoff)]
        if joined.empty:
            continue
        joined["percentile_rank"] = _percentile_rank(joined["net_speculative"])
        joined["report_date"] = joined.index
        out = joined[PROCESSED_COLUMNS].copy()
        for column in ("report_date", "release_date", "effective_date"):
            out[column] = pd.DatetimeIndex(out[column]).tz_localize("UTC")
        out.index = pd.DatetimeIndex(out.index).tz_localize("UTC")
        out.index.name = "date"
        frames[str(asset)] = out
    return frames


def summary_lines(frames: dict[str, pd.DataFrame]) -> list[str]:
    """One line per asset: rows, first and last report date, first and last effective date."""
    lines = []
    for asset in sorted(frames):
        f = frames[asset]
        lines.append(
            "{} rows={} first_report={} last_report={} first_effective={} "
            "last_effective={} unverified_release_rows={}".format(
                asset,
                len(f),
                f.index[0].date(),
                f.index[-1].date(),
                f["effective_date"].iloc[0].date(),
                f["effective_date"].iloc[-1].date(),
                int((~f["release_verified"]).sum()),
            )
        )
    return lines


def write_processed(
    frames: dict[str, pd.DataFrame],
    out_dir: Path = PROCESSED_DIR,
    allow_shrink: bool = False,
) -> list[Path]:
    """Write the per-asset Parquet files: shrink guard first, then atomic writes."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not allow_shrink:
        for asset, frame in frames.items():
            target = out_dir / f"{asset}.parquet"
            if target.exists():
                existing = pq.ParquetFile(target).metadata.num_rows
                if len(frame) < existing:
                    raise ShrinkError(
                        f"{target}: the build has {len(frame)} rows, the file holds "
                        f"{existing}; nothing was written (use --allow-shrink)"
                    )
    written = []
    for asset, frame in frames.items():
        target = out_dir / f"{asset}.parquet"
        tmp = target.with_name(target.name + ".tmp")
        try:
            frame.to_parquet(tmp, engine="pyarrow")
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()
        written.append(target)
        logger.info("Saved %s: %d weekly records", target, len(frame))
    return written


def main(argv: Sequence[str] | None = None) -> int:
    today = dt.date.today()
    parser = argparse.ArgumentParser(description="Download and process CFTC COT data")
    parser.add_argument(
        "--years",
        nargs="+",
        type=int,
        default=list(range(2010, today.year + 1)),
        help="Years to download (default: 2010 to current year). Download only.",
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="Build from the cached ZIP files and use no network",
    )
    parser.add_argument(
        "--refresh-current-year",
        action="store_true",
        help="Download the current year again (and the previous year in January)",
    )
    parser.add_argument(
        "--cutoff",
        type=dt.date.fromisoformat,
        default=None,
        help="YYYY-MM-DD: drop rows whose effective date is after this day",
    )
    parser.add_argument(
        "--allow-shrink",
        action="store_true",
        help="Allow a build with fewer rows than an existing processed file",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Turn TLS verification off (logs a warning)",
    )
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--out-dir", type=Path, default=PROCESSED_DIR)
    args = parser.parse_args(argv)

    if not args.no_download:
        for year in args.years:
            refresh = args.refresh_current_year and (
                year == today.year or (year == today.year - 1 and today.month == 1)
            )
            download_year(
                year, raw_dir=args.raw_dir, refresh=refresh, insecure=args.insecure
            )

    zips = cached_zip_paths(args.raw_dir)
    all_dfs = [df for df in (parse_zip(p) for p in zips) if not df.empty]
    if not all_dfs:
        logger.error(
            "No COT data in %s. Check the cache or the connection.", args.raw_dir
        )
        return 1

    combined = pd.concat(all_dfs, ignore_index=True)
    logger.info("Combined: %d rows across %d files", len(combined), len(all_dfs))
    frames = build_processed(combined, args.cutoff, load_overrides())
    if not frames:
        logger.error("No rows after the cutoff.")
        return 1
    for line in summary_lines(frames):
        logger.info(line)
    try:
        write_processed(frames, args.out_dir, args.allow_shrink)
    except ShrinkError as exc:
        logger.error("%s", exc)
        return 2
    logger.info("COT data acquisition complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
