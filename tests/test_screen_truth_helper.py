"""The helper that the screen truth test compares with has to stay independent.

It is only worth something if it cannot share a fault with the platform, and if its
own rules are right. So its imports are checked, and a few of its figures are compared
with values worked out by hand.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

FOLDER = Path(__file__).resolve().parent / "screen_truth"
ALLOWED = {"numpy", "pandas", "scipy", "statsmodels"}
sys.path.insert(0, str(FOLDER))

import expected  # noqa: E402


def _imported(path: Path) -> set[str]:
    """First names of everything a file imports, at any depth."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add("." if node.level else str(node.module).split(".")[0])
    return names


def test_the_helper_shares_no_code_with_the_platform() -> None:
    """Input: every import in expected.py, also one inside a function."""
    foreign = _imported(FOLDER / "expected.py") - set(sys.stdlib_module_names)
    assert foreign <= ALLOWED, foreign - ALLOWED


def _bars(opens: list[float], closes: list[float]) -> pd.DataFrame:
    days = pd.bdate_range("2024-01-01", periods=len(opens))
    return pd.DataFrame({"open": opens, "close": closes}, index=days)


def test_ledger_by_hand() -> None:
    """Input: long on the first evening, short on the third, 100,000 a trade, 15 a cost.

    Bought at 100, sold at 110: 1,000 units earn 10,000. Sold short at 110, still open
    at 99 on the last evening: 909.09 units earn 10,000.
    """
    bars = _bars([100, 100, 105, 110], [100, 104, 108, 99])
    book = expected.backtest(bars, np.array([1, 1, -1, -1]), expected.Terms())
    assert [t["net"] for t in book.trades] == pytest.approx([9_985, 9_985])
    assert [t["bars"] for t in book.trades] == [2, 1]
    assert book.equity == pytest.approx([1e6, 1_003_985, 1_007_985, 1_019_970])
    assert book.returns == pytest.approx(
        [0, 3_985 / 1e6, 4_000 / 1_003_985, 11_985 / 1_007_985]
    )


def test_position_keeps_its_side_until_the_exit() -> None:
    """Input: entry at 0.5, exit at 0, and a missing value."""
    signal = np.array([0.4, 0.6, 0.1, 0.0, -0.6, -0.1, np.nan, -0.1])
    held = expected.positions(signal, (0.5, 0.5, 0.0))
    assert list(held) == [0, 1, 1, 0, -1, -1, 0, 0]


def test_return_through_a_negative_price() -> None:
    """Input: 18.27, -37.63 and 10.01: down by 306 percent, then up by 127."""
    returns = expected.daily_returns(np.array([18.27, -37.63, 10.01]))
    assert returns == pytest.approx([-3.05966, 1.26601], abs=1e-5)


def test_slope_and_roll_yield_by_hand() -> None:
    """Input: 100, 99 and 98 at 30, 60 and 90 days."""
    points = [{"close": c, "days": d} for c, d in ((100, 30), (99, 60), (98, 90))]
    assert expected.slope(points) == pytest.approx(-0.02 * 365 / 60)
    assert expected.roll_yield(points) == pytest.approx((100 / 99 - 1) * 365 / 30)


def test_value_at_risk_by_hand() -> None:
    """Input: losses of 1 to 99. The 95 percent level is the fifth worst of 99."""
    pnl = -np.arange(1.0, 100.0)
    assert expected.value_at_risk(pnl, 0.95) == pytest.approx(95)
    assert expected.shortfall(pnl, 0.95) == pytest.approx(97)
