import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import React from 'react'
import { queryClient as qc } from '@/app/queryClient'
import { CurveComparisonChart } from '@/components/charts/CurveComparisonChart'
import { goldCurveSnapshotFixture } from '../../mocks/fixtures/curve'
import { mockChartInstance } from '../../setup'
import type { AssetSnapshotWithLabel } from '@/api/hooks/useCurveSnapshots'

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

const goldSnapshot: AssetSnapshotWithLabel = {
  asset: 'gold',
  label: 'Gold',
  snapshot: { ...goldCurveSnapshotFixture },
}

const wtiSnapshot: AssetSnapshotWithLabel = {
  asset: 'wti',
  label: 'WTI Crude',
  snapshot: {
    ...goldCurveSnapshotFixture,
    asset: 'wti',
    front_price: 78.2,
    points: [
      { ticker: 'CLQ26', close: 78.2, vs_front: 0, days_to_delivery: 30, data_date: '2026-07-17' },
      {
        ticker: 'CLU26',
        close: 79.1,
        vs_front: 0.0115,
        days_to_delivery: 61,
        data_date: '2026-07-17',
      },
    ],
  },
}

describe('CurveComparisonChart', () => {
  it('renders ChartFrame without errors with 2-asset fixture', () => {
    expect(() =>
      render(<CurveComparisonChart snapshots={[goldSnapshot, wtiSnapshot]} height={320} />, {
        wrapper: Wrapper,
      })
    ).not.toThrow()
  })

  it('loading=true → ChartFrame loading state', () => {
    render(<CurveComparisonChart snapshots={[]} height={320} loading={true} />, {
      wrapper: Wrapper,
    })
    expect(document.querySelector('.animate-shimmer')).toBeTruthy()
  })

  it('empty snapshots → ChartFrame empty state', () => {
    render(
      <CurveComparisonChart
        snapshots={[]}
        height={320}
        empty={{ message: 'Select assets to compare.' }}
      />,
      { wrapper: Wrapper }
    )
    expect(screen.getByText('Select assets to compare.')).toBeInTheDocument()
  })

  // Input: a front contract in its delivery month, 23 days after the first; before, the axis
  // began at 0 and left it out
  it('keeps a front contract with negative days on the axis', () => {
    mockChartInstance.setOption.mockClear()
    const [front, ...others] = goldCurveSnapshotFixture.points
    const snapshot = {
      ...goldCurveSnapshotFixture,
      points: [{ ...front, days_to_delivery: -23 }, ...others],
    }
    render(<CurveComparisonChart snapshots={[{ ...goldSnapshot, snapshot }]} />, {
      wrapper: Wrapper,
    })
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      xAxis: { min?: number }
      series: { data: number[][] }[]
    }
    expect(option.xAxis.min).toBeUndefined()
    expect(option.series[0].data[0]).toEqual([-23, 0])
  })

  // Input: vs_front of 0.0115 for the second WTI contract. The chart draws what the server sent and
  // writes the fraction as percent.
  it('draws the distance to the front that the server sent', () => {
    mockChartInstance.setOption.mockClear()
    render(<CurveComparisonChart snapshots={[wtiSnapshot]} />, { wrapper: Wrapper })
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      yAxis: { axisLabel: { formatter: (value: number) => string } }
      series: { data: number[][] }[]
    }
    expect(option.series[0].data).toEqual([
      [30, 0],
      [61, 0.0115],
    ])
    expect(option.yAxis.axisLabel.formatter(0.0115)).toBe('+1.15%')
  })
})
