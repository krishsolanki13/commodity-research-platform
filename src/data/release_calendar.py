"""Publication calendar for the weekly alternative-data series.

A weekly observation is indexed by the day it describes (its report date), but
it is known to the market only on its release date. A signal that acts on the
report date acts on information that did not yet exist. This module turns a
report date into three dates (the CFTC Commitments of Traders series below; the
EIA petroleum series has its own functions further down):

    report_date     the as-of date of the data (a Tuesday, or the Monday before
                    when the Tuesday is a federal holiday)
    release_date    the day the CFTC published it
    effective_date  the first business day after the release date; a signal may
                    use the observation on bars dated on or after this day

CFTC Commitments of Traders rule (Tuesday and Friday regime): the report is
released on the Friday of its week at 15:30 Eastern. When a federal holiday
falls on a Wednesday, Thursday or Friday of that week, the release moves to the
next business day after the Friday. A row in config/release_overrides.yaml
replaces the rule for the report dates that it lists (the lapses in
appropriations of 2013, 2018 to 2019 and 2025). Each row carries the page it
was taken from and a verified flag. A date that comes from a rule, COT or EIA,
is a computed date that nobody read on a publication page, so its verified flag
is always False.

From 16 Dec 2026 the CFTC publishes twice a week (data of Monday on Wednesday,
data of Wednesday on Friday). That regime is not modelled: a report date from
the first semiweekly as-of date on raises ValueError.

A business day here is a day that is not a United States federal holiday.
The as-of join of the signals makes a bar on a day that the futures exchange
closes safe: the bar uses the latest observation whose effective date is on or
before the bar.

EIA Weekly Petroleum Status Report rule: the week ends on a Friday (the period)
and the report is released on the Wednesday after it at 10:30 Eastern, which is
before the futures settlement of that day. When a federal holiday falls on the
Monday, Tuesday or Wednesday of the release week, the release moves to the next
business day after the Wednesday (a Thursday). The rule reproduces every
holiday-shifted week that the EIA release schedule lists for 2025 and 2026. A
row in the eia section of config/release_overrides.yaml replaces the rule for
the periods that it lists (a closure on a day that is not a federal holiday, a
lapse in appropriations, an outage); a row may carry its own effective date for
a release after the settlement. The effective date of an EIA observation is its
release date, with one exception: when a holiday moved the rule release, the
effective date is the next business day after the rule date. Some of those weeks
were published a day later than the rule says, and a signal that acts one bar
late is point-in-time safe while one that acts one bar early is not. Releases
before 2025 follow the rule unless a row says otherwise: the rule was not
checked against the schedule of those years, so a week with an unlisted closure
can differ by a day or two.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from pandas.tseries.holiday import USFederalHolidayCalendar
from pandas.tseries.offsets import CustomBusinessDay

DEFAULT_OVERRIDES_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "release_overrides.yaml"
)

BASIS_RULE = "rule"
BASIS_VERIFIED = "override_verified"
BASIS_UNVERIFIED = "override_unverified"

EIA_PERIOD_WEEKDAY = 4  # the EIA week ends on a Friday
EIA_RELEASE_LAG_DAYS = 5  # the Wednesday after that Friday

_FEDERAL_BUSINESS_DAY = CustomBusinessDay(calendar=USFederalHolidayCalendar())


@dataclass(frozen=True)
class ReleaseOverride:
    """One sourced release date for one report date."""

    report_date: dt.date
    release_date: dt.date
    verified: bool
    source_kind: str
    source_url: str
    note: str


@dataclass(frozen=True)
class EiaOverride:
    """One sourced release date for one EIA weekly period."""

    period: dt.date
    release_date: dt.date
    effective_date: dt.date
    verified: bool
    source_kind: str
    source_url: str
    note: str


@dataclass(frozen=True)
class OverrideTable:
    """The parsed overrides file: the COT rows and the EIA rows."""

    by_report_date: dict[dt.date, ReleaseOverride]
    semiweekly_from: dt.date | None
    eia_by_period: dict[dt.date, EiaOverride] = field(default_factory=dict)


@dataclass(frozen=True)
class ReleaseInfo:
    """Release date of one report date and how it was obtained."""

    report_date: dt.date
    release_date: dt.date
    verified: bool
    basis: str
    source_url: str


def _to_date(value: Any, label: str) -> dt.date:
    if isinstance(value, dt.datetime):
        raise ValueError(f"{label}: a date without a time is required, got {value!r}")
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{label}: not an ISO date: {value!r}") from exc
    raise ValueError(f"{label}: not a date: {value!r}")


def _parse_eia_overrides(section: Any) -> dict[dt.date, EiaOverride]:
    """Validate the optional eia section and return its rows keyed by period."""
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ValueError("release overrides: the eia section must be a mapping")
    by_period: dict[dt.date, EiaOverride] = {}
    for index, row in enumerate(section.get("overrides") or []):
        where = f"eia.overrides[{index}]"
        url = row.get("source_url")
        if not isinstance(url, str) or not url.startswith("http"):
            raise ValueError(f"{where}: source_url is required")
        verified = row.get("verified")
        if not isinstance(verified, bool):
            raise ValueError(f"{where}: verified must be true or false")
        release = _to_date(row.get("release_date"), f"{where}.release_date")
        effective_raw = row.get("effective_date")
        effective = (
            release
            if effective_raw is None
            else _to_date(effective_raw, f"{where}.effective_date")
        )
        if effective < release:
            raise ValueError(
                f"{where}: effective date {effective} is earlier than release {release}"
            )
        periods = row.get("periods")
        if not isinstance(periods, list) or not periods:
            raise ValueError(f"{where}: periods must be a non-empty list")
        for raw in periods:
            period = _to_date(raw, f"{where}.periods")
            if period.weekday() != EIA_PERIOD_WEEKDAY:
                raise ValueError(f"{where}: period {period} is not a Friday")
            if release < period + dt.timedelta(days=EIA_RELEASE_LAG_DAYS):
                raise ValueError(
                    f"{where}: release {release} is earlier than period {period} + "
                    f"{EIA_RELEASE_LAG_DAYS} days"
                )
            if period in by_period:
                raise ValueError(f"{where}: period {period} appears twice")
            by_period[period] = EiaOverride(
                period=period,
                release_date=release,
                effective_date=effective,
                verified=verified,
                source_kind=str(row.get("source_kind", "")),
                source_url=url,
                note=str(row.get("note", "")),
            )
    return by_period


def parse_overrides(doc: dict[str, Any]) -> OverrideTable:
    """Validate the parsed YAML document and return the COT override table."""
    if doc.get("schema_version") != 1:
        raise ValueError("release overrides: schema_version must be 1")
    cot = doc.get("cot")
    if not isinstance(cot, dict):
        raise ValueError("release overrides: the cot section is missing")
    semi_raw = cot.get("semiweekly_from_report_date")
    semiweekly_from = (
        None
        if semi_raw is None
        else _to_date(semi_raw, "cot.semiweekly_from_report_date")
    )
    rows = cot.get("overrides") or []
    by_report_date: dict[dt.date, ReleaseOverride] = {}
    for index, row in enumerate(rows):
        where = f"cot.overrides[{index}]"
        url = row.get("source_url")
        if not isinstance(url, str) or not url.startswith("http"):
            raise ValueError(f"{where}: source_url is required")
        verified = row.get("verified")
        if not isinstance(verified, bool):
            raise ValueError(f"{where}: verified must be true or false")
        release = _to_date(row.get("release_date"), f"{where}.release_date")
        report_dates = row.get("report_dates")
        if not isinstance(report_dates, list) or not report_dates:
            raise ValueError(f"{where}: report_dates must be a non-empty list")
        for raw in report_dates:
            report = _to_date(raw, f"{where}.report_dates")
            if release < report + dt.timedelta(days=3):
                raise ValueError(
                    f"{where}: release {release} is earlier than report {report} + 3 days"
                )
            if report in by_report_date:
                raise ValueError(f"{where}: report date {report} appears twice")
            by_report_date[report] = ReleaseOverride(
                report_date=report,
                release_date=release,
                verified=verified,
                source_kind=str(row.get("source_kind", "")),
                source_url=url,
                note=str(row.get("note", "")),
            )
    return OverrideTable(
        by_report_date=by_report_date,
        semiweekly_from=semiweekly_from,
        eia_by_period=_parse_eia_overrides(doc.get("eia")),
    )


def load_overrides(path: Path | None = None) -> OverrideTable:
    """Read and validate the overrides file (default: config/release_overrides.yaml)."""
    target = DEFAULT_OVERRIDES_PATH if path is None else Path(path)
    doc = yaml.safe_load(target.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"release overrides: {target} is not a mapping")
    return parse_overrides(doc)


def _holidays_between(start: dt.date, end: dt.date) -> list[dt.date]:
    days = USFederalHolidayCalendar().holidays(
        start=pd.Timestamp(start), end=pd.Timestamp(end)
    )
    return [stamp.date() for stamp in days]


@lru_cache(maxsize=1)
def _federal_holiday_days() -> frozenset[dt.date]:
    """Every United States federal holiday date from 1970 to 2100, computed once."""
    return frozenset(_holidays_between(dt.date(1970, 1, 1), dt.date(2100, 12, 31)))


def next_business_day(day: dt.date) -> dt.date:
    """Return the first United States business day after ``day``."""
    following: dt.date = (pd.Timestamp(day) + _FEDERAL_BUSINESS_DAY).date()
    return following


def cot_rule_release_date(report_date: dt.date) -> dt.date:
    """Release date by the Tuesday-and-Friday rule (no override applied).

    The report is released on the Friday of its week. A federal holiday on a
    Wednesday, Thursday or Friday of that week moves the release to the next
    business day after the Friday.
    """
    if report_date.weekday() > 3:
        raise ValueError(
            f"COT report date {report_date} is a {report_date.strftime('%A')}; "
            "a Monday, Tuesday, Wednesday or Thursday is required"
        )
    friday = report_date + dt.timedelta(days=4 - report_date.weekday())
    tuesday = friday - dt.timedelta(days=3)
    window_start = tuesday + dt.timedelta(days=1)
    if _holidays_between(window_start, friday):
        return next_business_day(friday)
    return friday


def cot_release(
    report_date: dt.date, overrides: OverrideTable | None = None
) -> ReleaseInfo:
    """Release date of one COT report date: the override row, else the rule."""
    table = load_overrides() if overrides is None else overrides
    if table.semiweekly_from is not None and report_date >= table.semiweekly_from:
        raise ValueError(
            f"COT report date {report_date}: the semiweekly regime from "
            f"{table.semiweekly_from} is not modelled"
        )
    row = table.by_report_date.get(report_date)
    if row is not None:
        basis = BASIS_VERIFIED if row.verified else BASIS_UNVERIFIED
        return ReleaseInfo(
            report_date=report_date,
            release_date=row.release_date,
            verified=row.verified,
            basis=basis,
            source_url=row.source_url,
        )
    return ReleaseInfo(
        report_date=report_date,
        release_date=cot_rule_release_date(report_date),
        verified=False,
        basis=BASIS_RULE,
        source_url="",
    )


def cot_effective_date(release_date: dt.date) -> dt.date:
    """First business day after the release date."""
    return next_business_day(release_date)


def cot_release_table(
    report_dates: Iterable[dt.date | pd.Timestamp],
    overrides: OverrideTable | None = None,
) -> pd.DataFrame:
    """Release and effective dates for a set of COT report dates.

    Returns one row per distinct report date, sorted, with the columns
    report_date, release_date, effective_date (timezone-naive datetimes),
    release_verified (bool), release_basis (rule, override_verified or
    override_unverified) and source_url (empty for the rule).
    """
    table = load_overrides() if overrides is None else overrides
    days = sorted({pd.Timestamp(item).date() for item in report_dates})
    rows: list[dict[str, Any]] = []
    for day in days:
        info = cot_release(day, table)
        rows.append(
            {
                "report_date": pd.Timestamp(day),
                "release_date": pd.Timestamp(info.release_date),
                "effective_date": pd.Timestamp(cot_effective_date(info.release_date)),
                "release_verified": info.verified,
                "release_basis": info.basis,
                "source_url": info.source_url,
            }
        )
    frame = pd.DataFrame(
        rows,
        columns=[
            "report_date",
            "release_date",
            "effective_date",
            "release_verified",
            "release_basis",
            "source_url",
        ],
    )
    for column in ("report_date", "release_date", "effective_date"):
        frame[column] = pd.to_datetime(frame[column])
    return frame


@dataclass(frozen=True)
class EiaReleaseInfo:
    """Release and effective date of one EIA period and how they were obtained."""

    period: dt.date
    release_date: dt.date
    effective_date: dt.date
    verified: bool
    basis: str
    source_url: str


def eia_rule_release_date(period: dt.date) -> dt.date:
    """Release date by the Wednesday rule (no override applied).

    The report of the week that ends on the Friday ``period`` is released on the
    Wednesday after it. A federal holiday on the Monday, Tuesday or Wednesday of
    that release week moves the release to the next business day after the
    Wednesday.
    """
    if period.weekday() != EIA_PERIOD_WEEKDAY:
        raise ValueError(
            f"EIA period {period} is a {period.strftime('%A')}; a Friday is required"
        )
    wednesday = period + dt.timedelta(days=EIA_RELEASE_LAG_DAYS)
    release_week = [wednesday - dt.timedelta(days=back) for back in (2, 1, 0)]
    if any(day in _federal_holiday_days() for day in release_week):
        return next_business_day(wednesday)
    return wednesday


def eia_effective_date(release_date: dt.date) -> dt.date:
    """Effective date of an EIA observation released on ``release_date``.

    The release (10:30 Eastern, or 12:00 on a holiday-shifted Thursday) is before
    the futures settlement of the same day, so the observation may be used on bars
    dated on the release date itself. ``eia_release`` adds one business day when a
    holiday moved the rule release.
    """
    return release_date


def eia_release(
    period: dt.date, overrides: OverrideTable | None = None
) -> EiaReleaseInfo:
    """Release and effective date of one EIA period: the override row, else the rule.

    By the rule, a release on its normal Wednesday is effective on that day. A
    release that a holiday moved is effective one business day after the rule
    date, because the rule date of such a week can be a day too early.
    """
    table = load_overrides() if overrides is None else overrides
    row = table.eia_by_period.get(period)
    if row is not None:
        basis = BASIS_VERIFIED if row.verified else BASIS_UNVERIFIED
        return EiaReleaseInfo(
            period=period,
            release_date=row.release_date,
            effective_date=row.effective_date,
            verified=row.verified,
            basis=basis,
            source_url=row.source_url,
        )
    release = eia_rule_release_date(period)
    moved = release != period + dt.timedelta(days=EIA_RELEASE_LAG_DAYS)
    return EiaReleaseInfo(
        period=period,
        release_date=release,
        effective_date=(
            next_business_day(release) if moved else eia_effective_date(release)
        ),
        verified=False,
        basis=BASIS_RULE,
        source_url="",
    )


def eia_release_table(
    periods: Iterable[dt.date | pd.Timestamp],
    overrides: OverrideTable | None = None,
) -> pd.DataFrame:
    """Release and effective dates for a set of EIA periods.

    Returns one row per distinct period, sorted, with the columns period,
    release_date, effective_date (timezone-naive datetimes), release_verified
    (bool), release_basis (rule, override_verified or override_unverified) and
    source_url (empty for the rule).
    """
    table = load_overrides() if overrides is None else overrides
    days = sorted({pd.Timestamp(item).date() for item in periods})
    rows: list[dict[str, Any]] = []
    for day in days:
        info = eia_release(day, table)
        rows.append(
            {
                "period": pd.Timestamp(day),
                "release_date": pd.Timestamp(info.release_date),
                "effective_date": pd.Timestamp(info.effective_date),
                "release_verified": info.verified,
                "release_basis": info.basis,
                "source_url": info.source_url,
            }
        )
    frame = pd.DataFrame(
        rows,
        columns=[
            "period",
            "release_date",
            "effective_date",
            "release_verified",
            "release_basis",
            "source_url",
        ],
    )
    for column in ("period", "release_date", "effective_date"):
        frame[column] = pd.to_datetime(frame[column])
    return frame
