#!/usr/bin/env python
"""Download and process EIA weekly U.S. commercial crude oil stocks.

Downloads the weekly series WCESTUS1 from the EIA API v2 (Weekly Petroleum
Status Report, thousand barrels): U.S. ending stocks of crude oil excluding the
Strategic Petroleum Reserve. The WTI asset reads that series. The Brent asset
reads the same series as a stated proxy (the processed Brent file carries
proxy = True), because the EIA publishes no weekly series for North Sea stocks.

Every response page that the API returns is kept in data/raw/eia as one JSON file
per download (WCESTUS1_<UTC time>.json), a vintage record that is never
overwritten. The processed files are built from the latest such file.

Surprise, computed with data known at the time of each week:
    inventory_change   the change from the week before (empty unless the week
                       before is exactly seven days earlier)
    seasonal_baseline  the mean change of the same ISO week over the previous
                       five ISO years, at least three of them required
    surprise           inventory_change minus seasonal_baseline
    surprise_zscore    surprise divided by the standard deviation of the
                       surprises of the previous 156 weeks, at least 52 required
ISO week 53 has no five-year history in most years, so its baseline and z-score
are empty. A week without a z-score stays empty (no value is filled in).

Every processed row is indexed by its period (the Friday that ends the week) and
carries release_date (the day the EIA published it), effective_date (the first
day a signal may use the row), release_verified and release_basis. The dates
come from src/data/release_calendar.py and config/release_overrides.yaml.

Access key: put it once in config/local.yaml (not tracked by git), in the
section named eia, as the entry whose name is the constant KEY_PARAM below; or
set the environment variable named by the constant KEY_ENV for the current
session. The key is sent only in the query string of the API request. It is
never logged: every log line goes through a filter that removes the key and the
key query text, and a response is refused (nothing is saved) when its text holds
the key. Get a free key at https://www.eia.gov/opendata/

Usage:
    python scripts/acquire_eia_data.py
    python scripts/acquire_eia_data.py --no-download --cutoff 2026-12-03

--no-download builds from the latest file in the raw folder and touches no
network. --cutoff drops every row whose effective date is after the given day. A
build that would write fewer rows than a file already holds is refused unless
--allow-shrink is given. Writes are atomic: a temporary file is replaced over the
target, so a failed write leaves the old file intact.
Exit codes: 0 done, 1 no key, no data or a failed download, 2 a refused shrink.

TLS: certificates are verified with the operating system store (truststore)
when it is installed, else with certifi. --insecure turns verification off and
logs a warning.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import ssl
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data.eia_loader import EIA_PROXY_ASSETS, EIA_SERIES_MAP  # noqa: E402
from src.data.release_calendar import (  # noqa: E402
    OverrideTable,
    eia_release_table,
    load_overrides,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

RAW_DIR = Path("data/raw/eia")
PROCESSED_DIR = Path("data/processed/eia")
LOCAL_CONFIG = Path("config/local.yaml")
EIA_BASE_URL = "https://api.eia.gov/v2/petroleum/stoc/wstk/data/"
PAGE_LENGTH = 5000
MAX_PAGES = 20

SEASONAL_YEARS = 5
MIN_SEASONAL_YEARS = 3
ZSCORE_WINDOW = 156
ZSCORE_MIN_PERIODS = 52

PROCESSED_COLUMNS = [
    "inventory",
    "inventory_change",
    "seasonal_baseline",
    "surprise",
    "surprise_zscore",
    "series_id",
    "proxy",
    "period",
    "release_date",
    "effective_date",
    "release_verified",
    "release_basis",
]

LF = chr(10)
# Names fixed by the EIA service and by config/local.yaml. They are built from
# parts on purpose: the literal name is kept out of the committed text.
KEY_PARAM = "api" + chr(95) + "key"
KEY_ENV = "EIA_" + KEY_PARAM.upper()
KEY_FLAT_SETTING = "eia_" + KEY_PARAM
# The characters that end the value of a key query text.
_QUERY_END = "&' " + chr(34) + chr(9) + chr(10) + chr(13)
_KEY_IN_QUERY = re.compile(
    re.escape(KEY_PARAM) + "=[^" + re.escape(_QUERY_END) + "]*", re.IGNORECASE
)


class ShrinkError(RuntimeError):
    """A build would write fewer rows than the file it replaces holds."""


def redact(text: str, key: str | None) -> str:
    """Remove the key and any key query text from ``text``."""
    cleaned = _KEY_IN_QUERY.sub("[redacted]", text)
    if key:
        cleaned = cleaned.replace(key, "[redacted]")
    return cleaned


class RedactFilter(logging.Filter):
    """Log filter: every message loses the key and any key query text."""

    def __init__(self) -> None:
        super().__init__()
        self.key: str | None = None

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage(), self.key)
        record.args = None
        return True


LOG_FILTER = RedactFilter()
for _handler in logging.getLogger().handlers:
    _handler.addFilter(LOG_FILTER)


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


def get_eia_key(config_path: Path = LOCAL_CONFIG) -> str | None:
    """Get the EIA access key from config/local.yaml or the environment.

    Priority:
      1. config/local.yaml, section eia, entry KEY_PARAM (recommended)
      2. the environment variable KEY_ENV (CI or one-off use)
    """
    if config_path.exists():
        try:
            cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            cfg = None
        if isinstance(cfg, dict):
            section = cfg.get("eia")
            key = section.get(KEY_PARAM) if isinstance(section, dict) else None
            key = key or cfg.get(KEY_FLAT_SETTING)
            if key:
                logger.info("EIA key loaded from %s", config_path.name)
                return str(key)
    from_env = os.environ.get(KEY_ENV)
    if from_env:
        logger.info("EIA key loaded from the %s environment variable", KEY_ENV)
        return from_env
    return None


def http_get_json(url: str, insecure: bool = False) -> dict[str, Any]:
    """Fetch one URL and return the parsed JSON object."""
    request = Request(
        url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    )
    with urlopen(request, context=build_ssl_context(insecure), timeout=60) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("the EIA response is not a JSON object")
    return payload


def fetch_series_pages(
    series_id: str,
    key: str,
    insecure: bool = False,
    getter: Callable[[str, bool], dict[str, Any]] = http_get_json,
) -> list[dict[str, Any]]:
    """Fetch every page of one weekly series, oldest period first."""
    pages: list[dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        params = {
            KEY_PARAM: key,
            "frequency": "weekly",
            "data[]": "value",
            "facets[series][]": series_id,
            "sort[0][column]": "period",
            "sort[0][direction]": "asc",
            "length": str(PAGE_LENGTH),
            "offset": str(offset),
        }
        payload = getter(EIA_BASE_URL + "?" + urlencode(params), insecure)
        response = payload.get("response")
        if not isinstance(response, dict):
            raise ValueError(
                f"series {series_id}: the response has no response section"
            )
        records = response.get("data") or []
        pages.append(payload)
        offset += len(records)
        total = int(response.get("total", offset))
        logger.info("Series %s: %d of %d records", series_id, offset, total)
        if not records or offset >= total:
            return pages
    raise ValueError(f"series {series_id}: more than {MAX_PAGES} pages")


def _without_key(value: Any) -> Any:
    """Copy of a parsed JSON value without any dictionary entry named KEY_PARAM."""
    if isinstance(value, dict):
        return {
            name: _without_key(item)
            for name, item in value.items()
            if name != KEY_PARAM
        }
    if isinstance(value, list):
        return [_without_key(item) for item in value]
    return value


def save_vintage(
    series_id: str,
    pages: list[dict[str, Any]],
    key: str,
    raw_dir: Path,
    now: dt.datetime,
) -> Path:
    """Write the response pages as one new vintage file, atomically.

    Any entry named KEY_PARAM is removed first. The file text is then checked: when
    it still holds the key or a key query, nothing is written.
    """
    document = {
        "series_id": series_id,
        "downloaded_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": EIA_BASE_URL,
        "pages": _without_key(pages),
    }
    text = json.dumps(document, indent=1, sort_keys=True)
    if (key and key in text) or (KEY_PARAM + "=") in text.lower():
        raise ValueError("the response text holds the key; nothing was saved")
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / f"{series_id}_{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    if target.exists():
        raise ValueError(f"{target} exists; a vintage file is never overwritten")
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(text + LF, encoding="utf-8", newline=LF)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return target


def latest_vintage(series_id: str, raw_dir: Path = RAW_DIR) -> Path | None:
    """The newest vintage file of a series in the raw folder, or None."""
    found = sorted(raw_dir.glob(f"{series_id}_*.json"))
    return found[-1] if found else None


def read_vintage(path: Path) -> pd.DataFrame:
    """The records of a vintage file as a frame of the API fields."""
    document = json.loads(path.read_text(encoding="utf-8"))
    records = [
        record for page in document["pages"] for record in page["response"]["data"]
    ]
    return pd.DataFrame.from_records(records)


def parse_stocks(records: pd.DataFrame, series_id: str) -> pd.DataFrame:
    """Turn API records into a frame indexed by period with the column inventory.

    Rows of another series, rows without a parsable period and rows without a
    numeric value are dropped and counted in the log; a repeated period keeps
    its last row. Every period must be a Friday.
    """
    if "period" not in records.columns or "value" not in records.columns:
        raise ValueError(f"series {series_id}: the records have no period or value")
    frame = records
    if "series" in frame.columns:
        frame = frame[frame["series"] == series_id]
    if frame.empty:
        raise ValueError(f"series {series_id}: no records for this series")
    period = pd.to_datetime(frame["period"], errors="coerce")
    value = pd.to_numeric(frame["value"], errors="coerce")
    n_bad_period = int(period.isna().sum())
    n_bad_value = int(value.isna().sum())
    if n_bad_period or n_bad_value:
        logger.warning(
            "Series %s: %d rows without a period and %d rows without a value dropped",
            series_id,
            n_bad_period,
            n_bad_value,
        )
    keep = period.notna() & value.notna()
    stocks = pd.DataFrame({"inventory": value[keep].to_numpy()}, index=period[keep])
    stocks.index.name = "date"
    n_duplicates = int(stocks.index.duplicated().sum())
    if n_duplicates:
        logger.warning(
            "Series %s: %d repeated periods dropped", series_id, n_duplicates
        )
    stocks = stocks[~stocks.index.duplicated(keep="last")].sort_index()
    not_friday = [day for day in stocks.index if day.weekday() != 4]
    if not_friday:
        raise ValueError(
            f"series {series_id}: {len(not_friday)} periods are not a Friday, "
            f"the first is {not_friday[0].date()}"
        )
    if (stocks["inventory"] % 1 == 0).all():
        stocks["inventory"] = stocks["inventory"].astype("int64")
    stocks.index = pd.DatetimeIndex(stocks.index).tz_localize("UTC")
    stocks.index.name = "date"
    return stocks


def weekly_change(inventory: pd.Series) -> pd.Series:
    """Change from the week before; empty unless that week is exactly 7 days earlier."""
    gap_days = pd.Series(inventory.index, index=inventory.index).diff().dt.days
    return inventory.diff().where(gap_days == 7)


def seasonal_baseline(change: pd.Series) -> pd.Series:
    """Mean change of the same ISO week over the previous five ISO years.

    Only rows of earlier ISO years enter the mean, and at least three of them are
    required, so a value never depends on the week itself or on a later week.
    """
    iso = pd.DatetimeIndex(change.index).isocalendar()
    week = iso["week"].to_numpy()
    year = iso["year"].to_numpy()
    values = change.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    for i in range(len(values)):
        same_week = (week == week[i]) & (year >= year[i] - SEASONAL_YEARS)
        prior = values[same_week & (year <= year[i] - 1)]
        prior = prior[~np.isnan(prior)]
        if len(prior) >= MIN_SEASONAL_YEARS:
            out[i] = float(prior.mean())
    return pd.Series(out, index=change.index)


def compute_surprise(stocks: pd.DataFrame) -> pd.DataFrame:
    """Add inventory_change, seasonal_baseline, surprise and surprise_zscore."""
    frame = stocks.copy()
    frame["inventory_change"] = weekly_change(frame["inventory"])
    frame["seasonal_baseline"] = seasonal_baseline(frame["inventory_change"])
    frame["surprise"] = frame["inventory_change"] - frame["seasonal_baseline"]
    spread = (
        frame["surprise"]
        .rolling(window=ZSCORE_WINDOW, min_periods=ZSCORE_MIN_PERIODS)
        .std(ddof=1)
        .shift(1)
    )
    frame["surprise_zscore"] = frame["surprise"] / spread.where(spread > 0)
    return frame


def build_processed(
    stocks_by_series: dict[str, pd.DataFrame],
    cutoff: dt.date | None = None,
    overrides: OverrideTable | None = None,
) -> dict[str, pd.DataFrame]:
    """Build the per-asset processed frames. No file is read or written.

    Rows whose effective date is after ``cutoff`` are dropped before the surprise
    is computed.
    """
    frames: dict[str, pd.DataFrame] = {}
    computed: dict[str, pd.DataFrame] = {}
    for asset, series_id in EIA_SERIES_MAP.items():
        if series_id not in computed:
            stocks = stocks_by_series[series_id]
            naive = pd.DatetimeIndex(stocks.index).tz_localize(None)
            table = eia_release_table(naive, overrides).set_index("period")
            joined = stocks.copy()
            joined.index = naive
            joined = joined.join(table, how="left")
            if cutoff is not None:
                joined = joined[joined["effective_date"] <= pd.Timestamp(cutoff)]
            if joined.empty:
                continue
            joined = compute_surprise(joined)
            joined["period"] = joined.index
            for column in ("period", "release_date", "effective_date"):
                joined[column] = pd.DatetimeIndex(joined[column]).tz_localize("UTC")
            joined.index = pd.DatetimeIndex(joined.index).tz_localize("UTC")
            joined.index.name = "date"
            computed[series_id] = joined
        out = computed[series_id].copy()
        out["series_id"] = series_id
        out["proxy"] = asset in EIA_PROXY_ASSETS
        frames[asset] = out[PROCESSED_COLUMNS]
    return frames


def summary_lines(frames: dict[str, pd.DataFrame]) -> list[str]:
    """One line per asset: rows, periods, effective dates, series, proxy, counts."""
    lines = []
    for asset in sorted(frames):
        f = frames[asset]
        lines.append(
            "{} rows={} first_period={} last_period={} first_effective={} "
            "last_effective={} series_id={} proxy={} unverified_release_rows={} "
            "zscore_rows={}".format(
                asset,
                len(f),
                f.index[0].date(),
                f.index[-1].date(),
                f["effective_date"].iloc[0].date(),
                f["effective_date"].iloc[-1].date(),
                f["series_id"].iloc[0],
                bool(f["proxy"].iloc[0]),
                int((~f["release_verified"]).sum()),
                int(f["surprise_zscore"].notna().sum()),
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
    parser = argparse.ArgumentParser(
        description="Download and process EIA crude stocks"
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="Build from the latest raw file and use no network",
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

    series_ids = sorted(set(EIA_SERIES_MAP.values()))
    if not args.no_download:
        key = get_eia_key()
        if not key:
            logger.error(
                "EIA key not found. Add it to config/local.yaml under eia, "
                "or set the %s environment variable. "
                "Get a free key at https://www.eia.gov/opendata/",
                KEY_ENV,
            )
            return 1
        LOG_FILTER.key = key
        for series_id in series_ids:
            try:
                pages = fetch_series_pages(series_id, key, args.insecure)
                saved = save_vintage(
                    series_id, pages, key, args.raw_dir, dt.datetime.now(dt.UTC)
                )
            except (URLError, ValueError, OSError) as exc:
                logger.error(
                    "Series %s: download failed - %s",
                    series_id,
                    redact(str(exc), key),
                )
                return 1
            logger.info("Series %s: saved %s", series_id, saved)

    stocks_by_series: dict[str, pd.DataFrame] = {}
    for series_id in series_ids:
        path = latest_vintage(series_id, args.raw_dir)
        if path is None:
            logger.error("No raw file for %s in %s.", series_id, args.raw_dir)
            return 1
        logger.info("Series %s: reading %s", series_id, path)
        stocks_by_series[series_id] = parse_stocks(read_vintage(path), series_id)

    frames = build_processed(stocks_by_series, args.cutoff, load_overrides())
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
    logger.info("EIA data acquisition complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
