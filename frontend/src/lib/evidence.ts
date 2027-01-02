/** Shared words for the evidence behind a signal, so every screen says the same. */
import type { components } from '@/api/schema'

type SignalEvaluationData = components['schemas']['SignalEvaluationData']
type CarryChain = components['schemas']['CarryChain']

/** Shown for a value that an older run or report does not hold. Never a default instead. */
export const NOT_RECORDED = 'not recorded for this run'

export const EM_DASH = '\u2014'

export const RETURN_BASIS =
  'Returns use an unadjusted front-month price series and exclude roll return.'

export const BLOCK_ICIR_LABEL = 'Block ICIR'
export const BLOCK_ICIR_HINT =
  'Not evidence of skill. For a slow signal, noise alone gives values near -1.3.'

/**
 * Whether the ICIR of an evaluation comes from separate blocks. Evaluations stored earlier hold
 * one from overlapping windows under the same name, and none of the fields read here.
 */
export function hasBlockIcir(evaluation: SignalEvaluationData): boolean {
  return (
    evaluation.window != null ||
    evaluation.rank_ic != null ||
    evaluation.icir_rolling_overlapping != null
  )
}

export const NOT_DISTINGUISHABLE = 'not distinguishable from zero'

/**
 * The standard error of an IC in words, and whether the IC lies inside two of them. An evaluation
 * stored before the standard error was recorded has neither.
 */
export function icUncertainty(
  ic: number | null | undefined,
  se: number | null | undefined
): { text: string; nearZero: boolean } | null {
  if (ic == null || se == null) return null
  return { text: `\u00b1 ${se.toFixed(3)}`, nearZero: Math.abs(ic) < 2 * se }
}

/** First and last bar of an evaluation. */
export function evaluatedPeriod(evaluation: SignalEvaluationData): string {
  return evaluation.window
    ? `${evaluation.window.first_bar} to ${evaluation.window.last_bar}`
    : NOT_RECORDED
}

export function validCurveText(chain: Pick<CarryChain, 'n_valid_dates' | 'n_dates'>): string {
  return `valid curve on ${chain.n_valid_dates} of ${chain.n_dates} dates`
}
