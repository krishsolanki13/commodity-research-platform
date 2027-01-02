import { describe, it, expect, beforeEach } from 'vitest'
import { render } from '@testing-library/react'
import { ReturnHistogram } from '@/components/charts/ReturnHistogram'
import { returnDistributionFixture } from '../../mocks/fixtures/returns'
import { mockChartInstance } from '../../setup'

describe('ReturnHistogram', () => {
  beforeEach(() => mockChartInstance.setOption.mockClear())

  // Input: the distribution of the server for 4,255 returns, one of them the -306% of WTI in
  // April 2020. Before, the browser took log returns of thinned prices, which has no value there.
  it('draws the counts the server sent', () => {
    render(<ReturnHistogram distribution={returnDistributionFixture} height={250} />)
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      series: { data: unknown[] }[]
    }
    const counts = option.series[0].data.map((bar) =>
      Number(typeof bar === 'number' ? bar : (bar as { value: number }).value)
    )
    expect(counts).toEqual(returnDistributionFixture.counts)
  })

  it('draws nothing without a return', () => {
    const none = { ...returnDistributionFixture, n: 0, edges: [], counts: [] }
    render(<ReturnHistogram distribution={none} />)
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as { series: unknown[] }
    expect(option.series).toEqual([])
  })
})
