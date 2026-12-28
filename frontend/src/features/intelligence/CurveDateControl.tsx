import { z } from 'zod'
import { DateScrubber } from '@/components/inputs/DateScrubber'
import { useCurveValidDates } from '@/api/hooks/useCurveValidDates'
import { validCurveText } from '@/lib/evidence'
import { useUrlState } from '@/lib/useUrlState'

// Minimal schema — reads only the fields this component needs from the URL.
// setUrlState merges URL params; other fields (n_contracts, lookback) are untouched.
const schema = z.object({
  asset: z.string().optional(),
  observation_date: z.string().optional(),
})

const defaults = {
  asset: undefined as string | undefined,
  observation_date: undefined as string | undefined,
}

/** Choice of the observation date, limited to the days with a valid futures curve. */
export function CurveDateControl() {
  // All hooks called unconditionally — early return is below
  const [{ asset, observation_date }, setUrlState] = useUrlState(schema, defaults)
  const { data: valid } = useCurveValidDates(asset ?? null)

  if (!asset) return null

  const dates = valid?.dates ?? []
  const unknownDate = !!observation_date && !!valid && !dates.includes(observation_date)

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center gap-3">
        <span className="font-mono text-xs text-text-secondary">Observation date:</span>
        <DateScrubber
          value={observation_date ?? null}
          onChange={(date) => setUrlState({ observation_date: date })}
          dates={dates}
          disabled={!valid}
        />
      </div>
      {valid && (
        <span className="font-mono text-xs text-text-secondary">
          {validCurveText({ n_valid_dates: valid.n_valid, n_dates: valid.n_dates })}
        </span>
      )}
      {unknownDate && (
        <span className="font-mono text-xs text-warn">
          {observation_date} has no valid curve. Choose another date.
        </span>
      )}
    </div>
  )
}
