from __future__ import annotations

import datetime
import math
from typing import Any, Literal, Self

import pandas as pd
from pydantic import (
    BaseModel,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

# ── Shared primitives ─────────────────────────────────────────────────────────

# The one severity rule of src.data.acquisition_qc.QCReport
DataHealth = Literal["ok", "warn", "crit", "missing"]


class ColumnarSeries(BaseModel):
    """Time series in columnar format.

    index: epoch milliseconds UTC.
    columns: column_name → list of float | None (None encodes NaN).
    This is the wire format for ALL time series (OHLCV, equity, signals, etc.).
    3–5× smaller than row-of-objects format.
    """

    index: list[int] = Field(description="Epoch milliseconds UTC")
    columns: dict[str, list[float | None]] = Field(
        description="Column values. None encodes NaN (JSON null)."
    )


class ErrorDetail(BaseModel):
    code: str
    message: str
    detail: str | None = None
    field_errors: dict[str, str] | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorDetail


class DeleteResponse(BaseModel):
    deleted: bool
    run_id: str


# ── Assets ────────────────────────────────────────────────────────────────────


class AssetMetadata(BaseModel):
    """assets.yaml contract for one asset."""

    name: str
    display_name: str
    ticker_continuous: str
    contract_root: str
    exchange_suffix: str
    exchange: str
    currency: str
    unit: str
    contract_multiplier: int
    tick_size: float
    tick_value: float


class AssetSummaryResponse(BaseModel):
    name: str
    last_price: float | None
    last_date: str | None  # ISO date
    return_1d: float | None  # fraction, not percent
    return_1w: float | None
    return_1m: float | None
    realized_vol_63d: float | None  # annualized fraction
    avg_volume_20d: float | None
    bar_count: int
    data_health: DataHealth
    flagged_anomalies: int  # bars flagged by the quality check
    return_1y: float | None  # over 252 bars; None under 253 bars
    closes_20d: list[float | None]  # the last 20 closes, for the mini chart


class UniverseResponse(BaseModel):
    assets: list[AssetMetadata]
    summaries: dict[str, AssetSummaryResponse]  # keyed by asset name
    total_runs: int
    prices_to: str | None  # ISO date: the oldest last price date of the markets
    last_ingestion: str | None
    # ISO datetime UTC: when the newest processed price file was written


class OhlcvResponse(BaseModel):
    asset: str
    from_date: str
    to_date: str
    bars: int  # actual bars returned (after downsampling if applied)
    bars_original: int  # bars before downsampling
    downsampled: bool
    data: ColumnarSeries  # columns: open, high, low, close, volume


class ReturnDistributionResponse(BaseModel):
    """Histogram of the daily price returns of one market, as fractions.

    counts[i] returns lie between edges[i] and edges[i + 1]. All bins have one
    width except the first and the last, which reach to the smallest and the
    largest return. The counts add up to n.
    """

    asset: str
    from_date: str
    to_date: str
    n: int
    edges: list[float]
    counts: list[int]
    mean: float | None
    median: float | None


class CumulativeReturnsResponse(BaseModel):
    """Return of each market since its first price of the period, as a fraction.

    Every series is on the trading days of its own market, so the dates differ.
    """

    from_date: str | None
    to_date: str | None
    series: dict[str, ColumnarSeries]  # keyed by asset name; one "value" column


# ── Features ──────────────────────────────────────────────────────────────────


class ParamSpec(BaseModel):
    name: str
    kind: Literal["int", "float", "bool", "str"]
    default: Any
    min: float | None = None
    max: float | None = None
    description: str
    unit: str | None = None  # e.g. "bars", "%", "USD"
    choices: list[str] | None = None  # every accepted value of a text parameter


class IndicatorMeta(BaseModel):
    name: str  # e.g. "ema"
    display_name: str  # e.g. "Exponential Moving Average"
    category: Literal["trend", "momentum", "oscillator", "volatility", "volume"]
    params_schema: list[ParamSpec]
    column_name_template: str  # e.g. "ema_{period}"


class IndicatorCatalogResponse(BaseModel):
    indicators: list[IndicatorMeta]


class FeatureSpecRequest(BaseModel):
    name: str  # indicator name, e.g. "ema"
    params: dict[str, Any]  # e.g. {"period": 50}


class FeatureComputeRequest(BaseModel):
    asset: str
    from_date: str | None = None
    to_date: str | None = None
    specs: list[FeatureSpecRequest]


class FeatureSpecResponse(BaseModel):
    indicator_name: str
    params: dict[str, Any]
    column_name: str  # e.g. "ema_50"
    asset: str
    computed_at: str  # ISO datetime UTC


class FeatureComputeResponse(BaseModel):
    asset: str
    from_date: str
    to_date: str
    bars: int
    specs: list[FeatureSpecResponse]
    columns: ColumnarSeries  # columns keyed by column_name (e.g. "ema_50", "ema_200")


# ── Signals ───────────────────────────────────────────────────────────────────


class StrategyMeta(BaseModel):
    name: str  # e.g. "ema_crossover"
    display_name: str  # e.g. "EMA Crossover"
    description: str
    params_schema: list[ParamSpec]
    default_params: dict[str, Any]  # from strategies.yaml


class StrategyCatalogResponse(BaseModel):
    strategies: list[StrategyMeta]


class SignalGenerateRequest(BaseModel):
    asset: str
    strategy: str
    params: dict[str, Any]
    from_date: str | None = None
    to_date: str | None = None


class CarryChain(BaseModel):
    """How many of the dates of a carry result had a valid chain."""

    n_valid_dates: int
    n_dates: int
    first_valid_date: str | None = None


class SignalGenerateResponse(BaseModel):
    asset: str
    strategy: str
    params: dict[str, Any]
    bars: int
    raw_signal: ColumnarSeries  # columns: {"raw": [...]}
    position_signal: (
        ColumnarSeries  # columns: {"position": [...]}  values in {-1, 0, 1}
    )
    carry_chain: CarryChain | None = None  # carry only


class DecayEntry(BaseModel):
    horizon: int  # bars forward: 1, 2, 5, 10, 20
    ic: float | None  # None if insufficient data


class DateWindow(BaseModel):
    """Two dates in ISO form, in order. null is an open end."""

    from_date: str | None = None
    to_date: str | None = None

    @field_validator("from_date", "to_date")
    @classmethod
    def _iso_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parsed = datetime.date.fromisoformat(value)
        except ValueError as exc:
            raise PydanticCustomError(
                "invalid_date", "a date must be written as YYYY-MM-DD"
            ) from exc
        return parsed.isoformat()

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        # ISO dates sort as text.
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise PydanticCustomError(
                "invalid_window", "from_date must not be after to_date"
            )
        return self


class EvaluationWindow(DateWindow):
    """The period a launch evaluates the signal on. null is an open end."""

    from_date: str | None
    to_date: str | None


class EvaluationWindowUsed(BaseModel):
    """The requested period of an evaluation and the bars found in it."""

    from_date: str | None  # as requested; null is an open end
    to_date: str | None
    first_bar: str  # ISO date
    last_bar: str  # ISO date


class SignalEvaluationData(BaseModel):
    """IC Gate data. ic_band follows ADR-007 five-way classification:
    |IC| >= 0.05 and IC > 0  → "strong"
    |IC| >= 0.05 and IC < 0  → "inverse_meaningful"
    0.02 <= IC < 0.05        → "weak_positive"
    -0.05 < IC <= -0.02      → "weak_inverse"
    |IC| < 0.02              → "noise"
    """

    ic: float | None
    icir: float | None
    turnover: float | None
    decay: list[DecayEntry]  # 5 entries at horizons 1, 2, 5, 10, 20
    evaluation_window: int  # bars used for IC calculation
    computed_at: str  # ISO datetime UTC
    ic_band: Literal[
        "strong", "weak_positive", "weak_inverse", "inverse_meaningful", "noise"
    ]
    rank_ic: float | None = None  # Spearman rank IC at horizon 1
    rank_decay: list[DecayEntry] | None = None  # rank IC at horizons 1, 2, 5, 10, 20
    icir_rolling_overlapping: float | None = None  # ICIR from overlapping windows
    window: EvaluationWindowUsed | None = None  # null on older runs
    n_obs: int | None = None  # pairs of signal and next return
    ic_se: float | None = None  # 1 / sqrt(n_obs); null on older runs


class SignalEvaluateRequest(BaseModel):
    asset: str
    strategy: str
    params: dict[str, Any]
    from_date: str | None = None
    to_date: str | None = None


class AdfRow(BaseModel):
    """ADF on the 1:1 spread (known cointegrating vector) over one period."""

    label: str
    start: str  # first bar of the period, ISO date
    end: str  # last bar of the period, ISO date
    n_obs: int
    tau: float | None  # None under gate_min_obs observations
    p_value: float | None


class SignalEvaluateResponse(BaseModel):
    asset: str
    strategy: str
    params: dict[str, Any]
    evaluation: SignalEvaluationData
    adf_table: list[AdfRow] | None = None  # WTI-Brent spread only
    carry_chain: CarryChain | None = None  # carry only


SIGNAL_EVALUATION_MESSAGE = (
    "signal_evaluation is not accepted; send evaluation_window and the server "
    "computes the evaluation"
)
SIGNAL_THRESHOLD_MESSAGE = (
    "signal_threshold is not accepted; set the entry and exit parameters of the "
    "strategy (for momentum: entry_threshold, exit_threshold)"
)


def _reject_signal_threshold(data: Any) -> Any:
    """Refuse the removed request field instead of ignoring it."""
    if isinstance(data, dict) and "signal_threshold" in data:
        raise PydanticCustomError(
            "signal_threshold_not_accepted", SIGNAL_THRESHOLD_MESSAGE
        )
    return data


# ── Backtests + task lifecycle ─────────────────────────────────────────────────


class BacktestLaunchRequest(BaseModel):
    asset: str
    strategy: str
    params: dict[str, Any]
    from_date: str | None = None
    to_date: str | None = None
    initial_capital: float = 1_000_000.0
    commission_per_trade: float = 5.0
    slippage_ticks: int = 1
    sizing_method: Literal["fixed_notional", "volatility_scaled"] = "fixed_notional"
    notional_usd: float = 100_000.0
    target_annual_vol: float | None = None
    evaluation_window: EvaluationWindow | None = None
    # The server evaluates the signal on this window before the backtest and
    # stores the numbers. null = launched without an evaluation (IC gate
    # override). Accepted without error: gate enforcement is client-side
    # doctrine only (ADR-007).

    @model_validator(mode="before")
    @classmethod
    def _no_signal_threshold(cls, data: Any) -> Any:
        return _reject_signal_threshold(data)

    @model_validator(mode="before")
    @classmethod
    def _no_client_evaluation(cls, data: Any) -> Any:
        """Refuse numbers typed by a client. An explicit null is ignored."""
        if isinstance(data, dict) and data.get("signal_evaluation") is not None:
            raise PydanticCustomError(
                "signal_evaluation_not_accepted", SIGNAL_EVALUATION_MESSAGE
            )
        return data


class TaskLaunchResponse(BaseModel):
    run_id: str
    status: Literal["queued"] = "queued"


class TaskStatusResponse(BaseModel):
    run_id: str
    status: Literal["queued", "running", "persisting", "complete", "failed"]
    error: str | None = None
    executed_at: str | None = None  # ISO datetime UTC; set on complete or failed


# ── Runs ──────────────────────────────────────────────────────────────────────


class ProvenanceInfo(BaseModel):
    git_sha: str  # 8-char SHA, e.g. "dcde2a36"
    dirty_flag: bool
    package_versions: dict[str, str]  # e.g. {"pandas": "2.3.3", "numpy": "2.5.0"}


class RunListItem(BaseModel):
    run_id: str
    asset: str
    strategy: str
    status: Literal["complete", "failed", "running", "queued"]
    from_date: str
    to_date: str
    sharpe: float | None
    max_drawdown: float | None
    total_return: float | None
    cagr: float | None
    win_rate: float | None
    n_trades: int | None
    ic: float | None
    ic_se: float | None  # null on older runs
    ic_band: str | None
    executed_at: str


class RunListResponse(BaseModel):
    runs: list[RunListItem]
    total: int
    page: int
    page_size: int


class RunDetailResponse(BaseModel):
    run_id: str
    asset: str
    strategy: str
    status: Literal["complete", "failed"]
    from_date: str
    to_date: str
    params: dict[str, Any]  # complete params.json content
    metrics: dict[str, float | None]
    # the scalar metrics of metrics.json; profit_factor is null without a losing trade
    provenance: ProvenanceInfo
    signal_evaluation: SignalEvaluationData | None  # None = override was used


class SeriesResponse(BaseModel):
    run_id: str
    name: Literal[
        "equity_curve", "pnl", "positions", "rolling_sharpe_63", "rolling_drawdown"
    ]
    data: ColumnarSeries  # single "value" column


class TradeRecord(BaseModel):
    direction: Literal["long", "short"]
    entry_date: str  # ISO date
    exit_date: str  # ISO date
    entry_price: float
    exit_price: float
    duration_bars: int
    gross_pnl: float
    cost: float
    net_pnl: float
    return_pct: float
    force_closed: bool


class TradeStats(BaseModel):
    """Statistics over all trades of the active filter, not of one page."""

    n_trades: int
    avg_duration_bars: float | None
    avg_win: float | None
    avg_loss: float | None
    largest_win: float | None
    largest_loss: float | None


class TradesPageResponse(BaseModel):
    run_id: str
    trades: list[TradeRecord]
    page: int
    page_size: int
    total: int
    stats: TradeStats


class CompareRunSummary(BaseModel):
    run_id: str
    asset: str
    strategy: str
    params: dict[str, Any]
    metrics: dict[str, float | None]
    metrics_vs_first: dict[str, float | None]
    # each metric minus that of the first run; null where either is missing
    from_date: str
    to_date: str


class AlignedRunSeries(BaseModel):
    run_id: str
    equity_normalized: ColumnarSeries
    # percent since the first shared date: 12.5 stands for +12.5%


class CompareRequest(BaseModel):
    ids: list[str] = Field(min_length=2, max_length=8)


class CompareResponse(BaseModel):
    runs: list[CompareRunSummary]
    aligned_series: list[AlignedRunSeries]
    intersection_from: str | None  # None if no common dates
    intersection_to: str | None
    intersection_bars: int | None
    mixed_assets: bool  # True if comparing across different assets


# ── Portfolio ─────────────────────────────────────────────────────────────────


class PortfolioLaunchRequest(DateWindow):
    strategy: str
    params: dict[str, Any]
    assets: list[str] | None = None  # None = all 6 assets
    initial_capital_per_asset: float = Field(default=1_000_000.0, gt=0)
    commission_per_trade: float = Field(default=5.0, ge=0)
    slippage_ticks: int = Field(default=1, ge=0)
    sizing_method: Literal["fixed_notional", "volatility_scaled"] = "fixed_notional"
    notional_usd: float = 100_000.0
    target_annual_vol: float = 0.01

    @model_validator(mode="before")
    @classmethod
    def _no_signal_threshold(cls, data: Any) -> Any:
        return _reject_signal_threshold(data)


class PortfolioAssetHeadline(BaseModel):
    asset: str
    sharpe: float | None
    max_drawdown: float | None
    total_return: float | None
    cagr: float | None
    n_trades: int | None
    absolute_pnl: float | None  # USD P&L (from absolute_pnl_by_asset)


class PortfolioSummaryResponse(BaseModel):
    run_id: str
    strategy: str
    assets: list[str]
    skipped_assets: list[str]
    portfolio_date_range_from: str
    portfolio_date_range_to: str
    portfolio_date_range_bars: int
    initial_capital_per_asset: float
    initial_capital_total: float
    portfolio_metrics: dict[str, float | None]
    # Keys: total_return, cagr, sharpe, sortino, calmar, max_drawdown,
    #       portfolio_vol, n_trading_days
    absolute_pnl_by_asset: dict[str, float]  # always-stable USD attribution
    pnl_pct_by_asset: dict[str, float]  # the same as a fraction of the asset's capital
    asset_contributions: dict[str, float] | None  # None when |total_pnl/capital| < 1%
    per_asset_headlines: list[PortfolioAssetHeadline]
    git_sha: str = "unknown"
    dirty_flag: bool = False
    package_versions: dict[str, str] = Field(default_factory=dict)


class VarBacktestLevelResponse(BaseModel):
    n: int
    exceptions: int
    expected: float
    kupiec_lr: float
    kupiec_p: float
    christoffersen_lr: float
    christoffersen_p: float
    cc_lr: float
    cc_p: float
    traffic_light: str | None = None  # green | yellow | red; 99% block only
    traffic_light_exceptions: int | None = None


class VarBacktestResponse(BaseModel):
    status: str  # ok | not_applicable
    reason: str | None = None
    window: int
    levels: dict[str, VarBacktestLevelResponse] = Field(default_factory=dict)


class RiskReportResponse(BaseModel):
    run_id: str
    portfolio_var_95: float | None  # positive USD loss magnitude; None if < 20 obs
    portfolio_var_99: float | None
    portfolio_var_95_pct: float | None
    portfolio_var_99_pct: float | None
    portfolio_es_95: float | None  # Expected Shortfall; always >= VaR at same level
    portfolio_es_99: float | None
    asset_var_95: dict[str, float | None]
    asset_var_99: dict[str, float | None]
    avg_gross_notional_by_asset: dict[str, float]
    avg_net_notional_by_asset: dict[str, float]
    total_avg_gross_notional: float
    total_avg_net_notional: float
    portfolio_diversification_benefit: float | None
    # sum(asset VaR99) / VaR99 of the same assets' summed P&L
    lookback_days: int
    methodology: str = "historical_simulation"
    # Note: VaR is backward-looking (realized P&L history, not current positions × scenarios)

    # Basis of the figures. None on a run stored before these were recorded.
    as_of_date: str | None = None
    n_obs: int | None = None

    # VaR and ES as fractions of capital and of average gross notional
    portfolio_es_95_pct: float | None = None
    portfolio_es_99_pct: float | None = None
    avg_gross_notional_window: float | None = None
    portfolio_var_95_pct_gross: float | None = None
    portfolio_var_99_pct_gross: float | None = None
    portfolio_es_95_pct_gross: float | None = None
    portfolio_es_99_pct_gross: float | None = None
    diversification_excluded: list[str] = Field(default_factory=list)

    # Out-of-sample VaR backtest
    var_backtest: VarBacktestResponse | None = None
    asset_var_backtest: dict[str, VarBacktestResponse] = Field(default_factory=dict)

    # Contribution to daily P&L volatility
    asset_contribution_to_vol_usd: dict[str, float] = Field(default_factory=dict)
    asset_contribution_to_vol_pct: dict[str, float] = Field(default_factory=dict)
    portfolio_pnl_vol_usd: float | None = None
    ctr_method: str | None = None
    ctr_excluded: list[str] = Field(default_factory=list)


class RollingCorrSeries(BaseModel):
    """Rolling correlation between one asset pair."""

    asset_a: str
    asset_b: str
    data: ColumnarSeries  # single "value" column, values in [-1, 1]


class CorrelationReportResponse(BaseModel):
    run_id: str
    # Pairwise Pearson correlation of STRATEGY daily returns (not price returns)
    correlation_matrix: dict[str, dict[str, float]]
    # API symmetrizes TD-M17-A before returning: both [a][b] and [b][a] present
    rolling_correlations_63: dict[str, dict[str, RollingCorrSeries]]
    rolling_correlations_126: dict[str, dict[str, RollingCorrSeries]]
    realized_vol_by_asset: dict[str, float]
    # STRATEGY P&L VOLATILITY (2–8%/yr for EMA 50/200), NOT commodity price vol
    # (15–60%/yr). Must NOT be relabeled as "asset_volatility".
    portfolio_realized_vol: float
    avg_pairwise_correlation: float
    most_correlated_pair: tuple[str, str, float]
    least_correlated_pair: tuple[str, str, float]
    framing_note: str = (
        "Correlations are between strategy daily returns (PnL / initial_capital), "
        "not commodity price returns. Strategies with frequent flat periods show lower "
        "static correlation than underlying prices. Use rolling charts to see structural relationships."
    )


class PortfolioEquityResponse(BaseModel):
    run_id: str
    portfolio_equity: (
        ColumnarSeries  # columns: {"value": [...]}; starts at initial_capital_total
    )
    portfolio_pnl: ColumnarSeries  # daily PnL series
    portfolio_drawdown: ColumnarSeries  # from the highest equity so far; 0 or below


class PortfolioRunListItem(BaseModel):
    """Summary of a single portfolio run for the run list endpoint.

    Read from portfolio_summary.json on disk. Provides enough data
    for the frontend portfolioHistory store and run selector UI.
    """

    run_id: str
    strategy_name: str
    assets: list[str]
    skipped_assets: list[str] = []
    total_return: float | None = None
    sharpe: float | None = None
    max_drawdown: float | None = None
    portfolio_vol: float | None = None
    initial_capital_total: float | None = None
    portfolio_date_range: list[str] = []


class PortfolioRunListResponse(BaseModel):
    """Response for GET /api/portfolio/runs."""

    runs: list[PortfolioRunListItem]
    total: int


class PortfolioAssetsResponse(BaseModel):
    run_id: str
    assets: list[str]
    asset_metrics: dict[str, dict[str, float | None]]
    asset_run_ids: dict[str, str | None] = {}


# ── System ────────────────────────────────────────────────────────────────────


class DataFlag(BaseModel):
    date: str
    violation_type: str
    detail: str


class AssetDataStatus(BaseModel):
    name: str
    bar_count: int
    from_date: str | None
    to_date: str | None
    last_ingested: str | None  # ISO datetime UTC
    flagged_anomalies: int  # flagged bars; 0 with the one flag of a missing file
    data_health: DataHealth
    flags: list[DataFlag]


class DataStatusResponse(BaseModel):
    assets: list[AssetDataStatus]
    total_flags: int


class AltDataCoverage(BaseModel):
    """First and last dates, rows and release basis of one processed COT or EIA file."""

    asset: str
    source: Literal["cot", "eia"]
    available: bool
    rows: int
    first_report_date: str | None  # COT report date; EIA week-ending period
    last_report_date: str | None
    first_effective_date: str | None  # first day a value may drive a position
    last_effective_date: str | None
    series_id: str | None  # EIA series id; COT contract market code
    proxy: bool | None  # True when the series is a stated proxy; None if not stated
    release_verified_share: float | None  # share of rows with a verified release date
    message: str


class AltDataCoverageResponse(BaseModel):
    source: Literal["cot", "eia"]
    assets: list[AltDataCoverage]


class IngestRequest(BaseModel):
    asset: str | None = None  # None = ingest all 6 assets


class IngestResponse(BaseModel):
    status: Literal["ok", "partial", "failed"]
    assets_ingested: list[str]
    assets_failed: list[str]
    detail: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    backend_tests: int


class ConfigResponse(BaseModel):
    config: dict[str, Any]  # config.yaml content, sanitized
    assets: dict[str, Any]  # assets.yaml content
    strategies: dict[str, Any]  # strategies.yaml content


def _nan_to_none(v: float | None) -> float | None:
    """Shared NaN→None serializer. JSON does not support NaN."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return v


# The closed list of src.core.types.CHAIN_REASONS, as an OpenAPI enum.
ChainReason = Literal[
    "front_not_in_store",
    "second_not_in_store",
    "front_too_far",
    "front_stale",
    "second_stale",
    "non_positive_price",
]


class CurvePointResponse(BaseModel):
    ticker: str
    close: float
    vs_front: float | None  # close / front close - 1; None if the front is not > 0
    days_to_delivery: int
    data_date: str


class FuturesCurveResponse(BaseModel):
    asset: str
    observation_date: str
    chain_status: Literal["valid", "no_valid_chain"]
    reason: ChainReason | None = None  # set when chain_status is no_valid_chain
    date: str  # the date asked for, or the last valid date when none was given
    first_valid_date: str | None = None
    last_valid_date: str | None = None
    regime: str | None
    front_price: float | None
    back_price: float | None
    n_contracts: int
    annualized_slope_pct: float | None
    roll_yield_annualized: float | None
    basis: float | None
    basis_pct: float | None
    points: list[CurvePointResponse]

    @field_serializer(
        "annualized_slope_pct",
        "roll_yield_annualized",
        "basis",
        "basis_pct",
        "front_price",
        "back_price",
    )
    def _nan_float(self, v: float | None) -> float | None:
        return _nan_to_none(v)


class CurveAvailableResponse(BaseModel):
    assets: list[str]


class TermStructureSnapshotSummary(BaseModel):
    observation_date: str
    valid: bool
    reason: ChainReason | None = None
    regime: str | None
    annualized_slope_pct: float | None
    roll_yield_annualized: float | None
    basis: float | None
    front_price: float | None
    n_contracts: int

    @field_serializer(
        "annualized_slope_pct", "roll_yield_annualized", "basis", "front_price"
    )
    def _nan_float(self, v: float | None) -> float | None:
        return _nan_to_none(v)


class CurveHistoryResponse(BaseModel):
    asset: str
    from_date: str
    to_date: str
    n_snapshots: int
    n_dates: int
    n_valid: int
    first_valid_date: str | None = None
    last_valid_date: str | None = None
    snapshots: list[TermStructureSnapshotSummary]


class CurveValidDatesResponse(BaseModel):
    asset: str
    n_dates: int  # trading days looked at
    n_valid: int
    first_valid_date: str | None = None
    last_valid_date: str | None = None
    dates: list[str]  # sorted ISO dates with a valid chain


class ValidationLaunchRequest(BaseModel):
    """Request body for POST /api/validation/run.

    With run_id the validation trades as that run did: its sizing, costs, capital
    and period. Asset, strategy and parameters must then be those of the run, and
    the fields below it must be absent. Without run_id each of those fields that
    is absent takes the platform default, over the whole price history.
    """

    asset: str
    strategy_name: str
    parameters: dict[str, object]
    n_splits: int = Field(default=5, ge=2, le=20)
    embargo_bars: int = Field(default=10, ge=0, le=63)
    mode: Literal["optimise", "fixed"] = "optimise"
    # Partial parameter maps that replace the configured grid (optimise only).
    grid: list[dict[str, object]] | None = None
    run_id: str | None = None
    sizing_method: Literal["fixed_notional", "volatility_scaled"] | None = None
    notional_usd: float | None = Field(default=None, gt=0)
    target_annual_vol: float | None = Field(default=None, gt=0)
    commission_per_trade: float | None = Field(default=None, ge=0)
    slippage_ticks: int | None = Field(default=None, ge=0)
    initial_capital: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _one_basis(self) -> Self:
        given = [name for name in _EXECUTION_FIELDS if getattr(self, name) is not None]
        if self.run_id is not None and given:
            raise PydanticCustomError(
                "two_bases",
                "run_id already sets the sizing, costs and capital; remove {names}",
                {"names": ", ".join(given)},
            )
        if self.sizing_method != "volatility_scaled" and self.target_annual_vol:
            raise PydanticCustomError(
                "target_without_scaling",
                "target_annual_vol needs sizing_method volatility_scaled",
            )
        if self.sizing_method == "volatility_scaled" and self.notional_usd:
            raise PydanticCustomError(
                "notional_with_scaling",
                "notional_usd needs sizing_method fixed_notional",
            )
        return self


_EXECUTION_FIELDS = (
    "sizing_method",
    "notional_usd",
    "target_annual_vol",
    "commission_per_trade",
    "slippage_ticks",
    "initial_capital",
)


class ValidationStatusResponse(BaseModel):
    """Response for GET /api/validation/{id}/status."""

    validation_run_id: str
    status: str  # queued | running | complete | failed
    error: str | None = None
    completed: int | None = None  # training evaluations done (optimise)
    total: int | None = None  # grid points x folds (optimise)


class TrainTestSplitResponse(BaseModel):
    """Date boundaries for one walk-forward fold — returned in ValidationReportResponse."""

    fold_idx: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    n_train_bars: int
    n_test_bars: int
    embargo_bars: int


class WalkForwardFoldResponse(BaseModel):
    """Per-fold train/test Sharpe and return metrics."""

    split: TrainTestSplitResponse
    train_sharpe: float | None
    test_sharpe: float | None
    train_return: float | None
    test_return: float | None
    train_max_dd: float | None
    test_max_dd: float | None
    train_n_trades: int
    test_n_trades: int
    oos_is_sharpe_ratio: float | None = None
    chosen_parameters: dict[str, object] | None = None
    valid: bool | None = None
    invalid_reason: str | None = None


class ParameterStabilityResponse(BaseModel):
    """How many folds chose one grid point."""

    parameters: dict[str, object]
    n_folds: int


class ValidationExecutionResponse(BaseModel):
    """What a validation traded with."""

    source: Literal["defaults", "request", "run"]
    run_id: str | None
    sizing: dict[str, Any]  # as in params.json of a run, e.g. {"sizer": ...}
    sizing_recorded: bool
    # False: the run is older than the record of the sizing; the default was used
    commission_per_trade: float  # USD
    slippage_ticks: int
    initial_capital_usd: float
    first_bar: str  # ISO date
    last_bar: str


class ValidationReportResponse(BaseModel):
    """Response for GET /api/validation/{id}/report."""

    validation_run_id: str
    asset: str
    strategy_name: str
    parameters: dict[str, object]
    n_splits: int
    embargo_bars: int
    computation_date: str
    folds: list[WalkForwardFoldResponse]
    insample_sharpe: float | None
    outsample_sharpe: float | None
    insample_return: float | None
    outsample_return: float | None
    median_oos_is_sharpe_ratio: float | None = None
    sharpe_se: float | None  # Mertens (2002) standard error of the Sharpe
    psr: float | None
    n_trials: int  # trial count used for DSR; holds n_trials_unique
    sr_benchmark: float | None  # DSR benchmark, in annualised Sharpe units
    dsr: float | None
    is_significant: bool
    dsr_threshold: float
    git_sha: str = "unknown"
    dirty_flag: bool = False
    package_versions: dict[str, str] = Field(default_factory=dict)

    # ── Trial-set counting ───────────────────────────────────────────────
    # All optional so legacy reports without these keys still deserialize.
    # trial_set_path and trial_set_manifest are internal and never exposed.
    n_trials_raw: int | None = None
    n_trials_distinct: int | None = None
    n_trials_unique: int | None = None
    n_trials_effective: int | None = None
    n_trials_invalid: int | None = None
    n_trials_legacy: int | None = None
    trial_sharpe_std: float | None = None
    dsr_effective_n: float | None = None
    dsr_method: str | None = None
    sharpe_se_method: str | None = None
    trial_set_sha256: str | None = None

    # -- Walk-forward mode ------------------------------------------------
    # A report stored without these is a fixed-parameter, in-sample report.
    mode: Literal["optimise", "fixed"] = "fixed"
    status: str | None = None  # ok | no_track
    returns_basis: Literal["out_of_sample", "in_sample"] = "in_sample"
    grid: list[dict[str, object]] | None = None
    grid_sha256: str | None = None
    n_wfo_configs: int | None = None
    parameter_stability: list[ParameterStabilityResponse] = Field(default_factory=list)
    outsample_sortino: float | None = None
    outsample_max_drawdown: float | None = None
    oos_series: ColumnarSeries | None = None  # columns: return, equity
    n_folds_requested: int | None = None
    n_folds_valid: int | None = None
    execution: ValidationExecutionResponse | None = None  # null on older reports


class RollingICResponse(BaseModel):
    """Response for GET /api/signals/rolling-ic.

    Contains the rolling IC time series as a ColumnarSeries:
      - index: epoch-ms timestamps
      - columns.rolling_ic: IC values in [-1, 1] or null for first window-1 bars

    Consistent with the static IC: the signal is built on the prices of the same
    period, and the return definition is the same.
    """

    asset: str
    strategy_name: str
    parameters: dict[str, object]
    window: int
    from_date: str | None  # the period asked for; null is an open end
    to_date: str | None
    ic_se: float  # standard error of each value: 1 / sqrt(window)
    data: ColumnarSeries


# ── Serialization utilities ────────────────────────────────────────────────────


def series_to_columnar(series: pd.Series, col_name: str = "value") -> ColumnarSeries:
    """Convert a pandas Series with DatetimeIndex to ColumnarSeries (epoch ms).

    NaN values become None (serialized as JSON null).
    """
    index_ms = (series.index.as_unit("ns").view("int64") // 1_000_000).tolist()
    values: list[float | None] = [
        None if pd.isna(v) else float(v) for v in series.values
    ]
    return ColumnarSeries(index=index_ms, columns={col_name: values})


def df_to_columnar(df: pd.DataFrame) -> ColumnarSeries:
    """Convert a pandas DataFrame with DatetimeIndex to ColumnarSeries (epoch ms).

    NaN values become None (serialized as JSON null).
    """
    index_ms = (df.index.as_unit("ns").view("int64") // 1_000_000).tolist()
    columns: dict[str, list[float | None]] = {
        col: [None if pd.isna(v) else float(v) for v in df[col].values]
        for col in df.columns
    }
    return ColumnarSeries(index=index_ms, columns=columns)


class RegimeMetricsResponse(BaseModel):
    """Performance metrics for one regime in a regime attribution report."""

    regime: str
    n_days: int = 0
    coverage: float = 0.0
    sharpe: float | None = None
    total_return: float | None = None
    max_drawdown: float | None = None
    n_trades: int = 0
    win_rate: float | None = None


class RegimeAttributionResponse(BaseModel):
    """Response for GET /api/runs/{run_id}/regime-attribution."""

    run_id: str
    asset: str
    strategy_name: str
    n_contracts: int
    computation_date: str
    regime_metrics: dict[str, RegimeMetricsResponse] = {}
    regime_coverage: dict[str, float] = {}
    dominant_regime: str = ""
    total_days_with_regime: int = 0
    total_days_in_run: int = 0
    git_sha: str = "unknown"
    dirty_flag: bool = False
    package_versions: dict[str, str] = Field(default_factory=dict)


class RegimeAttributionJobRequest(BaseModel):
    """Request body for POST /api/regime-attribution/compute."""

    run_id: str
    asset: str
    n_contracts: int = 4


class RegimeAttributionJobStatusResponse(BaseModel):
    """Response for GET /api/regime-attribution/{job_id}/status."""

    job_id: str
    status: str  # queued | running | complete | failed
    error: str | None = None


class PortfolioRegimeJobRequest(BaseModel):
    portfolio_run_id: str
    n_contracts: int = 4


class PortfolioRegimeAttributionResponse(BaseModel):
    """Regime attribution of a portfolio.

    The P&L of a regime on a day is the P&L of the assets that are in it on that
    day. n_days counts the portfolio days with at least one such asset.
    """

    portfolio_run_id: str
    n_assets_computed: int
    assets_computed: list[str] = []
    computation_date: str = ""
    portfolio_regime_metrics: dict[str, RegimeMetricsResponse] = {}
    regime_coverage: dict[str, float] = {}
    # mean share of days over the assets; "insufficient" = no valid curve
    dominant_regime: str = ""
    git_sha: str = "unknown"
    dirty_flag: bool = False
    package_versions: dict[str, str] = Field(default_factory=dict)


class SweepLaunchRequest(BaseModel):
    asset: str
    strategy_name: str
    param_grid: dict[str, list]


class SweepStatusResponse(BaseModel):
    sweep_id: str
    status: str
    n_combinations: int = 0
    n_complete: int = 0
    n_failed: int = 0
    error: str | None = None


class SweepRunSummaryResponse(BaseModel):
    sweep_id: str
    run_id: str
    parameters: dict[str, object]
    sharpe: float | None = None
    total_return: float | None = None
    max_drawdown: float | None = None
    n_trades: int = 0
    status: str = "complete"
    error: str | None = None


class SweepResultResponse(BaseModel):
    sweep_id: str
    asset: str
    strategy_name: str
    param_grid: dict[str, list]
    n_combinations: int
    n_complete: int
    n_failed: int
    computation_date: str
    runs: list[SweepRunSummaryResponse]
    best_run_id: str | None = None  # the completed run with the highest Sharpe
    git_sha: str = "unknown"
    dirty_flag: bool = False
    package_versions: dict[str, str] = Field(default_factory=dict)


class SweepListItem(BaseModel):
    sweep_id: str
    asset: str
    strategy_name: str
    n_combinations: int
    n_complete: int
    n_failed: int
    computation_date: str


class SweepListResponse(BaseModel):
    sweeps: list[SweepListItem]
    total: int


class QCReportResponse(BaseModel):
    """Response for GET /api/system/data/qc.

    Data quality of one asset's OHLCV history, made from the processed price file
    and kept until that file changes. data_health follows one rule on every
    screen: "crit" needs a structural fault, a note never lowers it.
    """

    asset: str
    generated_at: str
    bar_count: int
    from_date: str
    to_date: str
    zero_volume_days: int
    ohlc_violations: int  # bars with the high under the low
    duplicate_dates: int = 0  # bars that share their date with another bar
    close_outside_range: int = 0  # settlement outside the day's range: a note
    large_gap_flags: int
    flagged_anomalies: int = 0
    data_health: DataHealth
    anomalies: list[str] = []
    notes: list[str] = []


class COTRecordResponse(BaseModel):
    date: str
    net_speculative: float | None = None
    percentile_rank: float | None = None


class COTDataResponse(BaseModel):
    """Response for GET /api/system/data/cot."""

    asset: str
    available: bool
    records: list[COTRecordResponse]
    message: str = ""


class EIARecordResponse(BaseModel):
    date: str
    inventory: float | None = None
    surprise: float | None = None
    surprise_zscore: float | None = None


class EIADataResponse(BaseModel):
    """Response for GET /api/system/data/eia."""

    asset: str
    available: bool
    records: list[EIARecordResponse]
    message: str = ""


class CurvePCAResponse(BaseModel):
    """Response for GET /api/intelligence/pca.

    PCA on the daily log changes of the forward curve of one asset. The name of
    each component is in factor_labels, in the order of pc_labels. It is read from
    the loadings: "level" if they share a sign, "slope" if the sign changes once
    along the curve, "curvature" if it changes twice, else "factor k".

    factor_series and factor_index_epoch_ms have equal length (n_observation_dates,
    the same number as n_obs).
    """

    asset: str
    n_components: int
    n_contracts: int
    n_observation_dates: int
    computation_date: str
    explained_variance_ratio: list[float]
    cumulative_variance_ratio: list[float]
    loadings: dict[str, list[float]]
    factor_series: dict[str, list[float | None]]
    factor_index_epoch_ms: list[int]
    pc_labels: list[str]
    factor_labels: list[str]
    method: str
    n_obs: int
    first_date: str  # ISO date of the first change used
    last_date: str
