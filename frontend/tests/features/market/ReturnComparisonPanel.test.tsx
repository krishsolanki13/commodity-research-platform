import { describe, it, expect, beforeEach } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ReturnComparisonPanel } from '@/features/market/ReturnComparisonPanel'
import { mockChartInstance } from '../../setup'

interface Option {
  xAxis: { type: string }
  series: { name: string; data: [number, number | null][] }[]
}

describe('ReturnComparisonPanel', () => {
  beforeEach(() => mockChartInstance.setOption.mockClear())

  // Input: gold without 3 July and WTI without 2 July. Before, every market was drawn on the dates
  // of the first one, so the -30% of WTI on 3 July stood at 2 July.
  it('draws each market on its own dates', async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ReturnComparisonPanel range="1M" />
      </QueryClientProvider>
    )
    await waitFor(() => expect(mockChartInstance.setOption).toHaveBeenCalled())
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as Option
    const byDay = Object.fromEntries(
      option.series.map((s) => [
        s.name,
        s.data.map(([date, value]) => [new Date(date).toISOString().slice(0, 10), value]),
      ])
    )
    expect(option.xAxis.type).toBe('time')
    expect(byDay).toEqual({
      Gold: [
        ['2026-07-01', 0],
        ['2026-07-02', 0.01],
        ['2026-07-06', 0.02],
      ],
      WTI: [
        ['2026-07-01', 0],
        ['2026-07-03', -0.3],
        ['2026-07-06', -0.4],
      ],
    })
  })
})
