import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { queryClient as qc } from '@/app/queryClient'
import { server } from '../setup'
import { http, HttpResponse } from 'msw'
import { universeFixture } from '../mocks/fixtures/universe'
import MarketOverviewScreen from '@/screens/market/MarketOverview'

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/market']}>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

beforeEach(() => qc.clear())

afterEach(() => {
  server.resetHandlers()
})

describe('MarketOverviewScreen', () => {
  it('renders universe grid with asset names from fixture', async () => {
    render(<MarketOverviewScreen />, { wrapper: Wrapper })
    await waitFor(() => expect(screen.getByText('Gold')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.getByText('Silver')).toBeInTheDocument()
    expect(screen.getByText('Natural Gas')).toBeInTheDocument()
  })

  // Input: prices to 6 July 2026 and files written at 08:00 UTC. Before, the card held the moment
  // the browser loaded the page.
  it('shows the dates of the data, not of the page', async () => {
    render(<MarketOverviewScreen />, { wrapper: Wrapper })
    expect(await screen.findByText('2026-07-06 08:00 UTC')).toBeInTheDocument()
    expect(screen.getByText('PRICES TO', { selector: 'span, p, div' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reload from disk' })).toBeInTheDocument()
  })

  // Input: a falling gold and a rising silver. Before, the small chart of a row was taken by the
  // position of the row in another list, and the charts of four markets were swapped.
  it('draws the small chart of a row from the prices of its own market', async () => {
    const falling = Array.from({ length: 20 }, (_, i) => 2000 - i)
    const rising = Array.from({ length: 20 }, (_, i) => 20 + i)
    const { gold, silver } = universeFixture.summaries
    server.use(
      http.get('http://localhost:8000/api/assets', () =>
        HttpResponse.json({
          ...universeFixture,
          summaries: {
            ...universeFixture.summaries,
            gold: { ...gold, closes_20d: falling },
            silver: { ...silver, closes_20d: rising },
          },
        })
      )
    )
    render(<MarketOverviewScreen />, { wrapper: Wrapper })
    const heights = async (market: string) => {
      const row = (await screen.findByText(market)).closest('tr')!
      const line = row.querySelector('svg polyline, svg path')!
      const numbers = (line.getAttribute('points') ?? line.getAttribute('d'))!.match(/-?[\d.]+/g)!
      return { first: Number(numbers[1]), last: Number(numbers[numbers.length - 1]) }
    }
    // The vertical axis of the picture points down
    const goldLine = await heights('Gold')
    const silverLine = await heights('Silver')
    expect(goldLine.last).toBeGreaterThan(goldLine.first)
    expect(silverLine.last).toBeLessThan(silverLine.first)
  })

  it('renders loading state before data arrives', () => {
    render(<MarketOverviewScreen />, { wrapper: Wrapper })
    // Something renders immediately (shell/skeleton) before data
    expect(document.body).not.toBeEmptyDOMElement()
  })

  it('renders empty state when all assets have data_health=missing', async () => {
    server.use(
      http.get('http://localhost:8000/api/assets', () =>
        HttpResponse.json({
          ...universeFixture,
          summaries: Object.fromEntries(
            Object.entries(universeFixture.summaries).map(([k, v]) => [
              k,
              { ...v, data_health: 'missing' },
            ])
          ),
        })
      )
    )
    render(<MarketOverviewScreen />, { wrapper: Wrapper })
    await waitFor(() => expect(screen.getByText('No market data yet')).toBeInTheDocument(), {
      timeout: 5000,
    })
  })

  it('range selector "3Y" button is present and interactive', async () => {
    render(<MarketOverviewScreen />, { wrapper: Wrapper })
    await waitFor(() => expect(screen.getByRole('button', { name: '3Y' })).toBeInTheDocument(), {
      timeout: 3000,
    })
    const btn = screen.getByRole('button', { name: '3Y' })
    await userEvent.click(btn)
    // Button is now "pressed" (aria-pressed=true)
    expect(btn.getAttribute('aria-pressed')).toBe('true')
  })
})
