import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AssetMetricsPanel } from '@/features/market/AssetMetricsPanel'
import { universeFixture } from '../../mocks/fixtures/universe'

describe('AssetMetricsPanel', () => {
  // Input: WTI with a return of 43.86% over 252 bars in the summary. Before, the panel divided the
  // last close by the 252nd from the end of a thinned series and read 78.67%.
  it('shows the return over a year that the server computed', () => {
    render(<AssetMetricsPanel asset="wti" summary={universeFixture.summaries.wti} />)
    expect(screen.getByText('1Y%')).toBeInTheDocument()
    expect(screen.getByText('+43.86%')).toBeInTheDocument()
  })

  it('shows the return over a month with less than a year of prices', () => {
    const summary = { ...universeFixture.summaries.wti, return_1y: null }
    render(<AssetMetricsPanel asset="wti" summary={summary} />)
    expect(screen.queryByText('1Y%')).not.toBeInTheDocument()
    expect(screen.getByText('1M%')).toBeInTheDocument()
  })
})
