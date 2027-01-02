import { useQuery } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'
import { rangeToDateParams, type RangePreset } from '@/lib/date-range'

type CumulativeReturnsResponse = components['schemas']['CumulativeReturnsResponse']

/** Return of every market since its first price of the range, on its own trading days. */
export function useCumulativeReturns(range: RangePreset) {
  const { from_date, to_date } = rangeToDateParams(range)
  return useQuery({
    queryKey: qk.cumulativeReturns(from_date, to_date),
    queryFn: () => {
      const qs = new URLSearchParams({ from_date, to_date, downsample: 'view' })
      return client.get<CumulativeReturnsResponse>(`/api/assets/cumulative-returns?${qs}`)
    },
    staleTime: 5 * 60 * 1000,
  })
}
