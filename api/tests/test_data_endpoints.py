"""API tests for COT and EIA data endpoints."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.main import app
from src.data.cot_loader import COTDataLoader
from src.data.eia_loader import EIADataLoader

client = TestClient(app)

SKIP_NO_COT = pytest.mark.skipif(
    not Path("data/processed/cot/gold.parquet").exists(),
    reason="COT data not acquired",
)

SKIP_NO_EIA = pytest.mark.skipif(
    not Path("data/processed/eia/wti.parquet").exists(),
    reason="EIA data not acquired",
)

SKIP_NO_BRENT_COT = pytest.mark.skipif(
    not Path("data/processed/cot/brent.parquet").exists(),
    reason="Brent COT not acquired",
)


@SKIP_NO_COT
def test_cot_endpoint_returns_200_for_gold() -> None:
    """GET /api/system/data/cot?asset=gold returns available COT records."""
    response = client.get("/api/system/data/cot?asset=gold")
    assert response.status_code == 200
    data = response.json()
    assert data["available"] is True
    assert len(data["records"]) > 0


@SKIP_NO_BRENT_COT
def test_cot_endpoint_brent_returns_records() -> None:
    """Brent COT (contract code 06765T, from 2011) is available once acquired."""
    response = client.get("/api/system/data/cot?asset=brent")
    assert response.status_code == 200
    data = response.json()
    assert data["available"] is True
    assert len(data["records"]) > 0


@SKIP_NO_EIA
def test_eia_endpoint_returns_200_for_wti() -> None:
    """GET /api/system/data/eia?asset=wti returns available EIA records."""
    response = client.get("/api/system/data/eia?asset=wti")
    assert response.status_code == 200
    data = response.json()
    assert data["available"] is True
    assert len(data["records"]) > 0


def test_eia_endpoint_gold_returns_unavailable() -> None:
    """Gold is not a crude oil asset — available=False."""
    response = client.get("/api/system/data/eia?asset=gold")
    assert response.status_code == 200
    assert response.json()["available"] is False


def test_eia_coverage_reports_dates_rows_series_and_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both crude assets are listed with dates, series id, proxy and verified share."""
    index = pd.date_range("2024-01-05", periods=4, freq="7D", tz="UTC")
    effective = pd.date_range("2024-01-10", periods=4, freq="7D", tz="UTC")

    def fake_load(self: EIADataLoader, asset: str) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "effective_date": effective,
                "series_id": "WCESTUS1",
                "proxy": asset == "brent",
                "release_verified": [True, False, False, False],
            },
            index=index,
        )

    monkeypatch.setattr(EIADataLoader, "load", fake_load)
    response = client.get("/api/system/data/eia/coverage")
    assert response.status_code == 200
    data = response.json()
    assert data["source"] == "eia"
    assert [row["asset"] for row in data["assets"]] == ["brent", "wti"]
    brent, wti = data["assets"]
    assert brent["available"] is True
    assert brent["rows"] == 4
    assert brent["first_report_date"] == "2024-01-05"
    assert brent["last_report_date"] == "2024-01-26"
    assert brent["first_effective_date"] == "2024-01-10"
    assert brent["last_effective_date"] == "2024-01-31"
    assert brent["series_id"] == "WCESTUS1"
    assert brent["proxy"] is True
    assert wti["proxy"] is False
    assert brent["release_verified_share"] == 0.25


def test_cot_coverage_lists_six_assets_and_marks_a_missing_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing file gives available False and the acquisition hint, not an error."""
    index = pd.date_range("2024-01-02", periods=3, freq="7D", tz="UTC")
    effective = pd.date_range("2024-01-06", periods=3, freq="7D", tz="UTC")

    def fake_load(self: COTDataLoader, asset: str) -> pd.DataFrame:
        if asset == "brent":
            return pd.DataFrame()
        return pd.DataFrame(
            {
                "effective_date": effective,
                "contract_code": "088691",
                "release_verified": True,
            },
            index=index,
        )

    monkeypatch.setattr(COTDataLoader, "load", fake_load)
    response = client.get("/api/system/data/cot/coverage")
    assert response.status_code == 200
    data = response.json()
    assert data["source"] == "cot"
    names = [row["asset"] for row in data["assets"]]
    assert names == ["brent", "copper", "gold", "natural_gas", "silver", "wti"]
    brent = data["assets"][0]
    assert brent["available"] is False
    assert brent["rows"] == 0
    assert brent["first_report_date"] is None
    assert "acquire_cot_data.py" in brent["message"]
    gold = data["assets"][2]
    assert gold["available"] is True
    assert gold["rows"] == 3
    assert gold["first_report_date"] == "2024-01-02"
    assert gold["last_report_date"] == "2024-01-16"
    assert gold["first_effective_date"] == "2024-01-06"
    assert gold["last_effective_date"] == "2024-01-20"
    assert gold["series_id"] == "088691"
    assert gold["proxy"] is None
    assert gold["release_verified_share"] == 1.0


def test_coverage_of_a_file_without_release_columns_leaves_them_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file built before the release columns existed still reports its rows."""
    index = pd.date_range("2024-01-05", periods=3, freq="7D", tz="UTC")

    def fake_load(self: EIADataLoader, asset: str) -> pd.DataFrame:
        return pd.DataFrame({"inventory": [1.0, 2.0, 3.0]}, index=index)

    monkeypatch.setattr(EIADataLoader, "load", fake_load)
    response = client.get("/api/system/data/eia/coverage")
    assert response.status_code == 200
    row = response.json()["assets"][0]
    assert row["available"] is True
    assert row["rows"] == 3
    assert row["first_report_date"] == "2024-01-05"
    assert row["first_effective_date"] is None
    assert row["last_effective_date"] is None
    assert row["series_id"] is None
    assert row["proxy"] is None
    assert row["release_verified_share"] is None


@SKIP_NO_EIA
def test_eia_coverage_matches_the_processed_files() -> None:
    """The WTI row equals the processed file; Brent, when present, is the proxy."""
    response = client.get("/api/system/data/eia/coverage")
    assert response.status_code == 200
    rows = {row["asset"]: row for row in response.json()["assets"]}
    wti = rows["wti"]
    assert wti["available"] is True
    assert wti["rows"] == len(EIADataLoader().load("wti"))
    assert wti["series_id"] == "WCESTUS1"
    assert wti["proxy"] is False
    assert wti["first_effective_date"] >= wti["first_report_date"]
    assert wti["last_effective_date"] >= wti["last_report_date"]
    if rows["brent"]["available"]:
        assert rows["brent"]["proxy"] is True


@SKIP_NO_COT
def test_cot_coverage_matches_the_processed_files() -> None:
    """The Gold row equals the processed file and its effective dates are later."""
    response = client.get("/api/system/data/cot/coverage")
    assert response.status_code == 200
    rows = {row["asset"]: row for row in response.json()["assets"]}
    gold = rows["gold"]
    assert gold["available"] is True
    assert gold["rows"] == len(COTDataLoader().load("gold"))
    assert gold["series_id"] == "088691"
    assert gold["first_effective_date"] > gold["first_report_date"]
    assert gold["last_effective_date"] > gold["last_report_date"]
