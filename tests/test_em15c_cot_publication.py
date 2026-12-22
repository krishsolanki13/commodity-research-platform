"""COT acquisition by contract code and alignment on the publication date.

Every test uses synthetic data: no live parquet, no network, no config file
other than config/release_overrides.yaml.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import ssl
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.data import cot_loader
from src.data.release_calendar import (
    BASIS_RULE,
    BASIS_UNVERIFIED,
    BASIS_VERIFIED,
    cot_effective_date,
    cot_release,
    cot_release_table,
    cot_rule_release_date,
    load_overrides,
    parse_overrides,
)
from src.signal.cot import COTPositioningSignal

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "acquire_cot_data.py"

# Release dates published by the CFTC for 2026 (cftc.gov, "COT release schedule",
# read on 16 Dec 2026). Each date follows its Tuesday report date by the rule.
CFTC_2026_RELEASES = {
    1: [5, 9, 16, 23, 30],
    2: [6, 13, 20, 27],
    3: [6, 13, 20, 27],
    4: [3, 10, 17, 24],
    5: [1, 8, 15, 22, 29],
    6: [5, 12, 22, 26],
    7: [6, 10, 17, 24, 31],
    8: [7, 14, 21, 28],
    9: [4, 11, 18, 25],
    10: [2, 9, 16, 23, 30],
    11: [6, 16, 20, 30],
    12: [4, 11, 18, 28],
}


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("acquire_cot_data_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


acquire = _load_script()

HEADER = [
    "Market_and_Exchange_Names",
    "Report_Date_as_YYYY-MM-DD",
    "CFTC_Contract_Market_Code",
    "CFTC_Market_Code",
    "M_Money_Positions_Long_All",
    "M_Money_Positions_Short_All",
    "M_Money_Positions_Spread_All",
    "Change_in_M_Money_Long_All",
]
HEADER_OLD = [
    "Market_and_Exchange_Names",
    "Report_Date_as_MM_DD_YYYY",
    "CFTC_Contract_Market_Code",
    "CFTC_Market_Code",
    "M_Money_Positions_Long_All",
    "M_Money_Positions_Short_All",
    "M_Money_Positions_Spread_All",
    "Change_in_M_Money_Long_All",
]

# (name as written in the file, code as written in the file, asset)
PADDED = {
    "gold": ("GOLD - COMMODITY EXCHANGE INC. ", "088691 "),
    "silver": ("SILVER - COMMODITY EXCHANGE INC. ", "084691 "),
    "copper": ("COPPER-GRADE #1 - COMMODITY EXCHANGE INC. ", "085692 "),
    "wti": ("CRUDE OIL, LIGHT SWEET - NEW YORK MERCANTILE EXCHANGE ", "067651 "),
    "natural_gas": ("NATURAL GAS - NEW YORK MERCANTILE EXCHANGE ", "023651 "),
}
RECENT = {
    "gold": ("GOLD - COMMODITY EXCHANGE INC.", "088691"),
    "silver": ("SILVER - COMMODITY EXCHANGE INC.", "084691"),
    "copper": ("COPPER- #1 - COMMODITY EXCHANGE INC.", "085692"),
    "wti": ("WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE", "067651"),
    "natural_gas": ("NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE", "023651"),
    "brent": ("BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE", "06765T"),
}


def _write_zip(path: Path, header: list[str], rows: list[list[str]]) -> None:
    lines = [",".join(header)]
    for row in rows:
        lines.append(",".join(f'"{cell}"' for cell in row))
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("f_year.txt", chr(10).join(lines) + chr(10))


def _tuesdays(first: str, n: int) -> list[str]:
    return [d.strftime("%Y-%m-%d") for d in pd.date_range(first, periods=n, freq="7D")]


def _rows(
    markets: dict[str, tuple[str, str]], dates: list[str], old_dates: bool = False
) -> list[list[str]]:
    rows = []
    for i, day in enumerate(dates):
        stamp = pd.Timestamp(day).strftime("%m/%d/%Y") if old_dates else day
        for asset, (name, code) in markets.items():
            base = 1000 * (list(markets).index(asset) + 1)
            rows.append(
                [name, stamp, code, "CMX", str(base + 10 * i), str(base // 2), "7", "3"]
            )
    return rows


@pytest.fixture
def raw_dir(tmp_path: Path) -> Path:
    raw = tmp_path / "raw"
    raw.mkdir()
    # 2010 file: padded names and codes, a name that a later file does not use,
    # dates written as MM/DD/YYYY, plus an unrelated market and a decoy that
    # carries a mapped name under another code.
    old_rows = _rows(PADDED, _tuesdays("2010-01-05", 30), old_dates=True)
    old_rows += [
        [
            "CORN - CHICAGO BOARD OF TRADE ",
            "01/05/2010",
            "002602 ",
            "CBT",
            "5",
            "4",
            "1",
            "1",
        ],
        [
            "GOLD - COMMODITY EXCHANGE INC. ",
            "01/05/2010",
            "999999 ",
            "CMX",
            "9",
            "9",
            "9",
            "9",
        ],
    ]
    _write_zip(raw / "fut_disagg_2010.zip", HEADER_OLD, old_rows)
    # 2014 file: recent names, Brent starts, dates written as YYYY-MM-DD.
    _write_zip(
        raw / "fut_disagg_2014.zip", HEADER, _rows(RECENT, _tuesdays("2014-01-07", 40))
    )
    return raw


def _combined(raw: Path) -> pd.DataFrame:
    frames = [acquire.parse_zip(p) for p in acquire.cached_zip_paths(raw)]
    return pd.concat(frames, ignore_index=True)


# -- code mapping --------------------------------------------------------------------
def test_codes_map_six_assets_and_exclude_the_unrelated() -> None:
    expected = {
        "gold": "088691",
        "silver": "084691",
        "copper": "085692",
        "wti": "067651",
        "natural_gas": "023651",
        "brent": "06765T",
    }
    assert cot_loader.COT_CONTRACT_CODES.items() == expected.items()
    assert acquire.CODE_TO_ASSET["06765T"] == "brent"


def test_padded_names_and_codes_are_mapped_by_stripped_code(raw_dir: Path) -> None:
    frames = acquire.build_processed(_combined(raw_dir))
    assert sorted(frames) == [
        "brent",
        "copper",
        "gold",
        "natural_gas",
        "silver",
        "wti",
    ]
    for asset, frame in frames.items():
        assert (frame["contract_code"] == cot_loader.COT_CONTRACT_CODES[asset]).all()
        assert not frame["market_name"].str.endswith(" ").any()
    # 30 weeks from the padded 2010 file and 40 from the 2014 file, no brent in 2010.
    assert len(frames["gold"]) == 70
    assert len(frames["copper"]) == 70
    assert len(frames["brent"]) == 40
    # The decoy (a gold name under code 999999) and corn are not in any asset.
    assert frames["gold"]["long_specs"].max() < 9000
    assert frames["copper"]["market_name"].nunique() == 2


def test_codes_keep_their_leading_zero_and_the_net_is_long_minus_short(
    raw_dir: Path,
) -> None:
    frames = acquire.build_processed(_combined(raw_dir))
    gold = frames["gold"]
    assert gold["contract_code"].iloc[0] == "088691"
    assert (gold["net_speculative"] == gold["long_specs"] - gold["short_specs"]).all()
    assert gold.index.tz is not None and str(gold.index.tz) == "UTC"
    assert gold.index.is_monotonic_increasing and gold.index.is_unique


def test_selection_uses_the_all_positions_columns_not_the_spread() -> None:
    choice = acquire.select_columns([c.lower() for c in HEADER])
    assert choice is not None
    assert choice.long == "m_money_positions_long_all"
    assert choice.short == "m_money_positions_short_all"
    assert choice.code == "cftc_contract_market_code"


# -- calendar ------------------------------------------------------------------------
def _date(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def test_standard_friday_and_effective_monday() -> None:
    info = cot_release(_date("2024-07-02"))
    assert info.release_date == _date("2024-07-08")  # 4 Jul 2024 is a Thursday
    assert cot_rule_release_date(_date("2024-03-05")) == _date("2024-03-08")
    assert cot_effective_date(_date("2024-03-08")) == _date("2024-03-11")


def test_a_friday_holiday_moves_the_release_to_monday() -> None:
    # Juneteenth 2026 falls on a Friday.
    assert cot_rule_release_date(_date("2026-06-16")) == _date("2026-06-22")


def test_a_holiday_later_in_the_week_moves_the_release_to_monday() -> None:
    # Thanksgiving 2026 is Thursday 26 Nov; the CFTC released on Monday 30 Nov.
    assert cot_rule_release_date(_date("2026-11-24")) == _date("2026-11-30")


def test_a_monday_holiday_before_the_report_does_not_move_it() -> None:
    assert cot_rule_release_date(_date("2026-01-20")) == _date("2026-01-23")


def test_a_tuesday_holiday_report_dated_monday_keeps_its_friday() -> None:
    # Veterans Day 2025 is Tuesday 11 Nov: the as-of date is Monday 10 Nov.
    assert cot_rule_release_date(_date("2025-11-10")) == _date("2025-11-14")


def test_effective_date_skips_a_monday_holiday() -> None:
    assert cot_effective_date(_date("2026-01-16")) == _date("2026-01-20")


def test_rule_reproduces_the_cftc_2026_release_schedule() -> None:
    published = sorted(
        dt.date(2026, month, day)
        for month, days in CFTC_2026_RELEASES.items()
        for day in days
    )
    reports = []
    day = dt.date(2025, 12, 30)
    while day <= dt.date(2026, 12, 8):
        reports.append(day)
        day += dt.timedelta(days=7)
    reports += [dt.date(2026, 12, 15), dt.date(2026, 12, 22)]
    assert [cot_rule_release_date(d) for d in reports] == published


def test_dates_are_ordered_for_every_report_date() -> None:
    reports = pd.date_range("2010-01-05", "2026-11-24", freq="7D")
    table = cot_release_table(reports)
    gap = table["release_date"] - table["report_date"]
    assert (gap >= dt.timedelta(days=3)).all()
    assert (table["effective_date"] > table["release_date"]).all()
    assert table["effective_date"].is_monotonic_increasing


def test_an_override_row_wins_over_the_rule() -> None:
    report = _date("2025-09-30")
    assert cot_rule_release_date(report) == _date("2025-10-03")
    info = cot_release(report)
    assert info.release_date == _date("2025-11-19")
    # Read on a republication site, not on cftc.gov: never marked verified.
    assert info.basis == BASIS_UNVERIFIED
    assert info.source_url.startswith("https://")


def test_unverified_rows_are_marked_and_the_rule_is_marked() -> None:
    table = cot_release_table(
        [_date("2013-10-08"), _date("2013-10-01"), _date("2024-07-02")]
    ).set_index("report_date")
    assert table.loc[pd.Timestamp("2013-10-01"), "release_basis"] == BASIS_VERIFIED
    assert table.loc[pd.Timestamp("2013-10-08"), "release_basis"] == BASIS_UNVERIFIED
    assert not bool(table.loc[pd.Timestamp("2013-10-08"), "release_verified"])
    assert table.loc[pd.Timestamp("2024-07-02"), "release_basis"] == BASIS_RULE


def test_every_override_row_names_its_source_and_follows_the_report() -> None:
    overrides = load_overrides()
    assert len(overrides.by_report_date) >= 25
    for row in overrides.by_report_date.values():
        assert row.source_url.startswith("https://")
        assert row.release_date >= row.report_date + dt.timedelta(days=3)
        if row.source_kind == "republished_copy":
            assert not row.verified


def test_an_override_without_a_source_url_is_refused() -> None:
    doc = {
        "schema_version": 1,
        "cot": {
            "overrides": [
                {
                    "report_dates": ["2013-10-01"],
                    "release_date": "2013-10-25",
                    "verified": True,
                }
            ]
        },
    }
    with pytest.raises(ValueError, match="source_url"):
        parse_overrides(doc)


def test_the_semiweekly_regime_is_refused() -> None:
    with pytest.raises(ValueError, match="semiweekly"):
        cot_release(_date("2026-12-14"))
    assert cot_release(_date("2026-12-08")).release_date == _date("2026-12-11")


# -- point-in-time alignment ---------------------------------------------------------
def _weekly_frame(seed: int = 7, n: int = 80) -> pd.DataFrame:
    reports = pd.date_range("2024-01-02", periods=n, freq="7D", tz="UTC")
    ranks = np.random.default_rng(seed).uniform(0.0, 100.0, n)
    table = cot_release_table(reports.tz_localize(None)).set_index("report_date")
    return pd.DataFrame(
        {
            "percentile_rank": ranks,
            "effective_date": pd.DatetimeIndex(table["effective_date"]).tz_localize(
                "UTC"
            ),
        },
        index=reports,
    )


def _bars() -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-01", "2025-09-30", tz="UTC")


def _signal(monkeypatch: pytest.MonkeyPatch, frame: pd.DataFrame) -> pd.Series:
    monkeypatch.setattr(cot_loader.COTDataLoader, "load", lambda self, asset: frame)
    feature_frame = SimpleNamespace(asset="gold", data=pd.DataFrame(index=_bars()))
    signal = COTPositioningSignal(config=None)  # type: ignore[arg-type]
    return signal.generate(feature_frame)  # type: ignore[arg-type]


def _reference_date_alignment(frame: pd.DataFrame) -> pd.Series:
    """The alignment that this build replaced: weekly values on the report date."""
    pct = frame["percentile_rank"]
    weekly = pd.Series(0.0, index=pct.index)
    weekly[pct > 80.0] = -1.0
    weekly[pct < 20.0] = 1.0
    bars = _bars()
    return weekly.reindex(bars.union(weekly.index)).ffill().reindex(bars).fillna(0.0)


def test_point_in_time_property_holds_on_the_effective_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = _weekly_frame()
    k = 40
    neutral = frame.copy()
    neutral.iloc[k, neutral.columns.get_loc("percentile_rank")] = 50.0
    crowded = frame.copy()
    crowded.iloc[k, crowded.columns.get_loc("percentile_rank")] = 95.0
    effective = frame["effective_date"].iloc[k]
    next_effective = frame["effective_date"].iloc[k + 1]
    before = _signal(monkeypatch, neutral)
    after = _signal(monkeypatch, crowded)
    early = before.index < effective
    assert early.any()
    assert (before[early] == after[early]).all()
    window = (before.index >= effective) & (before.index < next_effective)
    assert window.any()
    assert (before[window] == 0.0).all()
    assert (after[window] == -1.0).all()


def test_reference_date_alignment_violates_the_property() -> None:
    frame = _weekly_frame()
    k = 40
    neutral = frame.copy()
    neutral.iloc[k, neutral.columns.get_loc("percentile_rank")] = 50.0
    crowded = frame.copy()
    crowded.iloc[k, crowded.columns.get_loc("percentile_rank")] = 95.0
    effective = frame["effective_date"].iloc[k]
    old_before = _reference_date_alignment(neutral)
    old_after = _reference_date_alignment(crowded)
    early = old_before.index < effective
    changed = (old_before[early] != old_after[early]).sum()
    assert changed >= 3  # the Tuesday, Wednesday, Thursday and Friday bars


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


# -- build, flags, cutoff, safety ----------------------------------------------------
def test_rows_per_asset_equal_the_independent_per_code_count(raw_dir: Path) -> None:
    combined = _combined(raw_dir)
    frames = acquire.build_processed(combined)
    code = combined["cftc_contract_market_code"].str.strip()
    for asset, expected_code in cot_loader.COT_CONTRACT_CODES.items():
        rows = combined[code == expected_code]
        dates = pd.to_datetime(
            rows["report_date_as_yyyy-mm-dd"], errors="coerce"
        ).fillna(pd.to_datetime(rows["report_date_as_mm_dd_yyyy"], errors="coerce"))
        assert len(frames[asset]) == dates.nunique()


def test_cutoff_drops_rows_whose_effective_date_is_after_it(raw_dir: Path) -> None:
    combined = _combined(raw_dir)
    cutoff = dt.date(2014, 6, 30)
    frames = acquire.build_processed(combined, cutoff)
    for frame in frames.values():
        assert (frame["effective_date"] <= pd.Timestamp(cutoff, tz="UTC")).all()
    full = acquire.build_processed(combined)
    assert len(frames["gold"]) < len(full["gold"])
    # The first report that is cut has an effective date after the cutoff.
    cut = full["gold"].loc[~full["gold"].index.isin(frames["gold"].index)]
    assert (cut["effective_date"] > pd.Timestamp(cutoff, tz="UTC")).all()


def test_publication_columns_are_present_and_typed(raw_dir: Path) -> None:
    frame = acquire.build_processed(_combined(raw_dir))["wti"]
    assert list(frame.columns) == acquire.PROCESSED_COLUMNS
    assert (frame["report_date"] == frame.index).all()
    assert frame["release_verified"].dtype == bool
    assert (frame["effective_date"] > frame["release_date"]).all()
    assert (frame["release_date"] >= frame["report_date"] + dt.timedelta(days=3)).all()


def test_shrink_guard_refuses_and_writes_nothing(raw_dir: Path, tmp_path: Path) -> None:
    frames = acquire.build_processed(_combined(raw_dir))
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
    assert len(pd.read_parquet(out / "gold.parquet")) == len(frames["gold"]) - 5


def test_atomic_write_leaves_the_old_file_when_the_write_fails(
    raw_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frames = acquire.build_processed(_combined(raw_dir))
    out = tmp_path / "out"
    acquire.write_processed({"gold": frames["gold"]}, out)
    before = (out / "gold.parquet").read_bytes()

    def broken(self: pd.DataFrame, path: object, **kwargs: object) -> None:
        Path(str(path)).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", broken)
    with pytest.raises(OSError):
        acquire.write_processed({"gold": frames["gold"]}, out)
    assert (out / "gold.parquet").read_bytes() == before
    assert not list(out.glob("*.tmp"))


def test_no_download_builds_from_every_cached_zip_and_uses_no_network(
    raw_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the network was used")

    monkeypatch.setattr(acquire, "urlopen", forbidden)
    out = tmp_path / "out"
    code = acquire.main(
        [
            "--no-download",
            "--years",
            "2014",
            "--raw-dir",
            str(raw_dir),
            "--out-dir",
            str(out),
        ]
    )
    assert code == 0
    # --years 2014 did not limit the processing: the 2010 file is in the result.
    gold = pd.read_parquet(out / "gold.parquet")
    assert gold.index[0].year == 2010
    assert (out / "brent.parquet").exists()


def test_a_cached_year_is_not_downloaded_again_unless_refreshed(
    raw_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_urlopen(request: object, **kwargs: object) -> None:
        calls.append("called")
        raise acquire.URLError("offline")

    monkeypatch.setattr(acquire, "urlopen", fake_urlopen)
    kept = acquire.download_year(2014, raw_dir=raw_dir)
    assert kept == raw_dir / "fut_disagg_2014.zip" and not calls
    before = (raw_dir / "fut_disagg_2014.zip").read_bytes()
    assert acquire.download_year(2014, raw_dir=raw_dir, refresh=True) is None
    assert calls == ["called"]
    assert (raw_dir / "fut_disagg_2014.zip").read_bytes() == before
    assert not list(raw_dir.glob("*.tmp"))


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
