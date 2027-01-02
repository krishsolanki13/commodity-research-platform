import { cn } from '@/lib/cn'
import { percent } from '@/lib/fmt'
import { RegimeBadge } from '@/components/data/RegimeBadge'
import { useCurveSnapshot } from '@/api/hooks/useCurveSnapshot'
import { hasValidChain } from '@/lib/curve'

interface RegimeContextChipProps {
  asset: string
  compact?: boolean
}

export function RegimeContextChip({ asset, compact = false }: RegimeContextChipProps) {
  const { data, isLoading } = useCurveSnapshot(asset, 2, undefined)

  // Fail silently — chip is supplementary context only.
  // Must return null for: loading, error, no data. No spinners, no error messages.
  if (isLoading || !data || !hasValidChain(data) || data.regime === null) return null

  return (
    <div
      role="status"
      aria-label={`${asset} term structure regime: ${data.regime}`}
      className="flex items-center gap-2 text-xs"
    >
      {!compact && <span className="font-mono text-text-secondary">Term structure:</span>}
      <RegimeBadge regime={data.regime} size="sm" />
      {!compact &&
        data.annualized_slope_pct != null &&
        !Number.isNaN(data.annualized_slope_pct) && (
          <span
            className={cn('font-mono', data.regime === 'backwardation' ? 'text-gain' : 'text-warn')}
          >
            {percent(data.annualized_slope_pct)}/yr
          </span>
        )}
      {/* The latest valid curve, which can be older than the prices beside it. Two contracts, so
          the slope differs from the one of a longer curve on the other screens */}
      {!compact && (
        <span className="font-mono text-text-secondary">first two contracts, on {data.date}</span>
      )}
    </div>
  )
}
