import { MetricStat } from '@/components/data/MetricStat'
import { icUncertainty, NOT_DISTINGUISHABLE } from '@/lib/evidence'
import { cn } from '@/lib/cn'
import type { components } from '@/api/schema'

type SignalEvaluationData = components['schemas']['SignalEvaluationData']

interface IcStatProps {
  evaluation: SignalEvaluationData
  className?: string
}

const IC_HINT =
  'Correlation of the signal with the return of the next bar, with its standard error if there ' +
  'were no relation: 1 / square root of the number of bars'

/** The IC with its standard error, and the words for an IC that noise alone can give. */
export function IcStat({ evaluation, className }: IcStatProps) {
  return (
    <div className={cn('gap-0.5 flex flex-col', className)}>
      <MetricStat label="IC" value={evaluation.ic} format="ic" hint={IC_HINT} />
      <IcUncertainty evaluation={evaluation} />
    </div>
  )
}

/** The line under an IC: its standard error and, where it applies, what that means. */
export function IcUncertainty({ evaluation }: { evaluation: SignalEvaluationData | null }) {
  const uncertainty = icUncertainty(evaluation?.ic, evaluation?.ic_se)
  if (!uncertainty) return null
  return (
    <span className="font-mono text-xs text-text-secondary">
      {uncertainty.text}
      {uncertainty.nearZero && <span className="block text-warn">{NOT_DISTINGUISHABLE}</span>}
    </span>
  )
}
