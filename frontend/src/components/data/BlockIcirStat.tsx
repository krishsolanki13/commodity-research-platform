import { MetricStat } from '@/components/data/MetricStat'
import { BLOCK_ICIR_HINT, BLOCK_ICIR_LABEL, hasBlockIcir, NOT_RECORDED } from '@/lib/evidence'
import type { components } from '@/api/schema'

type SignalEvaluationData = components['schemas']['SignalEvaluationData']

interface BlockIcirStatProps {
  evaluation: SignalEvaluationData | null
  className?: string
}

/** The ICIR with its one label and hint. It carries no colour: it is not a measure of skill. */
export function BlockIcirStat({ evaluation, className }: BlockIcirStatProps) {
  const recorded = evaluation === null || hasBlockIcir(evaluation)
  return (
    <MetricStat
      label={BLOCK_ICIR_LABEL}
      hint={BLOCK_ICIR_HINT}
      value={recorded ? evaluation?.icir : null}
      emptyText={recorded ? undefined : NOT_RECORDED}
      format="ic"
      tone="neutral"
      className={className}
    />
  )
}
