import { render, screen } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import { TermStructureHistoryChart } from '@/components/charts/TermStructureHistoryChart'
import { mockChartInstance } from '../../setup'
import { goldCurveHistoryFixture } from '../../mocks/fixtures/curve'
import type { components } from '@/api/schema'

type Snapshot = components['schemas']['TermStructureSnapshotSummary']

function snapshot(observation_date: string, slope: number | null): Snapshot {
  return {
    observation_date,
    valid: slope !== null,
    reason: slope === null ? 'front_stale' : null,
    regime: slope === null ? null : 'contango',
    annualized_slope_pct: slope,
    roll_yield_annualized: slope === null ? null : -slope,
    basis: null,
    front_price: null,
    n_contracts: slope === null ? 0 : 4,
  }
}

const day = (date: string) => new Date(date).getTime()

describe('TermStructureHistoryChart', () => {
  beforeEach(() => {
    mockChartInstance.setOption.mockClear()
  })

  it('uses axis tooltip trigger for dual-series hover', () => {
    render(
      <TermStructureHistoryChart snapshots={goldCurveHistoryFixture.snapshots} height={320} />
    )
    const calls = mockChartInstance.setOption.mock.calls
    expect(calls.length).toBeGreaterThan(0)
    const option = calls[calls.length - 1][0] as { tooltip?: { trigger?: string } }
    expect(option.tooltip?.trigger).toBe('axis')
  })

  it('renders ChartFrame wrapper without errors with 10-snapshot history fixture', () => {
    const { container } = render(
      <TermStructureHistoryChart snapshots={goldCurveHistoryFixture.snapshots} height={320} />
    )
    expect(container.firstChild).toBeTruthy()
  })

  it('shows loading state when loading=true without crashing', () => {
    const { container } = render(
      <TermStructureHistoryChart snapshots={[]} loading={true} height={320} />
    )
    expect(container.firstChild).toBeTruthy()
    expect(screen.queryByText(/no history data/i)).toBeNull()
  })

  it('does not throw when snapshots array is empty', () => {
    expect(() => render(<TermStructureHistoryChart snapshots={[]} height={320} />)).not.toThrow()
  })

  it('renders regime bands without throwing with mixed-regime history', () => {
    expect(() =>
      render(
        <TermStructureHistoryChart
          snapshots={goldCurveHistoryFixture.snapshots}
          height={300}
          showRegimeBands={true}
        />
      )
    ).not.toThrow()
  })

  // Input: January, February, no valid curve in March, April alone, no valid curve in May
  it('draws no line and no regime band across a gap', () => {
    render(
      <TermStructureHistoryChart
        snapshots={[
          snapshot('2026-01-02', 0.04),
          snapshot('2026-02-02', 0.05),
          snapshot('2026-03-02', null),
          snapshot('2026-04-01', 0.03),
          snapshot('2026-05-01', null),
        ]}
      />
    )
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      series: {
        name?: string
        connectNulls?: boolean
        data: unknown[]
        markArea?: { data: { xAxis: number }[][] }
      }[]
    }
    const slope = option.series.find((s) => s.name === 'Slope %/yr')!
    expect(slope.connectNulls).toBe(false)
    expect(slope.data).toEqual([
      [day('2026-01-02'), 0.04],
      [day('2026-02-02'), 0.05],
      [day('2026-03-02'), null],
      { value: [day('2026-04-01'), 0.03], symbol: 'circle' },
      [day('2026-05-01'), null],
    ])
    const contango = option.series.find((s) => s.markArea && s.markArea.data.length > 0)!
    expect(contango.markArea!.data).toEqual([
      [{ xAxis: day('2026-01-02') }, { xAxis: day('2026-02-02') }],
      [{ xAxis: day('2026-04-01') }, { xAxis: day('2026-04-01') }],
    ])
  })

  // Input: only dates without a valid curve
  it('says that no date has a valid curve', () => {
    render(<TermStructureHistoryChart snapshots={[snapshot('2026-03-02', null)]} />)
    expect(
      screen.getByText('No date in this period has a valid futures curve.')
    ).toBeInTheDocument()
  })
})
