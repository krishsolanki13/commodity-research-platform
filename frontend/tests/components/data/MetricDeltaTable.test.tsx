import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MetricDeltaTable } from '@/components/data/MetricDeltaTable'
import { compareFixture } from '../../mocks/fixtures/compare'

describe('MetricDeltaTable', () => {
  it('renders 8 metric rows by default', () => {
    render(<MetricDeltaTable runs={compareFixture.runs} />)
    const expectedLabels = [
      'Sharpe',
      'Sortino',
      'Calmar',
      'Total Return',
      'CAGR',
      'Max Drawdown',
      'Win Rate',
      'Profit Factor',
    ]
    for (const label of expectedLabels) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
  })

  // Input: a second run with a Sharpe ratio 0.111 above the first and a null difference in the
  // profit factor. Before, the browser subtracted and took a missing value for 0.
  it('shows the differences the server sent, and none for the first run', () => {
    const [first, second] = compareFixture.runs
    const withoutFactor = {
      ...second,
      metrics: { ...second.metrics, profit_factor: null },
      metrics_vs_first: { ...second.metrics_vs_first, profit_factor: null },
    }
    render(<MetricDeltaTable runs={[first, withoutFactor]} />)
    expect(screen.getAllByText(/^\+0\.11$/).length).toBeGreaterThan(0)
    expect(screen.queryByText('+0.00')).not.toBeInTheDocument()
    expect(screen.queryByText('+0.27')).not.toBeInTheDocument()
  })

  it('column headers use ASSET · strategy labels', () => {
    render(<MetricDeltaTable runs={compareFixture.runs} />)
    expect(screen.getByText('GOLD · ema_crossover')).toBeInTheDocument()
    expect(screen.getByText('SILVER · ema_crossover')).toBeInTheDocument()
  })
})
