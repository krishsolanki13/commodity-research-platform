import type { components } from '@/api/schema'

type ReturnDistributionResponse = components['schemas']['ReturnDistributionResponse']

export const returnDistributionFixture: ReturnDistributionResponse = {
  asset: 'gold',
  from_date: '2010-01-04',
  to_date: '2026-07-06',
  n: 4255,
  edges: [-3.06, -0.05, -0.02, 0.01, 0.04, 1.27],
  counts: [20, 900, 2000, 1300, 35],
  mean: 0.00031,
  median: 0.00052,
}
