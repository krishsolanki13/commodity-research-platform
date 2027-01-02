import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, it, expect } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { mockChartInstance, server } from '../../setup'
import { WalkForwardChart } from '@/components/charts/WalkForwardChart'
import { RunValidationTab } from '@/features/runs/RunValidationTab'
import { ValidationFoldTable } from '@/features/runs/ValidationFoldTable'
import { ValidationReportView } from '@/features/runs/ValidationReportView'
import type { components } from '@/api/schema'

type ValidationReportResponse = components['schemas']['ValidationReportResponse']
type WalkForwardFoldResponse = components['schemas']['WalkForwardFoldResponse']

const API = 'http://localhost:8000'

function Wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

const mockFolds = [
  { fold: 0, is_sharpe: 0.45, oos_sharpe: 0.38 },
  { fold: 1, is_sharpe: 0.52, oos_sharpe: null },
  { fold: 2, is_sharpe: -0.1, oos_sharpe: 0.05 },
]

function fold(
  fold_idx: number,
  overrides: Partial<WalkForwardFoldResponse> = {}
): WalkForwardFoldResponse {
  return {
    split: {
      fold_idx,
      train_start: '2015-01-01',
      train_end: '2018-01-01',
      test_start: '2018-01-15',
      test_end: '2019-01-01',
      n_train_bars: 750,
      n_test_bars: 250,
      embargo_bars: 10,
    },
    train_sharpe: 0.5,
    test_sharpe: 0.45,
    train_return: 0.12,
    test_return: 0.1,
    train_max_dd: -0.08,
    test_max_dd: -0.09,
    train_n_trades: 40,
    test_n_trades: 12,
    oos_is_sharpe_ratio: 0.9,
    valid: true,
    invalid_reason: null,
    ...overrides,
  }
}

function baseReport(overrides: Partial<ValidationReportResponse> = {}): ValidationReportResponse {
  return {
    validation_run_id: 'val-1',
    asset: 'gold',
    strategy_name: 'ema_crossover',
    parameters: { fast_period: 50 },
    n_splits: 1,
    embargo_bars: 10,
    computation_date: '2026-08-06',
    folds: [fold(0)],
    insample_sharpe: 0.52,
    outsample_sharpe: 0.44,
    insample_return: 0.1,
    outsample_return: 0.09,
    median_oos_is_sharpe_ratio: 0.9,
    sharpe_se: 0.1,
    psr: 0.812,
    n_trials: 7,
    sr_benchmark: 0.61,
    dsr: 0.334,
    is_significant: false,
    dsr_threshold: 0.95,
    dsr_method: 'null_approx',
    sharpe_se_method: 'mertens_2002',
    git_sha: '0458306e',
    dirty_flag: false,
    mode: 'fixed',
    status: 'ok',
    returns_basis: 'in_sample',
    n_folds_requested: 1,
    n_folds_valid: 1,
    ...overrides,
  }
}

function optimisedReport(
  overrides: Partial<ValidationReportResponse> = {}
): ValidationReportResponse {
  const chosen = { fast_period: 20, slow_period: 100 }
  return baseReport({
    mode: 'optimise',
    returns_basis: 'out_of_sample',
    insample_return: null,
    outsample_sortino: 0.58,
    outsample_max_drawdown: -0.071,
    oos_series: {
      index: [1514764800000, 1514851200000],
      columns: { return: [0.001, -0.002], equity: [1_001_000, 998_998] },
    },
    folds: [
      fold(0, { chosen_parameters: chosen }),
      fold(1, {
        chosen_parameters: chosen,
        test_sharpe: 0.1,
        oos_is_sharpe_ratio: 0.2,
        valid: false,
        invalid_reason: 'test_window_thin',
      }),
    ],
    parameter_stability: [
      { parameters: chosen, n_folds: 2 },
      { parameters: { fast_period: 50, slow_period: 200 }, n_folds: 0 },
    ],
    n_wfo_configs: 7,
    n_folds_requested: 2,
    ...overrides,
  })
}

describe('WalkForwardChart', () => {
  beforeEach(() => mockChartInstance.setOption.mockClear())

  it('renders without crashing with 3 folds of mock data', () => {
    expect(() => render(<WalkForwardChart folds={mockFolds} />, { wrapper: Wrapper })).not.toThrow()
    expect(screen.getByText('Walk-Forward Folds')).toBeInTheDocument()
  })

  it('renders loading state', () => {
    render(<WalkForwardChart folds={[]} loading={true} />, { wrapper: Wrapper })
    expect(document.querySelector('.animate-shimmer')).toBeTruthy()
  })

  // Input: a window without a Sharpe; before, it was drawn as a Sharpe of 0
  it('draws no bar for a null Sharpe', () => {
    render(<WalkForwardChart folds={mockFolds} />, { wrapper: Wrapper })
    const option = mockChartInstance.setOption.mock.calls.at(-1)![0] as {
      series: { data: { value: number | null }[] }[]
    }
    expect(option.series[1].data.map((d) => d.value)).toEqual([0.38, null, 0.05])
  })
})

describe('ValidationFoldTable', () => {
  function cells(foldOverrides: Partial<WalkForwardFoldResponse>) {
    const { container } = render(
      <ValidationFoldTable report={baseReport({ folds: [fold(0, foldOverrides)] })} />,
      { wrapper: Wrapper }
    )
    const row = container.querySelector('tbody tr')!
    return { row, test: row.children[4], ratio: row.children[5] }
  }

  // Input: training -0.5, test -0.6; the division gives 1.20, which reads as a success
  it.each([null, 1.2])('gives no colour and no ratio when training lost (%s)', (ratio) => {
    const {
      row,
      test,
      ratio: cell,
    } = cells({
      train_sharpe: -0.5,
      test_sharpe: -0.6,
      oos_is_sharpe_ratio: ratio,
    })
    expect(test).toHaveTextContent('\u22120.60')
    expect(cell).toHaveTextContent('\u2014')
    expect(row.querySelector('.text-gain, .text-warn, .text-loss')).toBeNull()
  })

  // Input: a good ratio from a window with too few days in a position
  it('gives no colour to a fold that is not valid', () => {
    const { row, ratio } = cells({ valid: false, invalid_reason: 'train_window_thin' })
    expect(ratio).toHaveTextContent('0.90')
    expect(row.querySelector('.text-gain, .text-warn, .text-loss')).toBeNull()
  })

  // Input: training 0.5, test 0.45
  it.each([
    [0.45, 0.9, 'text-gain', '0.90'],
    [0.3, 0.6, 'text-warn', '0.60'],
    [0.15, 0.3, 'text-loss', '0.30'],
  ])('colours a test Sharpe of %s against training 0.5', (sharpe, ratio, tone, text) => {
    const { test, ratio: cell } = cells({ test_sharpe: sharpe, oos_is_sharpe_ratio: ratio })
    expect(test).toHaveClass(tone)
    expect(cell).toHaveTextContent(text)
  })
})

describe('ValidationReportView', () => {
  // Input: a report with fixed parameters
  it('fixed parameters: never says out-of-sample', () => {
    render(<ValidationReportView report={baseReport()} />, { wrapper: Wrapper })
    expect(document.body.textContent).not.toMatch(/out.of.sample/i)
    expect(screen.getByText('Time-stability check (fixed parameters)')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Earlier window Sharpe' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Later window Sharpe' })).toBeInTheDocument()
  })

  // Input: 4 valid folds of 5; the server also averages the fold that is not valid
  it('fixed parameters: the hint of both means names every fold with a Sharpe', () => {
    render(
      <ValidationReportView report={baseReport({ n_folds_requested: 5, n_folds_valid: 4 })} />,
      {
        wrapper: Wrapper,
      }
    )
    const hints = [...document.querySelectorAll('[data-hint]')].map((node) =>
      node.getAttribute('data-hint')
    )
    const means = hints.filter((hint) => hint?.startsWith('Mean over'))
    expect(means).toEqual(Array(2).fill('Mean over all folds with a Sharpe, valid or not'))
  })

  // Input: a report of an optimisation
  it('optimisation: shows the track, its scope and what was counted', () => {
    render(<ValidationReportView report={optimisedReport()} />, { wrapper: Wrapper })
    const text = document.body.textContent
    expect(screen.getByText('Out-of-sample track')).toBeInTheDocument()
    expect(
      screen.getByText(
        'Out-of-sample covers the choice among the grid points. The grid itself, and ' +
          'parameters outside it, were chosen by the user.'
      )
    ).toBeInTheDocument()
    for (const label of ['SORTINO', 'MAX DRAWDOWN', 'PSR', 'DSR', 'DSR HURDLE', 'TRIALS COUNTED'])
      expect(screen.getByText(label)).toBeInTheDocument()
    expect(text).toContain('Standard error: Mertens (2002)')
    expect(text).toContain('DSR method: null_approx')
    expect(text).toContain('Valid folds: 1 of 2')
    expect(text).toContain('Median test/train Sharpe: 0.90')
  })

  it('optimisation: shows the choice of each fold and of each grid point', () => {
    render(<ValidationReportView report={optimisedReport()} />, { wrapper: Wrapper })
    const folds = screen.getByRole('table', { name: 'Folds' })
    expect(within(folds).getAllByText('fast_period 20, slow_period 100')).toHaveLength(2)
    expect(folds).toHaveTextContent('too few days with a position (test)')
    const grid = screen.getByRole('table', { name: 'Grid points' })
    expect(within(grid).getByRole('row', { name: /fast_period 20, slow_period 100 2/ }))
    expect(within(grid).getByRole('row', { name: /fast_period 50, slow_period 200 0/ }))
  })

  // Input: status no_track; every statistic is null
  it('says that there is no track', () => {
    render(
      <ValidationReportView
        report={optimisedReport({
          status: 'no_track',
          outsample_sharpe: null,
          outsample_return: null,
          psr: null,
          dsr: null,
          n_folds_valid: 0,
          folds: [
            fold(0, {
              train_sharpe: null,
              test_sharpe: null,
              oos_is_sharpe_ratio: null,
              valid: false,
              invalid_reason: 'no_eligible_configuration',
            }),
          ],
        })}
      />,
      { wrapper: Wrapper }
    )
    expect(screen.getByRole('status')).toHaveTextContent(/^No test track/)
    expect(screen.queryByText('PSR')).not.toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Folds' })).toHaveTextContent(
      'no grid point held a position on enough training days'
    )
  })

  // Input: 0 of 5 valid folds
  it('says that no fold is valid', () => {
    render(
      <ValidationReportView
        report={baseReport({
          n_folds_requested: 5,
          n_folds_valid: 0,
          outsample_sharpe: null,
          outsample_return: null,
          folds: [0, 1, 2, 3, 4].map((i) =>
            fold(i, { valid: false, invalid_reason: 'train_window_thin' })
          ),
        })}
      />,
      { wrapper: Wrapper }
    )
    expect(screen.getByRole('status')).toHaveTextContent(/^None of the 5 folds is valid/)
    expect(screen.getAllByText('too few days with a position (earlier window)')).toHaveLength(5)
  })
})

describe('what a report says it traded with', () => {
  const execution: NonNullable<ValidationReportResponse['execution']> = {
    source: 'run',
    run_id: 'run-1',
    sizing: { sizer: 'volatility_scaled', target_annual_vol: 0.1, method: 'point_in_time' },
    sizing_recorded: true,
    commission_per_trade: 7.5,
    slippage_ticks: 2,
    initial_capital_usd: 5_000_000,
    first_bar: '2012-01-03',
    last_bar: '2026-12-03',
  }

  it('states sizing, costs, capital and period', () => {
    render(<ValidationReportView report={optimisedReport({ execution })} />, { wrapper: Wrapper })
    expect(screen.getByText('Traded as the run was, 2012-01-03 to 2026-12-03')).toBeInTheDocument()
    expect(screen.getByText(/^Sizing: scaled by volatility, target 10/)).toBeInTheDocument()
    expect(
      screen.getByText(
        'Costs: $7.50 commission and 2 ticks of slippage a trade. Capital: $5,000,000'
      )
    ).toBeInTheDocument()
  })

  it('says that a run did not record its sizing', () => {
    const unrecorded = { ...execution, sizing_recorded: false }
    render(<ValidationReportView report={optimisedReport({ execution: unrecorded })} />, {
      wrapper: Wrapper,
    })
    expect(screen.getByText(/did not record its sizing/)).toBeInTheDocument()
  })

  it('does not guess for a report from before the record', () => {
    render(<ValidationReportView report={optimisedReport({ execution: null })} />, {
      wrapper: Wrapper,
    })
    expect(screen.getByText('Sizing and costs: not recorded for this run')).toBeInTheDocument()
  })
})

describe('RunValidationTab', () => {
  function openTab() {
    render(
      <RunValidationTab
        runId="run-1"
        asset="gold"
        strategyName="ema_crossover"
        parameters={{ fast_period: 50, slow_period: 200 }}
      />,
      { wrapper: Wrapper }
    )
  }

  function serveValidation(status: Record<string, unknown>) {
    const sent: Record<string, unknown>[] = []
    server.use(
      http.post(`${API}/api/validation/run`, async ({ request }) => {
        sent.push((await request.json()) as Record<string, unknown>)
        return HttpResponse.json({ validation_run_id: 'val-1', status: 'queued' }, { status: 202 })
      }),
      http.get(`${API}/api/validation/val-1/status`, () =>
        HttpResponse.json({ validation_run_id: 'val-1', ...status })
      ),
      http.get(`${API}/api/validation/val-1`, () => HttpResponse.json(optimisedReport()))
    )
    return sent
  }

  it('optimises by default, with the grid left to the server', async () => {
    const user = userEvent.setup()
    const sent = serveValidation({ status: 'running', completed: 12, total: 45 })
    openTab()
    await user.click(screen.getByRole('button', { name: 'Launch Walk-Forward Validation' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0]).toMatchObject({ mode: 'optimise', grid: null })
    expect(await screen.findByText(/12 of 45 training evaluations/)).toBeInTheDocument()
  })

  it('launches the check of fixed parameters', async () => {
    const user = userEvent.setup()
    const sent = serveValidation({ status: 'running' })
    openTab()
    await user.click(screen.getByRole('button', { name: /^Time-stability check/ }))
    expect(document.body.textContent).not.toMatch(/out.of.sample/i)
    await user.click(screen.getByRole('button', { name: 'Launch Time-Stability Check' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0]).toMatchObject({ mode: 'fixed', grid: null })
  })

  // Input: the tab of run-1. Before, the request named no run, and the server validated another
  // one: fixed notional, default costs and 1,000,000 of capital.
  it('asks for a validation of this run and names no sizing of its own', async () => {
    const user = userEvent.setup()
    const sent = serveValidation({ status: 'running' })
    openTab()
    await user.click(screen.getByRole('button', { name: 'Launch Walk-Forward Validation' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0].run_id).toBe('run-1')
    expect(sent[0]).not.toHaveProperty('sizing_method')
    expect(sent[0]).not.toHaveProperty('commission_per_trade')
  })
})
