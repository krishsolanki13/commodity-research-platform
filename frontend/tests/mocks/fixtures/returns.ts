import type { components } from '@/api/schema'

type CumulativeReturnsResponse = components['schemas']['CumulativeReturnsResponse']
type ReturnDistributionResponse = components['schemas']['ReturnDistributionResponse']

const day = (date: string) => Date.parse(`${date}T00:00:00Z`)

/** Gold was closed on 3 July, WTI on 2 July. */
export const cumulativeReturnsFixture: CumulativeReturnsResponse = {
  from_date: '2026-07-01',
  to_date: '2026-07-06',
  series: {
    gold: {
      index: [day('2026-07-01'), day('2026-07-02'), day('2026-07-06')],
      columns: { value: [0, 0.01, 0.02] },
    },
    wti: {
      index: [day('2026-07-01'), day('2026-07-03'), day('2026-07-06')],
      columns: { value: [0, -0.3, -0.4] },
    },
  },
}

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
