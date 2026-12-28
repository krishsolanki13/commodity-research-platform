import { useQuery } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'

type AltDataCoverageResponse = components['schemas']['AltDataCoverageResponse']

/** What the stored positioning (cot) or inventory (eia) reports cover, for every asset. */
export function useAltDataCoverage(source: 'cot' | 'eia') {
  return useQuery({
    queryKey: qk.altDataCoverage(source),
    queryFn: () => client.get<AltDataCoverageResponse>(`/api/system/data/${source}/coverage`),
    staleTime: 10 * 60 * 1000,
  })
}
