"""Last trade dates and live contract months of the six futures.

Exchange expiry rules applied to holiday rules; no network and no data files.
US business days follow the NYMEX and COMEX full holidays, Brent follows
England and Wales bank holidays. A year outside the covered range raises.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from functools import cache

FIRST_YEAR = 2005
LAST_YEAR = 2035

# Brent: last trade dates in December of this year or later step back one more day.
BRENT_NEW_YEAR_RULE_FROM = 2025

_ALL_MONTHS = tuple(range(1, 13))
LISTED_MONTHS: dict[str, tuple[int, ...]] = {
    "wti": _ALL_MONTHS,
    "brent": _ALL_MONTHS,
    "natural_gas": _ALL_MONTHS,
    "gold": (2, 4, 6, 8, 12),
    "silver": (3, 5, 7, 9, 12),
    "copper": (3, 5, 7, 9, 12),
}

_LONDON_ONE_OFF = (
    date(2011, 4, 29),
    date(2012, 6, 5),
    date(2022, 6, 3),
    date(2022, 9, 19),
    date(2023, 5, 8),
)


class CalendarRangeError(Exception):
    """A date the holiday rules do not cover."""


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def _monday(year: int, month: int, number: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(-first.weekday()) % 7 + 7 * (number - 1))


def _last_monday(year: int, month: int) -> date:
    last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=last.weekday())


def _nearest_weekday(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@cache
def us_holidays(year: int) -> frozenset[date]:
    """Full NYMEX and COMEX holidays of one year."""
    first_thursday = date(year, 11, 1) + timedelta(
        days=(3 - date(year, 11, 1).weekday()) % 7
    )
    days = {
        _monday(year, 1, 3),
        _monday(year, 2, 3),
        _easter(year) - timedelta(days=2),
        _last_monday(year, 5),
        _nearest_weekday(date(year, 7, 4)),
        _monday(year, 9, 1),
        first_thursday + timedelta(days=21),
        _nearest_weekday(date(year, 12, 25)),
    }
    new_year = date(year, 1, 1)
    # A Saturday New Year is not observed on the Friday before.
    if new_year.weekday() != 5:
        days.add(_nearest_weekday(new_year))
    if year >= 2022:
        days.add(_nearest_weekday(date(year, 6, 19)))
    return frozenset(days)


@cache
def london_holidays(year: int) -> frozenset[date]:
    """England and Wales bank holidays of one year."""
    new_year = date(year, 1, 1)
    if new_year.weekday() >= 5:
        new_year += timedelta(days=7 - new_year.weekday())
    christmas = date(year, 12, 25)
    if christmas.weekday() == 4:
        festive = (christmas, date(year, 12, 28))
    elif christmas.weekday() == 5:
        festive = (date(year, 12, 27), date(year, 12, 28))
    elif christmas.weekday() == 6:
        festive = (date(year, 12, 26), date(year, 12, 27))
    else:
        festive = (christmas, date(year, 12, 26))
    early_may = date(2020, 5, 8) if year == 2020 else _monday(year, 5, 1)
    moved_spring = {2012: date(2012, 6, 4), 2022: date(2022, 6, 2)}
    spring = moved_spring.get(year, _last_monday(year, 5))
    days = {
        new_year,
        _easter(year) - timedelta(days=2),
        _easter(year) + timedelta(days=1),
        early_may,
        spring,
        _last_monday(year, 8),
        *festive,
    }
    days.update(day for day in _LONDON_ONE_OFF if day.year == year)
    return frozenset(days)


def _check(day: date) -> None:
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise CalendarRangeError(
            f"{day} is outside the holiday rules ({FIRST_YEAR} to {LAST_YEAR})"
        )


def is_us_business_day(day: date) -> bool:
    """True if NYMEX and COMEX hold a session that counts for expiry."""
    _check(day)
    return day.weekday() < 5 and day not in us_holidays(day.year)


def is_london_business_day(day: date) -> bool:
    """True if the day is a London business day."""
    _check(day)
    return day.weekday() < 5 and day not in london_holidays(day.year)


def _step_back(day: date, count: int, is_open: Callable[[date], bool]) -> date:
    while count > 0:
        day -= timedelta(days=1)
        if is_open(day):
            count -= 1
    return day


def _month_start(year: int, month: int, offset: int) -> date:
    index = year * 12 + month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def last_trade_date(asset: str, delivery_year: int, delivery_month: int) -> date:
    """Return the last trade date of one delivery month.

    Raises:
        KeyError: If the asset has no listed months.
        CalendarRangeError: If a date the rule needs is not covered.
    """
    if asset not in LISTED_MONTHS:
        raise KeyError(asset)
    if asset == "wti":
        reference = _month_start(delivery_year, delivery_month, -1).replace(day=25)
        if not is_us_business_day(reference):
            reference = _step_back(reference, 1, is_us_business_day)
        return _step_back(reference, 3, is_us_business_day)
    if asset == "natural_gas":
        first = date(delivery_year, delivery_month, 1)
        return _step_back(first, 3, is_us_business_day)
    if asset == "brent":
        after = _month_start(delivery_year, delivery_month, -1)
        last = _step_back(after, 1, is_london_business_day)
        if last.month == 12 and last.year >= BRENT_NEW_YEAR_RULE_FROM:
            last = _step_back(last, 1, is_london_business_day)
        return last
    after = _month_start(delivery_year, delivery_month, 1)
    return _step_back(after, 3, is_us_business_day)


def live_contracts(asset: str, day: date, count: int) -> list[tuple[int, int]]:
    """Return the first `count` listed (year, month) still trading on `day`.

    Chosen by the calendar alone, never by what a store holds.
    """
    _check(day)
    months = LISTED_MONTHS[asset]
    found: list[tuple[int, int]] = []
    year, month = day.year, day.month
    while len(found) < count:
        if month in months and last_trade_date(asset, year, month) >= day:
            found.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return found
