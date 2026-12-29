import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClient } from '@/app/queryClient'
import { SignalOverlayChart } from '@/components/charts/SignalOverlayChart'
import { mockChartInstance } from '../../setup'
import type { components } from '@/api/schema'

type ColumnarSeries = components['schemas']['ColumnarSeries']

const ohlcvFixture: ColumnarSeries = {
  index: [1609459200000, 1609545600000, 1609632000000],
  columns: {
    open: [1800, 1810, 1805],
    high: [1820, 1825, 1815],
    low: [1795, 1800, 1798],
    close: [1810, 1805, 1812],
  },
}

const rawFixture: ColumnarSeries = {
  index: [1609459200000, 1609545600000, 1609632000000],
  columns: { raw: [0.5, null, 0.8] },
}

const positionFixture: ColumnarSeries = {
  index: [1609459200000, 1609545600000, 1609632000000],
  columns: { position: [1, 0, 1] },
}

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

function lastChartOption(): {
  series?: Array<{ name?: string; tooltip?: { show?: boolean }; markArea?: { data?: unknown[] } }>
  yAxis?: Array<{ min?: number | null; max?: number | null; gridIndex?: number }>
} {
  const calls = mockChartInstance.setOption.mock.calls
  expect(calls.length).toBeGreaterThan(0)
  return calls[calls.length - 1][0] as {
    series?: Array<{ name?: string; tooltip?: { show?: boolean }; markArea?: { data?: unknown[] } }>
    yAxis?: Array<{ min?: number | null; max?: number | null; gridIndex?: number }>
  }
}

describe('SignalOverlayChart', () => {
  beforeEach(() => {
    mockChartInstance.setOption.mockClear()
  })

  it('signal series is named Signal', () => {
    render(
      <SignalOverlayChart ohlcv={ohlcvFixture} raw={rawFixture} position={positionFixture} />,
      { wrapper: Wrapper }
    )
    const option = lastChartOption()
    const signal = option.series?.find((s) => s.name === 'Signal')
    expect(signal).toBeDefined()
  })

  it('position series is removed — markArea used instead of dedicated pane', () => {
    render(
      <SignalOverlayChart ohlcv={ohlcvFixture} raw={rawFixture} position={positionFixture} />,
      { wrapper: Wrapper }
    )
    const option = lastChartOption()
    const position = option.series?.find((s) => s.name === 'Position')
    expect(position).toBeUndefined()
  })

  it('renders ChartFrame wrapper without errors with fixture data', () => {
    render(
      <SignalOverlayChart ohlcv={ohlcvFixture} raw={rawFixture} position={positionFixture} />,
      { wrapper: Wrapper }
    )
    expect(document.body).not.toBeEmptyDOMElement()
  })

  it('passes loading state through to ChartFrame', () => {
    render(
      <SignalOverlayChart
        ohlcv={ohlcvFixture}
        raw={rawFixture}
        position={positionFixture}
        loading={true}
      />,
      { wrapper: Wrapper }
    )
    expect(document.querySelector('.animate-shimmer')).toBeTruthy()
  })

  it('does not throw when raw signal contains null values', () => {
    expect(() =>
      render(
        <SignalOverlayChart ohlcv={ohlcvFixture} raw={rawFixture} position={positionFixture} />,
        { wrapper: Wrapper }
      )
    ).not.toThrow()
  })

  it('markArea bands are on signal series only — candlestick has no markArea', () => {
    const mixedPosition: ColumnarSeries = {
      index: [1609459200000, 1609545600000, 1609632000000],
      columns: { position: [1, -1, 1] },
    }
    render(
      <SignalOverlayChart ohlcv={ohlcvFixture} raw={rawFixture} position={mixedPosition} />,
      { wrapper: Wrapper }
    )
    const option = lastChartOption()
    const candlestick = option.series?.find((s) => s.name !== 'Signal')
    const signal = option.series?.find((s) => s.name === 'Signal')
    // Price pane: candlestick must have NO markArea (no background tints)
    expect(candlestick?.markArea).toBeUndefined()
    // Signal pane: signal series must have markArea with Long/Short band data
    expect(signal?.markArea).toBeDefined()
    expect(Array.isArray(signal?.markArea?.data)).toBe(true)
    expect((signal?.markArea?.data ?? []).length).toBeGreaterThan(0)
  })

  it('chart uses two-pane layout — only two yAxis entries', () => {
    render(
      <SignalOverlayChart ohlcv={ohlcvFixture} raw={rawFixture} position={positionFixture} />,
      { wrapper: Wrapper }
    )
    const option = lastChartOption()
    expect(option.yAxis?.length).toBe(2)
  })

  it('does not call setOption when ohlcv lacks OHLC columns (raw_signal fallback)', () => {
    const signalOnlyOhlcv: ColumnarSeries = {
      index: [1609459200000, 1609545600000],
      columns: { raw: [0.5, -0.3] },
    }
    expect(() =>
      render(
        <SignalOverlayChart
          ohlcv={signalOnlyOhlcv}
          raw={rawFixture}
          position={positionFixture}
        />,
        { wrapper: Wrapper }
      )
    ).not.toThrow()
    expect(mockChartInstance.setOption).not.toHaveBeenCalled()
    expect(screen.getByText(/No chart data for this window/i)).toBeInTheDocument()
  })

  describe('dates without a signal', () => {
    const DAY = 86_400_000
    const dates = [0, 1, 2, 3, 4, 5, 6, 7].map((n) => 1745798400000 + n * DAY)
    const flat = dates.map(() => 100)
    const prices: ColumnarSeries = {
      index: dates,
      columns: { open: flat, high: flat, low: flat, close: flat },
    }
    // The server sends only the dates with a signal: the first two, the fifth and the last two
    const kept = [dates[0], dates[1], dates[4], dates[6], dates[7]]
    const raw: ColumnarSeries = { index: kept, columns: { raw: [1.5, 1.4, 1.2, 1.1, 1.3] } }
    const position: ColumnarSeries = { index: kept, columns: { position: [1, 1, 1, 1, 1] } }

    interface DrawnOption {
      xAxis: Array<{ data: number[] }>
      series: Array<{ data: unknown[]; markArea?: { data: Array<[{ xAxis: string }, object]> } }>
    }

    function draw(ohlcv: ColumnarSeries): DrawnOption {
      render(<SignalOverlayChart ohlcv={ohlcv} raw={raw} position={position} />, {
        wrapper: Wrapper,
      })
      return mockChartInstance.setOption.mock.calls.at(-1)![0] as DrawnOption
    }

    // Input: 8 dates with prices, 5 of them with a signal; before, the signal pane had 5 dates
    // and its second and third point stood side by side
    it('both panes have the same dates and the signal has a gap', () => {
      const option = draw(prices)
      expect(option.xAxis[0].data).toEqual(dates)
      expect(option.xAxis[1].data).toEqual(dates)
      expect(option.series[1].data).toEqual([
        1.5,
        1.4,
        null,
        null,
        { value: 1.2, symbol: 'circle' },
        null,
        1.1,
        1.3,
      ])
    })

    // Input: long on all five dates; before, one band covered the three dates without a signal
    it('a position band ends at a gap', () => {
      const bands = draw(prices).series[1].markArea!.data
      expect(bands.map(([start, end]) => [start.xAxis, (end as { xAxis: string }).xAxis])).toEqual([
        [String(dates[0]), String(dates[1])],
        [String(dates[4]), String(dates[4])],
        [String(dates[6]), String(dates[7])],
      ])
    })

    // Input: no open on the second date; before, every later candle moved one date to the left
    it('a date without a price keeps its place', () => {
      const open = flat.map((value, i) => (i === 1 ? null : value))
      const candles = draw({ ...prices, columns: { ...prices.columns, open } }).series[0].data
      expect(candles).toHaveLength(dates.length)
      expect(candles[1]).toBe('-')
      expect(candles[2]).toEqual([100, 100, 100, 100])
    })
  })
})
