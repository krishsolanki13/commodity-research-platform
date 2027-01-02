/**
 * A refused request shows the sentence of the server next to its button, and the button works
 * again. The server refuses in two shapes: its own envelope for parameter checks, and a list for
 * the validation of the request itself.
 */
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { describe, expect, it, vi } from 'vitest'
import { server } from '../setup'
import StrategyBuilder from '@/screens/backtest/StrategyBuilder'
import { PortfolioAnalytics } from '@/screens/portfolio/PortfolioAnalytics'
import { SweepExplorer } from '@/screens/sweeps/SweepExplorer'
import ResearchWorkbench from '@/screens/research/ResearchWorkbench'
import { RunValidationTab } from '@/features/runs/RunValidationTab'

const API = 'http://localhost:8000'

const SHAPES = [
  {
    shape: 'envelope',
    sentence: 'slow_period must be greater than fast_period.',
    body: {
      error: {
        code: 'INVALID_PARAMETERS',
        message: 'slow_period must be greater than fast_period.',
        field_errors: { slow_period: 'too small' },
      },
    },
  },
  {
    shape: 'list',
    sentence: 'signal_threshold was removed; use the strategy parameters',
    body: {
      detail: [
        {
          type: 'value_error',
          loc: ['body'],
          msg: 'signal_threshold was removed; use the strategy parameters',
        },
      ],
    },
  },
]

const EMA = encodeURIComponent(JSON.stringify({ fast_period: 50, slow_period: 200 }))

const PANELS: { name: string; path: string; url: string; screen: ReactElement; button: RegExp }[] =
  [
    {
      name: 'backtest launch',
      path: '/api/backtests',
      url: `/?asset=gold&strategy=ema_crossover&params=${EMA}`,
      screen: <StrategyBuilder />,
      button: /launch backtest/i,
    },
    {
      name: 'portfolio launch',
      path: '/api/portfolio/run',
      url: '/',
      screen: <PortfolioAnalytics />,
      button: /launch portfolio backtest/i,
    },
    {
      name: 'signal generation',
      path: '/api/signals/generate',
      url: `/?asset=gold&strategy=ema_crossover&params=${EMA}`,
      screen: <ResearchWorkbench />,
      button: /evaluate signal/i,
    },
    {
      name: 'signal evaluation',
      path: '/api/signals/evaluate',
      url: `/?asset=gold&strategy=ema_crossover&params=${EMA}`,
      screen: <ResearchWorkbench />,
      button: /evaluate signal/i,
    },
    {
      name: 'validation launch',
      path: '/api/validation/run',
      url: '/',
      screen: (
        <RunValidationTab
          runId="run-1"
          asset="gold"
          strategyName="ema_crossover"
          parameters={{ fast_period: 50, slow_period: 200 }}
        />
      ),
      button: /launch .*validation/i,
    },
  ]

function open(element: ReactElement, url: string) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>{element}</MemoryRouter>
    </QueryClientProvider>
  )
}

describe.each(SHAPES)('a 422 as $shape', ({ sentence, body }) => {
  it.each(PANELS)('is shown next to the button: $name', async (panel) => {
    const user = userEvent.setup()
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    let requests = 0
    server.use(
      http.post(`${API}${panel.path}`, () => {
        requests += 1
        return HttpResponse.json(body, { status: 422 })
      })
    )
    open(panel.screen, panel.url)

    const button = await screen.findByRole('button', { name: panel.button })
    await waitFor(() => expect(button).toBeEnabled())
    await user.click(button)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(sentence)
    expect(button.parentElement).toContainElement(alert)

    const again = screen.getByRole('button', { name: panel.button })
    await waitFor(() => expect(again).toBeEnabled())
    await user.click(again)
    await waitFor(() => expect(requests).toBe(2))
  })

  it('is shown next to the button: sweep launch', async () => {
    const user = userEvent.setup()
    server.use(
      http.get(`${API}/api/sweeps`, () => HttpResponse.json({ sweeps: [], total: 0 })),
      http.post(`${API}/api/sweeps`, () => HttpResponse.json(body, { status: 422 }))
    )
    open(<SweepExplorer />, '/?asset=gold&strategy_name=donchian_breakout')
    await user.type(await screen.findByPlaceholderText(/e\.g\. 10, 20/), '20, 55')
    const button = screen.getByRole('button', { name: /launch sweep/i })
    await user.click(button)
    const alert = await screen.findByRole('alert')
    expect(within(alert).getByText(sentence)).toBeInTheDocument()
    await waitFor(() => expect(button).toBeEnabled())
  })
})
