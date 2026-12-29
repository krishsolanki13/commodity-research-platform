import { beforeEach, describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { PCTimeSeriesChart } from '@/components/charts/PCTimeSeriesChart'
import { mockChartInstance } from '../../setup'

interface ChartOption {
  yAxis: { axisLabel: { formatter?: (value: number) => string } }
  tooltip: { formatter: (params: unknown[]) => string }
}

function drawnOption(): ChartOption {
  render(
    <PCTimeSeriesChart
      factorSeries={{ PC1: [0.0121, -0.0084], PC2: [0.0012, 0.0004] }}
      indexEpochMs={[1777593600000, 1777680000000]}
      pcLabels={['PC1', 'PC2']}
    />
  )
  return mockChartInstance.setOption.mock.calls.at(-1)![0] as ChartOption
}

describe('PCTimeSeriesChart', () => {
  beforeEach(() => {
    mockChartInstance.setOption.mockClear()
  })

  // Input: factors of daily changes, near 0.01; before, the labels read 0.0, 0.0, 0.0, 0.0
  it('gives neighbouring ticks different labels', () => {
    const label = drawnOption().yAxis.axisLabel.formatter ?? String
    const ticks = [0, 0.005, 0.01, 0.015]
    expect(new Set(ticks.map((tick) => label(tick))).size).toBe(ticks.length)
  })

  it('shows a small factor value in the tooltip', () => {
    const text = drawnOption().tooltip.formatter([
      { marker: '', seriesName: 'PC2', value: 0.0012, axisValue: '2026-05-01' },
    ])
    expect(text).toContain('0.0012')
  })
})
