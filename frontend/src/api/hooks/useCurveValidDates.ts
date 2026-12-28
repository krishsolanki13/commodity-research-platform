import { useQuery } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'

type CurveValidDatesResponse = components['schemas']['CurveValidDatesResponse']

/** Every trading day of an asset with a valid futures curve. */
export function useCurveValidDates(asset: string | null) {
  return useQuery({
    queryKey: qk.curveValidDates(asset ?? ''),
    queryFn: () => client.get<CurveValidDatesResponse>(`/api/curves/${asset}/valid-dates`),
    enabled: !!asset,
    staleTime: 10 * 60 * 1000,
  })
}
