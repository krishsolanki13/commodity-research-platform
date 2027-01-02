import { useQuery } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'

type ReturnDistributionResponse = components['schemas']['ReturnDistributionResponse']

/** Histogram, mean and median of the daily returns, from every bar of the period. */
export function useReturnDistribution(asset: string, fromDate: string, toDate: string) {
  return useQuery({
    queryKey: qk.returnDistribution(asset, fromDate, toDate),
    queryFn: () => {
      const qs = new URLSearchParams({ from_date: fromDate, to_date: toDate })
      return client.get<ReturnDistributionResponse>(
        `/api/assets/${asset}/return-distribution?${qs}`
      )
    },
    staleTime: 5 * 60 * 1000,
    enabled: !!asset,
  })
}
