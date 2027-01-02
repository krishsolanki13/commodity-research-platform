"""Data quality control for OHLCV assets.

Computes a QCReport from a loaded OHLCV DataFrame: bar count, date range,
duplicate dates, bars with the high under the low, large price moves, notes and
one overall severity. Every screen that shows the health of a market reads this
report, so there is one severity rule.

Used by:
  - GET /api/system/data/qc, /api/system/data-status, /api/assets and the asset
    summary, through stored_qc(), which keeps a report until the file changes
  - scripts/acquire_data.py (optional: write_qc_report() after ingestion)

QCReport is a lightweight dataclass — no Parquet storage needed.
The /api/data/qc endpoint computes and returns in < 100ms for 4,150 bars.
"""

from __future__ import annotations

import datetime
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from src.core.config import Config
from src.core.returns import price_return
from src.data.loader import DataLoader
from src.data.store import price_file

logger = logging.getLogger(__name__)

# Thresholds for data quality flags
_LARGE_PRICE_GAP_THRESHOLD = 0.15  # 15% day-over-day gap → flag
_MIN_BARS = 252  # under one year of bars is a structural fault
_MAX_FLAGGED_SHARE = 0.05  # a larger share of flagged bars is a warning


@dataclass(frozen=True)
class QCFlag:
    """One bar that needs a look."""

    date: str  # ISO date
    violation_type: str  # duplicate_date | high_below_low | large_gap
    detail: str


@dataclass
class QCReport:
    """Data quality assessment for one asset's OHLCV history.

    data_health, the one severity rule:
      "missing": there is no price file that can be read
      "crit": a structural fault: a duplicate date, a bar with the high under
              the low, or fewer than 252 bars
      "warn": more than 5% of the bars are flagged
      "ok": everything else

    A close outside the range of its day is a note and never lowers the health:
    a settlement price is a volume-weighted average and can lie outside the
    traded high and low (ADR-001 section 3.1.4).

    flags: the bars that need a look, with the date and the reason.
    anomalies: human-readable list of the faults and flags found.
    notes: human-readable list of what is expected in this kind of series.
    """

    asset: str
    generated_at: str  # ISO datetime UTC
    bar_count: int
    from_date: str  # ISO date of first bar
    to_date: str  # ISO date of last bar
    zero_volume_days: int
    ohlc_violations: int  # bars with the high under the low
    large_gap_flags: int  # bars with > 15% day-over-day close move
    data_health: str  # "ok" | "warn" | "crit" | "missing"
    anomalies: list[str] = field(default_factory=list)
    duplicate_dates: int = 0  # bars whose date occurs more than once
    close_outside_range: int = 0  # bars with low <= high and the close outside
    notes: list[str] = field(default_factory=list)
    flags: list[QCFlag] = field(default_factory=list)

    @property
    def flagged_anomalies(self) -> int:
        """Number of flagged bars."""
        return len(self.flags)


def missing_qc(asset: str, reason: str) -> QCReport:
    """Return the report of an asset without a usable price file."""
    return QCReport(
        asset=asset,
        generated_at=datetime.datetime.now(datetime.UTC).isoformat(),
        bar_count=0,
        from_date="",
        to_date="",
        zero_volume_days=0,
        ohlc_violations=0,
        large_gap_flags=0,
        data_health="missing",
        anomalies=[reason],
    )


def _flags(mask: pd.Series, violation_type: str, detail: pd.Series) -> list[QCFlag]:
    """Return one flag for every True bar of the mask."""
    return [
        QCFlag(day.date().isoformat(), violation_type, str(text))
        for day, text in detail[mask.to_numpy()].items()
    ]


def compute_qc(ohlcv: pd.DataFrame, asset: str) -> QCReport:
    """Compute a QCReport from a loaded OHLCV DataFrame.

    Args:
        ohlcv: NormalizedOHLCV DataFrame with open/high/low/close/volume
               columns and a DatetimeIndex.
        asset: Asset identifier for the report.

    Returns:
        QCReport with all quality metrics populated.
    """
    n = len(ohlcv)
    if n == 0:
        return missing_qc(asset, "No data available")

    anomalies: list[str] = []
    notes: list[str] = []
    flags: list[QCFlag] = []

    repeated = pd.Series(ohlcv.index.duplicated(keep=False), index=ohlcv.index)
    duplicates = int(repeated.sum())
    if duplicates > 0:
        anomalies.append(f"{duplicates} bars share their date with another bar")
        detail = pd.Series("date occurs more than once", index=ohlcv.index)
        flags += _flags(repeated, "duplicate_date", detail)

    inverted = 0
    outside = 0
    if all(c in ohlcv.columns for c in ["high", "low", "close"]):
        high, low, close = ohlcv["high"], ohlcv["low"], ohlcv["close"]
        high_below_low = high < low
        inverted = int(high_below_low.sum())
        if inverted > 0:
            anomalies.append(f"{inverted} bars with the high under the low")
            detail = "high " + high.astype(str) + ", low " + low.astype(str)
            flags += _flags(high_below_low, "high_below_low", detail)
        # A bar with its high under its low has no range to be outside of
        above = (close > high) & ~high_below_low
        below = (close < low) & ~high_below_low
        outside = int((above | below).sum())
        if outside > 0:
            notes.append(
                f"{outside} closes outside the range of their day "
                f"({int(above.sum())} above the high, {int(below.sum())} below "
                "the low): settlement prices, expected in this series"
            )

    large_gaps = 0
    if "close" in ohlcv.columns:
        move = price_return(ohlcv["close"].ffill())
        large = move.abs() > _LARGE_PRICE_GAP_THRESHOLD
        large_gaps = int(large.sum())
        if large_gaps > 0:
            anomalies.append(
                f"{large_gaps} price moves of more than "
                f"{_LARGE_PRICE_GAP_THRESHOLD:.0%} in a day"
            )
            detail = move.map(lambda value: f"close moved {value:+.1%} in a day")
            flags += _flags(large, "large_gap", detail)

    zero_vol = int((ohlcv["volume"] == 0).sum()) if "volume" in ohlcv.columns else 0
    if zero_vol > 0:
        notes.append(f"{zero_vol} bars with zero volume")

    if n < _MIN_BARS:
        anomalies.append(f"Only {n} bars, at least {_MIN_BARS} are needed")
    if duplicates > 0 or inverted > 0 or n < _MIN_BARS:
        data_health = "crit"
    elif large_gaps / n > _MAX_FLAGGED_SHARE:
        data_health = "warn"
    else:
        data_health = "ok"

    logger.info(
        "QC: %s, %d bars, health=%s, duplicates=%d, high<low=%d, moves=%d",
        asset,
        n,
        data_health,
        duplicates,
        inverted,
        large_gaps,
    )

    return QCReport(
        asset=asset,
        generated_at=datetime.datetime.now(datetime.UTC).isoformat(),
        bar_count=n,
        from_date=ohlcv.index[0].date().isoformat(),
        to_date=ohlcv.index[-1].date().isoformat(),
        zero_volume_days=zero_vol,
        ohlc_violations=inverted,
        large_gap_flags=large_gaps,
        data_health=data_health,
        anomalies=anomalies,
        duplicate_dates=duplicates,
        close_outside_range=outside,
        notes=notes,
        flags=sorted(flags, key=lambda flag: flag.date),
    )


# One report per price file, with the write time and size it was made from
_reports: dict[Path, tuple[tuple[int, int], QCReport]] = {}


def stored_qc(asset: str, config: Config) -> QCReport:
    """Return the report of the stored price file of an asset.

    The report is made once and kept until the write time or the size of the
    file changes. With another store than the file it is made on every call. An
    asset that cannot be loaded gives a "missing" report.
    """
    path = price_file(config, asset).resolve()
    stamp: tuple[int, int] | None = None
    if config.storage_backend == "parquet" and path.exists():
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_size)
        known = _reports.get(path)
        if known is not None and known[0] == stamp:
            return known[1]
    try:
        report = compute_qc(DataLoader(config).load(asset), asset)
    except Exception as exc:  # noqa: BLE001
        return missing_qc(asset, f"No price data for '{asset}': {str(exc)[:200]}")
    if stamp is not None:
        _reports[path] = (stamp, report)
    return report


def price_file_written_at(asset: str, config: Config) -> datetime.datetime | None:
    """Return when the processed price file of an asset was written, in UTC."""
    path = price_file(config, asset)
    if not path.exists():
        return None
    return datetime.datetime.fromtimestamp(path.stat().st_mtime, tz=datetime.UTC)


def write_qc_report(qc_report: QCReport, qc_dir: Path | None = None) -> Path:
    """Persist a QCReport to disk as JSON.

    Writes to {qc_dir}/{asset}_{date}.json.
    Default qc_dir: data/qc/.

    Args:
        qc_report: Computed QCReport.
        qc_dir: Override directory (default: data/qc/).

    Returns:
        Path to the written JSON file.
    """
    base_dir = qc_dir or Path(Config.load().paths["qc"])
    base_dir.mkdir(parents=True, exist_ok=True)

    date_str = datetime.date.today().isoformat()
    out_path = base_dir / f"{qc_report.asset}_{date_str}.json"

    data = {
        "asset": qc_report.asset,
        "generated_at": qc_report.generated_at,
        "bar_count": qc_report.bar_count,
        "from_date": qc_report.from_date,
        "to_date": qc_report.to_date,
        "zero_volume_days": qc_report.zero_volume_days,
        "ohlc_violations": qc_report.ohlc_violations,
        "duplicate_dates": qc_report.duplicate_dates,
        "close_outside_range": qc_report.close_outside_range,
        "large_gap_flags": qc_report.large_gap_flags,
        "data_health": qc_report.data_health,
        "anomalies": qc_report.anomalies,
        "notes": qc_report.notes,
    }
    out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    logger.info("QC report written: %s", out_path)
    return out_path
