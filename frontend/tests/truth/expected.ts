/** The shape of the two files of a store: what was launched, and what the screens have to show. */
import { readFileSync } from 'node:fs'
import path from 'node:path'

export type Point = [number, number | null]
type Value = number | null

export interface Market {
  last: number
  first_date: string
  last_date: string
  bars: number
  return_1d: number
  return_1w: number
  return_1m: number
  return_1y: number
  volatility: number
  closes_20d: number[]
  health: string
  flags: number
  duplicates: number
  high_under_low: number
  jumps: number
  outside: number
  zero_volume: number
  since_a_year: Point[]
  /** Date in milliseconds: open, close, low, high, volume. */
  bars_by_day: Record<string, number[]>
  ema_20: Point[]
  ema_50: Point[]
  sma_200: Point[]
  distribution: { n: number; edges: number[]; counts: number[]; mean: number; median: number }
}

export interface Trades {
  n: number
  average_bars: Value
  average_win: Value
  average_loss: Value
  largest_win: Value
  largest_loss: Value
}

export interface Trade {
  direction: string
  entry_date: string
  exit_date: string
  bars: number
  entry_price: number
  exit_price: number
  gross: number
  cost: number
  net: number
  return: number
  forced: boolean
}

export interface Quality {
  ic: number
  se: number
  near_zero: boolean
  rank_ic: number
  block_icir: number
  turnover: number
  decay: number[]
  rolling_ic: Point[]
  bars: number
  signal_bars: number
  first: string
  last: string
}

/** A run as a row of a table. */
export interface Run {
  asset: string
  strategy: string
  from: string
  sharpe: number
  sortino: number
  calmar: number
  max_drawdown: number
  total_return: number
  cagr: number
  win_rate: number
  profit_factor: Value
  turnover: number
  trades: Trades
  signal: Quality | null
}

/** A run with everything its own screen shows. */
export interface FullRun extends Run {
  to: string
  equity: Point[]
  drawdown: Point[]
  rolling_sharpe: Point[]
  trade_log: Trade[]
  trades_by_direction: Record<'long' | 'short', Trades>
}

type Sweep = ({ failed: true } | ({ failed: false } & Run)) & {
  parameters: { fast_period: number; slow_period: number }
}

interface Fold {
  train: [string, string]
  test: [string, string]
  train_sharpe: number
  test_sharpe: number
}

interface ChosenFold extends Fold {
  ratio: Value
  chosen: { lookback_period: number; entry_threshold: number }
}

interface WalkForward {
  first: string
  last: string
  folds: ChosenFold[]
  valid_folds: number
  median_ratio: number
  sharpe: number
  sortino: number
  total_return: number
  max_drawdown: number
  psr: number
  dsr: number
  equity: Point[]
  chosen_by: number[]
}

interface Unchanged {
  mean_later_sharpe: number
  mean_later_return: number
  psr: number
  dsr: number
  hurdle: number
  trials: number
  folds: Fold[]
}

interface VarTest {
  days: number
  exceptions: number
  expected: number
  kupiec: number
  independence: number
  coverage: number
  last_250: number
}

type Measure = 'var_95' | 'var_99' | 'es_95' | 'es_99'

interface Risk extends Record<Measure, number> {
  capital: number
  gross_in_window: number
  tests: Record<string, VarTest>
  asset_var_99: Record<string, number>
  diversification: number
  contribution: Record<string, number>
  gross: number
  net: number
}

interface Regime {
  coverage: number
  sharpe: Value
  return: Value
}

interface Portfolio {
  from: string
  to: string
  days: number
  sharpe: number
  max_drawdown: number
  total_return: number
  cagr: number
  volatility: number
  equity: Point[]
  drawdown: Point[]
  pnl: Record<string, number>
  pnl_share: Record<string, number>
  assets: Record<string, Run>
  realized_volatility: Record<string, number>
  risk: Risk
  correlation: Record<string, Record<string, number>>
  average_correlation: number
  most_pair: [string, string, number]
  least_pair: [string, string, number]
  rolling_correlation: Record<string, Record<string, Point[]>>
  regimes: Record<'contango' | 'backwardation' | 'flat', Regime> & { none: number }
}

interface Curve {
  date: string
  points: { ticker: string; close: number; days: number; data_date: string }[]
  regime: string
  regime_2: string
  regime_4: string
  slope: number
  slope_2: number
  slope_4: number
  roll_yield: number
  basis: number
  basis_share: number
  against_front: number[]
  history_slope: Point[]
  history_roll_yield: Point[]
  history_valid: number
}

interface Components {
  days: number
  from: string
  to: string
  names: string[]
  explained: number[]
  cumulative: number[]
  loadings: number[][]
  factors: Point[][]
}

interface Research extends Quality {
  line: Point[]
  valid_dates?: number
  unit_root?: [string, string, string, number, Value, Value][]
}

interface Reports {
  rows: number
  first: string
  last: string
  effective: string
  series: Point[][]
}

interface Expected {
  markets: Record<string, Market>
  prices_to: string
  written: string
  flags: number
  stored_runs: number
  runs: Record<string, FullRun>
  comparison: { bars: number; from: string; to: string; series: Point[][] }
  sweep: Sweep[]
  portfolio: Portfolio
  walk_forward: WalkForward
  unchanged: Unchanged
  curves: Record<string, Curve>
  components: Record<string, Components>
  research: Record<string, Research>
  cot: Record<string, Reports>
  eia: Record<string, Reports | undefined>
}

interface Launched {
  runs: Record<
    string,
    {
      id: string
      request: {
        asset: string
        initial_capital?: number
        target_annual_vol?: number
        slippage_ticks?: number
      }
    }
  >
  portfolio: { id: string }
  sweep: { id: string }
}

function load<T>(name: string): T {
  return JSON.parse(readFileSync(path.join(process.env.TRUTH_ROOT ?? '', name), 'utf-8')) as T
}

export const expected = load<Expected>('expected.json')
export const launched = load<Launched>('launched.json')
