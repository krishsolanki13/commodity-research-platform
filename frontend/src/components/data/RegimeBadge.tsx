import { cn } from '@/lib/cn'
import { NOT_ENOUGH_CURVE_DATA, regimeText } from '@/lib/regime'

// NOTE: Token names 'warn-500' and 'warn-900a' are per the transfer package final
// decision. If tokens.css uses 'amber-500'/'amber-900a' instead, update the
// styleMap below and the corresponding test expectation in RegimeBadge.test.tsx.

export interface RegimeBadgeProps {
  /** A regime as the server names it; null when there is no curve to name. */
  regime: string | null | undefined
  size?: 'sm' | 'md'
  className?: string
}

const SIZE: Record<string, string> = {
  sm: 'inline-flex px-3 py-0.5 text-xs',
  md: 'inline-flex px-3 py-0.5 text-sm',
}

/** Guaranteed padding - Tailwind px-* was applied in F17 but still read as tight in QA. */
const PAD = { paddingLeft: 10, paddingRight: 10, paddingTop: 2, paddingBottom: 2 } as const

// All class strings listed statically so Tailwind includes them in the build
const STYLE: Record<string, string> = {
  contango: 'bg-accent-fill text-warn border-warn/30',
  backwardation: 'bg-gain-fill text-gain border-gain/30',
}
const PLAIN_STYLE = 'bg-bg-raised text-text-secondary border-border-strong'

export function RegimeBadge({ regime, size = 'md', className }: RegimeBadgeProps) {
  const base = cn('items-center rounded border font-mono font-medium tracking-wide', SIZE[size])

  if (regime == null) {
    return (
      <span
        role="status"
        aria-label="regime unknown"
        style={PAD}
        className={cn(base, 'border-border-strong bg-bg-raised text-text-disabled', className)}
      >
        —
      </span>
    )
  }

  const text = regimeText(regime)
  const isRegime = text !== NOT_ENOUGH_CURVE_DATA

  return (
    <span
      role="status"
      aria-label={isRegime ? `${regime} regime` : text}
      style={PAD}
      className={cn(base, STYLE[regime] ?? PLAIN_STYLE, className)}
    >
      {isRegime ? text.toUpperCase() : text}
    </span>
  )
}
