import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { RollingMetricChart } from '@/components/charts/RollingMetricChart'
import { mockChartInstance } from '../../setup'
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

const DAY = 86_400_000
const N = 100
const mockDrawdown: ColumnarSeries = {
  index: Array.from({ length: N }, (_, i) => i * DAY),
  columns: { value: Array.from({ length: N }, (_, i) => -i / 1000) },
}
// Thinned differently from the drawdown: only every third day
const mockSharpe: ColumnarSeries = {
  index: Array.from({ length: 34 }, (_, i) => i * 3 * DAY),
  columns: { value: Array.from({ length: 34 }, (_, i) => i / 10) },
}

describe('RollingMetricChart', () => {
  beforeEach(() => {
    mockChartInstance.setOption.mockClear()
  })

  it('renders with a title when valid data is provided', () => {
    render(<RollingMetricChart sharpe={mockSharpe} drawdown={mockDrawdown} title="Test Rolling" />)
    expect(screen.getByText('Test Rolling')).toBeInTheDocument()
  })

  it('renders without throwing when loading is true', () => {
    expect(() =>
      render(<RollingMetricChart sharpe={mockSharpe} drawdown={mockDrawdown} loading={true} />)
    ).not.toThrow()
  })

  it('does not throw when both series are empty', () => {
    const empty: ColumnarSeries = { index: [], columns: { value: [] } }
    expect(() => render(<RollingMetricChart sharpe={empty} drawdown={empty} />)).not.toThrow()
  })

  it('tooltip formatter includes marker HTML from CallbackDataParams', () => {
    render(<RollingMetricChart sharpe={mockSharpe} drawdown={mockDrawdown} title="Test Rolling" />)
    const calls = mockChartInstance.setOption.mock.calls
    expect(calls.length).toBeGreaterThan(0)
    const option = calls[calls.length - 1][0] as {
      tooltip?: { formatter?: (params: unknown) => string }
    }
    const formatter = option.tooltip?.formatter
    expect(formatter).toBeTypeOf('function')
    const marker = '<span>●</span>'
    const output = formatter!([
      {
        seriesName: 'Sharpe (63 days)',
        axisValue: 1609459200000,
        value: 0.5,
        marker,
      },
    ])
    expect(output).toContain(marker)
  })
  // Input: a drawdown on 100 days and a Sharpe ratio on every third of them. Before, the browser
  // computed both from thinned P&L and placed them by position.
  it('draws both series of the server on their own dates', () => {
    render(<RollingMetricChart sharpe={mockSharpe} drawdown={mockDrawdown} />)
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      xAxis: { data: number[] }
      series: { name: string; data: (number | null)[] }[]
    }
    const [sharpe, drawdown] = option.series
    expect(option.xAxis.data).toEqual(mockDrawdown.index)
    expect([sharpe.name, drawdown.name]).toEqual(['Sharpe (63 days)', 'Drawdown'])
    expect(sharpe.data.slice(0, 7)).toEqual([0, null, null, 0.1, null, null, 0.2])
    expect(drawdown.data).toEqual(mockDrawdown.columns.value)
  })
})
