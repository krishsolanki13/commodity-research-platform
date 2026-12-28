/**
 * The signal evaluation that travels from the workbench to a backtest launch.
 *
 * It describes one signal: an asset, a strategy and a set of parameters. A change of any of
 * the three makes it an evaluation of something else.
 */
import { safeJsonParse } from '@/lib/json'
import type { components } from '@/api/schema'

type SignalEvaluationData = components['schemas']['SignalEvaluationData']
type EvaluationWindow = components['schemas']['EvaluationWindow']

/** An evaluation that names the period it was computed on. */
export type WindowedEvaluation = SignalEvaluationData & {
  window: NonNullable<SignalEvaluationData['window']>
}

/** An evaluation without a window cannot be repeated by the server, so it counts as none. */
export function withWindow(
  evaluation: SignalEvaluationData | null | undefined
): WindowedEvaluation | null {
  return evaluation?.window ? (evaluation as WindowedEvaluation) : null
}

/**
 * Read the evaluation parameter of a link: the evaluation itself, or the whole answer of the
 * evaluate request around it. Null for unreadable text and for an evaluation without a window.
 */
export function evaluationFromLink(raw: string | null): WindowedEvaluation | null {
  const parsed = safeJsonParse<SignalEvaluationData | { evaluation?: SignalEvaluationData } | null>(
    raw ?? undefined,
    null
  )
  if (!parsed || typeof parsed !== 'object') return null
  return withWindow('evaluation' in parsed ? parsed.evaluation : (parsed as SignalEvaluationData))
}

/** The period the server evaluates the signal on, for a launch request. */
export function launchWindow(evaluation: WindowedEvaluation | null): EvaluationWindow | null {
  if (!evaluation) return null
  return { from_date: evaluation.window.from_date, to_date: evaluation.window.to_date }
}
