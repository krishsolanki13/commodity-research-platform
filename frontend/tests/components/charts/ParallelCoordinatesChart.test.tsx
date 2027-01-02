import { describe, it, expect, beforeEach } from 'vitest'
import { render } from '@testing-library/react'
import { ParallelCoordinatesChart } from '@/components/charts/ParallelCoordinatesChart'
import { mockChartInstance } from '../../setup'
import type { components } from '@/api/schema'

type SweepRun = components['schemas']['SweepRunSummaryResponse']

const run = (id: string, fast: number, status: string, sharpe: number | null): SweepRun => ({
  sweep_id: 'sweep-1',
  run_id: id,
  status,
  sharpe,
  n_trades: 0,
  parameters: { fast_period: fast, slow_period: 50 },
})

describe('ParallelCoordinatesChart', () => {
  beforeEach(() => mockChartInstance.setOption.mockClear())

  // Input: Sharpe ratios of -0.4 and -0.2, and a failed run. Before, the failed run was drawn with
  // a Sharpe ratio of 0, the best of the chart.
  it('leaves a failed run out', () => {
    render(
      <ParallelCoordinatesChart
        runs={[
          run('a', 10, 'complete', -0.4),
          run('b', 60, 'failed', null),
          run('c', 20, 'complete', -0.2),
        ]}
        paramKeys={['fast_period', 'slow_period']}
      />
    )
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      visualMap: { min: number; max: number }
      series: { data: number[][] }[]
    }
    expect(option.series[0].data).toEqual([
      [10, 50, -0.4],
      [20, 50, -0.2],
    ])
    expect([option.visualMap.min, option.visualMap.max]).toEqual([-0.4, -0.2])
  })
})
