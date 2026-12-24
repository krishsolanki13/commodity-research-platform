"""API tests for dates with and without a valid carry chain.

The contract store and the price series are synthetic and live under tmp_path.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.curve_coverage import invalidate_curve_coverage_cache
from api.main import create_app
from src.core.config import Config
from src.core.types import ContractMetadata
from src.data.contract_store import ContractParquetStore


def _bars(index: pd.DatetimeIndex, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": 1000.0,
            "open_interest": float("nan"),
        },
        index=index.tz_localize("UTC"),
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """WTI prices from April 2026; contracts August and September 2026 only."""
    config = Config.load("config/")
    config.paths = {
        **config.paths,
        "processed_data": str(tmp_path / "processed"),
        "contracts_raw": str(tmp_path / "contracts_raw"),
        "contracts_processed": str(tmp_path / "contracts"),
    }
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(config))
    series = tmp_path / "processed" / "continuous" / "wti.parquet"
    series.parent.mkdir(parents=True)
    _bars(pd.bdate_range("2026-04-01", "2026-07-17"), 80.0).to_parquet(series)
    store = ContractParquetStore(config)
    contract_days = pd.bdate_range("2026-06-01", "2026-07-17")
    for ticker, month, close in (("CLQ26", 8, 79.0), ("CLU26", 9, 78.0)):
        meta = ContractMetadata(ticker, "wti", "CL", month, 2026)
        store.write(_bars(contract_days, close), "wti", ticker, meta)
    invalidate_curve_coverage_cache()
    yield TestClient(create_app())
    invalidate_curve_coverage_cache()


# August is the front from 23 June; July is never stored.
_FIRST_VALID = "2026-06-23"
_LAST_VALID = "2026-07-17"


def test_a_date_without_a_chain_is_200_with_the_reason(client: TestClient) -> None:
    response = client.get("/api/curves/wti/snapshot?observation_date=2026-06-01")

    assert response.status_code == 200
    body = response.json()
    assert body["chain_status"] == "no_valid_chain"
    assert body["reason"] == "front_not_in_store"
    assert body["date"] == "2026-06-01"
    assert body["first_valid_date"] == _FIRST_VALID
    assert body["last_valid_date"] == _LAST_VALID
    assert body["points"] == []
    assert body["regime"] is None
    assert body["front_price"] is None
    assert body["n_contracts"] == 0


def test_without_a_date_the_last_valid_date_is_shown(client: TestClient) -> None:
    body = client.get("/api/curves/wti/snapshot").json()

    assert body["chain_status"] == "valid"
    assert body["reason"] is None
    assert body["observation_date"] == _LAST_VALID
    assert body["date"] == _LAST_VALID
    assert body["front_price"] == 79.0
    assert [p["ticker"] for p in body["points"]] == ["CLQ26", "CLU26"]


def test_history_keeps_invalid_dates_with_nulls(client: TestClient) -> None:
    response = client.get(
        "/api/curves/wti/history?from_date=2026-05-01&to_date=2026-07-17"
    )

    assert response.status_code == 200
    assert "NaN" not in response.text
    body = response.json()
    assert (body["n_dates"], body["n_valid"], body["n_snapshots"]) == (3, 1, 3)
    assert body["first_valid_date"] == body["last_valid_date"] == "2026-07-01"
    may, june, july = body["snapshots"]
    for item in (may, june):
        assert item["valid"] is False
        assert item["reason"] == "front_not_in_store"
        assert item["regime"] is None
        assert item["front_price"] is None
        assert item["roll_yield_annualized"] is None
    assert july["valid"] is True
    assert july["reason"] is None
    assert july["front_price"] == 79.0
    assert json.dumps(body["snapshots"])


def test_valid_dates_are_sorted_and_counted(client: TestClient) -> None:
    body = client.get("/api/curves/wti/valid-dates").json()

    expected = [
        str(stamp.date()) for stamp in pd.bdate_range(_FIRST_VALID, _LAST_VALID)
    ]
    assert body["dates"] == expected
    assert body["n_valid"] == len(expected)
    assert body["n_dates"] == len(pd.bdate_range("2026-04-01", "2026-07-17"))
    assert body["first_valid_date"] == _FIRST_VALID
    assert body["last_valid_date"] == _LAST_VALID


def test_valid_dates_of_an_unknown_asset_is_404(client: TestClient) -> None:
    assert client.get("/api/curves/notanasset/valid-dates").status_code == 404
    assert client.get("/api/curves/notanasset/snapshot").status_code == 404


def test_a_carry_window_before_coverage_names_the_first_valid_date(
    client: TestClient,
) -> None:
    from api.curve_coverage import raise_if_insufficient_curve_coverage

    with pytest.raises(Exception) as caught:
        raise_if_insufficient_curve_coverage("carry", "wti", "2026-06-01")

    detail = caught.value.detail
    assert detail["code"] == "INSUFFICIENT_CURVE_COVERAGE"
    assert detail["first_valid_date"] == _FIRST_VALID
    raise_if_insufficient_curve_coverage("carry", "wti", _FIRST_VALID)
