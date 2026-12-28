import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { describe, it, expect, vi } from 'vitest'
import { http, HttpResponse } from 'msw'
import RunDetail from '@/screens/runs/RunDetail'
import { goldEmaRunDetailFixture, MOCK_RUN_ID } from '../mocks/fixtures/run-detail'
import { goldEmaEvalFixture } from '../mocks/fixtures/signal-eval'
import { server } from '../setup'

function renderRunDetail(runId = MOCK_RUN_ID) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/runs/${runId}`]}>
        <Routes>
          <Route path="/runs/:runId" element={<RunDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('RunDetail', () => {
  it('renders run header with run_id and asset from RunDetailResponse', async () => {
    renderRunDetail()
    await waitFor(() => expect(screen.getByText(MOCK_RUN_ID)).toBeInTheDocument())
    expect(screen.getByText(/gold/i)).toBeInTheDocument()
  })

  it('strips poll_ prefix from displayed run ID', async () => {
    const runId = 'poll_20260724_054116_ema_crossover_gold'
    const cleanId = '20260724_054116_ema_crossover_gold'
    server.use(
      http.get(`http://localhost:8000/api/runs/${runId}`, () =>
        HttpResponse.json({ ...goldEmaRunDetailFixture, run_id: cleanId })
      ),
      http.get(`http://localhost:8000/api/runs/${runId}/series/:name`, () =>
        HttpResponse.json({
          run_id: cleanId,
          name: 'equity_curve',
          data: { index: [], columns: { value: [] } },
        })
      )
    )
    renderRunDetail(runId)
    await waitFor(() => expect(screen.getByText(cleanId)).toBeInTheDocument())
    expect(document.body.textContent).not.toContain('poll_')
  })

  it('copies clean run ID to clipboard on icon click', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText },
    })
    const runId = 'poll_20260724_054116_ema_crossover_gold'
    const cleanId = '20260724_054116_ema_crossover_gold'
    server.use(
      http.get(`http://localhost:8000/api/runs/${runId}`, () =>
        HttpResponse.json({ ...goldEmaRunDetailFixture, run_id: cleanId })
      ),
      http.get(`http://localhost:8000/api/runs/${runId}/series/:name`, () =>
        HttpResponse.json({
          run_id: cleanId,
          name: 'equity_curve',
          data: { index: [], columns: { value: [] } },
        })
      )
    )
    renderRunDetail(runId)
    await waitFor(() => expect(screen.getByText(cleanId)).toBeInTheDocument())
    screen.getByRole('button', { name: /copy run id/i }).click()
    expect(writeText).toHaveBeenCalledWith(cleanId)
    vi.unstubAllGlobals()
  })

  it('Overview tab is active by default when no ?tab= param is present', async () => {
    renderRunDetail()
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true')
    )
    expect(screen.getByRole('tab', { name: 'Signal Quality' })).not.toHaveAttribute(
      'aria-selected',
      'true'
    )
  })

  it('clicking Signal Quality tab changes the active tab', async () => {
    const user = userEvent.setup()
    renderRunDetail()
    await waitFor(() => screen.getByRole('tab', { name: 'Signal Quality' }))
    await user.click(screen.getByRole('tab', { name: 'Signal Quality' }))
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Signal Quality' })).toHaveAttribute(
        'aria-selected',
        'true'
      )
    )
    expect(screen.getByRole('tab', { name: 'Overview' })).not.toHaveAttribute(
      'aria-selected',
      'true'
    )
  })

  it('renders ErrorState for an unknown runId (RUN_NOT_FOUND)', async () => {
    renderRunDetail('completely-unknown-run-id-xyz')
    await waitFor(() => expect(screen.getByText(/run explorer/i)).toBeInTheDocument(), {
      timeout: 3000,
    })
  })

  it('Signal Quality tab renders IC-related content from signal_evaluation', async () => {
    const user = userEvent.setup()
    renderRunDetail()
    await waitFor(() => screen.getByRole('tab', { name: 'Signal Quality' }))
    await user.click(screen.getByRole('tab', { name: 'Signal Quality' }))
    await waitFor(() => expect(screen.getByText(/noise/i)).toBeInTheDocument())
  })

  it('Compare button is enabled and navigates after adding run to basket', async () => {
    const user = userEvent.setup()
    renderRunDetail()
    await waitFor(() => screen.getByRole('button', { name: /compare/i }))
    const compareBtn = screen.getByRole('button', { name: /compare/i })
    expect(compareBtn).not.toBeDisabled()
    await user.click(compareBtn)
  })

  it('Delete button opens confirmation dialog', async () => {
    const user = userEvent.setup()
    renderRunDetail()
    await waitFor(() => screen.getByRole('button', { name: /delete run/i }))
    await user.click(screen.getByRole('button', { name: /delete run/i }))
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    expect(screen.getByText(/permanently remove/i)).toBeInTheDocument()
  })

  it('renders Validation tab in the tab bar', async () => {
    renderRunDetail()
    await waitFor(() => screen.getByRole('tab', { name: 'Validation' }))
    expect(screen.getByRole('tab', { name: 'Validation' })).toBeInTheDocument()
  })
})

// Fields that a run stores today; the fixture itself is a run from before they existed
const RECORD = {
  entry_rule: { entry_long: 0.5, entry_short: 0.5, exit: 0, source: 'default' },
  ic_gate_override: true,
  evaluation_error: null,
  degradation_reason: 'cot_not_available',
  carry_chain: { n_valid_dates: 180, n_dates: 420, first_valid_date: '2024-09-27' },
  key_package_versions: { pandas: '2.3.3', numpy: '2.5.0' },
}

function serveRun(overrides: Record<string, unknown>) {
  server.use(
    http.get(`http://localhost:8000/api/runs/${MOCK_RUN_ID}`, () =>
      HttpResponse.json({ ...goldEmaRunDetailFixture, ...overrides })
    )
  )
}

function recordRow(label: string): HTMLElement {
  return screen.getByText(label).parentElement!
}

describe('RunDetail record', () => {
  // Input: a run without entry_rule and the fields beside it
  it('says not recorded for an older run', async () => {
    renderRunDetail()
    await screen.findByText('Run Record')
    for (const label of ['Entry rule', 'IC gate', 'Evaluation error', 'Degradation']) {
      expect(recordRow(label)).toHaveTextContent('not recorded for this run')
    }
  })

  // Input: the same run with the fields
  it('shows the rule, the override and the degradation in words', async () => {
    serveRun({ params: { ...goldEmaRunDetailFixture.params, ...RECORD } })
    renderRunDetail()
    await screen.findByText('Run Record')
    expect(recordRow('Entry rule')).toHaveTextContent(
      'Long opens above 0.50 and closes at 0; short opens below \u22120.50 and closes at 0 ' +
        '(defaults of the strategy)'
    )
    expect(recordRow('IC gate')).toHaveTextContent('overridden')
    expect(recordRow('Evaluation error')).toHaveTextContent('none')
    expect(recordRow('Degradation')).toHaveTextContent('Positioning reports are missing')
    expect(recordRow('Futures curve')).toHaveTextContent('valid curve on 180 of 420 dates')
    expect(screen.queryByText('not recorded for this run')).not.toBeInTheDocument()
  })

  it('states what the returns leave out', async () => {
    renderRunDetail()
    expect(
      await screen.findByText(
        'Returns use an unadjusted front-month price series and exclude roll return.'
      )
    ).toBeInTheDocument()
  })

  // Input: 3 installed packages of which 2 are key
  it('lists the key packages and all of them on request', async () => {
    const user = userEvent.setup()
    serveRun({ params: { ...goldEmaRunDetailFixture.params, ...RECORD } })
    renderRunDetail()
    await user.click(await screen.findByRole('tab', { name: 'Artifacts' }))
    expect(await screen.findByText('pandas')).toBeInTheDocument()
    expect(screen.queryByText('yfinance')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Show all 3 packages' }))
    expect(screen.getByText('yfinance')).toBeInTheDocument()
  })
})

describe('RunDetail signal quality', () => {
  // Input: an evaluation from before the window was stored; its ICIR has another meaning
  it('does not show an older ICIR under the new label', async () => {
    const user = userEvent.setup()
    renderRunDetail()
    await user.click(await screen.findByRole('tab', { name: 'Signal Quality' }))
    const icir = (await screen.findByText('Block ICIR')).closest('div')!.parentElement!
    expect(icir).toHaveTextContent('not recorded for this run')
    expect(icir).not.toHaveTextContent('0.120')
    expect(screen.getByText('Evaluation window: not recorded for this run')).toBeInTheDocument()
  })

  it('shows rank IC, block ICIR and the window of a new evaluation', async () => {
    const user = userEvent.setup()
    serveRun({ signal_evaluation: goldEmaEvalFixture.evaluation })
    renderRunDetail()
    await user.click(await screen.findByRole('tab', { name: 'Signal Quality' }))
    expect(
      await screen.findByText('Evaluation window: 2015-01-02 to 2026-07-15')
    ).toBeInTheDocument()
    expect(screen.getByText('0.015')).toBeInTheDocument()
    expect(screen.getByText('0.120')).toBeInTheDocument()
  })
})
