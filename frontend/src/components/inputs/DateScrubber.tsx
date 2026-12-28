import { cn } from '@/lib/cn'

interface DateScrubberProps {
  /** Chosen date, or null for the latest one. */
  value: string | null
  onChange: (date: string | null) => void
  /** The only dates that can be chosen, sorted, as YYYY-MM-DD. */
  dates: string[]
  disabled?: boolean
  className?: string
}

const SELECT_CLASSES = cn(
  'rounded-sm border border-border-strong bg-bg-app px-2 py-1 font-mono text-xs',
  'text-text-primary disabled:cursor-not-allowed disabled:opacity-50',
  'focus:outline-none focus:ring-1 focus:ring-focus-ring'
)

const monthOf = (date: string) => date.slice(0, 7)

/**
 * DateScrubber: a month and a day in it, both taken from a list of dates.
 *
 * A native date field cannot leave out single days, so a day without data could be picked. Two
 * short lists also stay quick with thousands of dates.
 */
export function DateScrubber({
  value,
  onChange,
  dates,
  disabled = false,
  className,
}: DateScrubberProps) {
  const latest = dates.at(-1)
  const months = [...new Set(dates.map(monthOf))].reverse()
  const shown = value ?? latest ?? ''
  // A date from a link can lie in a month without any choice; then the latest month is open
  const month = months.includes(monthOf(shown)) ? monthOf(shown) : (months[0] ?? '')
  const days = dates.filter((date) => monthOf(date) === month)
  const isChoice = days.includes(shown)
  const nothingToChoose = disabled || dates.length === 0

  return (
    <div className={cn('flex items-center gap-2', className)}>
      <button
        type="button"
        onClick={() => onChange(null)}
        aria-label="Use latest available date"
        aria-pressed={value === null}
        disabled={disabled}
        className={cn(
          'rounded-sm px-2 py-1 font-mono text-xs transition-colors duration-fast',
          'disabled:cursor-not-allowed disabled:opacity-50',
          value === null
            ? 'bg-accent font-medium text-bg-app'
            : 'border border-border-strong bg-bg-app text-text-secondary hover:bg-bg-hover'
        )}
      >
        Latest
      </button>

      <select
        aria-label="Observation month"
        value={month}
        disabled={nothingToChoose}
        onChange={(e) =>
          onChange(dates.filter((date) => monthOf(date) === e.target.value).at(-1) ?? null)
        }
        className={SELECT_CLASSES}
      >
        {months.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>

      <select
        aria-label="Observation date"
        value={isChoice ? shown : ''}
        disabled={nothingToChoose}
        onChange={(e) => onChange(e.target.value)}
        className={SELECT_CLASSES}
      >
        {!isChoice && (
          <option value="" disabled>
            choose a date
          </option>
        )}
        {days.map((day) => (
          <option key={day} value={day}>
            {day}
          </option>
        ))}
      </select>
    </div>
  )
}
