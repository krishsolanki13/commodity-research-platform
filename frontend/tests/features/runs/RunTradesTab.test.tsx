import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { RunTradesTab } from '@/features/runs/RunTradesTab'
import { server } from '../../setup'
import type { components } from '@/api/schema'

type TradesPageResponse = components['schemas']['TradesPageResponse']

const trade = (direction: 'long' | 'short'): TradesPageResponse['trades'][number] => ({
  entry_date: '2020-01-02',
  exit_date: '2020-06-15',
  entry_price: 1500,
  exit_price: 1600,
  direction,
  duration_bars: 10,
  gross_pnl: 510,
  cost: 10,
  net_pnl: 500,
  return_pct: 0.05,
  force_closed: false,
})

const answer = (direction: string | null): TradesPageResponse => ({
  run_id: 'run-1',
  trades: [trade(direction === 'short' ? 'short' : 'long')],
  total: direction ? 79 : 158,
  page: 1,
  page_size: 100,
  stats: {
    n_trades: direction ? 79 : 158,
    avg_duration_bars: direction ? 31.5 : 27.4,
    avg_win: 20100,
    avg_loss: -9300,
    largest_win: 88000,
    largest_loss: -41000,
  },
})

describe('RunTradesTab', () => {
  // Input: 158 trades, of which the page holds one. Before, the browser averaged the page, so the
  // duration read 10.
  it('shows the statistics of all trades of the filter, not of the page', async () => {
    server.use(
      http.get('http://localhost:8000/api/runs/:runId/trades', ({ request }) =>
        HttpResponse.json(answer(new URL(request.url).searchParams.get('direction')))
      )
    )
    render(
      <QueryClientProvider client={new QueryClient()}>
        <RunTradesTab runId="run-1" />
      </QueryClientProvider>
    )
    expect(await screen.findByText('158')).toBeInTheDocument()
    expect(screen.getByText('$88.0k')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /short/i }))
    expect(await screen.findByText('79')).toBeInTheDocument()
    expect(screen.queryByText('158')).not.toBeInTheDocument()
  })
})
