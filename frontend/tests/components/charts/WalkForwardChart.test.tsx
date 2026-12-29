import { beforeEach, describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { WalkForwardChart } from '@/components/charts/WalkForwardChart'
import { mockChartInstance } from '../../setup'

interface ChartOption {
  series: Array<{ name: string; data: Array<{ value: number | null }> }>
  tooltip: { formatter: (params: unknown[]) => string }
}

function drawnOption(): ChartOption {
  render(
    <WalkForwardChart
      folds={[
        { fold: 0, is_sharpe: null, oos_sharpe: 0.4 },
        { fold: 1, is_sharpe: 0.5, oos_sharpe: null },
        { fold: 2, is_sharpe: 0, oos_sharpe: -0.2 },
      ]}
    />
  )
  return mockChartInstance.setOption.mock.calls.at(-1)![0] as ChartOption
}

describe('WalkForwardChart', () => {
  beforeEach(() => {
    mockChartInstance.setOption.mockClear()
  })

  // Input: a fold without a Sharpe in one window, beside a fold whose Sharpe is 0
  it('draws no bar for a window without a Sharpe', () => {
    const [train, test] = drawnOption().series
    expect(train.data.map((bar) => bar.value)).toEqual([null, 0.5, 0])
    expect(test.data.map((bar) => bar.value)).toEqual([0.4, null, -0.2])
  })

  it('shows a dash in the tooltip for a window without a Sharpe', () => {
    const text = drawnOption().tooltip.formatter([
      { marker: '', seriesName: 'Train Sharpe', value: null },
    ])
    expect(text).toContain('\u2014')
    expect(text).not.toContain('0.00')
  })
})
