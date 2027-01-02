/** Words for a validation report. The report says which of the two questions it answers. */
import { EM_DASH, NOT_RECORDED } from '@/lib/evidence'
import { dec, fmt } from '@/lib/fmt'
import { describeTargetVol } from '@/lib/sizing'
import type { components } from '@/api/schema'

export type ValidationReport = components['schemas']['ValidationReportResponse']
export type ValidationFold = components['schemas']['WalkForwardFoldResponse']
export type ValidationMode = ValidationReport['mode']

export const MODE_LABEL: Record<ValidationMode, string> = {
  optimise: 'Walk-forward optimisation',
  fixed: 'Time-stability check (fixed parameters)',
}

export const MODE_TEXT: Record<ValidationMode, string> = {
  optimise:
    'In each fold the parameters are chosen from a grid on the earlier bars and used on the ' +
    'bars after them. The test windows join into one track.',
  fixed:
    'The parameters of this run on an earlier and a later window of each fold. Nothing is ' +
    'chosen, so this shows whether results are stable over time and nothing more.',
}

export const LAUNCH_LABEL: Record<ValidationMode, string> = {
  optimise: 'Launch Walk-Forward Validation',
  fixed: 'Launch Time-Stability Check',
}

export const OUT_OF_SAMPLE_SCOPE =
  'Out-of-sample covers the choice among the grid points. The grid itself, and parameters ' +
  'outside it, were chosen by the user.'

type Execution = NonNullable<ValidationReport['execution']>

function sizingText(sizing: Execution['sizing']): string {
  if (sizing.sizer === 'volatility_scaled') {
    return `scaled by volatility, target ${describeTargetVol(Number(sizing.target_annual_vol))}`
  }
  return `fixed notional of ${fmt.fullUsd(Number(sizing.notional_usd))} a position`
}

const BASIS_TEXT: Record<Execution['source'], string> = {
  run: 'Traded as the run was',
  request: 'Traded as requested',
  defaults: 'Traded with the platform defaults',
}

/** What a validation traded with, one line each. Reports from before this was recorded: one line. */
export function executionLines(execution: ValidationReport['execution']): string[] {
  if (!execution) return [`Sizing and costs: ${NOT_RECORDED}`]
  const { commission_per_trade: commission, slippage_ticks: ticks } = execution
  const lines = [
    `${BASIS_TEXT[execution.source]}, ${execution.first_bar} to ${execution.last_bar}`,
    `Sizing: ${sizingText(execution.sizing)}`,
    `Costs: $${dec(commission, 2)} commission and ${ticks} tick${ticks === 1 ? '' : 's'} of ` +
      `slippage a trade. Capital: ${fmt.fullUsd(execution.initial_capital_usd)}`,
  ]
  if (!execution.sizing_recorded) {
    lines.push('This run did not record its sizing, so the default was used.')
  }
  return lines
}

/** Names of the two windows of a fold. */
export function windowNames(report: ValidationReport): { train: string; test: string } {
  return report.mode === 'optimise'
    ? { train: 'Train', test: 'Test' }
    : { train: 'Earlier window', test: 'Later window' }
}

export function invalidReason(fold: ValidationFold, report: ValidationReport): string {
  if (fold.valid == null) return NOT_RECORDED
  if (fold.valid) return ''
  const { train, test } = windowNames(report)
  const words: Record<string, string> = {
    window_under_20_bars: 'a window has fewer than 20 bars',
    train_window_thin: `too few days with a position (${train.toLowerCase()})`,
    test_window_thin: `too few days with a position (${test.toLowerCase()})`,
    no_eligible_configuration: 'no grid point held a position on enough training days',
  }
  const code = fold.invalid_reason
  return code ? (words[code] ?? code) : NOT_RECORDED
}

const DSR_METHOD_TEXT: Record<string, string> = {
  trial_dispersion: 'hurdle from the spread of the trial Sharpes',
  null_approx: 'hurdle from the standard error of this Sharpe, an approximation',
}

export function dsrMethodText(method: string | null | undefined): string {
  if (!method) return NOT_RECORDED
  return DSR_METHOD_TEXT[method] ? `${method} (${DSR_METHOD_TEXT[method]})` : method
}

export function standardErrorText(method: string | null | undefined): string {
  if (!method) return NOT_RECORDED
  return method === 'mertens_2002' ? 'Mertens (2002)' : method
}

export function parameterText(params: Record<string, unknown> | null | undefined): string {
  if (!params) return EM_DASH
  return Object.entries(params)
    .map(([name, value]) => `${name} ${String(value)}`)
    .join(', ')
}
