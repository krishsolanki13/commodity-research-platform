import { useQuery } from '@tanstack/react-query'
import { client } from '@/api/client'
import { qk } from '@/api/queryKeys'
import type { components } from '@/api/schema'

type RollingICResponse = components['schemas']['RollingICResponse']

/** The period of an evaluation. null is an open end. */
export interface IcPeriod {
  from_date: string | null
  to_date: string | null
}

/** Rolling IC over the same period as the evaluation beside it. No period: nothing to ask. */
export function useRollingIC(
  asset: string | null,
  strategy: string | null,
  params: Record<string, unknown> | null,
  period: IcPeriod | null,
  window: number = 63
) {
  const paramsKey = JSON.stringify(params ?? {})
  const qs = new URLSearchParams({
    asset: asset ?? '',
    strategy: strategy ?? '',
    params: paramsKey,
    window: String(window),
  })
  if (period?.from_date) qs.set('from_date', period.from_date)
  if (period?.to_date) qs.set('to_date', period.to_date)
  return useQuery({
    queryKey: qk.rollingIc(
      asset!,
      strategy!,
      paramsKey,
      window,
      period?.from_date ?? null,
      period?.to_date ?? null
    ),
    queryFn: (): Promise<RollingICResponse> => client.get(`/api/signals/rolling-ic?${qs}`),
    enabled: !!asset && !!strategy && !!params && !!period,
    staleTime: Infinity,
  })
}
