import { useQuery } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'

type CompareResponse = components['schemas']['CompareResponse']

/** The order of the ids counts: the differences are to the first run. */
export function useRunCompare(ids: string[]) {
  return useQuery({
    queryKey: qk.runCompare(ids),
    queryFn: () => client.post<CompareResponse>('/api/runs/compare', { ids }),
    staleTime: Infinity,
    gcTime: 60 * 60 * 1000,
    enabled: ids.length >= 2,
    retry: 1,
  })
}
