"""EIA crude stocks: series, release dates, point-in-time surprise and alignment.

Every test uses synthetic data: no live parquet, no network, no config file
other than config/release_overrides.yaml.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import logging
import ssl
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pandas.tseries.holiday import USFederalHolidayCalendar

from src.data import eia_loader
from src.data.release_calendar import (
    BASIS_RULE,
    BASIS_UNVERIFIED,
    BASIS_VERIFIED,
    cot_release_table,
    eia_effective_date,
    eia_release,
    eia_release_table,
    eia_rule_release_date,
    load_overrides,
    next_business_day,
    parse_overrides,
)
from src.signal.eia import EIAInventorySignal

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "acquire_eia_data.py"

# Holiday-shifted releases of the EIA release schedule (eia.gov, "Weekly
# Petroleum Status Report Schedule"): week-ending Friday and the Thursday that
# the release moved to.
EIA_2025_SHIFTED = {
    "2024-12-27": "2025-01-02",
    "2025-01-17": "2025-01-23",
    "2025-02-14": "2025-02-20",
    "2025-05-23": "2025-05-29",
    "2025-08-29": "2025-09-04",
    "2025-10-10": "2025-10-16",
    "2025-11-07": "2025-11-13",
}
EIA_2026_SHIFTED = {
    "2026-01-16": "2026-01-22",
    "2026-02-13": "2026-02-19",
    "2026-05-22": "2026-05-28",
    "2026-09-04": "2026-09-10",
    "2026-10-09": "2026-10-15",
    "2026-11-06": "2026-11-12",
}


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("acquire_eia_data_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


acquire = _load_script()


LF = chr(10)


def _date(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def _fridays(first: str, last: str) -> list[dt.date]:
    return [d.date() for d in pd.date_range(first, last, freq="7D")]


# -- series and proxy ----------------------------------------------------------------
def test_both_crude_assets_read_the_commercial_stocks_series() -> None:
    assert {"wti": "WCESTUS1", "brent": "WCESTUS1"} == eia_loader.EIA_SERIES_MAP
    assert frozenset({"wti", "brent"}) == eia_loader.EIA_SUPPORTED_ASSETS


def test_brent_is_the_only_stated_proxy() -> None:
    assert frozenset({"brent"}) == eia_loader.EIA_PROXY_ASSETS


def test_the_old_series_ids_are_gone_from_the_sources() -> None:
    old = ("WCRSTUS1", "WCSSTUS1")
    for path in (
        SCRIPT,
        ROOT / "src" / "data" / "eia_loader.py",
        ROOT / "src" / "signal" / "eia.py",
    ):
        text = path.read_text(encoding="utf-8")
        assert not any(name in text for name in old), path.name


def test_docstrings_name_the_series_and_the_proxy() -> None:
    for text in (acquire.__doc__, eia_loader.__doc__):
        assert text is not None
        assert "WCESTUS1" in text
        assert "proxy" in text


# -- release dates -------------------------------------------------------------------
def test_an_ordinary_week_is_released_on_the_wednesday() -> None:
    # Thanksgiving 2026 is on the Thursday after this release.
    assert eia_rule_release_date(_date("2026-11-20")) == _date("2026-11-25")
    assert eia_rule_release_date(_date("2026-11-27")) == _date("2026-12-02")


@pytest.mark.parametrize("period, release", sorted(EIA_2025_SHIFTED.items()))
def test_rule_reproduces_the_eia_schedule_of_2025(period: str, release: str) -> None:
    assert eia_rule_release_date(_date(period)) == _date(release)


@pytest.mark.parametrize("period, release", sorted(EIA_2026_SHIFTED.items()))
def test_rule_reproduces_the_eia_schedule_of_2026(period: str, release: str) -> None:
    assert eia_rule_release_date(_date(period)) == _date(release)


def test_every_other_week_of_2025_and_2026_is_released_on_the_wednesday() -> None:
    shifted = {_date(p) for p in (*EIA_2025_SHIFTED, *EIA_2026_SHIFTED)}
    weeks = _fridays("2025-01-03", "2025-11-28") + _fridays("2026-01-02", "2026-11-27")
    checked = 0
    for period in weeks:
        if period in shifted:
            continue
        assert eia_rule_release_date(period) == period + dt.timedelta(days=5)
        checked += 1
    assert checked == 84  # 96 weeks, 12 of them holiday-shifted


def test_a_wednesday_holiday_moves_the_release_to_thursday() -> None:
    # Juneteenth 2024 was a Wednesday; the report came out a day later (20 Jun).
    assert eia_rule_release_date(_date("2024-06-14")) == _date("2024-06-20")


def test_a_thursday_or_friday_holiday_does_not_move_a_release() -> None:
    # Independence Day 2026 is observed on Friday 3 Jul; Juneteenth 2026 is a Friday.
    assert eia_rule_release_date(_date("2026-06-26")) == _date("2026-07-01")
    assert eia_rule_release_date(_date("2026-06-12")) == _date("2026-06-17")


def test_the_rule_agrees_with_the_pandas_holiday_calendar_for_every_sixth_week() -> (
    None
):
    calendar = USFederalHolidayCalendar()
    holidays = {
        stamp.date()
        for stamp in calendar.holidays(start="1982-01-01", end="2026-12-31")
    }
    for period in _fridays("1982-08-20", "2026-11-27")[::6]:
        wednesday = period + dt.timedelta(days=5)
        week = [wednesday - dt.timedelta(days=back) for back in (2, 1, 0)]
        expected = (
            next_business_day(wednesday)
            if any(day in holidays for day in week)
            else wednesday
        )
        assert eia_rule_release_date(period) == expected


def test_a_period_that_is_not_a_friday_is_refused() -> None:
    with pytest.raises(ValueError, match="Friday"):
        eia_rule_release_date(_date("2026-11-19"))


def test_the_rule_releases_and_becomes_effective_on_the_same_day() -> None:
    day = _date("2026-11-25")
    assert eia_effective_date(day) == day
    info = eia_release(_date("2026-11-20"))
    assert info.basis == BASIS_RULE and info.verified is False
    assert info.effective_date == info.release_date == day
    # A holiday week: the rule date is a Thursday, effective one business day later.
    moved = eia_release(_date("2026-11-06"))
    assert moved.basis == BASIS_RULE and moved.verified is False
    assert moved.release_date == _date("2026-11-12")
    assert moved.effective_date == _date("2026-11-13")


@pytest.mark.parametrize(
    "period, release, effective",
    [
        ("2019-12-20", "2019-12-26", "2019-12-27"),
        ("2019-12-27", "2020-01-02", "2020-01-03"),
        ("2024-12-20", "2024-12-26", "2024-12-27"),
    ],
)
def test_a_holiday_moved_release_is_effective_a_business_day_later(
    period: str, release: str, effective: str
) -> None:
    """Failing input: the week ended 2019-12-20 with an effective date of 26 Dec.

    That report was published on Friday 27 Dec 2019, so 26 Dec is look-ahead.
    """
    info = eia_release(_date(period))
    assert info.basis == BASIS_RULE
    assert info.release_date == _date(release)
    assert info.effective_date == _date(effective)


def test_no_rule_row_is_verified_and_effective_dates_never_go_back() -> None:
    """Failing input: any rule row of 2010 to 2026 with a verified flag of True."""
    eia = eia_release_table(_fridays("2010-01-01", "2026-11-27"))
    tuesdays = pd.date_range("2010-01-05", "2026-12-01", freq="W-TUE")
    cot = cot_release_table(tuesdays)
    for table in (eia, cot):
        rule = table[table["release_basis"] == BASIS_RULE]
        assert len(rule) > 800
        assert not rule["release_verified"].any()
        assert table["effective_date"].is_monotonic_increasing
        verified = table[table["release_basis"] == BASIS_VERIFIED]
        assert len(verified) > 0 and verified["release_verified"].all()


def test_dates_are_ordered_for_every_period() -> None:
    table = eia_release_table(_fridays("1990-01-05", "2026-11-27"))
    assert (table["release_date"] >= table["period"] + dt.timedelta(days=5)).all()
    assert (table["effective_date"] >= table["release_date"]).all()
    assert table["period"].is_monotonic_increasing
    assert table["period"].is_unique


def test_an_override_row_wins_over_the_rule() -> None:
    for period in ("2022-06-17", "2022-06-24"):
        info = eia_release(_date(period))
        assert info.release_date == _date("2022-06-29")
        assert info.effective_date == _date("2022-06-29")
        assert info.verified is True and info.basis == BASIS_VERIFIED
        assert info.source_url.startswith("https://www.eia.gov/")


def test_an_override_can_name_its_own_effective_date() -> None:
    info = eia_release(_date("2025-12-19"))
    assert info.release_date == _date("2025-12-29")
    assert info.effective_date == _date("2025-12-30")
    assert info.verified is False and info.basis == BASIS_UNVERIFIED


def test_every_shipped_eia_row_names_its_source_and_follows_the_period() -> None:
    rows = load_overrides().eia_by_period
    assert len(rows) == 10
    for period, row in rows.items():
        assert period.weekday() == 4
        assert row.source_url.startswith("http")
        assert row.release_date >= period + dt.timedelta(days=5)
        assert row.effective_date >= row.release_date
    assert sum(1 for row in rows.values() if not row.verified) == 8


def _doc(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "cot": {"semiweekly_from_report_date": None, "overrides": []},
        "eia": {"overrides": [row]},
    }


def _row(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "periods": ["2026-11-20"],
        "release_date": "2026-11-26",
        "verified": False,
        "source_kind": "secondary",
        "source_url": "https://example.org/page",
        "note": "test",
    }
    row.update(changes)
    return row


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"source_url": None}, "source_url"),
        ({"verified": "yes"}, "verified"),
        ({"periods": ["2026-11-19"]}, "not a Friday"),
        ({"periods": []}, "periods"),
        ({"periods": ["2026-11-20", "2026-11-20"]}, "twice"),
        ({"release_date": "2026-11-24"}, "earlier than period"),
        ({"effective_date": "2026-11-25"}, "effective date"),
    ],
)
def test_an_invalid_eia_row_is_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_overrides(_doc(_row(**changes)))


def test_a_file_without_an_eia_section_still_parses() -> None:
    doc = {"schema_version": 1, "cot": {"semiweekly_from_report_date": None}}
    assert parse_overrides(doc).eia_by_period == {}


def test_the_release_table_has_one_sorted_row_per_period() -> None:
    table = eia_release_table(
        [pd.Timestamp("2026-11-27"), pd.Timestamp("2026-11-20"), _date("2026-11-20")]
    )
    assert list(table.columns) == [
        "period",
        "release_date",
        "effective_date",
        "release_verified",
        "release_basis",
        "source_url",
    ]
    assert table["period"].tolist() == [
        pd.Timestamp("2026-11-20"),
        pd.Timestamp("2026-11-27"),
    ]
    assert table["release_verified"].dtype == bool


# -- point-in-time alignment of the signal ---------------------------------------------
def _weekly_frame(seed: int = 7, n: int = 80) -> pd.DataFrame:
    periods = pd.date_range("2024-01-05", periods=n, freq="7D", tz="UTC")
    z = np.random.default_rng(seed).normal(0.0, 1.5, n)
    table = eia_release_table(periods.tz_localize(None)).set_index("period")
    return pd.DataFrame(
        {
            "surprise_zscore": z,
            "effective_date": pd.DatetimeIndex(table["effective_date"]).tz_localize(
                "UTC"
            ),
        },
        index=periods,
    )


def _bars() -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-01", "2025-09-30", tz="UTC")


def _signal(
    monkeypatch: pytest.MonkeyPatch, frame: pd.DataFrame, asset: str = "wti"
) -> pd.Series:
    monkeypatch.setattr(eia_loader.EIADataLoader, "load", lambda self, name: frame)
    feature_frame = SimpleNamespace(asset=asset, data=pd.DataFrame(index=_bars()))
    signal = EIAInventorySignal(config=None)  # type: ignore[arg-type]
    return signal.generate(feature_frame)  # type: ignore[arg-type]


def _reference_date_alignment(frame: pd.DataFrame) -> pd.Series:
    """The alignment that this build replaced: weekly values on the period."""
    z = frame["surprise_zscore"].dropna()
    weekly = pd.Series(0.0, index=z.index)
    weekly[z < -1.0] = 1.0
    weekly[z > 1.0] = -1.0
    bars = _bars()
    return weekly.reindex(bars.union(weekly.index)).ffill().reindex(bars).fillna(0.0)


def test_point_in_time_property_holds_on_the_effective_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = _weekly_frame()
    k = 40
    neutral = frame.copy()
    neutral.iloc[k, neutral.columns.get_loc("surprise_zscore")] = 0.0
    drawn = frame.copy()
    drawn.iloc[k, drawn.columns.get_loc("surprise_zscore")] = -3.0
    effective = frame["effective_date"].iloc[k]
    next_effective = frame["effective_date"].iloc[k + 1]
    before = _signal(monkeypatch, neutral)
    after = _signal(monkeypatch, drawn)
    early = before.index < effective
    assert early.any()
    assert (before[early] == after[early]).all()
    window = (before.index >= effective) & (before.index < next_effective)
    assert window.any()
    assert (before[window] == 0.0).all()
    assert (after[window] == 1.0).all()


def test_reference_date_alignment_violates_the_property() -> None:
    frame = _weekly_frame()
    k = 40
    neutral = frame.copy()
    neutral.iloc[k, neutral.columns.get_loc("surprise_zscore")] = 0.0
    drawn = frame.copy()
    drawn.iloc[k, drawn.columns.get_loc("surprise_zscore")] = -3.0
    effective = frame["effective_date"].iloc[k]
    old_before = _reference_date_alignment(neutral)
    old_after = _reference_date_alignment(drawn)
    early = old_before.index < effective
    changed = (old_before[early] != old_after[early]).sum()
    assert changed >= 3  # the Friday, Monday and Tuesday bars before the release


def test_signal_is_flat_before_the_first_effective_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = _weekly_frame()
    signal = _signal(monkeypatch, frame)
    first = frame["effective_date"].iloc[0]
    assert (signal[signal.index < first] == 0.0).all()


def test_signal_without_an_effective_date_column_uses_the_calendar(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    frame = _weekly_frame()
    with_column = _signal(monkeypatch, frame)
    with caplog.at_level(logging.WARNING):
        without_column = _signal(monkeypatch, frame.drop(columns=["effective_date"]))
    assert with_column.equals(without_column)
    assert any("no effective_date column" in r.message for r in caplog.records)


def test_a_week_without_a_zscore_is_flat_and_does_not_carry_the_week_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = _weekly_frame()
    k = 40
    frame.iloc[k, frame.columns.get_loc("surprise_zscore")] = -3.0
    frame.iloc[k + 1, frame.columns.get_loc("surprise_zscore")] = np.nan
    signal = _signal(monkeypatch, frame)
    start = frame["effective_date"].iloc[k]
    nxt = frame["effective_date"].iloc[k + 1]
    after_start = (signal.index >= start) & (signal.index < nxt)
    assert (signal[after_start] == 1.0).all()
    after_next = (signal.index >= nxt) & (
        signal.index < frame["effective_date"].iloc[k + 2]
    )
    assert after_next.any()
    assert (signal[after_next] == 0.0).all()


def test_a_draw_is_long_and_a_build_is_short(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _weekly_frame()
    frame.iloc[30, frame.columns.get_loc("surprise_zscore")] = -2.0
    frame.iloc[31, frame.columns.get_loc("surprise_zscore")] = 2.0
    signal = _signal(monkeypatch, frame)
    first = frame["effective_date"].iloc[30]
    second = frame["effective_date"].iloc[31]
    assert signal[signal.index == first].iloc[0] == 1.0
    assert signal[signal.index == second].iloc[0] == -1.0


def test_a_non_crude_asset_is_flat(monkeypatch: pytest.MonkeyPatch) -> None:
    signal = _signal(monkeypatch, _weekly_frame(), asset="gold")
    assert (signal == 0.0).all()


# -- surprise, baseline and z-score -----------------------------------------------------
def _stocks(first: str = "2000-01-07", last: str = "2023-12-29") -> pd.DataFrame:
    index = pd.date_range(first, last, freq="7D", tz="UTC")
    rng = np.random.default_rng(11)
    season = 3000.0 * np.sin(2 * np.pi * np.arange(len(index)) / 52.18)
    level = 300000 + np.cumsum(rng.normal(0, 800, len(index))) + season
    stocks = pd.DataFrame({"inventory": level.round().astype("int64")}, index=index)
    stocks.index.name = "date"
    return stocks


def _oracle_baseline(change: pd.Series) -> pd.Series:
    iso = change.index.isocalendar()
    by_key = {
        (int(iso["year"].iloc[i]), int(iso["week"].iloc[i])): float(change.iloc[i])
        for i in range(len(change))
    }
    out = []
    for i in range(len(change)):
        year, week = int(iso["year"].iloc[i]), int(iso["week"].iloc[i])
        prior = [by_key.get((year - k, week), np.nan) for k in range(1, 6)]
        prior = [v for v in prior if not np.isnan(v)]
        out.append(float(np.mean(prior)) if len(prior) >= 3 else np.nan)
    return pd.Series(out, index=change.index)


def test_the_baseline_is_the_mean_of_the_same_iso_week_in_the_previous_five_years() -> (
    None
):
    frame = acquire.compute_surprise(_stocks())
    oracle = _oracle_baseline(frame["inventory_change"])
    pd.testing.assert_series_equal(
        frame["seasonal_baseline"], oracle, check_names=False, rtol=1e-12
    )
    assert frame["seasonal_baseline"].iloc[:150].isna().all()
    late = frame.iloc[400:]
    not_week_53 = (late.index.isocalendar()["week"] != 53).to_numpy()
    assert late["seasonal_baseline"][not_week_53].notna().all()


def test_iso_week_53_has_no_baseline_and_no_z_score() -> None:
    frame = acquire.compute_surprise(_stocks())
    week53 = frame.index.isocalendar()["week"] == 53
    late = frame.index > pd.Timestamp("2012-01-01", tz="UTC")
    rows = frame[week53.to_numpy() & late]
    assert len(rows) >= 1
    assert rows["seasonal_baseline"].isna().all()
    assert rows["surprise_zscore"].isna().all()


def test_a_value_never_depends_on_a_later_week() -> None:
    stocks = _stocks()
    full = acquire.compute_surprise(stocks)
    cut = 900
    tampered = stocks.copy()
    tampered.iloc[cut:, 0] = tampered.iloc[cut:, 0] * 3 + 12345
    other = acquire.compute_surprise(tampered)
    columns = ["inventory_change", "seasonal_baseline", "surprise", "surprise_zscore"]
    pd.testing.assert_frame_equal(
        full.iloc[:cut][columns], other.iloc[:cut][columns], check_exact=True
    )
    assert not full.iloc[cut + 5 :][columns].equals(other.iloc[cut + 5 :][columns])


def test_the_z_score_divides_by_the_spread_of_the_previous_156_weeks() -> None:
    frame = acquire.compute_surprise(_stocks())
    surprise = frame["surprise"]
    for i in (700, 900, 1100, len(frame) - 1):
        window = surprise.iloc[i - 156 : i]
        assert window.notna().sum() >= 52
        expected = surprise.iloc[i] / window.std(ddof=1)
        assert frame["surprise_zscore"].iloc[i] == pytest.approx(expected, rel=1e-12)


def test_a_week_without_history_has_no_z_score_and_not_zero() -> None:
    frame = acquire.compute_surprise(_stocks())
    early = frame["surprise_zscore"].iloc[:200]
    assert early.isna().all()
    assert not (frame["surprise_zscore"] == 0.0).any()


def test_the_change_is_empty_after_a_gap_in_the_weeks() -> None:
    stocks = _stocks("2020-01-03", "2020-03-27")
    gapped = stocks.drop(stocks.index[5])
    change = acquire.weekly_change(gapped["inventory"])
    assert change.iloc[5] != change.iloc[5]  # the row after the gap is empty
    assert change.iloc[4] == change.iloc[4]
    assert change.iloc[6] == change.iloc[6]


# -- processor -------------------------------------------------------------------------
def _records(stocks: pd.DataFrame, series_id: str = "WCESTUS1") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "period": stocks.index.strftime("%Y-%m-%d"),
            "series": series_id,
            "value": stocks["inventory"].astype(str).to_numpy(),
            "units": "MBBL",
        }
    )


def test_parse_stocks_drops_bad_rows_and_keeps_the_last_repeated_period() -> None:
    stocks = _stocks("2020-01-03", "2020-03-27")
    records = _records(stocks)
    extra = pd.DataFrame(
        [
            {
                "period": "2020-01-10",
                "series": "WCESTUS1",
                "value": "1",
                "units": "MBBL",
            },
            {
                "period": "2020-04-03",
                "series": "WCESTUS1",
                "value": "",
                "units": "MBBL",
            },
            {
                "period": "not a date",
                "series": "WCESTUS1",
                "value": "5",
                "units": "MBBL",
            },
            {"period": "2020-01-24", "series": "OTHER", "value": "7", "units": "MBBL"},
        ]
    )
    parsed = acquire.parse_stocks(
        pd.concat([records, extra], ignore_index=True), "WCESTUS1"
    )
    assert parsed.index.is_monotonic_increasing and parsed.index.is_unique
    assert len(parsed) == len(stocks)
    assert parsed.loc[pd.Timestamp("2020-01-10", tz="UTC"), "inventory"] == 1
    assert pd.Timestamp("2020-04-03", tz="UTC") not in parsed.index
    day = pd.Timestamp("2020-01-24", tz="UTC")
    assert parsed.loc[day, "inventory"] == stocks.loc[day, "inventory"]
    assert str(parsed["inventory"].dtype) == "int64"
    assert str(parsed.index.tz) == "UTC"


def test_parse_stocks_refuses_a_period_that_is_not_a_friday() -> None:
    records = pd.DataFrame(
        {"period": ["2020-01-03", "2020-01-09"], "value": ["1", "2"]}
    )
    with pytest.raises(ValueError, match="not a Friday"):
        acquire.parse_stocks(records, "WCESTUS1")


def _built(cutoff: dt.date | None = None) -> dict[str, pd.DataFrame]:
    return acquire.build_processed({"WCESTUS1": _stocks()}, cutoff)


def test_publication_columns_are_present_and_typed() -> None:
    frames = _built()
    wti, brent = frames["wti"], frames["brent"]
    assert list(wti.columns) == acquire.PROCESSED_COLUMNS
    assert (wti["period"] == wti.index).all()
    assert wti.index.name == "date" and str(wti.index.tz) == "UTC"
    assert wti["release_verified"].dtype == bool and wti["proxy"].dtype == bool
    assert (wti["series_id"] == "WCESTUS1").all()
    assert not wti["proxy"].any() and brent["proxy"].all()
    assert (wti["effective_date"] >= wti["release_date"]).all()
    assert (wti["release_date"] >= wti["period"] + dt.timedelta(days=5)).all()
    columns = [c for c in acquire.PROCESSED_COLUMNS if c not in ("proxy",)]
    pd.testing.assert_frame_equal(wti[columns], brent[columns])


def test_cutoff_drops_rows_whose_effective_date_is_after_it() -> None:
    cutoff = dt.date(2020, 6, 30)
    frames = _built(cutoff)
    full = _built()
    for frame in frames.values():
        assert (frame["effective_date"] <= pd.Timestamp(cutoff, tz="UTC")).all()
    cut = full["wti"].loc[~full["wti"].index.isin(frames["wti"].index)]
    assert len(cut) > 0
    assert (cut["effective_date"] > pd.Timestamp(cutoff, tz="UTC")).all()
    shared = ["inventory_change", "seasonal_baseline", "surprise", "surprise_zscore"]
    pd.testing.assert_frame_equal(
        frames["wti"][shared], full["wti"].loc[frames["wti"].index, shared]
    )


def test_a_cutoff_before_the_first_effective_date_gives_no_frames() -> None:
    assert _built(dt.date(1999, 1, 1)) == {}


def test_shrink_guard_refuses_and_writes_nothing(tmp_path: Path) -> None:
    frames = _built()
    out = tmp_path / "out"
    acquire.write_processed(frames, out)
    before = {p.name: p.read_bytes() for p in out.glob("*.parquet")}
    smaller = {asset: frame.iloc[:-5] for asset, frame in frames.items()}
    with pytest.raises(acquire.ShrinkError):
        acquire.write_processed(smaller, out)
    after = {p.name: p.read_bytes() for p in out.glob("*.parquet")}
    assert before == after
    assert not list(out.glob("*.tmp"))
    acquire.write_processed(smaller, out, allow_shrink=True)
    assert len(pd.read_parquet(out / "wti.parquet")) == len(frames["wti"]) - 5


def test_atomic_write_leaves_the_old_file_when_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = _built()
    out = tmp_path / "out"
    acquire.write_processed({"wti": frames["wti"]}, out)
    before = (out / "wti.parquet").read_bytes()

    def broken(self: pd.DataFrame, path: object, **kwargs: object) -> None:
        Path(str(path)).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", broken)
    with pytest.raises(OSError):
        acquire.write_processed({"wti": frames["wti"]}, out)
    assert (out / "wti.parquet").read_bytes() == before
    assert not list(out.glob("*.tmp"))


# -- the API key, the raw record and the network ------------------------------------------
KEY = "k3y0123456789abcdef0123456789abcdef01234567"
PARAM = acquire.KEY_PARAM
QUERY = PARAM + "="


def _pages(n: int = 3, with_key: bool = False) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"frequency": "weekly"}
    if with_key:
        params[PARAM] = KEY
    records = _records(_stocks("2020-01-03", "2020-01-17")).to_dict("records")
    return [
        {"response": {"total": str(n), "data": records}, "request": {"params": params}}
    ]


def test_redaction_removes_the_key_and_any_key_query() -> None:
    text = (
        f"GET https://api.example.org/v2/data/?{PARAM}={KEY}&length=5000 failed ({KEY})"
    )
    cleaned = acquire.redact(text, KEY)
    assert KEY not in cleaned and QUERY not in cleaned
    assert "[redacted]" in cleaned
    assert acquire.redact("no query here", None) == "no query here"


def test_the_log_filter_redacts_every_record() -> None:
    log_filter = acquire.RedactFilter()
    log_filter.key = KEY
    record = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "url %s", (f"?{PARAM}={KEY}",), None
    )
    assert log_filter.filter(record)
    assert KEY not in record.getMessage() and QUERY not in record.getMessage()


def test_a_vintage_file_has_no_key_entry_and_is_never_overwritten(
    tmp_path: Path,
) -> None:
    now = dt.datetime(2026, 12, 17, 9, 30, 5, tzinfo=dt.UTC)
    path = acquire.save_vintage("WCESTUS1", _pages(with_key=True), KEY, tmp_path, now)
    text = path.read_text(encoding="utf-8")
    assert path.name == "WCESTUS1_20261217T093005Z.json"
    assert KEY not in text and PARAM not in text
    assert json.loads(text)["series_id"] == "WCESTUS1"
    with pytest.raises(ValueError, match="never overwritten"):
        acquire.save_vintage("WCESTUS1", _pages(), KEY, tmp_path, now)
    assert not list(tmp_path.glob("*.tmp"))


def test_a_response_that_holds_the_key_elsewhere_is_refused_and_nothing_is_saved(
    tmp_path: Path,
) -> None:
    pages = _pages()
    pages[0]["request"]["note"] = f"sent with {KEY}"
    now = dt.datetime(2026, 12, 17, 9, 30, 5, tzinfo=dt.UTC)
    with pytest.raises(ValueError, match="holds the key") as raised:
        acquire.save_vintage("WCESTUS1", pages, KEY, tmp_path, now)
    assert KEY not in str(raised.value)
    assert not list(tmp_path.glob("*"))


def test_fetch_follows_the_pages_until_the_total_is_reached() -> None:
    seen: list[str] = []

    def getter(url: str, insecure: bool) -> dict[str, Any]:
        seen.append(url)
        offset = int(url.split("offset=")[1].split("&")[0])
        rows = 5000 if offset == 0 else 2500
        return {"response": {"total": "7500", "data": [{"period": "x"}] * rows}}

    pages = acquire.fetch_series_pages("WCESTUS1", KEY, getter=getter)
    assert len(pages) == 2 and len(seen) == 2
    assert "offset=5000" in seen[1] and "facets%5Bseries%5D%5B%5D=WCESTUS1" in seen[0]


def test_fetch_refuses_a_response_without_a_response_section() -> None:
    with pytest.raises(ValueError, match="no response section"):
        acquire.fetch_series_pages("WCESTUS1", KEY, getter=lambda url, insecure: {})


def _vintage(raw: Path, stamp: str, stocks: pd.DataFrame) -> None:
    pages = [
        {
            "response": {
                "total": str(len(stocks)),
                "data": _records(stocks).to_dict("records"),
            }
        }
    ]
    document = {"series_id": "WCESTUS1", "downloaded_utc": stamp, "pages": pages}
    raw.mkdir(parents=True, exist_ok=True)
    (raw / f"WCESTUS1_{stamp}.json").write_text(json.dumps(document), encoding="utf-8")


def test_no_download_builds_from_the_latest_vintage_and_uses_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the network was used")

    monkeypatch.setattr(acquire, "urlopen", forbidden)
    monkeypatch.setattr(acquire, "get_eia_key", forbidden)
    raw, out = tmp_path / "raw", tmp_path / "out"
    older = _stocks("2015-01-02", "2022-12-30")
    newer = _stocks("2000-01-07", "2023-12-29")
    _vintage(raw, "20260101T000000Z", older)
    _vintage(raw, "20260201T000000Z", newer)
    assert (
        acquire.main(["--no-download", "--raw-dir", str(raw), "--out-dir", str(out)])
        == 0
    )
    wti = pd.read_parquet(out / "wti.parquet")
    assert wti.index[0] == pd.Timestamp("2000-01-07", tz="UTC")
    assert (out / "brent.parquet").exists()


def test_without_a_key_the_download_stops_before_any_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the network was used")

    monkeypatch.setattr(acquire, "urlopen", forbidden)
    monkeypatch.setattr(acquire, "get_eia_key", lambda: None)
    code = acquire.main(
        ["--raw-dir", str(tmp_path / "raw"), "--out-dir", str(tmp_path / "out")]
    )
    assert code == 1
    assert not (tmp_path / "raw").exists()


def test_the_download_path_saves_a_vintage_builds_and_never_logs_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    stocks = _stocks()
    pages = [
        {
            "response": {
                "total": str(len(stocks)),
                "data": _records(stocks).to_dict("records"),
            },
            "request": {"params": {PARAM: KEY}},
        }
    ]
    monkeypatch.setattr(acquire, "get_eia_key", lambda: KEY)
    monkeypatch.setattr(acquire, "fetch_series_pages", lambda *a, **k: pages)
    raw, out = tmp_path / "raw", tmp_path / "out"
    with caplog.at_level(logging.INFO):
        code = acquire.main(["--raw-dir", str(raw), "--out-dir", str(out)])
    assert code == 0
    saved = list(raw.glob("WCESTUS1_*.json"))
    assert len(saved) == 1 and KEY not in saved[0].read_text(encoding="utf-8")
    assert (out / "wti.parquet").exists() and (out / "brent.parquet").exists()
    assert all(KEY not in r.getMessage() for r in caplog.records)


def test_a_failed_download_returns_1_and_keeps_the_key_out_of_the_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def failing(*args: object, **kwargs: object) -> None:
        raise acquire.URLError(f"cannot reach https://x.example/?{PARAM}={KEY}")

    monkeypatch.setattr(acquire, "get_eia_key", lambda: KEY)
    monkeypatch.setattr(acquire, "fetch_series_pages", failing)
    with caplog.at_level(logging.ERROR):
        code = acquire.main(
            ["--raw-dir", str(tmp_path / "raw"), "--out-dir", str(tmp_path / "out")]
        )
    assert code == 1
    assert caplog.records and all(KEY not in r.getMessage() for r in caplog.records)
    assert all(QUERY not in r.getMessage() for r in caplog.records)


def test_the_key_is_read_from_the_local_file_first_then_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "local.yaml"
    config.write_text(
        LF.join(["eia:", "  " + PARAM + ": from-file", ""]), encoding="utf-8"
    )
    monkeypatch.setenv(acquire.KEY_ENV, "from-env")
    assert acquire.get_eia_key(config) == "from-file"
    assert acquire.get_eia_key(tmp_path / "missing.yaml") == "from-env"
    monkeypatch.delenv(acquire.KEY_ENV)
    assert acquire.get_eia_key(tmp_path / "missing.yaml") is None
    config.write_text("other: 1" + LF, encoding="utf-8")
    assert acquire.get_eia_key(config) is None


def test_tls_is_verified_by_default_and_insecure_logs_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ctx = acquire.build_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    with caplog.at_level(logging.WARNING):
        loose = acquire.build_ssl_context(insecure=True)
    assert loose.verify_mode == ssl.CERT_NONE
    assert any("TLS verification is OFF" in r.message for r in caplog.records)
