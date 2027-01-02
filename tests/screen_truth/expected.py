"""What every screen has to show, worked out from the seed files alone.

Usage: python tests/screen_truth/expected.py <folder of the store> <today, ISO date>

Reads the stored prices, contracts and weekly reports and launched.json, which holds
the request of every job, and writes expected.json. Nothing here comes from the
platform: every definition is written again, mostly as plain loops, from the text of
the documentation. A test checks that this file imports nothing from src or api.

Conventions: fractions, not percent. A missing value is null. A series is a list of
[milliseconds since 1970, value].
"""

from __future__ import annotations

import json
import math
import sys
import warnings
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import combinations, pairwise, product
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats
from statsmodels.tsa.stattools import adfuller

MARKETS = ("gold", "silver", "copper", "wti", "brent", "natural_gas")
CURVE_MARKETS = ("wti", "brent", "gold", "natural_gas")
TICK_VALUE = {
    "gold": 10.0,
    "silver": 25.0,
    "copper": 12.5,
    "wti": 10.0,
    "brent": 10.0,
    "natural_gas": 10.0,
}
YEAR = 252
NAN = math.nan
Series = list[list[Any]]


def _milliseconds(day: pd.Timestamp) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def _line(days: pd.DatetimeIndex, values: np.ndarray | list[float]) -> Series:
    return [[_milliseconds(d), v] for d, v in zip(days, values, strict=True)]


def _iso(day: pd.Timestamp) -> str:
    return day.strftime("%Y-%m-%d")


# ---- Prices -----------------------------------------------------------------


class Store:
    """The seed files, each read once."""

    def __init__(self, folder: Path) -> None:
        self.files = folder / "data" / "processed"
        self.prices = {m: self._frame(f"continuous/{m}.parquet") for m in MARKETS}
        self.contracts = {m: self._contracts(m) for m in CURVE_MARKETS}

    def _frame(self, name: str) -> pd.DataFrame:
        frame = pd.read_parquet(self.files / name)
        frame.index = pd.DatetimeIndex(frame.index).tz_localize(None)
        return frame

    def weekly(self, source: str, market: str) -> pd.DataFrame:
        frame = self._frame(f"{source}/{market}.parquet")
        frame["effective_date"] = frame["effective_date"].dt.tz_localize(None)
        return frame

    def _contracts(self, market: str) -> list[dict[str, Any]]:
        """Every contract with its delivery month and closes, nearest first."""
        found = []
        for path in (self.files / "contracts" / market).glob("*.parquet"):
            meta = json.loads(path.with_suffix(".meta.json").read_text("utf-8"))
            close = self._frame(f"contracts/{market}/{path.name}")["close"]
            delivery = date(meta["contract_year"], meta["contract_month"], 1)
            found.append({"ticker": path.stem, "delivery": delivery, "close": close})
        return sorted(found, key=lambda contract: contract["delivery"])


def price_return(now: float, before: float) -> float:
    """The change over the size of the earlier price, so a move keeps its sign."""
    return (now - before) / abs(before) if before != 0 else NAN


def daily_returns(close: np.ndarray) -> np.ndarray:
    return np.array([price_return(b, a) for a, b in pairwise(close)])


def market(store: Store, name: str, today: date) -> dict[str, Any]:
    """The row of the market table, the asset page and the quality report."""
    bars = store.prices[name]
    close, returns = bars["close"].to_numpy(), daily_returns(bars["close"].to_numpy())
    high, low = bars["high"].to_numpy(), bars["low"].to_numpy()
    inverted = high < low
    jumps = int(np.sum(np.abs(returns) > 0.15))
    bad = int(inverted.sum())
    flags = bad + jumps
    health = "Critical" if bad else "Warning" if jumps > 0.05 * len(bars) else "Healthy"

    tails = np.quantile(returns, [0.005, 0.995])
    edges = [returns.min(), *np.linspace(tails[0], tails[1], 41), returns.max()]
    counts = [int(np.sum((returns >= a) & (returns < b))) for a, b in pairwise(edges)]
    counts[-1] += int(np.sum(returns == edges[-1]))

    recent = bars[bars.index >= _year_before(today)]
    first = recent["close"].iloc[0]
    return {
        "last": close[-1],
        "last_date": _iso(bars.index[-1]),
        "first_date": _iso(bars.index[0]),
        "bars": len(bars),
        "return_1d": price_return(close[-1], close[-2]),
        "return_1w": price_return(close[-1], close[-6]),
        "return_1m": price_return(close[-1], close[-22]),
        "return_1y": price_return(close[-1], close[-253]),
        "volatility": np.std(returns[-63:], ddof=1) * math.sqrt(YEAR),
        "closes_20d": close[-20:],
        "health": health,
        "flags": flags,
        "duplicates": int(bars.index.duplicated(keep=False).sum()),
        "high_under_low": bad,
        "jumps": jumps,
        "outside": int(np.sum(~inverted & ((close > high) | (close < low)))),
        "zero_volume": int(np.sum(bars["volume"] == 0)),
        "since_a_year": _line(
            recent.index, [price_return(c, first) for c in recent["close"]]
        ),
        "bars_by_day": {
            _milliseconds(d): [row.open, row.close, row.low, row.high, row.volume]
            for d, row in zip(bars.index, bars.itertuples(), strict=True)
        },
        "ema_20": _line(bars.index, ema(close, 20)),
        "ema_50": _line(bars.index, ema(close, 50)),
        "sma_200": _line(bars.index, sma(close, 200)),
        "distribution": {
            "n": len(returns),
            "edges": edges,
            "counts": counts,
            "mean": returns.mean(),
            "median": np.median(returns),
        },
    }


def _year_before(today: date) -> pd.Timestamp:
    return pd.Timestamp(today.year - 1, today.month, today.day)


# ---- Signals ----------------------------------------------------------------


def ema(values: np.ndarray, n: int) -> np.ndarray:
    weight, state, out = 2 / (n + 1), None, []
    for i, value in enumerate(values):
        state = value if state is None else weight * value + (1 - weight) * state
        out.append(state if i >= n - 1 else NAN)
    return np.array(out)


def sma(values: np.ndarray, n: int) -> np.ndarray:
    return np.array(
        [
            values[i - n + 1 : i + 1].mean() if i >= n - 1 else NAN
            for i in range(len(values))
        ]
    )


def momentum(close: np.ndarray, p: dict[str, Any]) -> np.ndarray:
    look, window = p["lookback_period"], p["z_score_window"]
    change = np.full(len(close), NAN)
    change[look:] = close[look:] / close[:-look] - 1
    out = np.full(len(close), NAN)
    for i in range(look + window - 1, len(close)):
        part = change[i - window + 1 : i + 1]
        out[i] = (change[i] - part.mean()) / (part.std(ddof=1) + 1e-10)
    return out


def rsi_score(close: np.ndarray, n: int) -> np.ndarray:
    """(50 - RSI) / 50 with Wilder's smoothing."""
    out, gain, loss = np.full(len(close), NAN), 0.0, 0.0
    for i in range(1, len(close)):
        move = close[i] - close[i - 1]
        up, down = max(move, 0.0), max(-move, 0.0)
        gain = up if i == 1 else gain + (up - gain) / n
        loss = down if i == 1 else loss + (down - loss) / n
        if i >= n:
            out[i] = -((100 - 100 / (1 + gain / loss) if loss > 0 else 100.0) - 50) / 50
    return out


def donchian(bars: pd.DataFrame, n: int) -> np.ndarray:
    high, low, close = (bars[c].to_numpy() for c in ("high", "low", "close"))
    out = np.full(len(close), NAN)
    for i in range(n, len(close)):
        top, bottom = high[i - n : i].max(), low[i - n : i].min()
        out[i] = (close[i] - (top + bottom) / 2) / (top - bottom + 1e-10)
    return out


def latest_report(
    days: pd.DatetimeIndex, reports: pd.DataFrame, column: str
) -> np.ndarray:
    """On every day the value of the last report that could be used by then."""
    usable = reports[["effective_date", column]].dropna().sort_values("effective_date")
    at = (
        np.searchsorted(usable["effective_date"].to_numpy(), days.to_numpy(), "right")
        - 1
    )
    values = usable[column].to_numpy()
    return np.array([values[i] if i >= 0 else NAN for i in at])


def spread(store: Store, days: pd.DatetimeIndex) -> pd.Series:
    """WTI less Brent on the given days; a holiday of Brent keeps its last close."""
    wti, brent = store.prices["wti"]["close"], store.prices["brent"]["close"]
    return wti.reindex(days) - brent.reindex(days).ffill()


def unit_root(values: np.ndarray) -> tuple[float, float]:
    """tau and p of the augmented Dickey-Fuller test with five lags."""
    if len(values) < YEAR:
        return NAN, NAN
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)  # the type of the answer
        answer = adfuller(values, maxlag=5, regression="c", autolag=None)
    return float(answer[0]), float(answer[1])


def spread_signal(
    store: Store, days: pd.DatetimeIndex, p: dict[str, Any]
) -> np.ndarray:
    """The negated z-score, zero in a month whose test on all earlier months fails."""
    window = spread(store, days)
    rolling = window.rolling(p["lookback"], min_periods=max(10, p["lookback"] // 4))
    score = (-(window - rolling.mean()) / rolling.std()).fillna(0.0)
    wti = store.prices["wti"].index
    history = spread(store, wti[wti <= days[-1]]).dropna()
    for month in sorted({(d.year, d.month) for d in days}):
        before = history[history.index < pd.Timestamp(*month, 1)]
        if not unit_root(before.to_numpy())[1] < p["gate_alpha"]:
            score[(days.year == month[0]) & (days.month == month[1])] = 0.0
    return score.to_numpy()


def raw_signal(
    store: Store, name: str, strategy: str, p: dict[str, Any], bars: pd.DataFrame
) -> np.ndarray:
    close, days = bars["close"].to_numpy(), bars.index
    if strategy == "ema_crossover":
        return ema(close, p["fast_period"]) - ema(close, p["slow_period"])
    if strategy == "momentum":
        return momentum(close, p)
    if strategy == "rsi_reversion":
        return rsi_score(close, p["period"])
    if strategy == "donchian_breakout":
        return donchian(bars, p["channel_period"])
    if strategy == "cot_positioning":
        rank = latest_report(days, store.weekly("cot", name), "percentile_rank")
        return np.where(
            rank > p["upper_pct"], -1.0, np.where(rank < p["lower_pct"], 1.0, 0.0)
        )
    if strategy == "eia_inventory":
        score = latest_report(days, store.weekly("eia", name), "surprise_zscore")
        return np.where(
            score > p["threshold"], -1.0, np.where(score < -p["threshold"], 1.0, 0.0)
        )
    if strategy == "wti_brent_spread":
        return spread_signal(store, days, p)
    if strategy == "carry":
        yields = [roll_yield(curve(store, name, d, p["n_contracts"])) for d in days]
        return np.array([NAN if math.isnan(y) else float(np.sign(y)) for y in yields])
    raise ValueError(strategy)


def levels(strategy: str, p: dict[str, Any]) -> tuple[float, float, float]:
    """Long entry, short entry and exit in the units of the signal."""
    if strategy == "momentum":
        return p["entry_threshold"], p["entry_threshold"], p["exit_threshold"]
    if strategy == "rsi_reversion":
        low, high = p["oversold_threshold"], p["overbought_threshold"]
        return (50 - low) / 50, (high - 50) / 50, (50 - p["exit_level"]) / 50
    if strategy == "donchian_breakout":
        return 0.5, 0.5, 0.0
    if strategy == "wti_brent_spread":
        return p["threshold"], p["threshold"], p["exit_threshold"]
    return 0.0, 0.0, 0.0


def positions(signal: np.ndarray, rule: tuple[float, float, float]) -> np.ndarray:
    long, short, leave = rule
    out, state = [], 0
    for value in signal:
        if math.isnan(value):
            state = 0
        elif value > long or (state == 1 and value > leave):
            state = 1
        elif value < -short or (state == -1 and value < -leave):
            state = -1
        else:
            state = 0
        out.append(state)
    return np.array(out)


# ---- Ledger -----------------------------------------------------------------


@dataclass
class Terms:
    """What a run trades with."""

    cost: float = 15.0
    capital: float = 1_000_000.0
    notional: float = 100_000.0
    target: float | None = None


@dataclass
class Book:
    """A backtest: equity on every day, closed trades and the exposure held."""

    days: pd.DatetimeIndex
    equity: np.ndarray
    exposure: np.ndarray
    trades: list[dict[str, Any]]
    capital: float

    @property
    def pnl(self) -> np.ndarray:
        return np.diff(self.equity, prepend=self.capital)

    @property
    def returns(self) -> np.ndarray:
        """P&L over the equity of the evening before; zero on the first day."""
        return np.r_[0.0, self.pnl[1:] / self.equity[:-1]]


def entry_volatility(close: np.ndarray) -> np.ndarray:
    """Volatility known at the open of a day: 63 returns up to the evening before."""
    returns, out = daily_returns(close), np.full(len(close), NAN)
    for i in range(21, len(close)):
        known = returns[max(0, i - 64) : i - 1]
        out[i] = max(known.std(ddof=1) * math.sqrt(YEAR), 0.05)
    return out


def backtest(
    bars: pd.DataFrame,
    wanted: np.ndarray,
    terms: Terms,
    volatility: np.ndarray | None = None,
) -> Book:
    """Trade at the open after the signal and mark to market at every close."""
    opens, closes = bars["open"].to_numpy(), bars["close"].to_numpy()
    if volatility is None:
        volatility = entry_volatility(closes)
    cash = banked = terms.capital
    units = size = 0.0
    held, entry = 0, {}
    equity, exposure, trades = [], [], []

    def close_trade(i: int, price: float, bars_held: int, forced: bool) -> float:
        gross = units * (price - entry["price"])
        trades.append(
            {
                "direction": "long" if held > 0 else "short",
                "entry_date": _iso(bars.index[entry["i"]]),
                "exit_date": _iso(bars.index[i]),
                "bars": bars_held,
                "entry_price": entry["price"],
                "exit_price": price,
                "gross": gross,
                "cost": terms.cost,
                "net": gross - terms.cost,
                "return": (gross - terms.cost) / size,  # net, on the notional
                "forced": forced,
            }
        )
        return gross - terms.cost

    for i, (open_, close) in enumerate(zip(opens, closes, strict=True)):
        target = int(wanted[i - 1]) if i > 0 else 0
        if target != held:
            if held != 0:
                cash += units * open_
                banked += close_trade(i, open_, i - entry["i"], False)
                units = size = 0.0
            if target != 0:
                size = terms.notional
                if terms.target is not None:
                    known = not math.isnan(volatility[i])
                    size = terms.target * banked / volatility[i] if known else 0.0
                units = target * size / abs(open_)
                cash -= units * open_ + terms.cost
                entry = {"i": i, "price": open_}
            held = target
        equity.append(cash + units * close)
        exposure.append(held * size)
    if held != 0:
        last = len(closes) - 1
        close_trade(last, closes[last], last - entry["i"] + 1, True)
    return Book(bars.index, np.array(equity), np.array(exposure), trades, terms.capital)


# ---- Statistics -------------------------------------------------------------


def sharpe(returns: np.ndarray) -> float:
    if len(returns) < 2:
        return NAN
    deviation = np.std(returns, ddof=1)
    return (
        float(np.mean(returns) / deviation * math.sqrt(YEAR))
        if deviation > 1e-10
        else 0.0
    )


def sortino(returns: np.ndarray) -> float:
    return float(
        np.mean(returns)
        / math.sqrt(np.mean(np.minimum(returns, 0) ** 2))
        * math.sqrt(YEAR)
    )


def drawdowns(equity: np.ndarray) -> np.ndarray:
    peak = np.maximum.accumulate(equity)
    return (equity - peak) / peak


def trade_statistics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    net = [t["net"] for t in trades]
    wins, losses = [x for x in net if x > 0], [x for x in net if x < 0]
    return {
        "n": len(trades),
        "average_bars": float(np.mean([t["bars"] for t in trades])) if trades else None,
        "average_win": sum(wins) / len(wins) if wins else 0.0,
        "average_loss": sum(losses) / len(losses) if losses else 0.0,
        "largest_win": max(net) if net else None,
        "largest_loss": min(net) if net else None,
    }


def run_statistics(book: Book) -> dict[str, Any]:
    net = [t["net"] for t in book.trades]
    total = book.equity[-1] / book.capital - 1
    growth = (1 + total) ** (YEAR / len(book.equity)) - 1
    worst = drawdowns(book.equity).min()
    lost = -sum(x for x in net if x < 0)
    sides = np.sign(book.exposure)
    return {
        "sharpe": sharpe(book.returns),
        "sortino": sortino(book.returns),
        "calmar": growth / abs(worst),
        "max_drawdown": worst,
        "total_return": total,
        "cagr": growth,
        "win_rate": sum(x > 0 for x in net) / len(net),
        "profit_factor": sum(x for x in net if x > 0) / lost if lost else None,
        "turnover": float(np.mean(np.abs(np.diff(sides)))),
        "trades": trade_statistics(book.trades),
    }


def correlation(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 2 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return NAN
    return float(np.corrcoef(a, b)[0, 1])


def signal_quality(
    bars: pd.DataFrame, signal: np.ndarray, wanted: np.ndarray
) -> dict[str, Any]:
    """IC with its error, rank IC, block ICIR, decay, rolling IC and turnover."""
    close = bars["close"].to_numpy()

    def ahead(horizon: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        later = [
            price_return(b, a)
            for a, b in zip(close[:-horizon], close[horizon:], strict=True)
        ]
        known = ~np.isnan(signal[:-horizon]) & ~np.isnan(later)
        return signal[:-horizon][known], np.array(later)[known], np.flatnonzero(known)

    now, later, at = ahead(1)
    blocks = [
        correlation(now[k : k + 63], later[k : k + 63])
        for k in range(0, len(now) - 62, 63)
    ]
    blocks = [ic for ic in blocks if not math.isnan(ic)]
    spread_of_blocks = np.std(blocks, ddof=1) if len(blocks) > 1 else 0.0
    rolling = [
        correlation(now[i - 62 : i + 1], later[i - 62 : i + 1]) if i >= 62 else NAN
        for i in range(len(now))
    ]
    held = np.r_[0, wanted[:-1]]
    ic = correlation(now, later)
    return {
        "ic": ic,
        "se": 1 / math.sqrt(len(now)),
        "near_zero": bool(abs(ic) < 2 / math.sqrt(len(now))),
        "rank_ic": float(stats.spearmanr(now, later).statistic),
        "block_icir": np.mean(blocks) / spread_of_blocks
        if spread_of_blocks > 1e-10
        else 0.0,
        "turnover": float(np.mean(np.abs(np.diff(held)))),
        "decay": [correlation(*ahead(h)[:2]) for h in (1, 2, 5, 10, 20)],
        "rolling_ic": _line(bars.index[at], rolling),
        "bars": len(bars),
        "signal_bars": int(np.sum(~np.isnan(signal))),
        "first": _iso(bars.index[0]),
        "last": _iso(bars.index[-1]),
    }


# ---- Runs -------------------------------------------------------------------


def _between(bars: pd.DataFrame, request: dict[str, Any]) -> pd.DataFrame:
    return bars.loc[request.get("from_date") : request.get("to_date")]


def _terms(request: dict[str, Any], market_name: str) -> Terms:
    """The defaults of the platform where the request leaves a field out."""
    capital = request.get("initial_capital", request.get("initial_capital_per_asset"))
    scaled = request.get("sizing_method") == "volatility_scaled"
    return Terms(
        cost=request.get("commission_per_trade", 5.0)
        + request.get("slippage_ticks", 1) * TICK_VALUE[market_name],
        capital=float(capital or 1_000_000.0),
        target=request["target_annual_vol"] if scaled else None,
    )


def trade(
    store: Store, name: str, strategy: str, p: dict[str, Any], request: dict[str, Any]
) -> tuple[Book, np.ndarray, np.ndarray, pd.DataFrame]:
    bars = _between(store.prices[name], request)
    signal = raw_signal(store, name, strategy, p, bars)
    wanted = positions(signal, levels(strategy, p))
    return backtest(bars, wanted, _terms(request, name)), signal, wanted, bars


def run(store: Store, request: dict[str, Any]) -> dict[str, Any]:
    """Everything the screens show about one backtest."""
    name, strategy, p = request["asset"], request["strategy"], request["params"]
    book, signal, wanted, bars = trade(store, name, strategy, p, request)
    returns = book.returns
    rolling = [
        sharpe(returns[i - 62 : i + 1]) if i >= 62 else NAN for i in range(len(returns))
    ]
    shown = request.get("evaluation_window")
    return {
        "asset": name,
        "strategy": strategy,
        "from": _iso(bars.index[0]),
        "to": _iso(bars.index[-1]),
        **run_statistics(book),
        "equity": _line(book.days, book.equity),
        "drawdown": _line(book.days, drawdowns(book.equity)),
        "rolling_sharpe": _line(book.days, rolling),
        "trade_log": book.trades,
        "trades_by_direction": {
            side: trade_statistics([t for t in book.trades if t["direction"] == side])
            for side in ("long", "short")
        },
        "signal": None if shown is None else signal_quality(bars, signal, wanted),
    }


def comparison(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """Two runs on their common days, in percent since the first of them."""
    lines = [dict(r["equity"]) for r in (first, second)]
    days = sorted(set(lines[0]) & set(lines[1]))
    return {
        "bars": len(days),
        "from": datetime.fromtimestamp(days[0] / 1000, UTC).strftime("%Y-%m-%d"),
        "to": datetime.fromtimestamp(days[-1] / 1000, UTC).strftime("%Y-%m-%d"),
        "series": [
            [[d, 100 * (line[d] / line[days[0]] - 1)] for d in days] for line in lines
        ],
    }


def sweep(store: Store, request: dict[str, Any]) -> list[dict[str, Any]]:
    """One row for every combination. A fast period above the slow one cannot run."""
    rows = []
    grid = request["param_grid"]
    for values in product(*grid.values()):
        p = dict(zip(grid, values, strict=True))
        row: dict[str, Any] = {
            "parameters": p,
            "failed": p["fast_period"] >= p["slow_period"],
        }
        if not row["failed"]:
            book, *_ = trade(store, request["asset"], request["strategy_name"], p, {})
            row.update(run_statistics(book), asset=request["asset"])
            row.update(strategy=request["strategy_name"], signal=None)
            row["from"] = _iso(book.days[0])
        rows.append(row)
    return rows


# ---- Walk-forward -----------------------------------------------------------


def _moments(returns: np.ndarray) -> tuple[float, float]:
    """Sharpe ratio of a day and its standard error (Mertens 2002)."""
    daily = np.mean(returns) / np.std(returns, ddof=1)
    skew = stats.skew(returns, bias=False)
    kurtosis = stats.kurtosis(returns, bias=False) + 3
    spread_ = 1 - skew * daily + (kurtosis - 1) / 4 * daily**2
    return daily, math.sqrt(spread_ / (len(returns) - 1))


def probability_above(returns: np.ndarray, hurdle: float) -> float:
    daily, error = _moments(returns)
    return float(stats.norm.cdf((daily - hurdle / math.sqrt(YEAR)) / error))


def best_of(trials: int) -> float:
    """Expected best of so many draws without any skill, in standard deviations."""
    euler = 0.5772156649015329
    return float(
        (1 - euler) * stats.norm.ppf(1 - 1 / trials)
        + euler * stats.norm.ppf(1 - 1 / (trials * math.e))
    )


def _grid() -> list[dict[str, Any]]:
    """The configured grid of the momentum strategy."""
    return [
        {
            "lookback_period": look,
            "z_score_window": 63,
            "entry_threshold": e,
            "exit_threshold": 0.0,
        }
        for look, e in product((20, 60, 120), (0.25, 0.5, 1.0))
    ]


def walk_forward(store: Store, request: dict[str, Any]) -> dict[str, Any]:
    """Five folds: choose on the past, trade the next window, join the windows."""
    name = request["asset"]
    bars, terms = _between(store.prices[name], request), _terms(request, name)
    close, n = bars["close"].to_numpy(), len(bars)
    volatility, grid, size = entry_volatility(close), _grid(), (n - 756 - 10) // 5
    wanted = [positions(momentum(close, p), levels("momentum", p)) for p in grid]

    def far(p: dict[str, Any]) -> float:
        """Distance from the configured defaults, for a tie."""
        return (
            abs(p["lookback_period"] - 20) / 20 + abs(p["entry_threshold"] - 0.5) / 0.5
        )

    def book_of(side: np.ndarray, a: int, b: int) -> Book:
        return backtest(bars.iloc[a:b], side[a:b], terms, volatility[a:b])

    joined, folds, start = np.zeros(n), [], 756 + 9
    for k in range(5):
        end = 756 + k * size
        ranked = []
        for j, p in enumerate(grid):
            past = book_of(wanted[j], 0, end)
            if np.sum(past.exposure != 0) >= 60:
                ranked.append((-sharpe(past.returns[1:]), far(p), j))
        score, _, chosen = min(ranked)
        joined[end + 9 : end + 10 + size] = wanted[chosen][end + 9 : end + 10 + size]
        folds.append({"train_sharpe": -score, "chosen": grid[chosen], "end": end})

    track = book_of(joined, start, 756 + 5 * size + 10)
    for fold in folds:
        a = fold["end"] + 10 - start
        part = track.returns[a : a + size]
        fold["test_sharpe"] = sharpe(part)
        fold["ratio"] = (
            fold["test_sharpe"] / fold["train_sharpe"]
            if fold["train_sharpe"] > 0
            else None
        )
        fold["valid"] = bool(np.sum(track.exposure[a : a + size] != 0) >= 60)
        end = fold.pop("end")
        fold["train"] = [_iso(bars.index[0]), _iso(bars.index[end - 1])]
        fold["test"] = [_iso(bars.index[end + 10]), _iso(bars.index[end + 9 + size])]
    returns = track.returns[1:]
    above_zero = probability_above(returns, 0.0)
    return {
        "first": _iso(bars.index[0]),
        "last": _iso(bars.index[-1]),
        "folds": folds,
        "valid_folds": sum(f["valid"] for f in folds),
        "median_ratio": float(
            np.median([f["ratio"] for f in folds if f["ratio"] is not None])
        ),
        "sharpe": sharpe(returns),
        "sortino": sortino(returns),
        "total_return": track.equity[-1] / track.equity[0] - 1,
        "max_drawdown": drawdowns(track.equity).min(),
        "psr": above_zero,
        "dsr": above_zero,  # one walk-forward setup, so the hurdle is zero
        "equity": _line(track.days[1:], track.equity[1:]),
        "chosen_by": [sum(f["chosen"] == p for f in folds) for p in grid],
        "grid": grid,
    }


def unchanged_parameters(store: Store, request: dict[str, Any]) -> dict[str, Any]:
    """The same parameters on every window, and the spread of nine trials."""
    name = request["asset"]
    bars, terms = _between(store.prices[name], request), _terms(request, name)
    close, n = bars["close"].to_numpy(), len(bars)
    volatility, size = entry_volatility(close), (n - 252 - 10) // 5

    def book_of(p: dict[str, Any], a: int = 0, b: int = n) -> Book:
        side = positions(momentum(close, p), levels("momentum", p))
        return backtest(bars.iloc[a:b], side[a:b], terms, volatility[a:b])

    own = book_of(request["params"])
    trials = [sharpe(book_of(p).returns[1:]) for p in _grid()]
    hurdle = float(np.std(trials, ddof=1)) * best_of(len(trials))
    folds = []
    for k in range(5):
        end = 252 + k * size
        before = book_of(request["params"], 0, end)
        after = book_of(request["params"], end + 10, end + 10 + size)
        folds.append(
            {
                "train_sharpe": sharpe(before.returns),
                "test_sharpe": sharpe(after.returns),
                "test_return": after.equity[-1] / terms.capital - 1,
                "train": [_iso(bars.index[0]), _iso(bars.index[end - 1])],
                "test": [_iso(bars.index[end + 10]), _iso(bars.index[end + 9 + size])],
            }
        )
    return {
        "sharpe": sharpe(own.returns),
        "total_return": own.equity[-1] / terms.capital - 1,
        "mean_later_sharpe": float(np.mean([f["test_sharpe"] for f in folds])),
        "mean_later_return": float(np.mean([f["test_return"] for f in folds])),
        "psr": probability_above(own.returns[1:], 0.0),
        "dsr": probability_above(own.returns[1:], hurdle),
        "hurdle": hurdle,
        "trials": len(trials),
        "folds": folds,
    }


# ---- Portfolio --------------------------------------------------------------


def value_at_risk(pnl: np.ndarray, level: float) -> float:
    """Historical loss at a level; the k-th worst of n stands for k / (n + 1)."""
    ordered = np.sort(pnl)
    place = (len(ordered) + 1) * (1 - level)
    k = int(min(max(math.floor(place), 1), len(ordered) - 1))
    return float(-(ordered[k - 1] + (place - k) * (ordered[k] - ordered[k - 1])))


def shortfall(pnl: np.ndarray, level: float) -> float:
    return float(-np.mean(pnl[pnl <= -value_at_risk(pnl, level)]))


def _likelihood(hits: int, days: int, rate: float) -> float:
    misses = days - hits
    return (misses * math.log(1 - rate) if misses else 0.0) + (
        hits * math.log(rate) if hits else 0.0
    )


def exceptions(pnl: np.ndarray, level: float) -> dict[str, Any]:
    """Each day against the VaR of the 252 days before it, and the three tests."""
    hit = np.array(
        [
            pnl[i] < -max(value_at_risk(pnl[i - 252 : i], level), 0)
            for i in range(252, len(pnl))
        ]
    )
    n, count = len(hit), int(hit.sum())
    unconditional = 2 * (
        _likelihood(count, n, count / n) - _likelihood(count, n, 1 - level)
    )
    after = {state: hit[1:][hit[:-1] == state] for state in (False, True)}
    pairs = [(int(x.sum()), len(x)) for x in after.values()]
    pooled = sum(h for h, _ in pairs) / sum(d for _, d in pairs)
    independence = 2 * sum(
        _likelihood(h, d, h / d) - _likelihood(h, d, pooled) for h, d in pairs if d
    )
    return {
        "days": n,
        "exceptions": count,
        "expected": n * (1 - level),
        "kupiec": float(stats.chi2.sf(unconditional, 1)),
        "independence": float(stats.chi2.sf(independence, 1)),
        "coverage": float(stats.chi2.sf(unconditional + independence, 2)),
        "last_250": int(hit[-250:].sum()),
    }


def on_days(days: pd.DatetimeIndex, pnl: pd.Series) -> np.ndarray:
    """P&L booked on the first shared day on or after the day it was earned."""
    out = np.zeros(len(days))
    for day, value in pnl.items():
        if days[0] <= day <= days[-1]:
            out[days.searchsorted(day)] += value
    return out


def regime_figures(pnl: np.ndarray, capital: float) -> dict[str, Any]:
    """Sharpe ratio, return and drawdown of some days put one after another."""
    if len(pnl) < 20:
        return {"sharpe": None, "return": None, "drawdown": None}
    return {
        "sharpe": sharpe(pnl),
        "return": pnl.sum() / capital,
        "drawdown": drawdowns(capital + np.r_[0.0, np.cumsum(pnl)]).min(),
    }


def portfolio(store: Store, request: dict[str, Any]) -> dict[str, Any]:
    """Six books on the days that all of them share."""
    strategy, p = request["strategy"], request["params"]
    books, signals = {}, {}
    for name in MARKETS:
        books[name], signal, wanted, bars = trade(store, name, strategy, p, request)
        signals[name] = signal_quality(bars, signal, wanted)
    days = books[MARKETS[0]].days
    for book in books.values():
        days = days.intersection(book.days)
    each = float(request["initial_capital_per_asset"])
    capital = each * len(books)
    series = {m: pd.Series(b.pnl, index=b.days) for m, b in books.items()}
    booked = {m: on_days(days, s) for m, s in series.items()}
    equity = sum(
        pd.Series(b.equity, index=b.days)[days].to_numpy() for b in books.values()
    )
    pnl = np.diff(equity, prepend=capital)
    total = equity[-1] / capital - 1
    growth = (1 + total) ** (YEAR / len(days)) - 1

    shared = pd.DataFrame({m: s[days] / each for m, s in series.items()})
    matrix = {
        a: {b: correlation(shared[a], shared[b]) for b in MARKETS} for a in MARKETS
    }
    pairs = {(a, b): matrix[a][b] for a, b in combinations(sorted(MARKETS), 2)}
    by_size = sorted(pairs, key=lambda pair: abs(pairs[pair]))
    window = {m: x[-252:] for m, x in booked.items()}
    covariance = np.cov(np.array(list(window.values())), ddof=1)
    variance = covariance.sum()
    gross = {m: np.abs(b.exposure[b.exposure != 0]).mean() for m, b in books.items()}
    net = {m: b.exposure[b.exposure != 0].mean() for m, b in books.items()}
    exposure = sum(
        pd.Series(np.abs(b.exposure), index=b.days)[days[-252:]].to_numpy()
        for b in books.values()
    )
    asset_var = {m: value_at_risk(x, 0.99) for m, x in window.items()}
    return {
        "from": _iso(days[0]),
        "to": _iso(days[-1]),
        "days": len(days),
        "sharpe": sharpe(pnl / capital),
        "max_drawdown": drawdowns(equity).min(),
        "total_return": total,
        "cagr": growth,
        "volatility": np.std(pnl / capital, ddof=1) * math.sqrt(YEAR),
        "equity": _line(days, equity),
        "drawdown": _line(days, drawdowns(equity)),
        "pnl": {m: x.sum() for m, x in booked.items()},
        "pnl_share": {m: x.sum() / each for m, x in booked.items()},
        "assets": {
            m: {
                **run_statistics(b),
                "asset": m,
                "strategy": strategy,
                "signal": signals[m],
            }
            | {"from": _iso(b.days[0])}
            for m, b in books.items()
        },
        "realized_volatility": {
            m: np.std(shared[m], ddof=1) * math.sqrt(YEAR) for m in MARKETS
        },
        "risk": {
            "var_95": value_at_risk(pnl[-252:], 0.95),
            "var_99": value_at_risk(pnl[-252:], 0.99),
            "es_95": shortfall(pnl[-252:], 0.95),
            "es_99": shortfall(pnl[-252:], 0.99),
            "capital": capital,
            "gross_in_window": exposure.mean(),
            "tests": {str(c): exceptions(pnl, c / 100) for c in (95, 99)},
            "asset_var_99": asset_var,
            "diversification": sum(asset_var.values())
            / value_at_risk(pnl[-252:], 0.99),
            "contribution": {
                m: row.sum() / variance
                for m, row in zip(window, covariance, strict=True)
            },
            "gross": sum(gross.values()),
            "net": sum(net.values()),
        },
        "correlation": matrix,
        "average_correlation": float(np.mean(list(pairs.values()))),
        "least_pair": [*by_size[0], pairs[by_size[0]]],
        "most_pair": [*by_size[-1], pairs[by_size[-1]]],
        "rolling_correlation": {
            str(n): {
                f"{a}/{b}": _line(
                    days, shared[a].rolling(n, min_periods=n).corr(shared[b]).to_numpy()
                )
                for a, b in reversed(by_size[-5:])
            }
            for n in (63, 126)
        },
        "regimes": portfolio_regimes(store, books, days, capital),
    }


def portfolio_regimes(
    store: Store, books: dict[str, Book], days: pd.DatetimeIndex, capital: float
) -> dict[str, Any]:
    """The P&L of the markets that are in a regime on a day, for each regime."""
    labels = {
        m: [
            regime(curve(store, m, d, 4)) if m in CURVE_MARKETS else None
            for d in b.days
        ]
        for m, b in books.items()
    }
    out: dict[str, Any] = {}
    for name in ("contango", "backwardation", "flat"):
        pnl, markets = np.zeros(len(days)), np.zeros(len(days))
        for m, book in books.items():
            inside = np.array([label == name for label in labels[m]])
            pnl += on_days(
                days, pd.Series(np.where(inside, book.pnl, 0.0), index=book.days)
            )
            markets += on_days(days, pd.Series(inside.astype(float), index=book.days))
        out[name] = {
            "days": int(np.sum(markets > 0)),
            "coverage": np.mean(
                [np.mean([x == name for x in labels[m]]) for m in books]
            ),
            **regime_figures(pnl[markets > 0], capital),
        }
    out["none"] = np.mean([np.mean([x is None for x in labels[m]]) for m in books])
    return out


# ---- Curves -----------------------------------------------------------------


def curve(store: Store, name: str, day: pd.Timestamp, n: int) -> list[dict[str, Any]]:
    """The nearest contracts that still trade on a day, with their last close."""
    points: list[dict[str, Any]] = []
    for contract in store.contracts[name]:
        close = contract["close"]
        if close.index[-1] < day or close.index[0] > day:
            continue
        seen = close.index[close.index <= day][-1]
        if (day - seen).days > 5:
            continue
        points.append(
            {
                "ticker": contract["ticker"],
                "close": float(close[seen]),
                "days": (pd.Timestamp(contract["delivery"]) - day).days,
                "months": (contract["delivery"].year - day.year) * 12
                + contract["delivery"].month
                - day.month,
                "data_date": _iso(seen),
            }
        )
        if len(points) == max(n, 2):
            break
    # No curve when the nearest contract delivers more than three months ahead
    if len(points) < 2 or points[0]["months"] > 3:
        return []
    return points[:n]


def slope(points: list[dict[str, Any]]) -> float:
    """Price of the last contract against the first, a year, between deliveries."""
    if len(points) < 2:
        return NAN
    first, last = points[0], points[-1]
    return (
        (last["close"] - first["close"])
        / first["close"]
        / (last["days"] - first["days"])
        * 365
    )


def roll_yield(points: list[dict[str, Any]]) -> float:
    """Price of the first contract against the second, a year."""
    if len(points) < 2:
        return NAN
    first, second = points[0], points[1]
    return (
        (first["close"] / second["close"] - 1) * 365 / (second["days"] - first["days"])
    )


def regime(points: list[dict[str, Any]]) -> str | None:
    value = slope(points)
    if math.isnan(value):
        return None
    return (
        "contango" if value > 0.005 else "backwardation" if value < -0.005 else "flat"
    )


def curve_screen(store: Store, name: str, today: date) -> dict[str, Any]:
    close = store.prices[name]["close"]
    day = close.index[-1]
    points = curve(store, name, day, 6)
    first = points[0]["close"]
    months = pd.date_range(f"{today.year - 3}-{today.month:02d}-01", today, freq="BMS")
    months = months[months >= pd.Timestamp(today.year - 3, today.month, today.day)]
    history = [curve(store, name, d, 6) for d in months]
    return {
        "date": _iso(day),
        "points": points,
        "regime": regime(points),
        "slope": slope(points),
        "slope_2": slope(points[:2]),
        "slope_4": slope(points[:4]),
        "regime_2": regime(points[:2]),
        "regime_4": regime(points[:4]),
        "roll_yield": roll_yield(points),
        "basis": close.iloc[-1] - first,
        "basis_share": (close.iloc[-1] - first) / close.iloc[-1],
        "against_front": [p["close"] / first - 1 for p in points],
        "history_slope": _line(months, [slope(x) for x in history]),
        "history_roll_yield": _line(months, [roll_yield(x) for x in history]),
        "history_valid": sum(len(x) > 0 for x in history),
    }


def principal_components(store: Store, name: str) -> dict[str, Any]:
    """Daily log changes of the four nearest contracts of the day before."""
    days = store.prices[name].index
    rows, dates = [], []
    for before, day in pairwise(days):
        nearest = [
            c["close"] for c in store.contracts[name] if before in c["close"].index
        ][:4]
        if len(nearest) == 4 and all(day in close.index for close in nearest):
            rows.append([math.log(close[day] / close[before]) for close in nearest])
            dates.append(day)
    changes = np.array(rows) - np.mean(rows, axis=0)
    _, sizes, vectors = np.linalg.svd(changes, full_matrices=False)
    vectors = vectors[:3] * np.sign(vectors[:3, -1:])
    share = sizes**2 / np.sum(sizes**2)
    turns = [int(np.sum(np.diff(np.sign(v)) != 0)) for v in vectors]
    return {
        "days": len(dates),
        "from": _iso(dates[0]),
        "to": _iso(dates[-1]),
        "explained": share[:3],
        "cumulative": np.cumsum(share)[:3],
        "loadings": vectors,
        "names": [
            {0: "level", 1: "slope", 2: "curvature"}.get(t, f"factor {i + 1}")
            for i, t in enumerate(turns)
        ],
        "factors": [_line(pd.DatetimeIndex(dates), changes @ v) for v in vectors],
    }


# ---- Research and reports ---------------------------------------------------


def research(
    store: Store, name: str, strategy: str, p: dict[str, Any], start: str
) -> dict[str, Any]:
    """The evidence of a signal from a start date on."""
    bars = store.prices[name].loc[start:]
    signal = raw_signal(store, name, strategy, p, bars)
    wanted = positions(signal, levels(strategy, p))
    out = signal_quality(bars, signal, wanted)
    out["line"] = _line(bars.index, signal)
    if strategy == "carry":
        out["valid_dates"] = int(np.sum(~np.isnan(signal)))
    if strategy == "wti_brent_spread":
        whole = spread(store, bars.index).dropna()
        first, last = whole.index[0].year, whole.index[-1].year
        blocks = [("full window", whole)]
        for year in range(first, last + 1, 5):
            end = min(year + 4, last)
            blocks.append((f"{year}-{end}", whole[str(year) : str(end)]))
        out["unit_root"] = [
            [
                label,
                _iso(x.index[0]),
                _iso(x.index[-1]),
                len(x),
                *unit_root(x.to_numpy()),
            ]
            for label, x in blocks
        ]
    return out


def weekly_reports(store: Store, source: str) -> dict[str, Any]:
    out = {}
    for name in MARKETS if source == "cot" else ("wti", "brent"):
        frame = store.weekly(source, name)
        columns = (
            ["net_speculative", "percentile_rank"]
            if source == "cot"
            else ["surprise_zscore"]
        )
        out[name] = {
            "rows": len(frame),
            "first": _iso(frame.index[0]),
            "last": _iso(frame.index[-1]),
            "effective": _iso(frame["effective_date"].max()),
            "series": [_line(frame.index, frame[c].to_numpy()) for c in columns],
        }
    return out


def _plain(value: Any) -> Any:
    """Numbers and lists that JSON knows; a value that is not a number is null."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple | np.ndarray):
        return [_plain(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    return None if isinstance(value, float) and not math.isfinite(value) else value


def work_out(folder: Path, today: date) -> dict[str, Any]:
    store = Store(folder)
    launched = json.loads((folder / "launched.json").read_text("utf-8"))
    markets = {name: market(store, name, today) for name in MARKETS}
    runs = {name: run(store, job["request"]) for name, job in launched["runs"].items()}
    swept = sweep(store, launched["sweep"]["request"])
    book = portfolio(store, launched["portfolio"]["request"])
    scaled = launched["runs"]["momentum_scaled"]["request"]
    files = (store.files / "continuous").glob("*.parquet")
    written = datetime.fromtimestamp(max(f.stat().st_mtime for f in files), UTC)
    signal = {
        "threshold": 1.0,
        "exit_threshold": 0.0,
        "lookback": 63,
        "gate_alpha": 0.05,
    }
    return {
        "markets": markets,
        "prices_to": min(m["last_date"] for m in markets.values()),
        "written": written.strftime("%Y-%m-%d %H:%M UTC"),
        "flags": sum(m["flags"] for m in markets.values()),
        "stored_runs": len(runs)
        + len(MARKETS)
        + sum(not row["failed"] for row in swept),
        "runs": runs,
        "comparison": comparison(runs["momentum_scaled"], runs["momentum_slow"]),
        "sweep": swept,
        "portfolio": book,
        "walk_forward": walk_forward(store, scaled),
        "unchanged": unchanged_parameters(store, scaled),
        "curves": {name: curve_screen(store, name, today) for name in CURVE_MARKETS},
        "components": {
            name: principal_components(store, name) for name in ("wti", "gold")
        },
        "research": {
            "momentum": research(
                store, "wti", "momentum", scaled["params"], "2015-01-01"
            ),
            "wti_brent_spread": research(
                store, "wti", "wti_brent_spread", signal, "2015-01-01"
            ),
            "carry": research(
                store,
                "wti",
                "carry",
                {"n_contracts": 4},
                _first_curve_day(store, "wti"),
            ),
        },
        "cot": weekly_reports(store, "cot"),
        "eia": weekly_reports(store, "eia"),
    }


def _first_curve_day(store: Store, name: str) -> str:
    return _iso(min(c["close"].index[0] for c in store.contracts[name]))


def main() -> None:
    folder, today = Path(sys.argv[1]), date.fromisoformat(sys.argv[2])
    answer = _plain(work_out(folder, today))
    (folder / "expected.json").write_text(json.dumps(answer), encoding="utf-8")


if __name__ == "__main__":
    main()
