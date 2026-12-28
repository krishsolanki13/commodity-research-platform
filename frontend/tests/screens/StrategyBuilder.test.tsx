import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route, useParams } from 'react-router-dom'
import { describe, it, expect } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../setup'
import { qk } from '@/api/queryKeys'
import StrategyBuilder from '@/screens/backtest/StrategyBuilder'
import { MOCK_RUN_ID } from '../mocks/fixtures/run-detail'
import { goldEmaEvalFixture } from '../mocks/fixtures/signal-eval'

function createTestClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
}

function RunDetailProbe() {
  const { runId } = useParams()
  return <div data-testid="run-detail-page" data-run-id={runId} />
}

function renderStrategyBuilder(url: string, qc = createTestClient(), withRunsRoute = false) {
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/backtest/new" element={<StrategyBuilder />} />
          {withRunsRoute && <Route path="/runs/:runId" element={<RunDetailProbe />} />}
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

const BASE_URL =
  '/backtest/new?asset=gold&strategy=ema_crossover&params=' +
  encodeURIComponent(JSON.stringify({ fast_period: 50, slow_period: 200 }))

describe('StrategyBuilder', () => {
  it('pre-fills asset and strategy context from URL params', async () => {
    renderStrategyBuilder(BASE_URL)
    await waitFor(() => expect(screen.getAllByText(/gold/i).length).toBeGreaterThan(0))
    expect(screen.getByRole('heading', { name: /strategy builder/i })).toBeInTheDocument()
  })

  it('shows cached signal evaluation when present in TanStack Query cache', async () => {
    const qc = createTestClient()
    const parsedParams = { fast_period: 50, slow_period: 200 }
    qc.setQueryData(qk.signalEvaluate('gold', 'ema_crossover', parsedParams), goldEmaEvalFixture)
    renderStrategyBuilder(BASE_URL, qc)
    await waitFor(() => expect(screen.getByText('Block ICIR')).toBeInTheDocument())
  })

  it('?evalOverride=1 shows IC Gate override notice in EvalSummaryCard', async () => {
    const overrideUrl = BASE_URL + '&evalOverride=1'
    renderStrategyBuilder(overrideUrl)
    await waitFor(() => expect(screen.getByText(/ic gate override/i)).toBeInTheDocument())
  })

  it('parses evaluation from URL searchParam', async () => {
    const evaluation = encodeURIComponent(
      JSON.stringify({
        ic: 0.05,
        icir: 0.8,
        turnover: 0.04,
        decay: [{ horizon: 1, ic: 0.05 }],
        evaluation_window: 100,
        computed_at: '2024-01-15T00:00:00Z',
        ic_band: 'strong',
        window: {
          from_date: '2018-01-01',
          to_date: '2019-12-31',
          first_bar: '2018-01-02',
          last_bar: '2019-12-31',
        },
      })
    )
    renderStrategyBuilder(`${BASE_URL}&evaluation=${evaluation}`)
    await waitFor(() => {
      expect(screen.getByText('0.050')).toBeInTheDocument()
      expect(screen.getByText('0.800')).toBeInTheDocument()
    })
    expect(screen.queryByText(/ic gate override/i)).not.toBeInTheDocument()
  })

  it('navigates to artifact run_id from status when it differs from poll_ id', async () => {
    const user = userEvent.setup()
    const pollId = 'poll_20260905_105607_carry_natural_gas'
    const artifactId = '20260905_105910_carry_natural_gas'
    server.use(
      http.post('http://localhost:8000/api/backtests', () =>
        HttpResponse.json({ run_id: pollId, status: 'queued' }, { status: 202 })
      ),
      http.get(`http://localhost:8000/api/backtests/${pollId}/status`, () =>
        HttpResponse.json({
          run_id: artifactId,
          status: 'complete',
          error: null,
          executed_at: '2026-09-05T10:59:10Z',
        })
      )
    )
    renderStrategyBuilder(BASE_URL, createTestClient(), true)
    await user.click(screen.getByRole('button', { name: /launch backtest/i }))
    await waitFor(() => expect(screen.getByTestId('run-detail-page')).toBeInTheDocument(), {
      timeout: 3000,
    })
    expect(screen.getByTestId('run-detail-page')).toHaveAttribute('data-run-id', artifactId)
  })

  it('clicking Launch Backtest triggers the POST /api/backtests mutation', async () => {
    const user = userEvent.setup()
    let postWasCalled = false
    server.use(
      http.post('http://localhost:8000/api/backtests', () => {
        postWasCalled = true
        return HttpResponse.json({ run_id: MOCK_RUN_ID, status: 'queued' }, { status: 202 })
      })
    )
    renderStrategyBuilder(BASE_URL, createTestClient(), false)
    await user.click(screen.getByRole('button', { name: /launch backtest/i }))
    await waitFor(() => expect(postWasCalled).toBe(true))
  })

  it('navigates to /runs/:runId after backtest reaches complete status', async () => {
    const user = userEvent.setup()
    renderStrategyBuilder(BASE_URL, createTestClient(), true)
    await user.click(screen.getByRole('button', { name: /launch backtest/i }))
    await waitFor(() => expect(screen.getByTestId('run-detail-page')).toBeInTheDocument(), {
      timeout: 3000,
    })
  })

  it('shows curve coverage restriction for Carry and hides it for EMA', async () => {
    renderStrategyBuilder('/backtest/new?asset=gold&strategy=carry')
    await waitFor(
      () =>
        expect(
          screen.getByText(/Carry requires futures curve data available from 2024-09-27/)
        ).toBeInTheDocument(),
      { timeout: 5000 }
    )
    expect(screen.getByLabelText('From date')).toHaveAttribute('min', '2024-09-27')
  })

  it('does not show curve coverage restriction for ema_crossover', async () => {
    renderStrategyBuilder(BASE_URL)
    await waitFor(() => expect(screen.getByRole('heading', { name: /strategy builder/i })).toBeInTheDocument())
    expect(
      screen.queryByText(/Carry requires futures curve data available from/)
    ).not.toBeInTheDocument()
    expect(screen.getByLabelText('From date')).not.toHaveAttribute('min')
  })
})

// Launch request, evaluation and refusals

const EVALUATION_2018_2019 = {
  ...goldEmaEvalFixture.evaluation,
  window: {
    from_date: '2018-01-01',
    to_date: '2019-12-31',
    first_bar: '2018-01-02',
    last_bar: '2019-12-31',
  },
}

function urlWith(evaluation: unknown, params: Record<string, unknown>) {
  return (
    '/backtest/new?asset=gold&strategy=ema_crossover' +
    `&params=${encodeURIComponent(JSON.stringify(params))}` +
    `&evaluation=${encodeURIComponent(JSON.stringify(evaluation))}`
  )
}

/** Record the launch request and answer it like the server does. */
function captureLaunch() {
  const captured: { body: Record<string, unknown> | null } = { body: null }
  server.use(
    http.post('http://localhost:8000/api/backtests', async ({ request }) => {
      captured.body = (await request.json()) as Record<string, unknown>
      return HttpResponse.json({ run_id: MOCK_RUN_ID, status: 'queued' }, { status: 202 })
    })
  )
  return captured
}

async function launchAndRead(url: string) {
  const user = userEvent.setup()
  const captured = captureLaunch()
  renderStrategyBuilder(url)
  await screen.findByText('fast_period')
  await user.click(screen.getByRole('button', { name: /launch backtest/i }))
  await waitFor(() => expect(captured.body).not.toBeNull())
  return captured.body!
}

describe('StrategyBuilder launch request', () => {
  // Input: an evaluation of 2018-2019 beside a backtest from 2015
  it('sends the window of the evaluation and neither removed field', async () => {
    const body = await launchAndRead(
      urlWith(EVALUATION_2018_2019, { fast_period: 50, slow_period: 200 })
    )
    expect(body.evaluation_window).toEqual({ from_date: '2018-01-01', to_date: '2019-12-31' })
    expect(body.from_date).toBe('2015-01-01')
    expect(body).not.toHaveProperty('signal_threshold')
    expect(body).not.toHaveProperty('signal_evaluation')
  })

  it('sends a null window with the override', async () => {
    const body = await launchAndRead(`${BASE_URL}&evalOverride=1`)
    expect(body.evaluation_window).toBeNull()
  })

  // Input: a link whose evaluation has no window
  it('treats an old link as not evaluated', async () => {
    const old = { ...EVALUATION_2018_2019, window: undefined }
    const oldLink = urlWith(old, { fast_period: 50, slow_period: 200 })
    const { unmount } = renderStrategyBuilder(oldLink)
    expect(await screen.findByText('No evaluation found')).toBeInTheDocument()
    unmount()
    expect((await launchAndRead(oldLink)).evaluation_window).toBeNull()
  })

  it('sends the target volatility, shown for volatility scaling only', async () => {
    const user = userEvent.setup()
    const captured = captureLaunch()
    renderStrategyBuilder(BASE_URL)
    expect(screen.queryByText('target_annual_vol')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Volatility Scaled' }))
    expect(screen.getByLabelText(/target volatility a year per asset/i)).toHaveValue(0.01)
    expect(screen.getByText(/1% a year per asset/)).toBeInTheDocument()
    expect(screen.queryByText('notional_usd')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /launch backtest/i }))
    await waitFor(() => expect(captured.body).not.toBeNull())
    expect(captured.body).toMatchObject({
      sizing_method: 'volatility_scaled',
      target_annual_vol: 0.01,
    })
  })
})

describe('StrategyBuilder evaluation of another signal', () => {
  // Input: an evaluation for 20/50; the slow period becomes 200
  it('drops the evaluation when a parameter changes', async () => {
    renderStrategyBuilder(urlWith(EVALUATION_2018_2019, { fast_period: 20, slow_period: 50 }))
    const slow = await screen.findByLabelText('Slow EMA period')
    expect(screen.queryByText('No evaluation found')).not.toBeInTheDocument()
    fireEvent.change(slow, { target: { value: '200' } })
    expect(await screen.findByText('No evaluation found')).toBeInTheDocument()
  })

  it('drops the evaluation when the strategy changes', async () => {
    const user = userEvent.setup()
    renderStrategyBuilder(urlWith(EVALUATION_2018_2019, { fast_period: 20, slow_period: 50 }))
    await user.click(await screen.findByText('Momentum'))
    expect(await screen.findByText('No evaluation found')).toBeInTheDocument()
  })

  it('drops the evaluation when the asset changes', async () => {
    const user = userEvent.setup()
    renderStrategyBuilder(urlWith(EVALUATION_2018_2019, { fast_period: 20, slow_period: 50 }))
    await screen.findByText('fast_period')
    await user.click(screen.getByRole('combobox', { name: 'Select asset' }))
    await user.click(await screen.findByRole('option', { name: /silver/i }))
    expect(await screen.findByText('No evaluation found')).toBeInTheDocument()
  })

  // Input: only the end date of the backtest changes
  it('keeps the evaluation when only a date changes', async () => {
    renderStrategyBuilder(urlWith(EVALUATION_2018_2019, { fast_period: 20, slow_period: 50 }))
    await screen.findByText('fast_period')
    const to = screen.getByLabelText('To date')
    fireEvent.change(to, { target: { value: '2024-06-28' } })
    fireEvent.blur(to)
    await waitFor(() => expect(screen.getByLabelText('To date')).toHaveValue('2024-06-28'))
    expect(screen.queryByText('No evaluation found')).not.toBeInTheDocument()
  })
})
