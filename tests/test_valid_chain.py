"""Expiry calendar, live-contract selection and the valid carry chain.

All stores are synthetic and live under tmp_path.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from src.commodity.curve import FuturesCurveBuilder
from src.core.config import Config
from src.core.types import CHAIN_REASONS, ContractMetadata
from src.data.contract_loader import ContractDataLoader
from src.data.contract_store import ContractParquetStore
from src.data.expiry_calendar import CalendarRangeError, last_trade_date
from src.research.pipeline import FeaturePipeline
from src.signal.carry import CarrySignal
from src.signal.position import PositionSignalConstructor

_ROOTS = {
    "wti": "CL",
    "brent": "BZ",
    "natural_gas": "NG",
    "gold": "GC",
    "silver": "SI",
    "copper": "HG",
}
_CODES = "FGHJKMNQUVXZ"


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    cfg = Config.load("config/")
    cfg.paths = {
        **cfg.paths,
        "contracts_raw": str(tmp_path / "contracts_raw"),
        "contracts_processed": str(tmp_path / "contracts"),
    }
    return cfg


def _bars(closes: pd.Series) -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": 1000.0,
            "open_interest": float("nan"),
        }
    )
    frame.index = pd.DatetimeIndex(closes.index, tz="UTC")
    return frame


def _series(start: str, end: str, close: float) -> pd.Series:
    return pd.Series(close, index=pd.bdate_range(start, end), dtype=float)


def _put(config: Config, asset: str, month: tuple[int, int], closes: pd.Series) -> str:
    year, number = month
    ticker = f"{_ROOTS[asset]}{_CODES[number - 1]}{year % 100:02d}"
    meta = ContractMetadata(
        ticker=ticker,
        asset=asset,
        contract_root=_ROOTS[asset],
        contract_month=number,
        contract_year=year,
    )
    ContractParquetStore(config).write(_bars(closes), asset, ticker, meta)
    return ticker


def _curve(config: Config, asset: str, day: date, n_contracts: int = 4):
    return FuturesCurveBuilder(config).build(
        asset, observation_date=day, n_contracts=n_contracts
    )


@pytest.mark.parametrize(
    ("asset", "month", "expected"),
    [
        ("wti", (2026, 12), date(2026, 11, 20)),
        ("gold", (2025, 12), date(2025, 12, 29)),
        ("wti", (2027, 1), date(2026, 12, 21)),
        ("wti", (2026, 7), date(2026, 6, 22)),
        ("wti", (2026, 8), date(2026, 7, 21)),
        ("wti", (2026, 9), date(2026, 8, 20)),
        ("natural_gas", (2026, 12), date(2026, 11, 25)),
        ("natural_gas", (2027, 1), date(2026, 12, 29)),
        ("gold", (2026, 12), date(2026, 12, 29)),
        ("copper", (2026, 12), date(2026, 12, 29)),
        ("silver", (2026, 12), date(2026, 12, 29)),
        ("brent", (2027, 1), date(2026, 11, 30)),
        ("brent", (2027, 2), date(2026, 12, 30)),
        ("brent", (2025, 8), date(2025, 6, 30)),
    ],
)
def test_last_trade_date(asset: str, month: tuple[int, int], expected: date) -> None:
    assert last_trade_date(asset, *month) == expected


def test_a_date_outside_the_holiday_rules_raises(config: Config) -> None:
    _put(config, "wti", (2026, 7), _series("2026-05-01", "2026-05-29", 80.0))

    with pytest.raises(CalendarRangeError):
        _curve(config, "wti", date(2040, 1, 2))
    assert not issubclass(CalendarRangeError, ValueError)


def test_the_loader_gives_every_contract_its_expiry_date(config: Config) -> None:
    _put(config, "wti", (2026, 7), _series("2026-05-01", "2026-05-29", 80.0))

    (meta,) = ContractDataLoader(config).list_contracts("wti")

    assert meta.expiry_date == date(2026, 6, 22)


def test_the_loader_never_offers_an_expired_contract(config: Config) -> None:
    for month in (7, 8, 9):
        _put(config, "wti", (2026, month), _series("2026-05-01", "2026-06-30", 80.0))

    curve = ContractDataLoader(config).load_curve(
        "wti", n_contracts=4, reference_date=date(2026, 6, 23)
    )

    assert [meta.contract_month for meta, _ in curve] == [8, 9]


# Monday 2026-06-01: front is July 2026, second August 2026.
_DAY = date(2026, 6, 1)
_CURRENT = ("2026-05-01", "2026-06-01")
_OLD = ("2026-05-01", "2026-05-20")


@pytest.mark.parametrize(
    ("front", "second", "reason"),
    [
        (None, (_CURRENT, 81.0), "front_not_in_store"),
        ((_CURRENT, 80.0), None, "second_not_in_store"),
        ((_OLD, 80.0), (_CURRENT, 81.0), "front_stale"),
        ((_CURRENT, 80.0), (_OLD, 81.0), "second_stale"),
        ((_CURRENT, -1.0), (_CURRENT, 81.0), "non_positive_price"),
    ],
)
def test_one_store_per_reason(
    config: Config, front: tuple | None, second: tuple | None, reason: str
) -> None:
    # A later contract is stored throughout: it is never promoted.
    _put(config, "wti", (2026, 9), _series(*_CURRENT, 82.0))
    for month, spec in (((2026, 7), front), ((2026, 8), second)):
        if spec is not None:
            _put(config, "wti", month, _series(*spec[0], spec[1]))

    curve = _curve(config, "wti", _DAY)

    assert curve.chain_state == reason
    assert reason in CHAIN_REASONS
    assert curve.points == []
    assert not curve.has_valid_chain


def test_a_front_more_than_three_months_ahead(config: Config) -> None:
    for month in ((2026, 12), (2027, 2)):
        _put(config, "gold", month, _series("2026-08-03", "2026-08-28", 2400.0))

    curve = _curve(config, "gold", date(2026, 8, 28))

    assert curve.chain_state == "front_too_far"
    assert curve.points == []


def test_a_bar_five_days_old_is_current_and_six_is_not(config: Config) -> None:
    for month in (7, 8):
        _put(config, "wti", (2026, month), _series("2026-05-01", "2026-05-29", 80.0))

    assert _curve(config, "wti", date(2026, 6, 3)).chain_state == "valid"
    assert _curve(config, "wti", date(2026, 6, 4)).chain_state == "front_stale"


def test_the_stored_september_contract_is_front_on_3_august(config: Config) -> None:
    _put(config, "wti", (2026, 8), _series("2026-07-01", "2026-07-21", 79.0))
    _put(config, "wti", (2026, 9), _series("2026-07-01", "2026-08-03", 80.0))
    _put(config, "wti", (2026, 10), _series("2026-07-01", "2026-08-03", 81.0))

    curve = _curve(config, "wti", date(2026, 8, 3))

    assert curve.chain_state == "valid"
    assert [p.metadata.contract_month for p in curve.points] == [9, 10]


def test_a_month_that_is_not_stored_is_left_out_and_not_replaced(
    config: Config,
) -> None:
    for month in (7, 8, 10, 11):
        _put(config, "wti", (2026, month), _series(*_CURRENT, 70.0 + month))

    curve = _curve(config, "wti", _DAY, n_contracts=4)

    assert curve.chain_state == "valid"
    assert [p.metadata.contract_month for p in curve.points] == [7, 8, 10]


def test_an_expired_brent_contract_with_a_later_bar_is_not_used(
    config: Config,
) -> None:
    august = pd.concat(
        [
            _series("2025-06-02", "2025-06-30", 67.0),
            pd.Series([999.0], index=pd.DatetimeIndex(["2025-07-01"])),
        ]
    )
    _put(config, "brent", (2025, 8), august)
    _put(config, "brent", (2025, 9), _series("2025-06-02", "2025-07-01", 66.0))
    _put(config, "brent", (2025, 10), _series("2025-06-02", "2025-07-01", 65.0))

    last_day = _curve(config, "brent", date(2025, 6, 30))
    next_day = _curve(config, "brent", date(2025, 7, 1))

    assert last_day.front_price == 67.0
    assert [p.metadata.contract_month for p in next_day.points] == [9, 10]
    assert next_day.front_price == 66.0


# July 2026 is the front from 20 May to 22 June. Its bars stop from 1 June to
# 12 June, so it is stale from 4 June to 12 June.
_GAP_STALE = [date(2026, 6, day) for day in (4, 5, 8, 9, 10, 11, 12)]


def _gapped_store(config: Config) -> list[str]:
    front = _series("2026-05-01", "2026-06-19", 80.0)
    front = front.drop(front.loc["2026-06-01":"2026-06-12"].index)
    return [
        _put(config, "wti", (2026, 7), front),
        _put(config, "wti", (2026, 8), _series("2026-05-01", "2026-06-19", 81.0)),
        _put(config, "wti", (2026, 9), _series("2026-05-01", "2026-06-19", 82.0)),
        _put(config, "wti", (2026, 10), _series("2026-05-01", "2026-06-19", 83.0)),
    ]


def _frame(asset: str, start: str, end: str):
    ohlcv = _bars(_series(start, end, 80.0))
    return FeaturePipeline([]).compute(ohlcv, asset=asset)


def test_an_invalid_gap_has_no_carry_value_and_a_flat_position(
    config: Config,
) -> None:
    _gapped_store(config)
    frame = _frame("wti", "2026-05-20", "2026-06-19")
    signal_gen = CarrySignal(config=config)

    raw = signal_gen.generate(frame)

    missing = [stamp.date() for stamp in raw[raw.isna()].index]
    assert missing == _GAP_STALE
    assert (raw.dropna() == -1.0).all()
    chain = {
        "n_valid_dates": len(frame.data) - len(_GAP_STALE),
        "n_dates": len(frame.data),
        "first_valid_date": "2026-05-20",
    }
    assert signal_gen.run_facts["carry_chain"] == chain
    assert raw.attrs["carry_chain"] == chain
    assert signal_gen.run_facts["data_available"] is True
    assert signal_gen.run_facts["degradation_reason"] is None
    positions = PositionSignalConstructor().build(raw, threshold=0.0)
    in_gap = [stamp.date() in _GAP_STALE for stamp in positions.index]
    assert (positions[in_gap] == 0).all()
    assert (positions[[not gap for gap in in_gap]] == -1).all()


def test_each_contract_is_read_once_per_call(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    tickers = _gapped_store(config)
    reads: list[str] = []
    load = ContractDataLoader.load_contract

    def counted(self, asset: str, ticker: str, force_reload: bool = False):
        reads.append(ticker)
        return load(self, asset, ticker, force_reload=force_reload)

    monkeypatch.setattr(ContractDataLoader, "load_contract", counted)
    days = [stamp.date() for stamp in pd.bdate_range("2026-05-20", "2026-06-19")]

    curves = FuturesCurveBuilder(config).build_historical_curves(
        "wti", dates=days, n_contracts=4
    )

    assert len(curves) == len(days)
    assert sorted(reads) == sorted(tickers)


def test_a_corrupt_contract_file_fails_the_carry_signal(config: Config) -> None:
    _gapped_store(config)
    broken = Path(config.paths["contracts_processed"]) / "wti" / "CLN26.parquet"
    broken.write_bytes(b"not a parquet file")

    with pytest.raises(Exception, match="(?i)parquet"):
        CarrySignal(config=config).generate(_frame("wti", "2026-05-20", "2026-05-22"))


def test_a_window_without_a_valid_date_is_recorded_as_unavailable(
    config: Config,
) -> None:
    _gapped_store(config)
    signal_gen = CarrySignal(config=config)

    raw = signal_gen.generate(_frame("wti", "2025-05-05", "2025-05-09"))

    assert raw.isna().all()
    assert signal_gen.run_facts["data_available"] is False
    assert signal_gen.run_facts["degradation_reason"] == "carry_no_valid_chain"
    assert signal_gen.run_facts["carry_chain"]["n_valid_dates"] == 0


def test_the_curve_pca_uses_only_dates_with_every_point(config: Config) -> None:
    from src.commodity.pca import CurvePCAEngine

    days = pd.bdate_range("2026-05-20", "2026-06-19")
    for month in (7, 8, 9):
        closes = pd.Series(
            [70.0 + month + (i % (month - 3)) for i in range(len(days))], index=days
        )
        if month == 9:
            closes = closes.drop(closes.loc["2026-06-01":"2026-06-12"].index)
        _put(config, "wti", (2026, month), closes)

    dates = [stamp.date() for stamp in days]
    curves = FuturesCurveBuilder(config).build_historical_curves(
        "wti", dates=dates, n_contracts=3
    )

    full = [c.observation_date for c in curves if c.n_points == 3]
    assert date(2026, 6, 10) not in full
    assert curves[dates.index(date(2026, 6, 10))].has_valid_chain
    engine = CurvePCAEngine(config)
    pairs = list(zip(dates[:-1], dates[1:], strict=True))
    changes, used = engine._log_changes("wti", pairs, 3, engine._closes("wti"))
    # A change needs the bars of two days, so 15 June, the first day after the
    # gap, is left out as well. No day inside the gap uses an older price.
    gap = pd.bdate_range("2026-06-01", "2026-06-15")
    assert used == [day for day in dates[1:] if pd.Timestamp(day) not in gap]
    assert changes.shape == (len(used), 3)
    assert set(used) < set(full)
