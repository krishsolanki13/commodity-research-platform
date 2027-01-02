import { describe, it, expect, beforeEach } from 'vitest'
import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClient } from '@/app/queryClient'
import { PriceChart } from '@/components/charts/PriceChart'
import { mockChartInstance } from '../../setup'
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

// 5-bar Gold fixture
const goldOhlcv: ColumnarSeries = {
  index: [1609459200000, 1609545600000, 1609632000000, 1609718400000, 1609804800000],
  columns: {
    open: [1898.0, 1902.5, 1910.0, 1905.0, 1915.0],
    high: [1908.0, 1915.0, 1918.0, 1912.0, 1925.0],
    low: [1892.0, 1898.0, 1903.0, 1900.0, 1908.0],
    close: [1902.5, 1910.0, 1905.0, 1910.0, 1920.0],
    volume: [12000, 14500, 11000, 13200, 15800],
  },
}

// Fixture with a null bar to verify gap handling (no throw, no interpolation)
const ohlcvWithNull: ColumnarSeries = {
  index: [1609459200000, 1609545600000, 1609632000000],
  columns: {
    open: [1898.0, null, 1910.0],
    high: [1908.0, null, 1918.0],
    low: [1892.0, null, 1903.0],
    close: [1902.5, null, 1905.0],
    volume: [12000, null, 11000],
  },
}

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

describe('PriceChart', () => {
  beforeEach(() => {
    mockChartInstance.setOption.mockClear()
  })

  it('renders without errors with Gold OHLCV fixture', () => {
    render(<PriceChart ohlcv={goldOhlcv} height={300} />, { wrapper: Wrapper })
    expect(document.body).not.toBeEmptyDOMElement()
  })

  it('does not throw when ohlcv contains null values', () => {
    expect(() =>
      render(<PriceChart ohlcv={ohlcvWithNull} height={300} />, { wrapper: Wrapper })
    ).not.toThrow()
  })

  it('passes loading state through to ChartFrame', () => {
    render(<PriceChart ohlcv={goldOhlcv} height={300} loading={true} />, { wrapper: Wrapper })
    expect(document.querySelector('.animate-shimmer')).toBeTruthy()
  })

  it('renders with overlay series without errors', () => {
    const overlay = {
      spec: {
        indicator_name: 'ema',
        params: { period: 50 },
        column_name: 'ema_50',
        asset: 'gold',
        computed_at: '2026-01-01T00:00:00Z',
      },
      series: {
        index: goldOhlcv.index,
        columns: { ema_50: [1900.0, 1905.0, 1908.0, 1910.0, 1915.0] },
      },
    }
    expect(() =>
      render(<PriceChart ohlcv={goldOhlcv} overlays={[overlay]} height={300} />, {
        wrapper: Wrapper,
      })
    ).not.toThrow()
  })

  // Input: 4,256 daily prices thinned to every other bar, and an EMA on all 4,256 bars. Before, the
  // first 2,128 EMA values were drawn under the 2,128 prices, so the line ended in the middle of
  // the history at today's date.
  it('draws an overlay on its own dates when the prices are thinned', () => {
    const day = 86_400_000
    const allDays = Array.from({ length: 4256 }, (_, i) => i * day)
    const drawnDays = allDays.filter((_, i) => i % 2 === 1)
    const prices = drawnDays.map((date) => date / day)
    const ohlcv = {
      index: drawnDays,
      columns: { open: prices, high: prices, low: prices, close: prices, volume: prices },
    }
    const spec = {
      indicator_name: 'ema',
      params: { period: 50 },
      column_name: 'ema_50',
      asset: 'gold',
      computed_at: '2026-01-01T00:00:00Z',
    }
    const series = { index: allDays, columns: { ema_50: allDays.map((date) => date / day) } }
    mockChartInstance.setOption.mockClear()
    render(<PriceChart ohlcv={ohlcv} overlays={[{ spec, series }]} />, { wrapper: Wrapper })

    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      series: { name?: string; data: (number | null)[] }[]
    }
    const overlay = option.series.find((s) => s.name?.toLowerCase().includes('ema'))
    // The value of the EMA is the number of its bar, and so is the price
    expect(overlay?.data).toEqual(prices)
    expect(overlay?.data.at(-1)).toBe(4255)
  })

  // Input: three days, the middle one without prices. Before, it was dropped and the last candle
  // moved to the middle day.
  it('keeps the place of a day without prices', () => {
    const value = [70, null, 72]
    const ohlcv = {
      index: [0, 86_400_000, 172_800_000],
      columns: { open: value, high: value, low: value, close: value, volume: [1, null, 1] },
    }
    mockChartInstance.setOption.mockClear()
    render(<PriceChart ohlcv={ohlcv} />, { wrapper: Wrapper })
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      series: { type: string; data: unknown[] }[]
    }
    expect(option.series.find((s) => s.type === 'candlestick')?.data).toEqual([
      [70, 70, 70, 70],
      '-',
      [72, 72, 72, 72],
    ])
  })

  it('volume series is named Volume', () => {
    render(<PriceChart ohlcv={goldOhlcv} height={300} volume={true} />, { wrapper: Wrapper })
    const calls = mockChartInstance.setOption.mock.calls
    expect(calls.length).toBeGreaterThan(0)
    const option = calls[calls.length - 1][0] as {
      series?: Array<{ name?: string }>
    }
    const volume = option.series?.find((s) => s.name === 'Volume')
    expect(volume).toBeDefined()
  })
})
